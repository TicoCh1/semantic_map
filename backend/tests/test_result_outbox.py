from types import SimpleNamespace
from unittest.mock import Mock

from backend.semantic_map.job_service import PromptBatchService


def test_outbox_is_opt_in_and_only_enqueues_completed_revisions(tmp_path, monkeypatch):
    service = SimpleNamespace(storage=Mock())
    job = SimpleNamespace(job_id="job_1", status="ready",
                          results=[SimpleNamespace(dataset_id="city", prompt_id="prompt")],
                          model_dump=lambda: {}, model_dump_json=lambda: '{"job_id":"job_1"}')
    folder = tmp_path / "outbox"
    monkeypatch.delenv("SEMANTIC_MAP_RESULT_OUTBOX", raising=False)
    PromptBatchService._write_job_file(service, job)
    assert not folder.exists()
    monkeypatch.setenv("SEMANTIC_MAP_RESULT_OUTBOX", str(folder))
    job.status = "scoring"
    PromptBatchService._write_job_file(service, job)
    assert not folder.exists()
    job.status = "ready"
    PromptBatchService._write_job_file(service, job)
    PromptBatchService._write_job_file(service, job)
    assert list(folder.iterdir()) == [folder / "job_1.json"]
    assert (folder / "job_1.json").read_text() == job.model_dump_json()
