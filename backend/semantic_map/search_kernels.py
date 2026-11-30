"""CUDA stage entry points. CPU scoring dispatches to search_index.reference_scores."""


def scan(x, scales, text, cred, raw, stats, agg):
    from ._search_kernels_cuda import scan as scan_cuda

    return scan_cuda(x, scales, text, cred, raw, stats, agg)


def normalize(y, stats):
    from ._search_kernels_cuda import normalize as normalize_cuda

    return normalize_cuda(y, stats)
