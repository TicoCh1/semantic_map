from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .city_catalog import city_ids_for_datasets


def _parse_int_list(value: str) -> tuple[int, ...]:
    items = []
    for raw in value.split(","):
        raw = raw.strip()
        if not raw:
            continue
        items.append(int(raw))
    return tuple(items)


def _parse_str_list(value: str) -> tuple[str, ...]:
    items = []
    for raw in value.split(","):
        item = raw.strip()
        if item:
            items.append(item)
    return tuple(dict.fromkeys(items))


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _optional_flag(name):
    value = os.getenv(name)
    if value is None:
        return None
    if value.lower() not in {"0", "1", "true", "false", "yes", "no", "on", "off"}:
        raise ValueError(f"Invalid boolean for {name}")
    return _parse_bool(value)


@dataclass(frozen=True)
class BackendSettings:
    workspace_root: Path
    qwen_repo_dir: Path
    model_dir: Path
    data_root: Path
    result_root: Path
    log_root: Path
    execution_log_root: Path
    execution_log_enabled: bool
    execution_log_fsync: bool
    tile_index_root: Path
    pano_tar_dir: Path
    pano_cache_root: Path
    pano_index_path: Path
    pano_tar_ranges: str
    public_base_url: str | None
    backend_token: str | None
    default_dataset_id: str
    default_dataset_ids: tuple[str, ...]
    default_dataset_group_id: str | None
    active_city_ids: tuple[str, ...]
    backfill_historical_queries: bool
    model_version: str
    scoring_version: str
    tile_index_version: str
    tile_zooms: tuple[int, ...]
    text_instruction: str
    selected_views: tuple[int, ...]
    embedding_device: str
    scoring_chunk_size: int
    density_trigger_points: int
    density_keep_points: int
    prompt_batch_window_ms: int
    prompt_batch_max_size: int
    prompt_queue_max_size: int
    job_memory_max_count: int
    job_memory_ttl_seconds: int
    prewrite_all_tiles: bool
    write_scores_jsonl: bool
    warmup_on_startup: bool
    temporary_scorer_enabled: bool
    temporary_point_count: int
    demo_alert_enabled: bool
    demo_alert_channel: str
    demo_alert_log_path: Path
    demo_alert_log_max_bytes: int
    demo_alert_log_backup_count: int
    demo_alert_log_dedupe_seconds: int
    demo_alert_heartbeat_retention_seconds: int
    demo_alert_email_to: tuple[str, ...]
    demo_alert_email_from: str
    demo_alert_gmail_client_id: str
    demo_alert_gmail_client_secret: str
    demo_alert_gmail_refresh_token: str
    demo_alert_gmail_user_id: str
    demo_alert_smtp_host: str
    demo_alert_smtp_port: int
    demo_alert_smtp_user: str
    demo_alert_smtp_password: str
    demo_alert_smtp_starttls: bool
    demo_alert_cooldown_seconds: int
    demo_alert_check_interval_seconds: int
    demo_alert_frontend_timeout_seconds: int
    demo_alert_watchdog_timeout_seconds: int
    demo_alert_job_stage_timeout_seconds: int
    demo_alert_pano_warmup_timeout_seconds: int
    demo_alert_min_disk_free_gb: float
    resident_cities: str = "all"
    index_precision: str = "int4_g128"
    view_agg: str = "max"
    pinned_fp16_top_k: int = 0
    keep_models_resident: bool | None = None
    reranker_buckets: int = 64
    reranker_variant: str = "linear_shared"

    def __post_init__(self):
        cities = self.resident_cities.split(",")
        if self.resident_cities not in {"all", "none"} and (
            len(cities) != len(set(cities)) or set(cities) - {"london", "shanghai", "rome", "new_york"}
        ):
            raise ValueError("Invalid SEMANTIC_MAP_RESIDENT_CITIES")
        if self.index_precision not in {"int4_g128", "fp16", "fp32"}:
            raise ValueError("Invalid SEMANTIC_MAP_INDEX_PRECISION")
        if self.view_agg not in {"max", "top2", "mean"} or self.pinned_fp16_top_k < 0:
            raise ValueError("Invalid view aggregation or negative pinned rerank count")
        if self.pinned_fp16_top_k and self.index_precision != "int4_g128":
            raise ValueError("Pinned FP16 reranking requires an INT4 index")
        if self.reranker_buckets not in {64, 128} or self.reranker_variant not in {"linear_shared", "fused_all"}:
            raise ValueError("Invalid F2 bucket count or variant")


def _default_workspace_root() -> Path:
    raw = os.getenv("WORKSPACE_ROOT")
    if raw:
        return Path(raw).expanduser()
    if (Path("/workspace") / "embedding" / "london_224_8_45").exists() or (Path("/workspace") / "Qwen3-VL-Embedding").exists():
        return Path("/workspace")
    return Path("~/workspace").expanduser()


def _path_env(name: str, default: Path) -> Path:
    return Path(os.getenv(name, str(default))).expanduser()


def _default_execution_log_root(workspace_root: Path, log_root: Path) -> Path:
    """Keep high-frequency fsync traffic off RunPod's /workspace FUSE volume."""

    if workspace_root == Path("/workspace"):
        pod_temp_log_root = _path_env(
            "POD_TEMP_LOG_ROOT",
            Path(os.getenv("TMPDIR", "/tmp")) / "semantic_backend" / "logs",
        )
        return pod_temp_log_root / "query_execution"
    return log_root / "query_execution"


def _default_public_base_url() -> str | None:
    raw = os.getenv("PUBLIC_BASE_URL") or os.getenv("RUNPOD_PROXY_BASE_URL")
    if raw:
        return raw.rstrip("/")

    pod_id = os.getenv("RUNPOD_POD_ID") or os.getenv("RUNPOD_POD_HOSTNAME")
    port = os.getenv("PORT", "8000")
    if pod_id:
        return f"https://{pod_id}-{port}.proxy.runpod.net"
    return None


@lru_cache(maxsize=1)
def get_backend_settings() -> BackendSettings:
    workspace_root = _default_workspace_root()
    log_root = _path_env("LOG_ROOT", workspace_root / "semantic_backend" / "logs")
    cpu_catalog = os.getenv("SEMANTICMAP_MODE") == "cpu"
    default_ids = ("london_224_8_45,shanghai_224_8_45_2B" if cpu_catalog else
                   ",".join(city + "_512_8_45_8B" for city in ("london","new_york","rome","shanghai")))
    default_dataset_id = os.getenv("DEFAULT_DATASET_ID", default_ids.split(",")[0])
    default_dataset_ids = _parse_str_list(os.getenv("DEFAULT_DATASET_IDS", default_ids)) or (default_dataset_id,)
    active_city_ids = _parse_str_list(os.getenv("BACKEND_CITIES", "")) or city_ids_for_datasets(default_dataset_ids)
    return BackendSettings(
        workspace_root=workspace_root,
        resident_cities=os.getenv("SEMANTIC_MAP_RESIDENT_CITIES", "all").lower().replace(" ", ""),
        index_precision=os.getenv("SEMANTIC_MAP_INDEX_PRECISION", "int4_g128"),
        view_agg=os.getenv("SEMANTIC_MAP_VIEW_AGG", "max"),
        pinned_fp16_top_k=int(os.getenv("SEMANTIC_MAP_PINNED_FP16_TOP_K", "0")),
        keep_models_resident=_optional_flag("SEMANTIC_MAP_KEEP_MODELS_RESIDENT"),
        reranker_buckets=int(os.getenv("SEMANTIC_MAP_RERANKER_BUCKETS", "64")),
        reranker_variant=os.getenv("SEMANTIC_MAP_RERANKER_VARIANT", "linear_shared"),
        qwen_repo_dir=_path_env("QWEN_REPO_DIR", workspace_root / "Qwen3-VL-Embedding"),
        model_dir=_path_env("MODEL_DIR", workspace_root / "models" / "Qwen3-VL-Embedding-8B"),
        data_root=_path_env("DATA_ROOT", workspace_root / ("embedding" if cpu_catalog else
                            "reruns/pano512_8B_curated_saber128_b0_lines_20261124/embedding")),
        result_root=_path_env("RESULT_ROOT", workspace_root / "semantic_backend" / "results"),
        log_root=log_root,
        execution_log_root=_path_env(
            "EXECUTION_LOG_ROOT",
            _default_execution_log_root(workspace_root, log_root),
        ),
        execution_log_enabled=_parse_bool(os.getenv("EXECUTION_LOG_ENABLED"), default=True),
        execution_log_fsync=_parse_bool(os.getenv("EXECUTION_LOG_FSYNC"), default=True),
        tile_index_root=_path_env("TILE_INDEX_ROOT", workspace_root / "semantic_backend" / "tile_index"),
        pano_tar_dir=_path_env("PANO_TAR_DIR", workspace_root / "pano"),
        pano_cache_root=_path_env("PANO_CACHE_ROOT", workspace_root / "semantic_backend" / "pano_cache"),
        pano_index_path=_path_env("PANO_INDEX_PATH", workspace_root / "semantic_backend" / "pano_index" / "pano_index.sqlite"),
        pano_tar_ranges=os.getenv(
            "PANO_TAR_RANGES",
            "01:10002:100005,02:100006:200001,03:200002:300001,04:300002:400001,05:400002:500001,06:500002:",
        ),
        public_base_url=_default_public_base_url(),
        backend_token=os.getenv("SEMANTIC_BACKEND_TOKEN"),
        default_dataset_id=default_dataset_id,
        default_dataset_ids=default_dataset_ids,
        default_dataset_group_id=os.getenv("DEFAULT_DATASET_GROUP_ID", "london_shanghai" if cpu_catalog and len(default_dataset_ids) > 1 else ""),
        active_city_ids=active_city_ids,
        backfill_historical_queries=_parse_bool(os.getenv("BACKFILL_HISTORICAL_QUERIES"), default=True),
        model_version=os.getenv("MODEL_VERSION", "qwen3-vl-embedding-2b" if os.getenv("SEMANTICMAP_MODE") == "cpu"
                                else "SemanticMap-EmbeddingLoRA-8B-saber128-b0-lines"),
        scoring_version=(os.getenv("SCORING_VERSION", "text-cor-t-qwen-cred-v1")
            if os.getenv("SEMANTICMAP_MODE") == "cpu" else
            "-".join([os.getenv("SCORING_VERSION", "saber128-b0-lines"), os.getenv("SEMANTIC_MAP_INDEX_PRECISION", "int4_g128"),
                      os.getenv("SEMANTIC_MAP_VIEW_AGG", "max"), "k" + os.getenv("SEMANTIC_MAP_PINNED_FP16_TOP_K", "0"),
                      "views" + os.getenv("SELECTED_VIEWS", "0,1,2,3,4,5,6,7")])),
        tile_index_version=os.getenv("TILE_INDEX_VERSION", "xyz-z13-area-v1"),
        tile_zooms=_parse_int_list(os.getenv("TILE_ZOOMS", "10,11,12,13")),
        text_instruction=os.getenv("TEXT_INSTRUCTION", "Find images matching this description."),
        selected_views=_parse_int_list(os.getenv("SELECTED_VIEWS", "0,1,2,3,4,5,6,7")),
        embedding_device=os.getenv("EMBEDDING_DEVICE", "cuda").strip().lower(),
        scoring_chunk_size=int(os.getenv("SCORING_CHUNK_SIZE", "32768")),
        density_trigger_points=int(os.getenv("DENSITY_TRIGGER_POINTS", "10000")),
        density_keep_points=int(os.getenv("DENSITY_KEEP_POINTS", "5000")),
        prompt_batch_window_ms=int(os.getenv("PROMPT_BATCH_WINDOW_MS", "250")),
        prompt_batch_max_size=int(os.getenv("PROMPT_BATCH_MAX_SIZE", "32")),
        prompt_queue_max_size=int(os.getenv("PROMPT_QUEUE_MAX_SIZE", "256")),
        job_memory_max_count=int(os.getenv("JOB_MEMORY_MAX_COUNT", "1000")),
        job_memory_ttl_seconds=int(os.getenv("JOB_MEMORY_TTL_SECONDS", "21600")),
        prewrite_all_tiles=_parse_bool(os.getenv("PREWRITE_ALL_TILES"), default=False),
        write_scores_jsonl=_parse_bool(os.getenv("WRITE_SCORES_JSONL"), default=False),
        warmup_on_startup=_parse_bool(os.getenv("WARMUP_ON_STARTUP"), default=True),
        temporary_scorer_enabled=_parse_bool(os.getenv("TEMPORARY_SCORER_ENABLED"), default=False),
        temporary_point_count=int(os.getenv("TEMPORARY_POINT_COUNT", "12000")),
        demo_alert_enabled=_parse_bool(os.getenv("DEMO_ALERT_ENABLED"), default=False),
        demo_alert_channel=os.getenv("DEMO_ALERT_CHANNEL", os.getenv("ALERT_CHANNEL", "auto")).strip().lower(),
        demo_alert_log_path=_path_env(
            "DEMO_ALERT_LOG_PATH",
            workspace_root / "semantic_backend" / "alerts" / "alerts.jsonl",
        ),
        demo_alert_log_max_bytes=int(os.getenv("DEMO_ALERT_LOG_MAX_BYTES", str(20 * 1024 * 1024))),
        demo_alert_log_backup_count=int(os.getenv("DEMO_ALERT_LOG_BACKUP_COUNT", "3")),
        demo_alert_log_dedupe_seconds=int(os.getenv("DEMO_ALERT_LOG_DEDUPE_SECONDS", "60")),
        demo_alert_heartbeat_retention_seconds=int(os.getenv("DEMO_ALERT_HEARTBEAT_RETENTION_SECONDS", "21600")),
        demo_alert_email_to=_parse_str_list(os.getenv("DEMO_ALERT_EMAIL_TO", os.getenv("ALERT_EMAIL_TO", ""))),
        demo_alert_email_from=os.getenv("DEMO_ALERT_EMAIL_FROM", os.getenv("ALERT_EMAIL_FROM", "")).strip(),
        demo_alert_gmail_client_id=os.getenv("DEMO_ALERT_GMAIL_CLIENT_ID", os.getenv("GMAIL_CLIENT_ID", "")).strip(),
        demo_alert_gmail_client_secret=os.getenv("DEMO_ALERT_GMAIL_CLIENT_SECRET", os.getenv("GMAIL_CLIENT_SECRET", "")),
        demo_alert_gmail_refresh_token=os.getenv("DEMO_ALERT_GMAIL_REFRESH_TOKEN", os.getenv("GMAIL_REFRESH_TOKEN", "")),
        demo_alert_gmail_user_id=os.getenv("DEMO_ALERT_GMAIL_USER_ID", "me").strip() or "me",
        demo_alert_smtp_host=os.getenv("DEMO_ALERT_SMTP_HOST", os.getenv("ALERT_SMTP_HOST", "")).strip(),
        demo_alert_smtp_port=int(os.getenv("DEMO_ALERT_SMTP_PORT", os.getenv("ALERT_SMTP_PORT", "587"))),
        demo_alert_smtp_user=os.getenv("DEMO_ALERT_SMTP_USER", os.getenv("ALERT_SMTP_USER", "")).strip(),
        demo_alert_smtp_password=os.getenv("DEMO_ALERT_SMTP_PASSWORD", os.getenv("ALERT_SMTP_PASSWORD", "")),
        demo_alert_smtp_starttls=_parse_bool(os.getenv("DEMO_ALERT_SMTP_STARTTLS", os.getenv("ALERT_SMTP_STARTTLS")), default=True),
        demo_alert_cooldown_seconds=int(os.getenv("DEMO_ALERT_COOLDOWN_SECONDS", "600")),
        demo_alert_check_interval_seconds=int(os.getenv("DEMO_ALERT_CHECK_INTERVAL_SECONDS", "15")),
        demo_alert_frontend_timeout_seconds=int(os.getenv("DEMO_ALERT_FRONTEND_TIMEOUT_SECONDS", "60")),
        demo_alert_watchdog_timeout_seconds=int(os.getenv("DEMO_ALERT_WATCHDOG_TIMEOUT_SECONDS", "60")),
        demo_alert_job_stage_timeout_seconds=int(os.getenv("DEMO_ALERT_JOB_STAGE_TIMEOUT_SECONDS", "60")),
        demo_alert_pano_warmup_timeout_seconds=int(os.getenv("DEMO_ALERT_PANO_WARMUP_TIMEOUT_SECONDS", "900")),
        demo_alert_min_disk_free_gb=float(os.getenv("DEMO_ALERT_MIN_DISK_FREE_GB", "5")),
    )
