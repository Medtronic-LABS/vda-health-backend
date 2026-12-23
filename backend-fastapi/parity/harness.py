"""Scenario harness shared by parity/record.py and parity/replay.py.

A scenario is an ordered list of Steps. Each step is one HTTP call. Later steps can use values
captured from earlier responses (ids, tokens) through `{name}` placeholders, so the same scenario
runs unchanged against the old backend (recording) and the new backend (replay), even though the
generated ids differ between runs.

Both runs must start from the same state: run `parity/reset_env.sh` before each run.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
# A checkout of the old NestJS backend at bd54f35, only needed to record against it or run it next to this one.
OLD_BACKEND_DIR = Path(os.environ.get("VDA_OLD_BACKEND_DIR") or ROOT.parent / "Backend")
OLD_BACKEND_ENV = OLD_BACKEND_DIR / ".env"
# Settings for a replay (dev token, Redis password): this backend's own .env, which uses the same names.
ENV_FILE = ROOT / ".env" if (ROOT / ".env").exists() else OLD_BACKEND_ENV
# Report images the old backend's tests used (copied from src/reports/__fixtures__ at bd54f35).
REPORT_IMAGES = ROOT / "tests" / "fixtures" / "report_images"

API_PREFIX = "/api/v1"
Capture = Callable[[Any], Any]


@dataclass
class Step:
    id: str
    method: str
    path: str  # may contain {placeholders}
    auth: str | None = None  # None | "patient" | "patient2" | "admin" | "doctor" | "dev" | a {placeholder}
    json: Any = None
    form: dict[str, str] | None = None
    files: dict[str, tuple[str, bytes, str]] | None = None
    headers: dict[str, str] = field(default_factory=dict)
    params: dict[str, str] | None = None
    capture: dict[str, Capture] = field(default_factory=dict)
    # tags: "ai" (depends on Gemini/Sarvam), "nondeterministic" (compare shape only), "binary"
    tags: tuple[str, ...] = ()
    note: str = ""


@dataclass
class Scenario:
    name: str
    description: str
    steps: list[Step]


def load_env(path: Path = ENV_FILE) -> dict[str, str]:
    env: dict[str, str] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    env.update({k: v for k, v in os.environ.items() if k.startswith(("DEV_AUTH", "VDA_"))})
    return env


def run_today() -> str:
    """The run's calendar date in India (follow-ups and adherence use Asia/Kolkata dates)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()


def _date_offset(match: re.Match[str]) -> str:
    from datetime import date, timedelta

    return (date.fromisoformat(run_today()) + timedelta(days=int(match.group(1)))).isoformat()


def _fill(value: Any, vars: dict[str, Any]) -> Any:
    if isinstance(value, str):
        # {date+N} / {date-N}: a calendar date relative to the run day (compared as offsets, see normalise.py)
        value = re.sub(r"\{date([+-][0-9]+)\}", _date_offset, value)

        def sub(m: re.Match[str]) -> str:
            key = m.group(1)
            if key not in vars:
                raise KeyError(f"placeholder {{{key}}} has no captured value yet")
            return str(vars[key])

        whole = re.fullmatch(r"\{(\w+)\}", value)
        if whole and whole.group(1) in vars:
            return vars[whole.group(1)]  # keep non-string types (numbers, lists)
        return re.sub(r"\{(\w+)\}", sub, value)
    if isinstance(value, dict):
        return {k: _fill(v, vars) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, vars) for v in value]
    return value


def static_tokens(env: dict[str, str]) -> dict[str, str]:
    base = env.get("DEV_AUTH_TOKEN") or "dev-token"
    return {"dev": base, "admin": f"{base}:admin", "doctor": f"{base}:medical-officer"}


@dataclass
class Result:
    step: Step
    request: dict[str, Any]
    status: int
    content_type: str
    body: Any
    error: str | None = None


def run_scenario(client: httpx.Client, scenario: Scenario, env: dict[str, str]) -> list[Result]:
    vars: dict[str, Any] = {"run_id": uuid.uuid4().hex[:8]}
    vars.update({f"token_{k}": v for k, v in static_tokens(env).items()})
    vars["admin_password"] = env.get("VDA_ADMIN_PASSWORD", "")
    vars["doctor_password"] = env.get("VDA_DOCTOR_PASSWORD", "")
    results: list[Result] = []
    for step in scenario.steps:
        try:
            path = _fill(step.path, vars)
            if not path.startswith(("/api/", "/metrics")) and path != "/api/v1":
                path = API_PREFIX + path
            headers = _fill(dict(step.headers), vars)
            if step.auth:
                token = vars.get(f"token_{step.auth}") or _fill(step.auth, vars)
                headers["Authorization"] = f"Bearer {token}"
            body = _fill(step.json, vars) if step.json is not None else None
            form = _fill(step.form, vars) if step.form else None
            params = _fill(step.params, vars) if step.params else None
        except KeyError as exc:
            results.append(Result(step, {"path": step.path}, 0, "", None, f"skipped: {exc}"))
            continue
        resp = client.request(step.method, path, headers=headers, json=body, data=form, files=step.files, params=params)
        ctype = resp.headers.get("content-type", "")
        if "json" in ctype:
            try:
                parsed: Any = resp.json()
            except ValueError:
                parsed = resp.text
        elif ctype.startswith(("text/", "application/xml")):
            parsed = resp.text
        else:
            parsed = {"__binary__": True, "bytes": len(resp.content), "content_type": ctype}
        for name, fn in step.capture.items():
            with contextlib.suppress(Exception):
                vars[name] = fn(parsed)
        req_record = {
            "method": step.method,
            "path": path,
            "auth": step.auth,
            "headers": {k: v for k, v in headers.items() if k.lower() != "authorization"},
            "params": params,
            "json": body,
            "form": form,
            "files": {
                k: {"filename": f[0], "bytes": len(f[1]), "content_type": f[2]} for k, f in (step.files or {}).items()
            },
        }
        results.append(Result(step, req_record, resp.status_code, ctype.split(";")[0], parsed))
    return results


def save_results(out_dir: Path, scenario: Scenario, results: list[Result]) -> None:
    sdir = out_dir / scenario.name
    sdir.mkdir(parents=True, exist_ok=True)
    for old in sdir.glob("*.json"):
        old.unlink()
    for i, r in enumerate(results, 1):
        record = {
            "scenario": scenario.name,
            "today": run_today(),
            "step": r.step.id,
            "tags": list(r.step.tags),
            "note": r.step.note,
            "request": r.request,
            "response": {"status": r.status, "content_type": r.content_type, "body": r.body},
            "error": r.error,
        }
        (sdir / f"{i:02d}-{r.step.id}.json").write_text(json.dumps(record, indent=2, ensure_ascii=False, default=str))
