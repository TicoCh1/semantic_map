"""Load the audited 216-target LoRA or its premerged BF16 equivalent."""

from pathlib import Path
import importlib.util
import os


def load_curated_embedder(base, workspace):
    import torch
    from src.models.qwen3_vl_embedding import Qwen3VLEmbedder

    merged = os.getenv("SEMANTIC_MAP_PREMERGED_DIR")
    model = Qwen3VLEmbedder(
        model_name_or_path=str(merged or base), dtype=torch.bfloat16
    )
    if not merged:
        release = Path(workspace) / "embed/releases/curated-saber128-b0-lines-20261124"
        spec = importlib.util.spec_from_file_location(
            "semantic_map_release_merge", release / "lora_merge.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        count = module.merge_lora(
            model,
            dict(
                path=str(module.MODEL_ROOT / module.WEIGHTS),
                rank=32,
                expected_linear_layers=216,
            ),
        )
        if count != 216:
            raise ValueError(f"Expected 216 merged linear layers, got {count}")
    configure_forward(model)
    return model


def configure_forward(embedder):
    import torch

    model = embedder.model
    language = model.model.language_model
    model.config.use_cache = language.config.use_cache = False
    model.register_forward_pre_hook(
        lambda mod, args, kwargs: (args, dict(kwargs, use_cache=False)),
        with_kwargs=True,
    )
    if not torch.cuda.is_available():
        return
    try:
        import triton  # Check availability before installing the GPU-only fast path.
        from .operators import rotary, fused_swiglu
    except ModuleNotFoundError as exc:
        if exc.name == "triton":
            return
        raise
    from transformers.models.qwen3_vl import modeling_qwen3_vl as impl

    original = impl.apply_rotary_pos_emb
    if not getattr(original, "_semantic_map_dispatch", False):

        def dispatch(q, k, cos, sin, unsqueeze_dim=1):
            if (
                q.is_cuda
                and q.dtype == torch.bfloat16
                and unsqueeze_dim == 1
                and q.stride(-1) == k.stride(-1) == cos.stride(-1) == 1
                and cos.stride() == sin.stride()
                and cos.shape[-1] % 2 == 0
                and cos.shape[:2] == (q.shape[0], q.shape[2])
                and cos.shape[-1] <= q.shape[-1]
            ):
                return rotary(q, k, cos, sin)
            return original(q, k, cos, sin, unsqueeze_dim=unsqueeze_dim)

        dispatch._semantic_map_dispatch = True
        impl.apply_rotary_pos_emb = dispatch
    for block in language.modules():
        if block.__class__.__name__.endswith("MLP") and hasattr(block, "gate_proj"):
            native = block.forward

            def forward(x, module=block, fallback=native):
                if not x.is_cuda or x.dtype != torch.bfloat16:
                    return fallback(x)
                return module.down_proj(
                    fused_swiglu(module.gate_proj(x), module.up_proj(x))
                )

            block.forward = forward
