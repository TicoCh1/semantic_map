"""Batch spatial groups into one grid and trim both directions in registers."""

import numpy as np
import torch
import triton
import triton.language as tl


def _morton(xy):
    xy = np.floor((xy - xy.min(0)) / 100).astype("int64")
    key = np.zeros(len(xy), "int64")
    for bit in range(24):
        key |= ((xy[:, 0] >> bit) & 1) << (2 * bit)
        key |= ((xy[:, 1] >> bit) & 1) << (2 * bit + 1)
    return np.argsort(key, kind="stable")


def trimmed(values, weights):
    values, idx = values.sort(dim=1, descending=True)
    weights = weights.expand_as(values).gather(1, idx)
    used = torch.minimum(weights, (0.8 - weights.cumsum(1) + weights).clamp_min(0))
    return (values.masked_fill(weights == 0, 0) * used).sum(1) / 0.8


@triton.jit(do_not_specialize=["H"])
def _dots(
    X,
    Q,
    Ids,
    Bits,
    Group,
    Off,
    Slots,
    Wq,
    Row,
    Col,
    H,
    D: tl.constexpr,
    BM: tl.constexpr,
    BN: tl.constexpr,
    BK: tl.constexpr,
    ROUND_BF16: tl.constexpr,
):
    m = tl.program_id(0) * BM + tl.arange(0, BM)
    tile = tl.program_id(1)
    n = tile * BN + tl.arange(0, BN)
    bits = tl.load(Bits + n)
    ids = tl.load(Ids + n).to(tl.int64)
    vm = (m < H) & (tl.load(Wq + m, m < H, 0) > 0)
    k = tl.arange(0, BK)
    acc = tl.full((BM, BN), 0, tl.float32)
    for j in range(0, D, BK):
        a = tl.load(Q + m[:, None] * D + j + k[None, :], m[:, None] < H, 0)
        b = tl.load(X + ids[:, None] * D + j + k[None, :])
        acc = tl.dot(a, tl.trans(b), acc)
    if ROUND_BF16:
        acc = acc.to(tl.bfloat16).to(tl.float32)
    acc = tl.where(vm[:, None] & (bits[None, :] != 0), acc, -float("inf"))
    tl.atomic_max(Row + n, tl.max(acc, 0), bits != 0, sem="relaxed")
    group_start = tl.load(Group + tile)
    i = tl.load(Off + tile)
    end = tl.load(Off + tile + 1)
    while i < end:
        slot = tl.load(Slots + i)
        v = tl.max(tl.where((bits[None, :] & (1 << slot)) != 0, acc, -float("inf")), 1)
        tl.atomic_max(Col + (group_start + slot) * H + m, v, vm, sem="relaxed")
        i += 1


@triton.jit
def _trim(v, w, idx):
    # Float-order transform sorts negative and positive scores in one unsigned key.
    f = v.to(tl.uint32, bitcast=True)
    key = tl.where((f >> 31) != 0, ~f, f ^ 0x80000000)
    pair = (key.to(tl.uint64) << 32) | idx.to(tl.uint64)
    order = tl.sort(pair, descending=True).to(tl.uint32).to(tl.int32)
    score = tl.gather(v, order, 0)
    weight = tl.gather(w, order, 0)
    take = tl.minimum(weight, tl.maximum(0.0, 0.8 - tl.cumsum(weight, 0) + weight))
    return tl.sum(tl.where(weight > 0, score, 0.0) * take, 0) / 0.8


@triton.jit(do_not_specialize=["H", "N"])
def _output(
    Row,
    Col,
    Wq,
    Pos,
    Wt,
    Wins,
    Y,
    # Actual polygon and window sizes vary across queries and batches.
    # Only the power-of-two reduction widths need compile-time constants.
    H,
    N,
    M: tl.constexpr,
    B: tl.constexpr,
):
    win = tl.program_id(0)
    m = tl.arange(0, M)
    n = tl.arange(0, B)
    wm = tl.load(Wq + m, m < H, 0.0)
    wn = tl.load(Wt + win * N + n, n < N, 0.0)
    a = tl.load(Col + win * H + m, (m < H) & (wm > 0), -float("inf"))
    pos = tl.load(Pos + win * N + n, n < N, 0)
    b = tl.load(Row + pos, (n < N) & (wn > 0), -float("inf"))
    y = 0.5 * (_trim(a, wm, m) + _trim(b, wn, n))
    tl.store(Y + tl.load(Wins + win), y)


def make_plan(target, width=16, batch=192, tile=32):
    order = _morton(target.centers)
    radius_m = target.radius_m
    if not np.isfinite(radius_m) or radius_m <= 0:
        raise ValueError("Invalid target radius")
    neighborhoods = target.data.tree.query_ball_point(target.centers, radius_m)
    plan = []
    for start in range(0, len(order), batch):
        windows = order[start : start + batch]
        pos = np.zeros(
            (len(windows), max(len(neighborhoods[i]) for i in windows)), "i4"
        )
        wt = np.zeros(pos.shape, "f4")
        all_ids = []
        all_bits = []
        groups = []
        offsets = [0]
        slots = []
        base = 0
        for first in range(0, len(windows), width):
            sets = [
                np.asarray(neighborhoods[i], dtype="i4")
                for i in windows[first : first + width]
            ]
            ids = np.unique(np.concatenate(sets))
            padded = triton.cdiv(len(ids), tile) * tile
            ids_buf = np.zeros(padded, "i4")
            ids_buf[: len(ids)] = ids
            masks = np.zeros(padded, "i4")
            for slot, members in enumerate(sets):
                loc = np.searchsorted(ids, members)
                masks[loc] |= 1 << slot
                pos[first + slot, : len(loc)] = base + loc
                weights = target.data.area[members]
                wt[first + slot, : len(loc)] = weights / weights.sum()
            for j in range(0, padded, tile):
                mask = int(np.bitwise_or.reduce(masks[j : j + tile]))
                slots.extend(i for i in range(len(sets)) if (1 << i) & mask)
                offsets.append(len(slots))
                groups.append(first)
            base += padded
            all_ids.append(ids_buf)
            all_bits.append(masks)
        items = (
            np.concatenate(all_ids),
            np.concatenate(all_bits),
            np.array(groups, "i4"),
            np.array(offsets, "i4"),
            np.array(slots, "i4"),
            pos,
            wt,
            windows.astype("i4"),
        )
        plan.append(tuple(torch.as_tensor(a, device="cuda") for a in items))
    return plan


def packed_score(x, q, wq, plan, nwindows, rounded=False):
    h, d = q.shape
    out = torch.empty(nwindows, device="cuda")
    for ids, bits, groups, off, slots, pos, wt, wins in plan:
        row = torch.full((len(ids),), -float("inf"), device="cuda")
        col = torch.full((len(wins), h), -float("inf"), device="cuda")
        _dots[(triton.cdiv(h, 64), len(groups))](
            x, q, ids, bits, groups, off, slots, wq, row, col, h, d, 64, 32, 64, rounded
        )
        if max(triton.next_power_of_2(h), triton.next_power_of_2(pos.shape[1])) > 2048:
            step = max(1, 32768 // max(h, pos.shape[1]))
            for start in range(0, len(wins), step):
                sl = slice(start, start + step)
                out[wins[sl].long()] = 0.5 * (
                    trimmed(col[sl], wq[None]) + trimmed(row[pos[sl].long()], wt[sl])
                )
        else:
            _output[(len(wins),)](
                row,
                col,
                wq,
                pos,
                wt,
                wins,
                out,
                h,
                pos.shape[1],
                triton.next_power_of_2(h),
                triton.next_power_of_2(pos.shape[1]),
            )
        del row, col
    return out.cpu().numpy()
