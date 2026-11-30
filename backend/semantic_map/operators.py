"""Lazy model operators with native Torch fallbacks."""


def _cuda_backend(tensor):
    if tensor.is_cuda:
        try:
            from . import _operators_cuda

            return _operators_cuda
        except ModuleNotFoundError as exc:
            if exc.name != "triton":
                raise
    return None


def fused_swiglu(g, u):
    backend = _cuda_backend(g)
    if backend is None:
        from torch.nn.functional import silu

        return silu(g) * u
    return backend.fused_swiglu(g, u)


def fused_rms(x, weight, eps, offset=False):
    backend = _cuda_backend(x)
    if backend is None:
        values = x.float()
        normalized = values * (values.square().mean(-1, keepdim=True) + eps).rsqrt()
        return (
            normalized * (1.0 + weight.float())
            if offset
            else normalized.to(x.dtype) * weight
        )
    return backend.fused_rms(x, weight, eps, offset)


def rotary(q, k, cos, sin, unsqueeze_dim=1):
    backend = _cuda_backend(q)
    if backend is not None and unsqueeze_dim == 1:
        return backend.rotary(q, k, cos, sin, unsqueeze_dim=1)
    import torch

    c, s = cos.unsqueeze(unsqueeze_dim), sin.unsqueeze(unsqueeze_dim)

    def apply(x):
        r = c.shape[-1]
        rotated = torch.cat((-x[..., r // 2 : r], x[..., : r // 2]), dim=-1)
        return torch.cat((x[..., :r] * c + rotated * s, x[..., r:]), dim=-1)

    return apply(q), apply(k)
