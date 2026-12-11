"""Parity check 2 inside pytest: replay every golden recording against the new backend and require 0 failures.

The backend runs as a subprocess, exactly as parity/run_new_backend.sh starts it (parity DB vda_parity, Redis :6380,
AI answered from the golden cassettes). Coverage follows it through coverage.py's subprocess patch
([tool.coverage.run] in pyproject.toml), so this replay counts toward `pytest --cov=app`.

Needs the local parity environment (Docker container vda_postgres_dev and the vda_parity_redis container); skipped
otherwise. It resets vda_parity first, as every replay must start from the same state.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
PORT = 8010


def _parity_env_available() -> bool:
    if not shutil.which("docker"):
        return False
    out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True, check=False)
    return "vda_postgres_dev" in out.stdout.split()


@pytest.mark.skipif(not _parity_env_available(), reason="local parity environment (Docker) not available")
def test_full_golden_replay_matches_old_backend(tmp_path: Path) -> None:
    subprocess.run(["bash", str(ROOT / "parity" / "reset_env.sh")], cwd=ROOT, check=True, capture_output=True)
    env = {k: v for k, v in os.environ.items() if k != "VDA_ENV_FILE"}  # the unit-test guard must not hide .env
    env.update(
        {
            "PORT": str(PORT),
            "DB_DATABASE": "vda_parity",
            "REDIS_PORT": "6380",
            "MOBILE_AUTH_MAX_REQUESTS": "100000",
            "RATE_LIMIT_TENANT_MAX_REQUESTS": "100000",
            "RATE_LIMIT_SESSION_MAX_REQUESTS": "100000",
            "PARITY_AI_MODE": "replay",
            "PARITY_AI_DIR": str(ROOT / "golden" / "ai_cassettes"),
            "AI_PROVIDER_ENABLED": "true",
            "SARVAM_ENABLED": "true",
            "SARVAM_SAARAS_STT_MODEL": "saaras:v3",
            "SARVAM_BULBUL_TTS_MODEL": "bulbul:v3",
            "GEMINI_API_KEY_1": "",
        }
    )
    log = (tmp_path / "server.log").open("w")
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(PORT),
            "--no-access-log",
        ],
        cwd=ROOT,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.monotonic() + 90
        while True:
            try:
                if httpx.get(f"http://127.0.0.1:{PORT}/api/v1/health/liveness", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if server.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"backend did not start; see {tmp_path / 'server.log'}")
            time.sleep(0.5)
        report = tmp_path / "replay.json"
        replay_env = {k: v for k, v in os.environ.items() if k != "VDA_ENV_FILE"}
        subprocess.run(
            [sys.executable, "-m", "parity.replay", "--base", f"http://127.0.0.1:{PORT}", "--report", str(report)],
            cwd=ROOT,
            env=replay_env,
            check=False,
            capture_output=True,
            timeout=1800,
        )
        result = json.loads(report.read_text())
    finally:
        server.send_signal(signal.SIGTERM)  # graceful: coverage writes its data file on SIGTERM ([tool.coverage.run])
        try:
            server.wait(timeout=60)
        except subprocess.TimeoutExpired:
            server.kill()
        log.close()
    failures = [f"{f['step']}: {f['problems'][:3]}" for f in result["failures"]]
    assert result["failed"] == 0, "\n".join(failures)
    assert result["passed"] + result["approved"] == result["total"]
