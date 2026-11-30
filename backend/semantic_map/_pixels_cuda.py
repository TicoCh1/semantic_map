"""Exact frozen F2 camera grid and bilinear uint8 resize, with CUDA patch packing."""

from functools import lru_cache
import numpy as np
from PIL import Image
import torch, triton
import triton.language as tl
from uf_training.views import YAWS, sampling_coordinates


@triton.jit
def _resize(
    X,
    Coeff,
    First,
    Y,
    W: tl.constexpr,
    H: tl.constexpr,
    OUT: tl.constexpr,
    AXIS: tl.constexpr,
    TAPS: tl.constexpr,
):
    p = tl.program_id(0) * 256 + tl.arange(0, 256)
    channel = p % 3
    yy = p // (3 * (OUT if AXIS == 1 else W))
    xx = p // 3 % (OUT if AXIS == 1 else W)
    coord = xx if AXIS == 1 else yy
    valid = p < (H * OUT * 3 if AXIS == 1 else OUT * W * 3)
    src = tl.load(First + coord, valid, 0)
    acc = tl.full((256,), 1 << 21, tl.int32)
    for j in range(TAPS):
        c = tl.load(Coeff + coord * TAPS + j, valid, 0)
        ix = tl.minimum(src + j, W - 1) if AXIS == 1 else xx
        iy = yy if AXIS == 1 else tl.minimum(src + j, H - 1)
        acc += c * tl.load(X + (iy * W + ix) * 3 + channel, valid, 0).to(tl.int32)
    tl.store(Y + p, tl.minimum(255, tl.maximum(0, acc >> 22)), valid)


@lru_cache(16)
def coeff(n, out):
    scale = n / out
    support = max(scale, 1.0)
    center = (np.arange(out) + 0.5) * scale
    start = np.maximum(0, (center - support + 0.5).astype("i4"))
    taps = int(np.ceil(2 * support)) + 1
    index = start[:, None] + np.arange(taps)
    w = np.maximum(0, 1 - np.abs(index + 0.5 - center[:, None]) / support) * (index < n)
    w = np.floor(w / w.sum(1)[:, None] * (1 << 22) + 0.5).astype("i4")
    return torch.tensor(start, device="cuda"), torch.tensor(w, device="cuda"), taps


def resize(x):
    for axis, out in ((1, 4096), (0, 2048)):
        if x.shape[axis] == out:
            continue
        h, w, _ = x.shape
        first, c, taps = coeff(x.shape[axis], out)
        shape = list(x.shape)
        shape[axis] = out
        y = torch.empty(shape, dtype=x.dtype, device=x.device)
        _resize[(triton.cdiv(y.numel(), 256),)](x, c, first, y, w, h, out, axis, taps)
        x = y
    return x


@triton.jit
def _project(X, Ids, Dx, Dy, Y, N: tl.constexpr):
    i = tl.program_id(0) * 256 + tl.arange(0, 256)
    # N is divisible by the tile width; cache the exact FP64 geometry.
    p = tl.load(Ids + i)
    y = p // 4096
    x = p % 4096
    right = (x + 1) % 4096
    bottom = tl.minimum(y + 1, 2047)
    dx = tl.load(Dx + i)
    dy = tl.load(Dy + i)
    for c in tl.static_range(3):
        a = tl.load(X + (y * 4096 + x) * 3 + c)
        b = tl.load(X + (y * 4096 + right) * 3 + c)
        d = tl.load(X + (bottom * 4096 + x) * 3 + c)
        e = tl.load(X + (bottom * 4096 + right) * 3 + c)
        value = (1.0 - dy) * ((1.0 - dx) * a + dx * b) + dy * ((1.0 - dx) * d + dx * e)
        tl.store(
            Y + (i // (512 * 512) * 3 + c) * 512 * 512 + i % (512 * 512),
            tl.extra.cuda.libdevice.rint(value).to(tl.uint8),
        )


@lru_cache(1)
def geometry():
    values = [
        sampling_coordinates(512, 45.0, float(yaw), 0.0, 4096, 2048) for yaw in YAWS
    ]
    u, v = np.asarray(values).transpose(1, 0, 2, 3)
    x = np.floor(u).astype("i4")
    y = np.floor(v).astype("i4")
    assert np.all((y >= 0) & (y < 2047))
    return [
        torch.as_tensor(a, device="cuda").contiguous()
        for a in (y * 4096 + x % 4096, u - x, v - y)
    ]


def project(x):
    x = resize(x)
    y = torch.empty((8, 3, 512, 512), dtype=torch.uint8, device="cuda")
    _project[(8 * 512 * 512 // 256,)](
        x, *geometry(), y, 8 * 512 * 512, enable_fp_fusion=False
    )
    return y


def decode(path):
    with Image.open(path) as im:
        return torch.from_numpy(np.array(im.convert("RGB"), copy=True)).pin_memory()


class PixelPrep:
    def __init__(self, judge):
        self.judge = judge
        self.stream = torch.cuda.Stream()

    def prepare(self, prompt, paths, pool, templates):
        from types import SimpleNamespace

        decoded = list(pool.map(decode, paths))
        with torch.cuda.stream(self.stream):
            views = [project(v.cuda(non_blocking=True)) for v in decoded]
            proc = self.judge.processor.image_processor
            packed = proc(
                images=[im for group in views for im in group.unbind()],
                do_resize=False,
                return_tensors="pt",
            )["pixel_values"].to(torch.bfloat16)
            if not packed.is_cuda:
                raise RuntimeError("F2 requires the CUDA image processor")
            if len(paths) not in templates:
                dummy = SimpleNamespace(
                    expand=lambda sample: [Image.new("RGB", (512, 512)) for _ in YAWS]
                )
                pair = self.judge.prepare(prompt, [{}], dummy, pool)
                templates[len(paths)] = [
                    {
                        k: v.repeat((len(paths),) + (1,) * (v.ndim - 1))
                        for k, v in batch.items()
                        if k != "pixel_values"
                    }
                    for batch in pair
                ]
            ready = self.stream.record_event()
        return [
            dict(batch, pixel_values=packed) for batch in templates[len(paths)]
        ], ready
