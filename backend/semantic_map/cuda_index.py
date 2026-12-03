"""GPU implementation loaded only for full-view text searches."""

import numpy as np

from .search_index import host_headroom, quantized_shard, pooled_shard


def view(x):
    import torch

    return torch.from_numpy(np.asarray(x))


class CudaIndex:
    def __init__(self, settings):
        import torch

        self.settings = settings
        self.cache = {}
        self.banks = {}
        self.quant = settings.index_precision == "int4_g128"
        dtype = {
            "fp16": torch.float16,
            "fp32": torch.float32,
            "int4_g128": torch.uint8,
        }[settings.index_precision]
        self.pooled = settings.view_agg == "mean" and not self.quant
        self.dtype = dtype
        self.host, self.device = [], []
        if settings.resident_cities != "all":
            for _ in range(2):
                h = torch.empty(
                    (1024, 4096)
                    if self.pooled
                    else (1024, 8, 2048 if self.quant else 4096),
                    dtype=dtype,
                    pin_memory=True,
                )
                hs = (
                    torch.empty((1024, 8, 32), dtype=torch.float16, pin_memory=True)
                    if self.quant
                    else None
                )
                self.host.append((h, hs))
                self.device.append(
                    (
                        torch.empty_like(h, device="cuda"),
                        torch.empty_like(hs, device="cuda") if self.quant else None,
                    )
                )
        self.copy = torch.cuda.Stream()
        self.busy = [None, None]
        self.ready = [None, None]

    def block(self, shard):
        import torch

        path = shard.emb_path
        if path in self.cache:
            return self.cache[path]
        from . import portable_assets as portable
        if portable.enabled() and self.quant and not self.settings.pinned_fp16_top_k:
            x, scale = portable.quantized(path, shard.count)
        else:
            if portable.enabled():
                portable.ensure_exact(path)
            src = np.load(path, mmap_mode="r")
            if src.shape != (shard.count, 8, 4096):
                raise ValueError(f"Expected eight 4096D views in {path}, got {src.shape}")
            x, scale = quantized_shard(path) if self.quant else (src, None)
        if self.pooled:
            x = pooled_shard(path, self.settings.index_precision)
        residents = self.settings.resident_cities.split(",")
        if residents == ["all"] or any(
            shard.dataset_id == c or shard.dataset_id.startswith(c + "_")
            for c in residents
        ):
            required = x.size * torch.empty((), dtype=self.dtype).element_size()
            required += scale.nbytes if scale is not None else 0
            free, _ = torch.cuda.mem_get_info()
            if required + 256 * 2**20 > free:
                raise MemoryError(
                    f"Insufficient GPU memory for {path.name}; select fewer resident cities"
                )
            x = view(x).to(device="cuda", dtype=self.dtype)
            scale = view(scale).cuda() if scale is not None else None
        if self.settings.pinned_fp16_top_k:
            needed = src.size * 2 + 5 * 2**30
            if host_headroom() < needed:
                raise MemoryError(
                    "Insufficient host RAM for the optional pinned FP16 bank"
                )
            chunks = []
            for lo in range(0, len(src), 1024):
                a = view(src[lo : lo + 1024])
                chunk = torch.empty(a.shape, dtype=torch.float16, pin_memory=True)
                chunk.copy_(a)
                chunks.append(chunk)
            self.banks[path] = chunks
        self.cache[path] = x, scale
        return x, scale

    def refine(self, raw, query, cred, shards):
        import torch

        k = min(self.settings.pinned_fp16_top_k, len(raw))
        ids = raw.topk(k).indices.sort().values
        host_ids = ids.cpu()
        # Gather only from pinned bank pages. Bound both scratch tensors to 128 rows.
        for shard in shards:
            offset = shard.start
            for chunk in self.banks[shard.emb_path]:
                lo, hi = np.searchsorted(
                    host_ids.numpy(), [offset, offset + len(chunk)]
                )
                for start in range(lo, hi, 128):
                    end = min(start + 128, hi)
                    rows = host_ids[start:end] - offset
                    staging = torch.empty(
                        (len(rows), *chunk.shape[1:]),
                        dtype=torch.float16,
                        pin_memory=True,
                    )
                    torch.index_select(chunk, 0, rows, out=staging)
                    dots = staging.cuda(non_blocking=True).float() @ query
                    if self.settings.view_agg == "max":
                        vals = dots.amax(1)
                    elif self.settings.view_agg == "top2":
                        vals = dots.topk(2).values.mean(1)
                    else:
                        vals = dots.mean(1)
                    idx = ids[start:end]
                    raw[idx] = vals * cred[idx]
                offset += len(chunk)

    def score(self, t, shards, cred):
        import torch
        import triton
        from .search_kernels import scan, normalize

        blocks = [self.block(shard) for shard in shards]
        n = len(cred)
        raw = torch.empty(n, device="cuda", dtype=torch.float32)
        # Stats segments can start on odd city/shard boundaries.
        rows_per_block = 16 if self.pooled else 2
        total_stats = sum(triton.cdiv(len(x), rows_per_block) for x, _ in blocks)
        stats = torch.empty((total_stats, 3), device="cuda", dtype=torch.float32)
        pos = 0
        si = 0
        idx = 0
        for x, s in blocks:
            resident = isinstance(x, torch.Tensor)
            for start in range(0, len(x), len(x) if resident else 1024):
                a = x[start:] if resident else x[start : start + 1024]
                count = len(a)
                scale = s[start : start + count] if s is not None else None
                if not resident:
                    slot = idx % 2
                    idx += 1
                    h, hs = self.host[slot]
                    d, ds = self.device[slot]
                    if self.ready[slot] is not None:
                        self.ready[slot].synchronize()
                    h[:count].copy_(view(a))
                    if scale is not None:
                        hs[:count].copy_(view(scale))
                    with torch.cuda.stream(self.copy):
                        if self.busy[slot] is not None:
                            self.copy.wait_event(self.busy[slot])
                        d[:count].copy_(h[:count], non_blocking=True)
                        if scale is not None:
                            ds[:count].copy_(hs[:count], non_blocking=True)
                        end = torch.cuda.Event()
                        end.record()
                        self.ready[slot] = end
                    torch.cuda.current_stream().wait_event(end)
                    a = d[:count]
                    scale = ds[:count] if ds is not None else None
                nb = triton.cdiv(count, rows_per_block)
                scan(
                    a,
                    scale if scale is not None else a,
                    t,
                    cred[pos : pos + count],
                    raw[pos : pos + count],
                    stats[si : si + nb],
                    self.settings.view_agg,
                )
                if not resident:
                    self.busy[slot] = torch.cuda.current_stream().record_event()
                pos += count
                si += nb
        assert pos == n and si == len(stats)
        if self.settings.pinned_fp16_top_k:
            self.refine(raw, t, cred, shards)
            z = (raw - raw.double().mean().float()) / (
                raw.double().std(unbiased=False).float() + 1.0e-12
            )
        else:
            z = raw.clone()
            normalize(z, stats)
        return raw.cpu().numpy(), z.cpu().numpy()
