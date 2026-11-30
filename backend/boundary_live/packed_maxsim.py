"""CUDA dispatch for Boundary Live. CPU catalog/precheck imports are dependency-free."""


def backend():
    try:
        if __package__:
            from . import _packed_cuda
        else:
            import _packed_cuda
        return _packed_cuda
    except ModuleNotFoundError as exc:
        if exc.name not in {"torch", "triton"}:
            raise
        return None


def reference_score(target, q, query_weights, rounded=False):
    """Exact bounded reference for Torch on CPU or CUDA without Triton."""
    import numpy as np
    import torch

    def trim(values, weights):
        order = values.argsort(descending=True)
        sorted_values = values[order]
        sorted_weights = weights[order]
        kept = torch.minimum(
            sorted_weights,
            (0.8 - sorted_weights.cumsum(0) + sorted_weights).clamp_min(0),
        )
        return (sorted_values.masked_fill(sorted_weights == 0, 0) * kept).sum() / 0.8

    windows = target.data.tree.query_ball_point(target.centers, target.radius_m)
    result = np.empty(len(windows), dtype=np.float32)
    q = q.float().contiguous()
    qw = query_weights.float().to(q.device)
    features = target.descriptors
    for i, members in enumerate(windows):
        if not len(members):
            raise ValueError("Empty target window")
        area = np.asarray(target.data.area[members], dtype=np.float32)
        tw = torch.as_tensor(area / area.sum(), device=q.device)
        left = torch.full((len(q),), -float("inf"), device=q.device)
        right = torch.full((len(members),), -float("inf"), device=q.device)
        for lo in range(0, len(members), 64):
            ids = members[lo : lo + 64]
            x = features[ids].to(device=q.device, dtype=torch.float32)
            for start in range(0, len(q), 128):
                query = q[start : start + 128]
                dots = query @ x.T
                if rounded:
                    dots = dots.bfloat16().float()
                dots.masked_fill_(
                    qw[start : start + len(query), None] <= 0, -float("inf")
                )
                dots.masked_fill_(tw[lo : lo + len(x)][None, :] <= 0, -float("inf"))
                left[start : start + len(query)] = torch.maximum(
                    left[start : start + len(query)], dots.amax(1)
                )
                right[lo : lo + len(x)] = torch.maximum(
                    right[lo : lo + len(x)], dots.amax(0)
                )
        result[i] = (0.5 * (trim(left, qw) + trim(right, tw))).item()
    return result
