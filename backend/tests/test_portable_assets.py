import io
import json
import numpy as np
import pytest

from semantic_map import portable_assets as assets
from semantic_map.dataset_loader import locate_dataset
from types import SimpleNamespace


def test_portable_index_without_full_views(tmp_path, monkeypatch):
    monkeypatch.setenv("SEMANTIC_MAP_PORTABLE_ROOT", str(tmp_path))
    assets.index.cache_clear()
    folder = tmp_path / "london_512_8_45_SABER128B0"
    folder.mkdir()
    path = folder / "views_emb_shard_00000.npy"
    np.save(folder / (path.stem + "_ref.npy"), np.zeros((2, 4)))
    rel = assets.relative(path)
    (tmp_path / "index.json").write_text(json.dumps([
        dict(path=rel, rows=2, offset=128, row_bytes=65536)
    ]))
    layout = locate_dataset("london_512_8_45_8B", SimpleNamespace(data_root=tmp_path))
    assert layout.embedding_paths == (path,)
    packed = tmp_path / "int4" / rel
    packed.mkdir(parents=True)
    np.save(packed / "codes.npy", np.zeros((2, 8, 2048), dtype="u1"))
    np.save(packed / "scales.npy", np.ones((2, 8, 32), dtype="f2"))
    assert assets.quantized(path, 2)[1].shape == (2, 8, 32)
    def fetch(key, start, size):
        assert (key, start, size) == ("gpu/v1/embedding/" + rel, 65664, 65536)
        return np.ones((8, 4096), dtype="<f2").tobytes()
    monkeypatch.setattr(assets, "read_range", fetch)
    assert assets.reference(path, 1).sum() == 32768
    with pytest.raises(IndexError):
        assets.reference(path, 2)
    assert not path.exists()
    assets.index.cache_clear()


@pytest.mark.parametrize("range_header,payload", [("bytes 1-3/4", b"abc"), ("bytes 0-2/4", b"a")])
def test_reject_bad_range(monkeypatch, range_header, payload):
    body = io.BytesIO(payload)
    response = dict(ContentLength=3, ContentRange=range_header, Body=body)
    monkeypatch.setattr(assets, "client", lambda: SimpleNamespace(get_object=lambda **kw: response))
    with pytest.raises(IOError):
        assets.read_range("test", 0, 3)
    assert body.closed
