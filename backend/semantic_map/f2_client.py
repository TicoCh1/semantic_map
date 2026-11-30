"""Persistent subprocess for the separately versioned reranker environment."""

import json
import os
from pathlib import Path
import subprocess
import sys


class F2Client:
    def __init__(self, settings, batch):
        workspace = settings.workspace_root
        release = (
            workspace
            / "semantic_backend/city-releases/curated-saber128-b0-lines-20261124"
        )
        package_dir = Path(__file__).resolve().parents[1]
        env = dict(os.environ)
        paths = [
            str(package_dir),
            os.getenv(
                "SEMANTIC_MAP_F2_PYTHONPATH", str(release / "rerank-f2/python-deps")
            ),
            str(release),
            str(workspace / "embed/releases/curated-saber128-b0-lines-20261124"),
            str(workspace / "Qwen3-VL-Embedding"),
            env.get("PYTHONPATH", ""),
        ]
        env["PYTHONPATH"] = os.pathsep.join(filter(None, paths))
        self.worker = subprocess.Popen(
            [
                os.getenv("SEMANTIC_MAP_F2_PYTHON", sys.executable),
                "-Bu",
                "-m",
                "semantic_map.f2_worker",
                settings.reranker_variant,
                str(batch),
            ],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )

        try:
            if self.worker.stdout.readline().strip() != "F2_READY":
                raise RuntimeError(
                    "F2 initialization failed; check worker stderr and the F2 runtime path"
                )
        except BaseException:
            self.close()
            raise

    def _request(self, payload):
        self.worker.stdin.write(json.dumps(payload) + "\n")
        self.worker.stdin.flush()
        line = self.worker.stdout.readline()
        if not line:
            raise RuntimeError(
                f"F2 worker exited ({self.worker.poll()}); check its stderr and release environment"
            )
        return json.loads(line)

    def move_to(self, device):
        if self._request({"move_to": device}) != device:
            raise RuntimeError("F2 residency handoff failed")

    def score(self, prompt, paths):
        scores = self._request(dict(prompt=prompt, paths=list(map(str,paths))))
        if len(scores) != len(paths):
            raise ValueError("F2 returned the wrong number of samples")
        return scores

    def close(self):
        try:
            self.worker.stdin.close()
            self.worker.wait(timeout=5)
        except (BrokenPipeError, subprocess.TimeoutExpired):
            self.worker.kill()
            self.worker.wait()
        finally:
            self.worker.stdout.close()
