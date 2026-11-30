"""GPU kernels used by the online scorer and model adapters."""

import torch
import triton
import triton.language as tl


@triton.jit
def _text_stage(
    X,
    T,
    W,
    Y,
    Stats,
    N: tl.constexpr,
    D: tl.constexpr,
    R: tl.constexpr,
    K: tl.constexpr,
):
    block = tl.program_id(0)
    r = block * R + tl.arange(0, R)
    k = tl.arange(0, K)
    acc = tl.full((R, K), 0, tl.float32)
    for j in range(0, D, K):
        v = tl.load(
            X + r[:, None].to(tl.int64) * D + j + k[None, :], r[:, None] < N, 0
        ).to(tl.float32)
        t = tl.load(T + j + k).to(tl.float32)
        acc += v * t[None, :]
    weighted = tl.sum(acc, 1) * tl.load(W + r, r < N, 0)
    count = tl.minimum(N - block * R, R)
    mean = tl.sum(weighted, 0) / count
    m2 = tl.sum(tl.where(r < N, (weighted - mean) * (weighted - mean), 0.0), 0)
    tl.store(Y + r, weighted, r < N)
    tl.store(Stats + block * 3, count.to(tl.float32))
    tl.store(Stats + block * 3 + 1, mean)
    tl.store(Stats + block * 3 + 2, m2)


@triton.jit
def _combine(S, O, N: tl.constexpr, R: tl.constexpr):
    b = tl.program_id(0)
    ids = b * R + tl.arange(0, R)
    n = tl.load(S + ids * 3, ids < N, 0.0)
    u = tl.load(S + ids * 3 + 1, ids < N, 0.0)
    m2 = tl.load(S + ids * 3 + 2, ids < N, 0.0)
    count = tl.sum(n, 0)
    mean = tl.sum(n * u, 0) / count
    # Chan's parallel combination of Welford (count, mean, M2).
    varsum = tl.sum(m2 + n * (u - mean) * (u - mean), 0)
    tl.store(O + b * 3, count)
    tl.store(O + b * 3 + 1, mean)
    tl.store(O + b * 3 + 2, varsum)


@triton.jit
def _standardize(Y, S, N: tl.constexpr, B: tl.constexpr):
    ids = tl.program_id(0) * B + tl.arange(0, B)
    count, mean, m2 = tl.load(S), tl.load(S + 1), tl.load(S + 2)
    std = tl.sqrt(m2 / count) + 1.0e-12
    tl.store(Y + ids, (tl.load(Y + ids, ids < N, 0.0) - mean) / std, ids < N)


@triton.jit
def _rms(
    X,
    Weight,
    Y,
    D: tl.constexpr,
    EPS: tl.constexpr,
    OFFSET: tl.constexpr,
    B: tl.constexpr,
):
    row = tl.program_id(0).to(tl.int64)
    i = tl.arange(0, B)
    x = tl.load(X + row * D + i, i < D, 0).to(tl.float32)
    w = tl.load(Weight + i, i < D, 0)
    v = x * tl.div_rn(1.0, tl.sqrt_rn(tl.sum(x * x, 0) / D + EPS))
    if OFFSET:
        out = v * (1.0 + w.to(tl.float32))
    else:
        out = v.to(X.dtype.element_ty) * w
    tl.store(Y + row * D + i, out, i < D)


@triton.jit
def _swiglu(G, U, Y, N: tl.constexpr, B: tl.constexpr):
    i = tl.program_id(0) * B + tl.arange(0, B)
    g = tl.load(G + i, i < N, 0)
    u = tl.load(U + i, i < N, 0)
    gf = g.to(tl.float32)
    activated = (gf * tl.sigmoid(gf)).to(g.dtype)
    tl.store(Y + i, activated * u, i < N)


def fused_rms(x, w, eps, offset=False):
    x = x.contiguous()
    y = torch.empty_like(x)
    d = x.shape[-1]
    _rms[(x.numel() // d,)](
        x, w, y, d, eps, offset, triton.next_power_of_2(d), enable_fp_fusion=False
    )
    return y


def fused_swiglu(g, u):
    y = torch.empty_like(g)
    _swiglu[(triton.cdiv(g.numel(), 512),)](g, u, y, g.numel(), 512)
    return y


@triton.jit
def _rope(
    X,
    C,
    S,
    Y,
    H: tl.constexpr,
    L: tl.constexpr,
    D: tl.constexpr,
    R: tl.constexpr,
    XB: tl.constexpr,
    XH: tl.constexpr,
    XL: tl.constexpr,
    CB: tl.constexpr,
    CL: tl.constexpr,
    B: tl.constexpr,
):
    row = tl.program_id(0).to(tl.int64)
    i = tl.arange(0, B)
    b = row // (H * L)
    h = (row // L) % H
    token = row % L
    off = b * XB + h * XH + token * XL
    x = tl.load(X + off + i, i < D, 0)
    partner = (i + R // 2) % R
    v = tl.load(X + off + partner, i < R, 0)
    v = tl.where(i < R // 2, -v, v)
    c = tl.load(C + b * CB + token * CL + i, i < R, 0)
    s = tl.load(S + b * CB + token * CL + i, i < R, 0)
    first = (x * c).to(x.dtype)
    second = (v * s).to(x.dtype)
    tl.store(Y + row * D + i, tl.where(i < R, first + second, x), i < D)


def rotary(q, k, cos, sin, *args, **kw):
    assert kw.get("unsqueeze_dim", 1) == 1 and cos.stride(-1) == sin.stride(-1) == 1

    def transform(x):
        b, h, l, d = x.shape
        assert (
            x.stride(-1) == 1
            and cos.shape[-1] % 2 == 0
            and cos.stride() == sin.stride()
        )
        y = torch.empty(x.shape, device=x.device, dtype=x.dtype)
        _rope[(b * h * l,)](
            x,
            cos,
            sin,
            y,
            h,
            l,
            d,
            cos.shape[-1],
            *x.stride()[:3],
            *cos.stride()[:2],
            triton.next_power_of_2(d),
            enable_fp_fusion=False,
        )
        return y

    return transform(q), transform(k)
