"""Read-only source shards and atomically published, process-local-disk INT4 caches."""

from pathlib import Path
import os
import shutil
import tempfile

import numpy as np


def quantize(views):
    groups = np.asarray(views, dtype=np.float32).reshape(len(views), 8, 32, 128)
    scale = (np.abs(groups).max(-1) / 7).astype(np.float16)
    divisor = np.where(scale > 0, scale, 1).astype(np.float32)
    signed = np.rint(groups / divisor[..., None]).clip(-7, 7).astype(np.int8)
    bits = signed.view(np.uint8) & 15
    packed = (bits[..., ::2] | (bits[..., 1::2] << 4)).reshape(len(views), 8, 2048)
    return packed, scale


def quantized_shard(source):
    import hashlib

    path = Path(source).resolve()
    stat = path.stat()
    # Metadata identifies immutable release shards without rereading their contents.
    identity = f"v1:{path}:{stat.st_size}:{stat.st_mtime_ns}"
    root = (
        Path(os.getenv("SEMANTIC_MAP_INDEX_CACHE", tempfile.gettempdir()))
        / "semantic-map-int4"
    )
    root.mkdir(parents=True, exist_ok=True)
    dest = root / hashlib.blake2s(identity.encode(), digest_size=16).hexdigest()
    views = np.load(path, mmap_mode="r")
    n = len(views)
    if views.shape[1:] != (8, 4096):
        raise ValueError(f"Expected eight 4096D views in {path}")
    if not dest.exists():
        work = Path(tempfile.mkdtemp(dir=root))
        try:
            x = np.lib.format.open_memmap(
                work / "codes.npy", "w+", "u1", shape=(n, 8, 2048)
            )
            s = np.lib.format.open_memmap(
                work / "scales.npy", "w+", "f2", shape=(n, 8, 32)
            )
            for lo in range(0, n, 128):
                x[lo : lo + 128], s[lo : lo + 128] = quantize(views[lo : lo + 128])
            x.flush()
            s.flush()
            del x, s
            try:
                work.rename(dest)
            except OSError:
                if not dest.is_dir():
                    raise
        finally:
            if work.exists():
                shutil.rmtree(work)
    codes, scales = (
        np.load(dest / name, mmap_mode="r") for name in ("codes.npy", "scales.npy")
    )
    if (
        codes.shape != (n, 8, 2048)
        or scales.shape != (n, 8, 32)
        or codes.dtype != np.uint8
        or scales.dtype != np.float16
    ):
        raise ValueError(f"Invalid INT4 cache {dest}")
    return codes, scales


def pooled_shard(source, precision):
    """Pool the eight views exactly once without normalizing the result."""
    import hashlib

    path = Path(source).resolve()
    stat = path.stat()
    key = f"mean-v1:{precision}:{path}:{stat.st_size}:{stat.st_mtime_ns}"
    root = (
        Path(os.getenv("SEMANTIC_MAP_INDEX_CACHE", tempfile.gettempdir()))
        / "semantic-map-mean"
    )
    root.mkdir(parents=True, exist_ok=True)
    dest = root / (hashlib.blake2s(key.encode(), digest_size=16).hexdigest() + ".npy")
    src = np.load(path, mmap_mode="r")
    dtype = np.float16 if precision == "fp16" else np.float32
    if not dest.exists():
        fd, name = tempfile.mkstemp(dir=root, suffix=".part")
        os.close(fd)
        try:
            out = np.lib.format.open_memmap(name, "w+", dtype, shape=(len(src), 4096))
            for lo in range(0, len(src), 128):
                out[lo : lo + 128] = src[lo : lo + 128].mean(axis=1, dtype=np.float32)
            out.flush()
            del out
            os.replace(name, dest)
        finally:
            Path(name).unlink(missing_ok=True)
    values = np.load(dest, mmap_mode="r")
    if values.shape != (len(src), 4096) or values.dtype != dtype:
        raise ValueError(f"Invalid pooled index {dest}")
    return values


def host_headroom():
    """Conservative headroom under both the host and the container limit."""
    import psutil

    free = psutil.virtual_memory().available
    cg = Path("/sys/fs/cgroup")
    if (cg / "memory.max").exists():
        limit = (cg / "memory.max").read_text().strip()
        if limit != "max":
            current = int((cg / "memory.current").read_text())
            stats = dict(
                line.split() for line in (cg / "memory.stat").read_text().splitlines()
            )
            reclaimable = max(
                0,
                int(stats.get("file", 0))
                - sum(
                    int(stats.get(k, 0))
                    for k in ("shmem", "file_dirty", "file_writeback")
                ),
            )
            free = min(free, int(limit) - current + reclaimable)
    return free


def reduce_views(dots, mode):
    if mode == "max":
        return dots.max(axis=1)
    if mode == "top2":
        return np.partition(dots, -2, axis=1)[:, -2:].mean(axis=1)
    return dots.mean(axis=1)


def reference_scores(shards, queries, credibility, settings):
    """Bounded NumPy fallback for installations without the CUDA kernels."""
    queries = np.asarray(queries, dtype=np.float32)
    out = np.empty((len(credibility), len(queries)), np.float32)
    for shard in shards:
        src = np.load(shard.emb_path, mmap_mode="r")
        for lo in range(0, len(src), 128):
            x = src[lo : lo + 128]
            if settings.view_agg == "mean" and settings.index_precision != "int4_g128":
                pooled = x.mean(axis=1, dtype=np.float32)
                if settings.index_precision == "fp16":
                    pooled = pooled.astype(np.float16).astype(np.float32)
                pos = shard.start + lo
                out[pos : pos + len(x)] = pooled @ queries.T
                continue
            if settings.index_precision == "int4_g128":
                codes, scales = quantize(x)
                nib = np.stack((codes & 15, codes >> 4), axis=-1).reshape(
                    -1, 8, 32, 128
                )
                x = (
                    ((nib.astype(np.int8) ^ 8) - 8)
                    * scales.astype(np.float32)[..., None]
                ).reshape(-1, 8, 4096)
            elif settings.index_precision == "fp16":
                x = x.astype(np.float16)
            pos = shard.start + lo
            out[pos : pos + len(x)] = reduce_views(
                x.astype(np.float32) @ queries.T, settings.view_agg
            )
    out *= np.asarray(credibility)[:, None]
    return out, (
        (out - out.mean(0, dtype=np.float64)) / (out.std(0, dtype=np.float64) + 1e-12)
    ).astype(np.float32)
