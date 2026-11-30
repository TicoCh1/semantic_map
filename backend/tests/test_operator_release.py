"""Local acceptance tests for the curated GPU release and catalog-only startup."""

import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.responses import Response
from fastapi.testclient import TestClient

from semantic_map.backend_config import get_backend_settings
from semantic_map.search_index import quantized_shard, reference_scores
from semantic_map.rerank_calibration import calibration_router
from semantic_map.tile_compression import TileCompression
from semantic_map.tile_writer import result_tile_write_queue
from semantic_map.tile_index import TileKey


def test_defaults_and_cpu_only_imports(tmp_path):
    script = """
import importlib, sys
from importlib.abc import MetaPathFinder
class BlockGPU(MetaPathFinder):
    def find_spec(self, name, *args):
        if name.split('.')[0] in {'torch','triton','transformers'}:
            raise ModuleNotFoundError(name, name=name)
sys.meta_path.insert(0, BlockGPU())
from semantic_map.backend_config import get_backend_settings
s = get_backend_settings()
assert (s.resident_cities, s.index_precision, s.view_agg, s.pinned_fp16_top_k) == ('all', 'int4_g128', 'max', 0)
for name in ('operators','search_kernels','search_index','cuda_index','f2_worker','gpu_pixels','f2_client',
             'text_cor_t_engine','embedding_runtime','rerank_calibration','cpu_api'):
    importlib.import_module('semantic_map.' + name)
from boundary_live import matching, packed_maxsim
assert packed_maxsim.backend() is None
from semantic_map.cpu_api import create_app
app = create_app(s)
assert '/api/scoring/jobs' in app.openapi()['paths']
assert 'torch' not in sys.modules and 'triton' not in sys.modules
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("SEMANTIC_MAP_")}
    env.update(WORKSPACE_ROOT=str(tmp_path), SEMANTICMAP_MODE="cpu")
    subprocess.run([sys.executable, "-c", script], env=env, check=True)


@pytest.mark.parametrize(
    "field,bad",
    [
        ("resident_cities", "rome,none"),
        ("resident_cities", "abc"),
        ("resident_cities", "rome,rome"),
        ("index_precision", "int8"),
        ("view_agg", "best"),
        ("pinned_fp16_top_k", -1),
        ("reranker_buckets", 32),
        ("reranker_variant", "unverified"),
    ],
)
def test_invalid_settings(field, bad):
    with pytest.raises(ValueError):
        replace(get_backend_settings(), **{field: bad})


def test_env_and_cache_identity(monkeypatch):
    monkeypatch.setenv("SEMANTICMAP_MODE", "gpu")
    monkeypatch.setenv("SEMANTIC_MAP_RESIDENT_CITIES", "rome, shanghai")
    monkeypatch.setenv("SEMANTIC_MAP_INDEX_PRECISION", "fp16")
    monkeypatch.setenv("SEMANTIC_MAP_VIEW_AGG", "top2")
    monkeypatch.setenv("SEMANTIC_MAP_RERANKER_BUCKETS", "128")
    get_backend_settings.cache_clear()
    try:
        config = get_backend_settings()
        assert (
            config.resident_cities == "rome,shanghai" and config.reranker_buckets == 128
        )
        assert "fp16-top2" in config.scoring_version
        assert config.model_dir.name == "Qwen3-VL-Embedding-8B"
        with pytest.raises(ValueError):
            replace(config, pinned_fp16_top_k=1)
    finally:
        get_backend_settings.cache_clear()


@pytest.mark.parametrize("precision", ["fp16", "fp32", "int4_g128"])
@pytest.mark.parametrize("mode", ["max", "top2", "mean"])
def test_full_view_scoring_and_global_normalization(
    precision, mode, tmp_path, monkeypatch
):
    from semantic_map.text_cor_t_engine import TextCorTScoringEngine, ShardInfo
    import torch

    monkeypatch.setenv("SEMANTIC_MAP_INDEX_CACHE", str(tmp_path))
    config = replace(
        get_backend_settings(),
        index_precision=precision,
        view_agg=mode,
        embedding_device="cpu_mmap",
    )
    engine = TextCorTScoringEngine(config)
    shards, records, slices = [], {}, {}
    src = np.zeros((5, 8, 4096), dtype=np.float16)
    # Exact group-128 endpoints give a known quantized answer including negative nibbles.
    src[:, :, 0] = (
        np.array([1, -1, 1, 0, -1, 0, -1, 1])[None, :] * np.arange(1, 6)[:, None] * 7
    )
    start = 0
    for name, count in (("london", 3), ("rome", 2)):
        path = tmp_path / (name + ".npy")
        np.save(path, src[start : start + count])
        records[name] = [None] * count
        slices[name] = start, start + count
        shards.append(ShardInfo(name, path, path, start, start + count, count, 4096))
        start += count
    weights = np.array([0, 1, 0.5, 0.75, 1], dtype=np.float32)
    # Make all aggregations distinct.
    src[1, 0, 0] = 0
    src[1, 2, 0] = 0
    np.save(shards[0].emb_path, src[:3])
    q = torch.zeros((1, 4096))
    q[:, 0] = 1
    with (
        patch.object(
            engine, "_combined_dataset_view", return_value=(records, slices, shards)
        ),
        patch.object(
            engine, "_load_or_compute_combined_credibility", return_value=weights
        ),
        patch.object(engine, "_embed_texts", return_value=q),
    ):
        values, _ = engine._score_dataset_group_with_timings_unlocked(
            tuple(records), ["facade"], dataset_group_id="both", scoring_version="test"
        )
    dots = np.sort(src[:, :, 0].astype(np.float32), axis=1)
    raw = (
        dots[:, -1]
        if mode == "max"
        else dots[:, -2:].mean(1)
        if mode == "top2"
        else dots.mean(1)
    ) * weights
    np.testing.assert_allclose(
        np.concatenate([values[c][0].scores for c in records]), raw, atol=1e-6
    )
    z = np.concatenate([values[c][0].zscores for c in records])
    pooled_raw, pooled_z = reference_scores(shards, q.numpy(), weights, config)
    np.testing.assert_allclose(
        pooled_z[:, 0], (raw - raw.mean()) / (raw.std() + 1e-12), atol=1e-6
    )
    for start, end in slices.values():
        local = raw[start:end]
        np.testing.assert_allclose(
            z[start:end], (local - local.mean()) / (local.std() + 1e-12), atol=1e-6
        )
    x, scale = quantized_shard(shards[0].emb_path)
    assert x.shape == (3, 8, 2048) and scale.shape == (3, 8, 32)
    del x, scale
    x, scale = quantized_shard(shards[0].emb_path)
    assert len(list((tmp_path / "semantic-map-int4").iterdir())) == 1


def test_progressive_tile_and_color_protocol():
    app = FastAPI()
    app.add_middleware(TileCompression)
    service = Mock()
    full = dict(
        status="ready",
        job_id="job",
        color_range=dict(mean=1.0, lower=-1.0, upper=3.0, field="zscore"),
        calibration=dict(
            samples=[dict(audit=1)],
            center_method="logit_zero",
            correlations=dict(agreement_percent=75),
        ),
    )
    service.get.side_effect = [dict(status="running"), full, full, full]
    app.include_router(calibration_router(service))
    tile_bytes = b" " * 900 + b'{"type":"FeatureCollection","features":[]}'

    @app.get("/tiles/10/512/511.geojson")
    def tile():
        return Response(
            tile_bytes,
            media_type="application/geo+json",
            headers={"Cache-Control": "immutable"},
        )

    client = TestClient(app)
    url = "/api/scoring/calibration/jobs/job"
    assert client.get(url).json()["status"] == "running"
    for enc in ("identity", "gzip"):
        resp = client.get("/tiles/10/512/511.geojson", headers={"Accept-Encoding": enc})
        assert (
            resp.content == tile_bytes and resp.headers["cache-control"] == "immutable"
        )
        assert resp.headers.get("content-encoding", "identity") == enc
    compact = client.get(url + "?display_only=true").json()
    assert set(compact) == {"status", "color_range"}
    assert "samples" not in client.get(url).json()["calibration"]
    assert client.get(url + "?detail=true").json()["calibration"]["samples"]
    center = TileKey(10, 512, 511)
    assert result_tile_write_queue(
        SimpleNamespace(entries_by_tile={}), center, prewrite_all=False
    ) == [center]


def test_cli_launch_flags():
    import shutil

    shell = shutil.which("bash")
    if sys.platform == "win32" or not shell:
        pytest.skip("Linux startup script")
    script = Path(__file__).resolve().parents[1] / "search_flags.sh"
    cmd = """set -eu
source "$1"; shift
parse_search_flags "$@"
for pair in "${search_flags[@]}"; do export "$pair"; done
echo "$city_selection/$SEMANTIC_MAP_RESIDENT_CITIES/$SEMANTIC_MAP_INDEX_PRECISION/$SEMANTIC_MAP_VIEW_AGG/$SEMANTIC_MAP_PINNED_FP16_TOP_K"
"""
    run = subprocess.run(
        [
            shell,
            "-c",
            cmd,
            "bash",
            str(script),
            "rome,london",
            "--resident-cities",
            "none",
            "--index-precision",
            "int4_g128",
            "--view-agg",
            "mean",
            "--pinned-fp16-top-k",
            "20",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert run.stdout.strip() == "rome,london/none/int4_g128/mean/20"
    assert (
        subprocess.run([shell, "-c", cmd, "bash", str(script), "--view-agg"]).returncode
        == 2
    )


def test_zero_credibility_sampling_and_directional_logits(tmp_path):
    import torch
    from semantic_map.rerank_calibration import RerankCalibrationService
    from semantic_map.scoring_models import PanoRecord

    config = replace(
        get_backend_settings(), workspace_root=tmp_path, reranker_buckets=128
    )
    service = RerankCalibrationService(config, None, None)
    service.jobs["pending"] = {}
    weights = np.array([False, False, True, False])
    raw = np.array([-2, 0, 0, 1], dtype=np.float32)
    data = dict(
        identity=dict(dataset_id="rome"),
        prompt="a bridge",
        scores=raw,
        zscores=raw.copy(),
        excluded_x0=weights,
        records=[PanoRecord(str(i), i, 0.0, 0.0, 202611) for i in range(4)],
    )
    reader = Mock()
    reader.locate.return_value.paths = [tmp_path / "pano.jpg"]
    client = Mock()
    client.score.return_value = [(-2.0, -4.0), (0.0, 0.0), (1.0, 3.0)]
    with (
        patch("semantic_map.f2_client.F2Client", return_value=client),
        patch.object(service, "_image_reader", return_value=reader),
    ):
        service._run(
            "pending",
            [data],
            dict(sampling=dict(method="uniform_zscore", count=128, bucket_width=0.5)),
        )
    result = service.get("pending")
    assert result["status"] == "ready", result
    samples = {s["row_index"]: s for s in result["calibration"]["samples"]}
    assert set(samples) == {0, 1, 3}
    assert (samples[0]["logit_fwd"], samples[0]["logit_rev"], samples[0]["logit"]) == (
        -2.0,
        -4.0,
        -3.0,
    )
    assert samples[3]["logit"] == 2.0
    client.move_to.assert_called_once_with("cpu")
    assert service._load_f2() is client
    client.move_to.assert_called_with("cuda")
    service.close()
    client.close.assert_called_once()


def test_residency_retains_both_models_and_uses_one_lock():
    import threading
    from semantic_map.gpu_residency import coordinate_reranker_residency

    engine = SimpleNamespace(_gpu_lock=threading.RLock())
    service = SimpleNamespace(
        enabled=True, dual_resident=True, before_inference=Mock(), keep_resident=False
    )
    coordinate_reranker_residency(engine, service)
    assert (
        service.keep_resident
        and service.before_inference is None
        and service.gpu_lock is engine._gpu_lock
    )


def test_boundary_cpu_fallback_respects_target_radius_and_bounded_large_query():
    import torch
    from scipy.spatial import cKDTree
    from boundary_live.packed_maxsim import reference_score

    n = 2051
    q = torch.tensor([[1.0, 0.0]]).repeat(n, 1)
    points = np.array([[0.0, 0.0], [10.0, 0.0], [300.0, 0.0]])
    target = SimpleNamespace(
        centers=points[:1],
        radius_m=9.0,
        descriptors=torch.tensor([[0.0, 1.0], [1.0, 0.0], [1.0, 0.0]]),
        data=SimpleNamespace(tree=cKDTree(points), area=np.ones(3)),
    )
    weights = torch.ones(n) / n
    assert reference_score(target, q, weights)[0] == 0.0
    target.radius_m = 11.0
    assert reference_score(target, q, weights)[0] == pytest.approx(
        (1.0 + 0.5 / 0.8) / 2, abs=1e-5
    )


def test_unpooled_reference_and_subview_paths():
    import torch
    from semantic_map.text_cor_t_engine import compute_reference_scores, compute_scores

    bank = np.zeros((1, 8, 4), "f4")
    bank[0, 0, 0] = 1
    bank[0, 1, 1] = 1
    q = torch.tensor([[1.0, 0.0, 0.0, 0.0]])
    assert compute_scores(bank, q, (1,))[0, 0] == 0
    assert compute_scores(bank, q, (0, 1))[0, 0] == 0.5
    iq = torch.tensor(bank.copy()).roll(1, dims=1)
    assert compute_reference_scores(bank, iq, (0, 1))[0, 0] == 0


def test_disable_both_embedding_cache_flags_and_override_explicit_true():
    import torch
    from semantic_map.embedding_runtime import configure_forward

    class Body(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.config = SimpleNamespace(use_cache=True)
            self.model = SimpleNamespace(
                language_model=SimpleNamespace(config=SimpleNamespace(use_cache=True))
            )

        def forward(self, *, use_cache):
            return use_cache

    body = Body()
    with patch.object(torch.cuda, "is_available", return_value=False):
        configure_forward(SimpleNamespace(model=body))
    assert not body.config.use_cache and not body.model.language_model.config.use_cache
    assert body(use_cache=True) is False


def test_pooled_index_and_zero_quality_gzip(tmp_path, monkeypatch):
    from semantic_map.search_index import pooled_shard
    from semantic_map.tile_compression import accepts_gzip

    monkeypatch.setenv("SEMANTIC_MAP_INDEX_CACHE", str(tmp_path))
    bank = np.zeros((2, 8, 4096), "f2")
    bank[:, 3, 0] = 1.0
    path = tmp_path / "src.npy"
    np.save(path, bank)
    pooled = pooled_shard(path, "fp16")
    assert pooled.shape == (2, 4096) and np.all(pooled[:, 0] == 0.125)
    assert pooled.dtype == np.float16
    assert not accepts_gzip("br, gzip;q=0, *;q=1") and accepts_gzip("br, *;q=.5")


def test_named_model_operators_have_native_cpu_math():
    import torch
    from semantic_map.operators import fused_swiglu, fused_rms, rotary

    x = torch.tensor([[1.0, -2.0, 0.5, 3.0]])
    assert torch.allclose(fused_swiglu(x, x), torch.nn.functional.silu(x) * x)
    assert torch.allclose(
        fused_rms(x, torch.ones(4), 0), x / x.square().mean(-1, keepdim=True).sqrt()
    )
    q = x.reshape(1, 1, 1, 4)
    c = torch.zeros((1, 1, 2))
    s = torch.ones_like(c)
    rq, rk = rotary(q, q, c, s)
    expect = torch.tensor([2.0, 1.0, 0.5, 3.0]).reshape_as(q)
    assert torch.equal(rq, expect) and torch.equal(rk, expect)
