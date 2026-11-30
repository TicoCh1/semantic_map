"""F2 worker entry point. Its Transformers runtime is isolated from the 8B encoder."""

import copy
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import json
import sys
from types import SimpleNamespace


def load_judge(mode, batch):
    import torch
    import f2_map_calibration as f2

    if mode == "linear_shared":
        judge = f2.Judge(SimpleNamespace(cap_gib=22, batch=batch, max_duty=1))
        tied = judge.model.get_input_embeddings().weight
        for module in judge.model.model.modules():
            if type(module) is torch.nn.Linear and module.weight is not tied:
                module.to(dtype=torch.bfloat16)
        return judge
    from kernel_backend import enable
    from uf_training.models_reranker import load_reranker
    from .operators import fused_rms, fused_swiglu, rotary
    from transformers.models.qwen3_5 import modeling_qwen3_5 as impl

    enable()
    wrap, processor, meta = load_reranker(
        "onejev", str(f2.MODEL), device="cuda", dtype=torch.bfloat16, attention="sdpa"
    )
    model = wrap.model.eval()
    head = model.get_output_embeddings()
    ids = [meta["positive_token_id"], meta["negative_token_id"]]
    judge = object.__new__(f2.Judge)
    judge.model, judge.processor, judge.torch = model, processor, torch
    judge.weights = head.weight[ids].float()
    judge.bias = head.bias[ids].float() if head.bias is not None else None
    impl.apply_rotary_pos_emb = rotary
    for m in model.model.language_model.modules():
        if m.__class__.__name__ == "Qwen3_5RMSNorm":
            m.forward = lambda x, m=m: fused_rms(x, m.weight, m.eps, True).to(x.dtype)
        elif m.__class__.__name__ == "Qwen3_5MLP":
            m.forward = lambda x, m=m: m.down_proj(
                fused_swiglu(m.gate_proj(x), m.up_proj(x))
            )
    return judge


def infer_pair(judge, pair, prefix):
    import torch

    body = judge.model.model
    visual = body.get_image_features
    cache = {}

    def shared(*args, **kwargs):
        if "vision" not in cache:
            cache["vision"] = visual(*args, **kwargs)
        return cache["vision"]

    body.get_image_features = shared
    try:
        scores = []
        with torch.inference_mode(), torch.autocast("cuda", dtype=torch.bfloat16):
            batches = [{k: v.cuda() for k, v in batch.items()} for batch in pair]
            if prefix:
                for inputs in batches:
                    mask = inputs["attention_mask"].bool()
                    if not (mask == mask[0]).all():
                        raise ValueError(
                            "F2 prefix needs identical padding within each direction"
                        )
                    for key in (
                        "input_ids",
                        "attention_mask",
                        "mm_token_type_ids",
                        "token_type_ids",
                    ):
                        if key in inputs:
                            inputs[key] = inputs[key][:, mask[0]].contiguous()
                a, b = (inputs["input_ids"] for inputs in batches)
                limit = min(a.shape[1], b.shape[1])
                diff = (a[:, :limit] != b[:, :limit]).any(0).nonzero()
                fork = int(diff[0].item()) if len(diff) else limit
                if (
                    fork < 1
                    or fork >= limit
                    or any(
                        (x[:, fork:] == judge.model.config.image_token_id).any()
                        for x in (a, b)
                    )
                ):
                    raise ValueError("Invalid F2 shared vision prefix")
            for index, inputs in enumerate(batches):
                mask = inputs["attention_mask"]
                last = (
                    torch.arange(mask.shape[1], device="cuda")
                    .expand_as(mask)
                    .masked_fill(~mask.bool(), -1)
                    .amax(1)
                )
                if prefix:
                    pos = body.compute_3d_position_ids(
                        input_ids=inputs["input_ids"],
                        inputs_embeds=None,
                        image_grid_thw=inputs["image_grid_thw"],
                        attention_mask=mask,
                        mm_token_type_ids=inputs.get("mm_token_type_ids"),
                    )
                    if index == 0:
                        pref = {
                            k: (
                                v[:, :fork]
                                if k
                                in (
                                    "input_ids",
                                    "attention_mask",
                                    "token_type_ids",
                                    "mm_token_type_ids",
                                )
                                else v
                            )
                            for k, v in inputs.items()
                        }
                        cache["prefix"] = body(
                            **pref,
                            position_ids=pos[:, :, :fork],
                            use_cache=True,
                            return_dict=True,
                        ).past_key_values
                    result = body.language_model(
                        input_ids=inputs["input_ids"][:, fork:],
                        attention_mask=mask,
                        position_ids=pos[:, :, fork:],
                        past_key_values=cache["prefix"]
                        if index
                        else copy.deepcopy(cache["prefix"]),
                        use_cache=True,
                        return_dict=True,
                    )
                    last = last - fork
                else:
                    result = body(**inputs, use_cache=False, return_dict=True)
                hidden = result.last_hidden_state[
                    torch.arange(len(last), device="cuda"), last
                ].float()
                with torch.autocast("cuda", enabled=False):
                    logits = torch.nn.functional.linear(
                        hidden, judge.weights.float(), judge.bias
                    )
                scores.append((logits[:, 0] - logits[:, 1]).cpu())
        return list(zip(scores[0].tolist(), (-scores[1]).tolist()))
    finally:
        body.get_image_features = visual


def score_request(judge, prep, request, mode, batch, decoders, ahead):
    import torch

    templates, scores = {}, []
    paths = request["paths"]

    def prepare(start):
        return prep.prepare(
            request["prompt"], paths[start : start + batch], decoders, templates
        )

    future = ahead.submit(prepare, 0)
    for lo in range(0, len(paths), batch):
        pair, ready = future.result()
        torch.cuda.current_stream().wait_event(ready)
        pair[0]["pixel_values"].record_stream(torch.cuda.current_stream())
        if lo + batch < len(paths):
            future = ahead.submit(prepare, lo + batch)
        scores.extend(infer_pair(judge, pair, mode == "fused_all"))
    return scores


def main():
    # Preserve a private protocol fd. Native extensions and model loaders can write to fd 1.
    import os

    protocol = os.fdopen(
        os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1
    )
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    import torch
    from .gpu_pixels import PixelPrep

    mode, batch = sys.argv[1], int(sys.argv[2])
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    with (
        redirect_stdout(sys.stderr),
        ThreadPoolExecutor(4) as decoders,
        ThreadPoolExecutor(1) as ahead,
    ):
        judge = load_judge(mode, batch)
        prep = PixelPrep(judge)
        print("F2_READY", file=protocol, flush=True)
        for line in sys.stdin:
            request = json.loads(line)
            device = request.get("move_to")
            if device is not None:
                if device not in {"cpu", "cuda"}:
                    raise ValueError("Invalid F2 residency destination")
                judge.model.to(device)
                judge.weights = judge.weights.to(device)
                if judge.bias is not None:
                    judge.bias = judge.bias.to(device)
                if device == "cpu":
                    from ._pixels_cuda import coeff, geometry

                    coeff.cache_clear()
                    geometry.cache_clear()
                    torch.cuda.empty_cache()
                print(json.dumps(device), file=protocol, flush=True)
                continue
            scores = score_request(judge, prep, request, mode, batch, decoders, ahead)
            print(json.dumps(scores, allow_nan=False), file=protocol, flush=True)


if __name__ == "__main__":
    main()
