"""Optional portable release. Standard AWS SDK configuration stays on the Pod."""
from functools import lru_cache
import json
import os
from pathlib import Path
import tempfile


def enabled():
    return bool(os.getenv("SEMANTIC_MAP_PORTABLE_ROOT"))


def root():
    return Path(os.environ["SEMANTIC_MAP_PORTABLE_ROOT"])


@lru_cache(maxsize=1)
def index():
    rows = json.loads((root() / "index.json").read_text())
    result = {row["path"]: row for row in rows}
    if len(result) != len(rows):
        raise ValueError("Duplicate portable shard")
    return result


def relative(path):
    return path.parent.name + "/" + path.name


def spec(path):
    row = index()[relative(path)]
    if row["row_bytes"] != 65536 or row["offset"] < 0 or row["rows"] <= 0:
        raise ValueError("Invalid portable shard layout")
    return row


def quantized(path, count):
    import numpy as np
    folder = root() / "int4" / relative(path)
    x, s = (np.load(folder / name, mmap_mode="r") for name in ("codes.npy", "scales.npy"))
    if (spec(path)["rows"] != count or x.shape != (count, 8, 2048) or
            s.shape != (count, 8, 32) or x.dtype != np.uint8 or s.dtype != np.float16):
        raise ValueError("Invalid portable INT4 index")
    return x, s


@lru_cache(maxsize=1)
def client():
    import boto3
    return boto3.client("s3", endpoint_url=os.environ["R2_ENDPOINT"], region_name="auto")


def read_range(key, start, size):
    if start < 0 or size <= 0:
        raise ValueError("Invalid range")
    end = start + size - 1
    response = client().get_object(Bucket="semantic-map-app", Key=key, Range=f"bytes={start}-{end}")
    body = response["Body"]
    try:
        if (response["ContentLength"] != size or
                not response.get("ContentRange", "").startswith(f"bytes {start}-{end}/")):
            raise IOError("Unexpected R2 range")
        data = body.read(size)
        if len(data) != size:
            raise IOError("Truncated R2 response")
        return data
    finally:
        body.close()


def reference(path, row):
    import numpy as np
    layout = spec(path)
    if not 0 <= row < layout["rows"]:
        raise IndexError(row)
    start = layout["offset"] + int(row) * 65536
    raw = read_range("gpu/v1/embedding/" + relative(path), start, 65536)
    return np.frombuffer(raw, dtype="<f2").reshape(8, 4096)


def ensure_exact(path):
    import numpy as np
    layout = spec(path)
    if path.exists():
        return
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        part = Path(tmp) / "views.npy"
        client().download_file("semantic-map-app", "gpu/v1/embedding/" + relative(path), str(part))
        a = np.load(part, mmap_mode="r")
        if a.dtype != np.dtype("<f2") or a.shape != (layout["rows"], 8, 4096) or a.offset != layout["offset"]:
            raise IOError("Unexpected exact shard layout")
        del a
        part.replace(path)


def panorama(entry):
    tar = Path(entry.tar_id).relative_to("/workspace/reruns/pano512_8B_q90_20260915_b200/pano")
    if ".." in tar.parts or tar.suffix != ".tar":
        raise ValueError("Invalid panorama archive")
    return read_range("imagery/q90-v1/tar/" + tar.as_posix(), entry.offset_data, entry.byte_size)
