"""Phase 0 step 1: build contract/openapi.v1.json from the NestJS export + route inventory + golden recordings.

The NestJS Swagger export lists the paths but describes almost no responses (1 of 97 operations). This script
fills the gaps from evidence:

  * every route in contract/routes.inventory.json (source file, line, guards, params) becomes an operation;
  * request bodies and responses are inferred from the golden recordings (genson), per status code;
  * the shared error envelope is declared once and referenced by every error response;
  * each operation carries `x-vda-source` (old file:line) and `x-vda-evidence` (golden samples used).

The output is a DRAFT for human review (Harish, Akash). Inferred schemas only know what the recordings showed,
so fields that never appeared, enum values and length limits still need checking against the DTOs.

Usage: uv run python tools/build_contract.py
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from genson import SchemaBuilder

ROOT = Path(__file__).resolve().parent.parent
PREFIX = "/api/v1"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

ERROR_SCHEMA = {
    "type": "object",
    "required": ["error"],
    "properties": {
        "error": {
            "type": "object",
            "required": ["code", "message", "retryable"],
            "properties": {
                "code": {"type": "string", "description": "Public error code, e.g. INVALID_REQUEST, SESSION_NOT_FOUND"},
                "message": {"type": "string"},
                "retryable": {"type": "boolean"},
                "patient_safe_message": {
                    "type": "object",
                    "description": "Localised patient-safe message keyed by language code (en, hi, ...)",
                    "additionalProperties": {"type": "string"},
                },
            },
            "additionalProperties": True,
        }
    },
    "additionalProperties": True,
}


AREAS = {
    "app.controller.ts": "Health and status",
    "health": "Health and status",
    "auth": "Sign-in (staff and patient mPIN)",
    "sessions": "Conversation sessions",
    "conversations": "Chat (AI assistant)",
    "dev": "Demo patients (admin portal)",
    "follow-ups": "Follow-ups",
    "facilities": "Health facilities",
    "schemes": "Government schemes",
    "medications": "Medications and adherence",
    "notifications": "Push notification devices",
    "prescriptions": "Prescriptions",
    "prescription-context": "Prescriptions",
    "reports": "Medical reports",
    "knowledge": "Knowledge base",
    "escalation": "Clinical escalations",
    "evaluation": "AI quality evaluation",
    "voice": "Voice",
    "observability": "Monitoring",
    "abdm": "ABDM health-record callbacks",
}
AREA_ORDER = list(dict.fromkeys(AREAS.values()))


def area_for(file: str) -> str:
    part = file.split("/")[1]
    return AREAS.get(part, part)


def served_path(route_path: str) -> str:
    """NestJS route path → the path actually served (global prefix, except /metrics)."""
    if route_path == "/metrics":
        return "/metrics"
    return (PREFIX + ("" if route_path == "/" else route_path)).rstrip("/") or PREFIX


def to_openapi_path(p: str) -> str:
    return re.sub(r":(\w+)", r"{\1}", p)


def path_regex(p: str) -> re.Pattern[str]:
    return re.compile("^" + re.sub(r":\w+", r"[^/]+", re.escape(p).replace(r"\:", ":")) + "$")


def specificity(p: str) -> tuple[int, int]:
    """Prefer routes with more static segments when several patterns match one recorded path."""
    segs = p.strip("/").split("/")
    return (sum(1 for s in segs if not s.startswith(":")), len(segs))


def infer(samples: list[Any]) -> dict[str, Any]:
    b = SchemaBuilder()
    for s in samples:
        b.add_object(s)
    schema = b.to_schema()
    schema.pop("$schema", None)
    return schema


# Success responses for operations the recordings could not reach yet. Taken from the old code's return types;
# marked x-vda-review-needed so reviewers know they are not yet observed. "same_as" reuses another operation's
# recorded 2xx schema when the code returns the same entity.
OVERRIDES: dict[tuple[str, str], dict[str, Any]] = {
    ("POST", "/api/v1/admin/escalations/:id/messages"): {
        "status": "201",
        "schema": {
            "type": "object",
            "required": ["speaker", "text", "createdAt"],
            "properties": {
                "speaker": {"type": "string", "enum": ["CLINICIAN"]},
                "text": {"type": "string"},
                "createdAt": {"type": "string", "format": "date-time"},
            },
        },
        "note": "escalation.service.ts sendClinicianMessage(): { speaker: 'CLINICIAN', text, createdAt }",
    },
    ("PATCH", "/api/v1/admin/escalations/:id/response-review"): {
        "status": "200",
        "same_as": ("PATCH", "/api/v1/admin/escalations/:id/review", "200"),
        "note": "escalation.service.ts reviewResponse() returns the ClinicalEscalation entity, same as /review",
    },
    ("POST", "/api/v1/sessions/:sessionId/clinical-review/teleconsultation"): {
        "status": "201",
        "schema": {
            "type": "object",
            "required": ["teleconsultationConfigured"],
            "properties": {"teleconsultationConfigured": {"type": "boolean"}},
            "additionalProperties": True,
        },
        "note": "escalation.service.ts requestTeleconsultation(); 400 TELECONSULTATION_FALLBACK_NOT_AVAILABLE unless review was requested and teleconsultation offered",
    },
    ("POST", "/api/v1/sessions/:sessionId/follow-ups/:followUpId/attendance"): {
        "status": "201",
        "same_as": ("GET", "/api/v1/sessions/:sessionId/follow-ups", "200"),
        "note": "follow-up.service.ts recordAttendance(); confirm whether it returns the refreshed follow-up view",
    },
    ("POST", "/api/v1/sessions/:sessionId/reports/:id/confirm-replacement"): {
        "status": "201",
        "same_as": ("GET", "/api/v1/sessions/:sessionId/reports/:id", "200"),
        "note": "medical-report.service.ts confirmReplacement(); 400 REPORT_REPLACEMENT_NOT_PENDING when no replacement is pending",
    },
    ("POST", "/api/v1/admin/facilities/import/documents/:documentId"): {
        "status": "201",
        "same_as": ("POST", "/api/v1/admin/facilities/import/structured", "201"),
        "note": "facility-import.service.ts importKnowledgeDocument(); import summary counts",
    },
    ("POST", "/api/v1/admin/facilities/import/documents/:documentId/file"): {
        "status": "201",
        "same_as": ("POST", "/api/v1/admin/facilities/import/structured", "201"),
        "note": "facility-import.service.ts importUploadedSource(); import summary counts",
    },
    ("POST", "/api/v1/dev/demo/patient-selection/:id/session"): {
        "status": "201",
        "same_as": ("POST", "/api/v1/dev/demo/patients/:id/session", "201"),
        "note": "dev-demo.controller.ts startLocalPatientSession(); recording had no local prototype patients to select",
    },
    ("POST", "/api/v1/dev/demo/patients/:patientId/prescriptions/:id/approve"): {
        "status": "201",
        "same_as": ("GET", "/api/v1/admin/prescriptions/:id", "200"),
        "note": "Legacy path: returns 400 LEGACY_PRESCRIPTION_APPROVAL_DISABLED while legacy approval is disabled (current config)",
    },
    ("POST", "/api/v1/voice/stt"): {
        "status": "201",
        "schema": {
            "type": "object",
            "required": ["transcript", "provider", "primaryProvider", "fallbackUsed"],
            "properties": {
                "transcript": {"type": "string"},
                "confidence": {"type": "number"},
                "detectedLanguage": {"type": "string"},
                "provider": {"type": "string"},
                "primaryProvider": {"type": "string"},
                "model": {"type": "string"},
                "fallbackUsed": {"type": "boolean"},
                "fallbackReason": {"type": "string"},
            },
        },
        "note": "ai/interfaces/stt-provider.interface.ts STTResponse",
    },
    ("POST", "/api/v1/voice/tts"): {
        "status": "201",
        "binary": "audio/*",
        "note": "voice.controller.ts tts(): raw audio bytes, Content-Type = provider mime type, Cache-Control: no-store",
    },
}


def dto_schema(dtos: dict[str, Any], name: str, components: dict[str, Any]) -> dict[str, Any] | None:
    """Turn an extracted class-validator DTO into an OpenAPI schema in components; returns a $ref."""
    name = name.strip().rstrip("[]")
    if name not in dtos:
        return None
    if name not in components:
        d = json.loads(json.dumps(dtos[name]))
        components[name] = {}  # placeholder against recursion
        parents = [p.strip() for p in d.pop("x-vda-extends", "").split(",") if p.strip()]
        for parent in parents:
            if parent in dtos:
                d["properties"] = {**dtos[parent]["properties"], **d["properties"]}
                d["required"] = sorted(set(d["required"]) | set(dtos[parent]["required"]))
        for _prop, ps in d["properties"].items():
            ts_type = ps.pop("x-vda-ts-type", "")
            nested = ps.pop("x-vda-nested", "")
            inner = re.search(r"=>\s*(\w+)", nested)
            if inner and inner.group(1) in dtos:
                ref = dto_schema(dtos, inner.group(1), components)
                if ps.get("type") == "array" or ts_type.endswith("[]"):
                    ps["type"] = "array"
                    ps["items"] = ref
                else:
                    ps.clear()
                    ps.update(ref or {})
            elif ps.get("type") == "array" and "items" not in ps:
                ps["items"] = {"type": "string"} if "string[]" in ts_type else {}
            if not ps.get("type") and "$ref" not in ps:
                if "enum" in ps:
                    ps["type"] = "string"
                elif ts_type in ("string", "number", "boolean"):
                    ps["type"] = ts_type
            if ps.pop("nullable", False) and "type" in ps:
                ps["type"] = [ps["type"], "null"]
        if not d["required"]:
            d.pop("required")
        d["description"] = (
            "Validated by NestJS ValidationPipe (whitelist: true): unknown properties are silently "
            "removed, not rejected. Any failure returns 400 INVALID_REQUEST."
        )
        components[name] = d
    return {"$ref": f"#/components/schemas/{name}"}


def main() -> None:
    export = json.loads((ROOT / "contract/openapi.nest-export.json").read_text())
    routes = json.loads((ROOT / "contract/routes.inventory.json").read_text())
    dtos = json.loads((ROOT / "contract/dto.schemas.json").read_text())
    dtos.pop("EnvironmentVariables", None)
    components: dict[str, Any] = {}

    # De-duplicate: GET /health is declared in two controllers; the one registered last wins at runtime.
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for r in routes:
        by_key[(r["method"], served_path(r["path"]))] = r
    ops = sorted(by_key.values(), key=lambda r: (served_path(r["path"]), r["method"]))
    patterns = sorted(
        ((r["method"], path_regex(served_path(r["path"])), r) for r in ops),
        key=lambda t: specificity(served_path(t[2]["path"])),
        reverse=True,
    )

    evidence: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    unmatched: list[str] = []
    for f in sorted((ROOT / "golden").glob("*/*.json")):
        if f.parent.name == "ai_cassettes":
            continue
        rec = json.loads(f.read_text())
        req, resp = rec["request"], rec["response"]
        if rec.get("error") or not resp["status"]:
            continue
        path = req["path"].split("?")[0]
        for method, rx, r in patterns:
            if method == req["method"] and rx.match(path):
                evidence[(r["method"], served_path(r["path"]))].append({**rec, "_file": str(f.relative_to(ROOT))})
                break
        else:
            unmatched.append(f"{req['method']} {path} -> {resp['status']} ({f.relative_to(ROOT)})")

    paths: dict[str, dict[str, Any]] = {}
    report_rows = []
    for r in ops:
        sp = served_path(r["path"])
        key = (r["method"], sp)
        recs = evidence.get(key, [])
        nest_op = export.get("paths", {}).get(to_openapi_path(sp), {}).get(r["method"].lower(), {})
        op: dict[str, Any] = {
            "operationId": r["handler"].replace(".", "_"),
            "tags": [area_for(r["file"])],
            "summary": nest_op.get("summary") or r["handler"],
            "x-vda-source": f"{r['file']}:{r['line']}",
            "x-vda-guards": r["guards"],
            "parameters": [],
            "responses": {},
        }
        for p in r["params"]:
            if p["kind"] == "Param":
                op["parameters"].append(
                    {"name": p["key"], "in": "path", "required": True, "schema": {"type": "string"}}
                )
            elif p["kind"] == "Query" and p["key"]:
                op["parameters"].append(
                    {"name": p["key"], "in": "query", "required": False, "schema": {"type": "string"}}
                )
            elif p["kind"] == "Headers" and p["key"]:
                op["parameters"].append(
                    {"name": p["key"], "in": "header", "required": False, "schema": {"type": "string"}}
                )
        # Every {param} in the path must be declared, even when the handler does not read it.
        for name in re.findall(r":(\w+)", sp):
            if not any(x["name"] == name and x["in"] == "path" for x in op["parameters"]):
                op["parameters"].append(
                    {
                        "name": name,
                        "in": "path",
                        "required": True,
                        "schema": {"type": "string"},
                        "description": "Present in the path; not read by the handler",
                    }
                )
        if "IdempotencyInterceptor" in " ".join(r["interceptors"]) and not any(
            x["name"] == "idempotency-key" for x in op["parameters"]
        ):
            op["parameters"].append(
                {"name": "Idempotency-Key", "in": "header", "required": True, "schema": {"type": "string"}}
            )
        # Query keys seen in recordings for routes that take the whole query object.
        seen_q = sorted(
            {k for rec in recs for k in (rec["request"].get("params") or {})} - {x["name"] for x in op["parameters"]}
        )
        for k in seen_q:
            op["parameters"].append(
                {"name": k, "in": "query", "required": False, "schema": {"type": "string"}, "x-vda-inferred": True}
            )
        if any("AuthGuard" in g for g in r["guards"]):  # the rate limiter alone does not need a token
            op["security"] = [{"bearer": []}]

        # Request body
        json_bodies = [
            rec["request"]["json"]
            for rec in recs
            if rec["request"].get("json") is not None and rec["response"]["status"] < 400
        ]
        has_files = any(rec["request"].get("files") for rec in recs) or any(
            p["kind"] == "UploadedFile" for p in r["params"]
        )
        body_param = next((p for p in r["params"] if p["kind"] == "Body"), None)
        if has_files:
            form_keys = sorted({k for rec in recs for k in (rec["request"].get("form") or {})})
            props: dict[str, Any] = {"file": {"type": "string", "format": "binary"}}
            props.update({k: {"type": "string"} for k in form_keys})
            op["requestBody"] = {
                "content": {"multipart/form-data": {"schema": {"type": "object", "properties": props}}}
            }
        elif json_bodies or body_param:
            ref = dto_schema(dtos, body_param["type"], components) if body_param and not body_param["key"] else None
            if ref:
                schema: dict[str, Any] = ref
                op["x-vda-request-rules"] = "from DTO"
            else:
                schema = infer(json_bodies) if json_bodies else {"type": "object"}
                if body_param:
                    schema["x-vda-ts-type"] = " ".join(body_param["type"].split())[:200]
                op["x-vda-request-rules"] = "inferred from recorded requests (no DTO class: values are NOT validated)"
            content: dict[str, Any] = {"schema": schema}
            if json_bodies:
                content["example"] = json_bodies[0]
            op["requestBody"] = {"required": True, "content": {"application/json": content}}

        # Responses per status
        by_status: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for rec in recs:
            by_status[rec["response"]["status"]].append(rec)
        for status, rs in sorted(by_status.items()):
            ctype = rs[0]["response"]["content_type"] or "application/json"
            desc = ", ".join(sorted({x["step"] for x in rs}))[:200]
            if status >= 400:
                codes = sorted(
                    {
                        (x["response"]["body"] or {}).get("error", {}).get("code", "?")
                        for x in rs
                        if isinstance(x["response"]["body"], dict)
                    }
                )
                op["responses"][str(status)] = {
                    "description": f"Error ({', '.join(codes)}). Seen in: {desc}",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}},
                }
            elif status == 204 or (
                isinstance(rs[0]["response"]["body"], dict)
                and rs[0]["response"]["body"].get("__binary__")
                and rs[0]["response"]["body"]["bytes"] == 0
            ):
                op["responses"][str(status)] = {"description": f"No content. Seen in: {desc}"}
            elif isinstance(rs[0]["response"]["body"], dict) and rs[0]["response"]["body"].get("__binary__"):
                op["responses"][str(status)] = {
                    "description": f"Binary. Seen in: {desc}",
                    "content": {ctype: {"schema": {"type": "string", "format": "binary"}}},
                }
            else:
                op["responses"][str(status)] = {
                    "description": f"Seen in: {desc}",
                    "content": {ctype: {"schema": infer([x["response"]["body"] for x in rs])}},
                }
        if r["httpCode"]:
            op["x-vda-http-code"] = r["httpCode"]
        if not op["responses"]:
            op["responses"]["default"] = {"description": "NOT YET OBSERVED — add a scenario or document from source"}
        op["x-vda-evidence"] = sorted({rec["_file"] for rec in recs})[:20]
        paths.setdefault(to_openapi_path(sp), {})[r["method"].lower()] = op
        report_rows.append((r["method"], sp, sorted(by_status), len(recs)))

    # Team decision 2026-12-07: patients sign in with an mPIN (no OTP). The field stays `pin` until the format is confirmed.
    for name in ("MobileSignupDto", "MobileLoginDto"):
        if name in components:
            components[name]["properties"]["pin"]["description"] = (
                "Patient mPIN (team decision 2026-12-07, no OTP). Today exactly 4 digits. OPEN: confirm length and "
                "whether it is bound to the device before the contract is frozen."
            )

    # Second pass: fill unobserved success responses from OVERRIDES.
    for (method, sp), ov in OVERRIDES.items():
        op = paths.get(to_openapi_path(sp), {}).get(method.lower())
        if op is None:
            raise SystemExit(f"override for unknown operation {method} {sp}")
        if any(k.startswith("2") for k in op["responses"]):
            continue
        entry: dict[str, Any] = {"description": f"From source, not yet observed: {ov['note']}"}
        if "schema" in ov:
            entry["content"] = {"application/json": {"schema": ov["schema"]}}
        elif "binary" in ov:
            entry["content"] = {ov["binary"]: {"schema": {"type": "string", "format": "binary"}}}
        else:
            m2, p2, st2 = ov["same_as"]
            src_resp = paths[to_openapi_path(p2)][m2.lower()]["responses"][st2]
            entry["content"] = json.loads(json.dumps(src_resp["content"]))
        op["responses"][ov["status"]] = entry
        op["responses"].pop("default", None)
        op["x-vda-review-needed"] = True

    doc = {
        "openapi": "3.1.0",
        "info": {
            "title": "VDA Health API",
            "version": "1.0.0",
            "description": (
                "Frozen API contract v1.0.0 (7 Dec 2026) for the FastAPI migration, describing the NestJS backend "
                "(reference commit bd54f35). Built from the NestJS export, the route inventory, the request "
                "validation rules in the code, and recorded real responses.\n\n"
                "**How to read it:** paths are exactly as served. Request rules marked *from DTO* are validated by "
                "the server; others are not validated today. Operations marked `x-vda-review-needed` have a success "
                "response described from code, not yet observed. `x-vda-source` points to the old code.\n\n"
                "**Open item:** patient sign-in uses an mPIN (no OTP). The `pin` field is 4 digits today; its final "
                "format is to be confirmed before freeze."
            ),
        },
        "servers": [{"url": "/"}],
        "tags": [{"name": a} for a in AREA_ORDER],
        "paths": dict(sorted(paths.items())),
        "components": {
            "schemas": {"ErrorEnvelope": ERROR_SCHEMA, **components},
            "securitySchemes": {
                "bearer": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "Patient JWT, or staff dev token (<DEV_AUTH_TOKEN>[:admin|:medical-officer])",
                }
            },
        },
    }
    import sys as _sys

    _sys.path.insert(0, str(ROOT / "tools"))
    import contract_corrections

    for line in contract_corrections.apply(doc):
        print("  review:", line)
    (ROOT / "contract/openapi.v1.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")

    lines = [
        "# Contract coverage",
        "",
        "Generated by `tools/build_contract.py`. Statuses observed in golden recordings per operation.",
        "",
        "| Method | Path | Statuses seen | Samples |",
        "|---|---|---|---|",
    ]
    for m, p, st, n in report_rows:
        lines.append(f"| {m} | `{p}` | {', '.join(map(str, st)) or '**none**'} | {n} |")
    if unmatched:
        lines += ["", "## Recorded requests that match no route", ""] + [f"- {u}" for u in unmatched]
    (ROOT / "contract/COVERAGE.md").write_text("\n".join(lines) + "\n")
    no_success = [f"{m} {p}" for m, p, st, _ in report_rows if not any(200 <= s < 300 for s in st)]
    print(
        f"operations={len(report_rows)} with_evidence={sum(1 for *_, n in report_rows if n)} "
        f"no_success_sample={len(no_success)} unmatched_recordings={len(unmatched)}"
    )
    for x in no_success:
        print("  no 2xx:", x)


if __name__ == "__main__":
    main()
