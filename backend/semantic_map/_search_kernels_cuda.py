import torch
import triton
import triton.language as tl
from ._operators_cuda import _combine, _standardize


@triton.jit
def _views(
    X,
    Scale,
    Text,
    Cred,
    Y,
    Stats,
    N: tl.constexpr,
    INT4: tl.constexpr,
    AGG: tl.constexpr,
):
    # Two panoramas per program. Each group consumes contiguous packed bytes.
    block = tl.program_id(0)
    pano = block * 2 + tl.arange(0, 2)
    rows = block.to(tl.int64) * 16 + tl.arange(0, 16)
    k = tl.arange(0, 128)
    acc = tl.full((16, 128), 0.0, tl.float32)
    for g in range(32):
        if INT4:
            # Load each nibble pair once. Join puts even then odd in original order.
            pair = tl.arange(0, 64)
            byte = tl.load(
                X + rows[:, None] * 2048 + g * 64 + pair[None, :],
                rows[:, None] < N * 8,
                0,
            ).to(tl.int32)
            low = ((byte & 15) ^ 8) - 8
            high = (byte >> 4) ^ 8
            vals = tl.reshape(tl.join(low, high - 8), (16, 128)).to(tl.float32)
            scale = tl.load(Scale + rows * 32 + g, rows < N * 8, 0.0).to(tl.float32)
            vals *= scale[:, None]
        else:
            vals = tl.load(
                X + rows[:, None] * 4096 + g * 128 + k[None, :],
                rows[:, None] < N * 8,
                0.0,
            ).to(tl.float32)
        query = tl.load(Text + g * 128 + k).to(tl.float32)
        acc += vals * query[None, :]
    dots = tl.reshape(tl.sum(acc, 1), (2, 8))
    if AGG == 0:
        pooled = tl.max(dots, 1)
    elif AGG == 1:
        idx = tl.argmax(dots, 1)
        second = tl.max(
            tl.where(tl.arange(0, 8)[None, :] != idx[:, None], dots, -float("inf")), 1
        )
        pooled = (tl.max(dots, 1) + second) * 0.5
    else:
        pooled = tl.sum(dots, 1) * 0.125
    y = pooled * tl.load(Cred + pano, pano < N, 0.0)
    count = tl.minimum(2, N - block * 2)
    mean = tl.sum(tl.where(pano < N, y, 0.0), 0) / count
    m2 = tl.sum(tl.where(pano < N, (y - mean) * (y - mean), 0.0), 0)
    tl.store(Y + pano, y, pano < N)
    tl.store(Stats + block * 3, count)
    tl.store(Stats + block * 3 + 1, mean)
    tl.store(Stats + block * 3 + 2, m2)


def scan(x, scales, text, cred, raw, stats, agg):
    if x.ndim == 2:
        from ._operators_cuda import _text_stage

        _text_stage[(triton.cdiv(len(x), 16),)](
            x, text, cred, raw, stats, len(x), 4096, 16, 128
        )
        return
    _views[(triton.cdiv(len(x), 2),)](
        x,
        scales,
        text,
        cred,
        raw,
        stats,
        len(x),
        x.dtype == torch.uint8,
        {"max": 0, "top2": 1, "mean": 2}[agg],
        num_warps=4,
    )


def normalize(y, stats):
    while len(stats) > 1:
        n = triton.cdiv(len(stats), 256)
        nxt = torch.empty((n, 3), device=y.device, dtype=torch.float32)
        _combine[(n,)](stats, nxt, len(stats), 256)
        stats = nxt
    _standardize[(triton.cdiv(len(y), 256),)](y, stats, len(y), 256)
    return stats
