"""Patient medical reports: upload, local OCR / text-layer facts, explanations, replacement and deletion.
Ported from src/reports/medical-report.service.ts.
"""

from __future__ import annotations

import functools
import hashlib
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.core.db import sessionmaker
from app.core.errors import bad_request, forbidden, not_found, service_unavailable
from app.core.jsjson import js_iso
from app.core.jstext import collapse_ws, js_trim
from app.core.security.identity import HostIdentity
from app.core.upload import UploadedFile
from app.integrations.ai import GenerateOptions, ai_provider
from app.modules.audit.service import log_event
from app.modules.consent.service import validate_consent
from app.modules.prescriptions.models import MedicalReport
from app.modules.reports import ocr
from app.modules.sessions.models import Session

A, I = re.A, re.I  # noqa: E741 - short flag aliases, as in the JS source
L = "[^\\W\\d_]"  # \p{L}


def _key(name: str) -> str:
    """name.toLowerCase().replace(/[^\\p{L}\\d]/gu, '')"""
    return "".join(ch for ch in name.lower() if ch.isalpha() or ch in "0123456789")


def _key_ln(name: str) -> str:
    """name.toLowerCase().replace(/[^\\p{L}\\p{N}]/gu, '')"""
    return "".join(ch for ch in name.lower() if ch.isalpha() or ch.isnumeric())


def _source(line: dict[str, Any]) -> dict[str, Any]:
    out = {"page": line["page"], "confidence": line["confidence"], "bbox": line["bbox"]}
    if line.get("rotationDegrees") is not None:
        out["rotationDegrees"] = line["rotationDegrees"]
    return out


async def _scope(db: AsyncSession, session_id: str, identity: HostIdentity) -> tuple[str, uuid.UUID]:
    if identity.auth_type != "MOBILE" or not identity.mobile_user_id:
        raise forbidden("MOBILE_PATIENT_REQUIRED")
    subject = f"mobile-user:{identity.mobile_user_id}"
    session = (
        await db.execute(
            select(Session).where(
                Session.id == uuid.UUID(session_id), Session.tenant_id == uuid.UUID(identity.tenant_id)
            )
        )
    ).scalar_one_or_none()
    if session is None or session.external_id != identity.external_id or session.subject_abha_ref != subject:
        raise not_found("SESSION_NOT_FOUND")
    now = datetime.now(UTC)
    if session.status != "ACTIVE" or now >= session.idle_expires_at or now >= session.absolute_expires_at:
        raise forbidden("SESSION_EXPIRED")
    await validate_consent(
        db, str(session.consent_artifact_id), identity.tenant_id, identity.external_id, ["record_read"]
    )
    return subject, session.consent_artifact_id


def validate_file(file: UploadedFile | None) -> str:
    if file is None or not file.buffer or len(file.buffer) > 10 * 1024 * 1024:
        raise bad_request("INVALID_REPORT_SIZE")
    mime, data = file.mimetype, file.buffer
    valid = (
        data[:5] == b"%PDF-"
        if mime == "application/pdf"
        else data[:3] == b"\xff\xd8\xff"
        if mime == "image/jpeg"
        else data[:8] == bytes([137, 80, 78, 71, 13, 10, 26, 10])
        if mime == "image/png"
        else False
    )
    if not valid:
        raise bad_request("UNSUPPORTED_REPORT_FILE")
    return mime


def safe_filename(name: str, mime: str) -> str:
    ext = ".pdf" if mime == "application/pdf" else ".png" if mime == "image/png" else ".jpg"
    stem = re.sub(r"\.[^.]+$", "", name or "report")
    # JS replaces UTF-16 code units: a character outside the BMP becomes two underscores.
    stem = "".join(ch if re.match(r"[a-zA-Z0-9_-]", ch) else "_" * (2 if ord(ch) > 0xFFFF else 1) for ch in stem)
    return f"{stem[:130] or 'report'}{ext}"


# ---- facts ----------------------------------------------------------------------------------------------------


def facts_from_ocr(raw: Any, ocr_text: str, lines: list[dict[str, Any]] | None) -> dict[str, Any]:
    source_text = ocr_text[:50_000]

    def exact(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        trimmed = js_trim(value)[:180]
        return trimmed if trimmed and trimmed in source_text else None

    src = raw if isinstance(raw, dict) else {}
    tests: list[dict[str, Any]] = []
    raw_tests = src.get("tests")
    for item in (raw_tests if isinstance(raw_tests, list) else [])[:60]:
        if not isinstance(item, dict):
            continue
        evidence = exact(item.get("evidence"))
        if not evidence:
            continue
        source_line = next((ln for ln in lines if ln["text"] == evidence), None) if lines is not None else None
        if lines is not None and source_line is None:
            continue
        raw_name = item.get("name")
        name = js_trim(raw_name)[:100] if isinstance(raw_name, str) and js_trim(raw_name) in evidence else None
        value = js_trim(item["value"])[:60] if isinstance(item.get("value"), str) else None
        if not name or not value:
            continue
        after = evidence[evidence.index(name) + len(name) :]
        if (
            re.match(r"^(?:interpretation|comments?|notes?)\b", evidence, I | A)
            or re.search(r"[<>]", after)
            or not re.match(r"^\s*[:=-]?\s*[0-9]", after)
        ):
            continue
        first = re.search(r"(?:^|[\s:=-])([0-9]+(?:\.[0-9]+)?)(?=\s|$)", after)
        printed_unit = js_trim(item["unit"]) if isinstance(item.get("unit"), str) else ""
        measured = after[: after.index(printed_unit)] if printed_unit and printed_unit in after else after
        readings = re.findall(rf"(?<!{L})(?<![0-9])[0-9]+(?:\.[0-9]+)?(?![0-9])(?!{L})", measured)
        if (
            (first.group(1) if first else None) != value
            or len(readings) != 1
            or re.search(r"\b(?:or|maybe|unclear)\b|[?？]|[0-9]\s*/\s*[0-9]", measured, A)
        ):
            continue

        def optional(f: Any, evidence: str = evidence) -> str | None:
            return js_trim(f)[:100] if isinstance(f, str) and js_trim(f) in evidence else None

        fact: dict[str, Any] = {
            "name": name,
            "value": value,
            "unit": optional(item.get("unit")),
            "referenceRange": optional(item.get("referenceRange")),
            "evidence": evidence,
        }
        if source_line:
            fact["source"] = _source(source_line)
        tests.append(fact)
    return {"reportName": exact(src.get("reportName")), "reportDate": exact(src.get("reportDate")), "tests": tests}


UNITS = (
    r"(?:mg\s*/\s*dL|g\s*/\s*dL|g\s*/\s*L|mg\s*/\s*L|mmol\s*/\s*L|mEq\s*/\s*L|IU\s*/\s*L|U\s*/\s*L|uIU\s*/\s*mL"
    r"|mIU\s*/\s*L|ng\s*/\s*mL|pg\s*/\s*mL|ng\s*/\s*dL|pg\s*/\s*dL|mcg\s*/\s*dL|µg\s*/\s*dL|million\s*/\s*(?:uL|µL)"
    r"|cells\s*/\s*(?:uL|µL|hpf)|/\s*(?:uL|µL|hpf)|x?10\^?[0-9]\s*/\s*(?:uL|µL)|fL|pg|%|mm\s*/\s*hr)"
)
NUMERIC_TAIL = re.compile(
    rf"^\s*+({UNITS})?\s*+((?:very\s+)?high|low|normal|H|L)?\s*+([0-9]+(?:\.[0-9]+)?\s*[-–]\s*[0-9]+(?:\.[0-9]+)?)?\s*+({UNITS})?\s*+$",
    I,
)
BLOCKED_LABEL = re.compile(
    r"^(?:age|sex|gender|pid|patient|sample|collected|reported|date|time|reference|ref\.?\s*by|method|page|interpretation"
    r"|comments?|notes?|probable\s+causes?|hexokinase|enzymatic|photometric)\b",
    I | A,
)
_CANDIDATE = re.compile(rf"^({L}(?:[^\W_]|[ ,()./+\-]){{1,78}}?)(?>\s*[:\t ]+\s*)(-?[0-9]+(?:\.[0-9]+)?)(.*)$")
_QUAL = r"(non[- ]reactive|positive|negative|reactive|trace|present|absent)"
_QUALITATIVE = re.compile(
    rf"^({L}(?:[^\W_]|[ ,()./+\-]){{1,78}}?)(?>\s*[:\t ]+\s*){_QUAL}(?:\s+(?:reference\s*[:=]?\s*)?{_QUAL})?\s*$", I
)
_NAME_PATTERN = (
    r"(?:glucose,?\s*fasting|fasting\s+(?:blood\s+)?(?:glucose|sugar)|random\s+(?:blood\s+)?(?:glucose|sugar)|rbs"
    r"|blood\s+glucose|blood\s+sugar|glucose|hba1c|hb\s*a1c)"
)
_GLUCOSE_TAIL = (
    r"\s*[:\-]?\s*([0-9]+(?:\.[0-9]+)?)\s*(mg\s*/\s*dL|%)\s*(?:\(?\s*([0-9]+(?:\.[0-9]+)?\s*[-–]\s*[0-9]+(?:\.[0-9]+)?"
    r"\s*(?:mg\s*/\s*dL|%)?)\s*\)?)?$"
)
_GLUCOSE_ROW = re.compile(rf"^({_NAME_PATTERN}){_GLUCOSE_TAIL}", I)
_GLUCOSE_ROW_PREFIXED = re.compile(rf"^(?:[^/]+/\s*)({_NAME_PATTERN}){_GLUCOSE_TAIL}", I)
_STANDALONE_LABEL = re.compile(rf"^({L}(?:[^\W_]|[ ,()./+\-]){{1,78}})$")
_REPORT_NAMES = re.compile(
    r"^(?:complete blood count|cbc|kidney function test|renal function test|liver function test|lipid profile"
    r"|thyroid profile|urine routine|blood sugar|fasting blood sugar|random blood sugar|hba1c report)$",
    I,
)


def facts_from_text_layer(source_text: str, lines: list[dict[str, Any]] | None) -> dict[str, Any]:
    tests: list[dict[str, Any]] = []
    source_lines = [js_trim(ln) for ln in re.split(r"\r?\n", source_text)[:250]]
    interp_re = re.compile(r"^(?:interpretation|comments?|notes?)\b", I | A)
    interpretation = next((i for i, ln in enumerate(source_lines) if interp_re.match(ln)), -1)
    interp_box = next((ln for ln in lines or [] if interp_re.match(ln["text"])), None)
    aligned: list[dict[str, Any]] = []
    if lines:

        def cmp(a: dict[str, Any], b: dict[str, Any]) -> int:
            return _sign(
                (a["page"] - b["page"])
                or ((a["bbox"]["y0"] + a["bbox"]["y1"]) - (b["bbox"]["y0"] + b["bbox"]["y1"]))
                or (a["bbox"]["x0"] - b["bbox"]["x0"])
            )

        ordered_lines = sorted(lines, key=functools.cmp_to_key(cmp))
        groups: list[list[dict[str, Any]]] = []
        for line in ordered_lines:
            previous = groups[-1] if groups else None
            anchor = previous[0] if previous else None
            centre = (line["bbox"]["y0"] + line["bbox"]["y1"]) / 2
            anchor_centre = (anchor["bbox"]["y0"] + anchor["bbox"]["y1"]) / 2 if anchor else 0
            tolerance = (
                min(anchor["bbox"]["y1"] - anchor["bbox"]["y0"], line["bbox"]["y1"] - line["bbox"]["y0"]) * 0.45
                if anchor
                else 0
            )
            if (
                anchor
                and previous is not None
                and anchor["page"] == line["page"]
                and abs(centre - anchor_centre) <= tolerance
            ):
                previous.append(line)
            else:
                groups.append([line])
        for group in [g for g in groups if len(g) > 1]:
            group.sort(key=lambda ln: ln["bbox"]["x0"])
            first = group[0]
            if interp_box and (
                first["page"] > interp_box["page"]
                or (first["page"] == interp_box["page"] and first["bbox"]["y0"] >= interp_box["bbox"]["y0"])
            ):
                continue
            joined = js_trim(collapse_ws(" ".join(ln["text"] for ln in group)))
            if len(joined) > 160 or not any(not re.search(r"[0-9]", ln["text"]) for ln in group):
                continue
            aligned.append(
                {
                    "text": joined,
                    "page": first["page"],
                    "confidence": min(ln["confidence"] for ln in group),
                    "bbox": {
                        "x0": min(ln["bbox"]["x0"] for ln in group),
                        "y0": min(ln["bbox"]["y0"] for ln in group),
                        "x1": max(ln["bbox"]["x1"] for ln in group),
                        "y1": max(ln["bbox"]["y1"] for ln in group),
                    },
                    "rotationDegrees": first.get("rotationDegrees"),
                }
            )
    result_lines = [
        *(source_lines if interpretation < 0 else source_lines[:interpretation]),
        *(a["text"] for a in aligned),
    ]
    evidence_lines = [*(lines or []), *aligned]

    def source_for(evidence: str) -> dict[str, Any] | None:
        line = next((it for it in evidence_lines if it["text"] == evidence), None)
        return _source(line) if line else None

    def parse_row(evidence: str) -> dict[str, Any] | None:
        if len(evidence) > 160 or BLOCKED_LABEL.match(evidence) or re.search("[<>?।]", evidence):
            return None
        candidate = _CANDIDATE.match(evidence)
        if candidate:
            name = js_trim(re.sub(r"[,.:\s-]+$", "", candidate.group(1)))
            tail = NUMERIC_TAIL.match(candidate.group(3))
            if (
                not name
                or BLOCKED_LABEL.match(name)
                or not tail
                or (not tail.group(1) and not tail.group(3) and not tail.group(4))
            ):
                return None
            unit = re.sub(r"\s+", "", tail.group(1) or tail.group(4) or "") or None
            if (
                tail.group(1)
                and tail.group(4)
                and re.sub(r"\s+", "", tail.group(1)).lower() != re.sub(r"\s+", "", tail.group(4)).lower()
            ):
                return None
            fact: dict[str, Any] = {
                "name": name,
                "value": candidate.group(2),
                "unit": unit,
                "referenceRange": f"{tail.group(3)}{' ' + tail.group(4) if tail.group(4) else ''}"
                if tail.group(3)
                else None,
                "evidence": evidence,
            }
            if tail.group(2):
                fact["flag"] = tail.group(2)
            src = source_for(evidence)
            if src:
                fact["source"] = src
            return fact
        q = _QUALITATIVE.match(evidence)
        if (
            not q
            or BLOCKED_LABEL.match(q.group(1))
            or (not q.group(3) and not re.search(r"\b(?:urine|protein|ketone|nitrite|glucose)\b", q.group(1), I | A))
        ):
            return None
        fact = {
            "name": js_trim(q.group(1)),
            "value": q.group(2),
            "unit": None,
            "referenceRange": q.group(3) or None,
            "evidence": evidence,
        }
        src = source_for(evidence)
        if src:
            fact["source"] = src
        return fact

    for line in result_lines:
        row = parse_row(line)
        if row:
            tests.append(row)
    for line in result_lines:
        m = _GLUCOSE_ROW.match(line) or _GLUCOSE_ROW_PREFIXED.match(line)
        if m:
            fact = {
                "name": m.group(1),
                "value": m.group(2),
                "unit": m.group(3),
                "referenceRange": m.group(4) or None,
                "evidence": line,
            }
            src_line = next((s for s in lines or [] if s["text"] == line), None)
            if src_line:
                fact["source"] = _source(src_line)
            tests.append(fact)
    value_line_re = re.compile(
        rf"^([0-9]+(?:\.[0-9]+)?)\s+({UNITS})\s+([0-9]+(?:\.[0-9]+)?\s*[-–]\s*[0-9]+(?:\.[0-9]+)?(?:\s*{UNITS})?)$", I
    )
    for index in range(len(result_lines) - 1):
        lm = _STANDALONE_LABEL.match(result_lines[index])
        name = js_trim(lm.group(1)) if lm else None
        if name and BLOCKED_LABEL.match(name):
            continue
        if not name:
            continue
        nxt = result_lines[index + 1]
        value_line = (
            (result_lines[index + 2] if index + 2 < len(result_lines) else None)
            if re.match(r"^(?:hexokinase|enzymatic|photometric)$", nxt, I)
            else nxt
        )
        r = value_line_re.match(value_line) if value_line is not None else None
        if not r:
            continue
        tests.append(
            {
                "name": name,
                "value": r.group(1),
                "unit": r.group(2),
                "referenceRange": r.group(3),
                "evidence": f"{name}\n{value_line}",
            }
        )
    date_line = next(
        (
            ln
            for ln in result_lines
            if re.match(
                r"^(?:report\s+)?date\s*[:\t ]+(?:[0-9]{1,2}/[A-Za-z]{3}/[0-9]{4}|[0-9]{4}-[0-9]{2}-[0-9]{2})$", ln, I
            )
        ),
        None,
    )
    dm = re.search(r"[0-9]{1,2}/[A-Za-z]{3}/[0-9]{4}|[0-9]{4}-[0-9]{2}-[0-9]{2}", date_line) if date_line else None
    report_date = dm.group(0) if dm else None
    report_name = next((ln for ln in result_lines if _REPORT_NAMES.match(ln)), None)
    unique = [
        t
        for i, t in enumerate(tests)
        if next(j for j, o in enumerate(tests) if o["name"].lower() == t["name"].lower() and o["value"] == t["value"])
        == i
    ]

    def index_of(evidence: str) -> int:
        return result_lines.index(evidence) if evidence in result_lines else -1

    def order(a: dict[str, Any], b: dict[str, Any]) -> int:
        if a.get("source") and b.get("source"):
            return _sign(a["source"]["page"] - b["source"]["page"]) or (
                a["source"]["bbox"]["y0"] - b["source"]["bbox"]["y0"]
            )
        return _sign(index_of(a["evidence"]) - index_of(b["evidence"]))

    unique.sort(key=functools.cmp_to_key(order))
    return {"reportName": report_name, "reportDate": report_date, "tests": unique}


def conflicting_names(lines: list[dict[str, Any]]) -> set[str]:
    values: dict[str, set[str]] = {}
    for line in lines:
        m = re.match(r"^(.{3,60}?)\s+([0-9]+(?:\.[0-9]+)?)(?=\s|$)", line["text"])
        if not m:
            continue
        values.setdefault(_key(m.group(1)), set()).add(m.group(2))
    return {name for name, readings in values.items() if len(readings) > 1}


REPORT_OCR_PROMPT = (
    "Extract report facts only from these source lines. Copy each test name, value, unit, reference range and "
    "complete evidence line exactly. Missing, conflicting or unclear items must be omitted. Do not diagnose or "
    "interpret.\n"
)
REPORT_OCR_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "rawText": {"type": "STRING"},
        "reportName": {"type": "STRING", "nullable": True},
        "reportDate": {"type": "STRING", "nullable": True},
        "tests": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "name": {"type": "STRING"},
                    "value": {"type": "STRING"},
                    "unit": {"type": "STRING", "nullable": True},
                    "referenceRange": {"type": "STRING", "nullable": True},
                    "evidence": {"type": "STRING"},
                },
            },
        },
    },
    "required": ["rawText", "tests"],
}

_EMPTY: dict[str, Any] = {"reportName": None, "reportDate": None, "tests": []}


async def extract(file: UploadedFile, mime_type: str) -> dict[str, Any]:
    body = ""
    if mime_type == "application/pdf":
        try:
            layer = ocr.read_pdf_text_layer(file.buffer)
            kept = [
                ln for ln in re.split(r"\r?\n", layer) if not re.match(r"^\s*--\s*[0-9]+\s+of\s+[0-9]+\s*--\s*$", ln)
            ]
            body = js_trim("\n".join(kept))[:50_000]
        except Exception:  # scanned PDFs may have no text layer
            body = ""
    ocr_lines: list[dict[str, Any]] | None = None
    uncertain = False
    source = "PDF_TEXT_LAYER" if js_trim(body) else "INDEPENDENT_OCR_V1"
    if not js_trim(body):
        try:
            result = await ocr.read(file.buffer, mime_type)
        except Exception as error:
            if isinstance(error, ocr.OcrError) and str(error) == "REPORT_OCR_BUSY":
                raise service_unavailable("REPORT_OCR_BUSY") from None
            return {"text": "", "facts": dict(_EMPTY, tests=[]), "source": None, "failed": True}
        ocr_lines = result["lines"]
        uncertain = result["hasUncertainRows"]
        body = "\n".join(ln["text"] for ln in ocr_lines)[:50_000]
    if not js_trim(body):
        return {"text": "", "facts": dict(_EMPTY, tests=[]), "source": None, "failed": False}
    conflicts = conflicting_names(ocr_lines) if ocr_lines else set()
    partial_facts = [
        {**ln["measurement"], "evidence": ln["text"], "source": _source(ln)}
        for ln in ocr_lines or []
        if ln.get("measurement")
    ]

    def verified(facts: dict[str, Any]) -> dict[str, Any]:
        readings: dict[str, set[str]] = {}
        for t in facts["tests"]:
            readings.setdefault(_key(t["name"]), set()).add(t["value"])
        kept = [
            t
            for t in facts["tests"]
            if _key(t["name"]) not in conflicts and len(readings.get(_key(t["name"]), set())) == 1
        ]
        kept = [
            t
            for i, t in enumerate(kept)
            if next(j for j, o in enumerate(kept) if o["name"] == t["name"] and o["value"] == t["value"]) == i
        ]
        out = {**facts, "tests": kept, "partialReading": uncertain}
        if kept:
            out["verification"] = "INDEPENDENT_OCR_V1" if source == "INDEPENDENT_OCR_V1" else "PDF_TEXT_LAYER_V1"
        return out

    def fallback() -> dict[str, Any]:
        parsed = facts_from_text_layer(body, ocr_lines)
        return verified({**parsed, "tests": [*parsed["tests"], *partial_facts]})

    deterministic = fallback()
    if deterministic["tests"]:
        return {"text": body, "facts": deterministic, "source": source, "failed": False}
    try:
        provider = ai_provider()
        if (await provider.health_check()).status != "AVAILABLE":
            return {"text": body, "facts": fallback(), "source": source, "failed": False}
        result_ai = await provider.generate(
            REPORT_OCR_PROMPT + body,
            GenerateOptions(
                response_format="json",
                temperature=0,
                timeout_ms=120_000,
                telemetry_label="PATIENT_REPORT_OCR",
                inline_data=[(mime_type, file.buffer)] if source == "PDF_TEXT_LAYER" else [],
                json_schema=REPORT_OCR_SCHEMA,
            ),
        )
        model_facts = verified(facts_from_ocr(result_ai.json or {}, body, ocr_lines))
        return {
            "text": body,
            "facts": model_facts if model_facts["tests"] else fallback(),
            "source": source,
            "failed": False,
        }
    except Exception:
        return {"text": body, "facts": fallback(), "source": source, "failed": False}


# ---- explanations ---------------------------------------------------------------------------------------------


def _sign(x: float) -> int:
    return (x > 0) - (x < 0)


def _num(s: str) -> float:
    return float(s)


def range_position(test: dict[str, Any]) -> str | None:
    if not re.match(r"^-?[0-9]+(?:\.[0-9]+)?$", test["value"]):
        return None
    rr = test.get("referenceRange")
    m = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*[-–]\s*([0-9]+(?:\.[0-9]+)?)(?:\s+(.+))?\s*$", rr) if rr else None
    if not m or _num(m.group(1)) >= _num(m.group(2)):
        return None
    unit = test.get("unit")
    if m.group(3) and (not unit or re.sub(r"\s", "", m.group(3)).lower() != re.sub(r"\s", "", unit).lower()):
        return None
    value = _num(test["value"])
    return "below" if value < _num(m.group(1)) else "above" if value > _num(m.group(2)) else "within"


def report_type(facts: dict[str, Any]) -> str:
    names = " ".join(t["name"].lower() for t in facts["tests"])

    def has(p: str) -> bool:
        return re.search(p, names, A) is not None

    if has(r"\b(?:hba1c|glycated hemoglobin)\b") and has(r"\b(?:glucose|sugar|rbs)\b"):
        return "GLUCOSE_HBA1C"
    if has(r"\b(?:hba1c|glycated hemoglobin)\b"):
        return "HBA1C"
    if has(r"\b(?:glucose|sugar|rbs)\b") and not has(r"\burine\b"):
        return "BLOOD_GLUCOSE"
    markers = sum(1 for p in (r"hemoglobin", r"platelet", r"\bwbc\b", r"\brbc\b") if has(p))
    if re.search(r"\b(?:cbc|complete blood count)\b", facts.get("reportName") or "", I | A) or markers >= 2:
        return "CBC"
    if has(r"\b(?:tsh|t3|t4|thyroid)\b"):
        return "THYROID"
    if has(r"\b(?:creatinine|urea|egfr)\b"):
        return "KIDNEY"
    if has(r"\b(?:alt|ast|bilirubin|albumin)\b"):
        return "LIVER"
    if has(r"\b(?:cholesterol|hdl|ldl|triglycerides)\b"):
        return "LIPID"
    if has(r"\b(?:urine|protein|ketone|nitrite)\b"):
        return "URINE"
    return "OTHER_LAB"


_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def report_date_value(value: str | None) -> float | None:
    if not value:
        return None
    indian = re.match(r"^([0-9]{1,2})/([A-Za-z]{3})/([0-9]{4})$", value)
    month = _MONTHS.index(indian.group(2).lower()) if indian and indian.group(2).lower() in _MONTHS else -1
    iso = re.match(r"^([0-9]{4})-([0-9]{2})-([0-9]{2})$", value)
    if not iso and (not indian or month < 0):
        return None
    year = int(iso.group(1) if iso else indian.group(3))  # type: ignore[union-attr]
    month_number = int(iso.group(2)) - 1 if iso else month
    day = int(iso.group(3) if iso else indian.group(1))  # type: ignore[union-attr]
    try:
        return datetime(year, month_number + 1, day, tzinfo=UTC).timestamp() * 1000
    except ValueError:
        return None


_MEANINGS: list[tuple[str, str, str]] = [
    (r"\burine\b", "यह पेशाब के नमूने की जाँच है।", "This tests a urine sample."),
    (
        r"\b(?:hba1c|glycated hemoglobin)\b",
        "यह पिछले लगभग 3 महीनों की औसत शुगर का संकेत देती है।",
        "This reflects average blood sugar over about three months.",
    ),
    (r"fasting", "यह खाली पेट खून में शुगर की मात्रा बताती है।", "This measures blood sugar after fasting."),
    (
        r"\b(?:random|rbs)\b",
        "यह किसी भी समय खून में शुगर की मात्रा बताती है।",
        "This measures blood sugar at any time of day.",
    ),
    (r"\b(?:glucose|sugar)\b", "यह खून में शुगर की मात्रा बताती है।", "This measures blood sugar."),
    (
        r"hemoglobin",
        "यह खून के उस हिस्से को मापती है जो शरीर में ऑक्सीजन पहुँचाता है।",
        "This measures the blood protein that carries oxygen.",
    ),
    (
        r"\b(?:wbc|white blood cell)",
        "यह बीमारी से लड़ने वाली सफेद रक्त कोशिकाएँ गिनती है।",
        "This counts white blood cells that help fight illness.",
    ),
    (r"platelet", "यह खून जमने में मदद करने वाली कोशिकाएँ गिनती है।", "This counts platelets that help blood clot."),
    (r"\b(?:creatinine|urea|egfr)\b", "यह किडनी के काम से जुड़ी जाँच है।", "This test relates to kidney function."),
    (r"\b(?:alt|ast|bilirubin|albumin)\b", "यह लिवर से जुड़ी जाँच है।", "This test relates to the liver."),
    (r"\b(?:tsh|t3|t4|thyroid)\b", "यह थायरॉयड ग्रंथि से जुड़ी जाँच है।", "This test relates to the thyroid gland."),
    (
        r"\b(?:cholesterol|hdl|ldl|triglycerides)\b",
        "यह खून में चर्बी से जुड़ी जाँच है।",
        "This measures a type of fat in the blood.",
    ),
]


HI_RELATIVE = {"above": "इससे ज्यादा है", "below": "इससे कम है", "within": "इस सीमा के भीतर है"}


def test_meaning(name: str, hindi: bool) -> str:
    key = name.lower()
    for pattern, hi, en in _MEANINGS:
        if re.search(pattern, key, A):
            return hi if hindi else en
    return ""


def explain(facts: dict[str, Any], language: str) -> str:
    hindi = language == "hi"
    tests = facts["tests"]
    if not tests:
        return (
            "रिपोर्ट साफ़ पढ़ी नहीं जा सकी। कृपया साफ़ फोटो लें या डॉक्टर से बात करें।"
            if hindi
            else "The report could not be read clearly. Please upload a clearer copy or speak to a clinician."
        )
    out_of_range = [t for t in tests if range_position(t) in ("above", "below")]
    compared = [t for t in tests if range_position(t)]

    def rank(t: dict[str, Any]) -> int:
        pos = range_position(t)
        return 0 if pos in ("above", "below") else 1 if pos == "within" else 2

    ranked = sorted(tests, key=rank)
    paragraphs: list[str] = []
    if len(tests) > 1:
        if hindi:
            tail = (
                f"{len(out_of_range)} लैब की छपी सीमा से बाहर हैं।"
                if out_of_range
                else "तुलना किए गए नतीजे छपी सीमा के भीतर हैं।"
                if compared
                else "सीमाएँ साफ़ नहीं पढ़ी गईं, इसलिए तुलना नहीं हुई।"
            )
            paragraphs.append(f"रिपोर्ट में {len(tests)} नतीजे पढ़े गए। {tail}")
        else:
            tail = (
                f"{len(out_of_range)} are outside the printed lab range."
                if out_of_range
                else "Compared results are within their printed ranges."
                if compared
                else "Ranges were not read clearly enough for comparison."
            )
            paragraphs.append(f"{len(tests)} results were read. {tail}")
    for t in ranked[:6]:
        relative = range_position(t)
        unit = t.get("unit")
        reading = f"{t['value']}{'%' if unit == '%' else f' {unit}' if unit else ''}"
        rr = t.get("referenceRange")
        printed = (
            f"{re.sub(r'\s*[-–]\s*', '–', rr)}{f' {unit}' if unit and not re.search('[A-Za-z%µ]', rr) else ''}"
            if rr
            else ""
        )
        meaning = test_meaning(t["name"], hindi)
        qualitative = re.match(r"^(?:positive|negative|reactive|non[- ]reactive|trace|present|absent)$", t["value"], I)
        if hindi:
            comparison = (
                f" इस लैब की छपी सीमा {printed} है। आपका नतीजा {HI_RELATIVE[relative]}।"
                if relative
                else f" छपी संदर्भ श्रेणी {rr} है; इसे उसी के साथ देखें।"
                if qualitative and rr
                else " लैब की सीमा भरोसे से नहीं पढ़ी गई। इसलिए इसे सामान्य, ज्यादा या कम नहीं कह सकते।"
            )
            paragraphs.append(f"{t['name']}: {meaning + ' ' if meaning else ''}रिपोर्ट में {reading} लिखा है।{comparison}")
        else:
            comparison = (
                f" This lab's printed range is {printed}. Your result is {relative} that range."
                if relative
                else f" The printed reference is {rr}; compare the words on the original report."
                if qualitative and rr
                else " The lab range was not read reliably, so this result cannot be called normal, high, or low."
            )
            paragraphs.append(
                f"{t['name']}: {meaning + ' ' if meaning else ''}The reported result is {reading}.{comparison}"
            )
    if len(tests) > 6:
        paragraphs.append(
            f"और {len(tests) - 6} नतीजे भी पढ़े गए हैं। उनके लिए अलग से पूछें।"
            if hindi
            else f"{len(tests) - 6} more results were read. Ask about a specific one for details."
        )
    if hindi:
        lead = (
            "सीमा से बाहर नतीजों पर डॉक्टर से बात करें। "
            if out_of_range
            else "एक रिपोर्ट से बीमारी की पुष्टि या खारिज नहीं होती। "
        )
        paragraphs.append(f"{lead}दवा या खुराक डॉक्टर की सलाह के बिना न बदलें। असली रिपोर्ट से मिलाएँ।")
    else:
        lead = (
            "Discuss out-of-range results with a clinician. "
            if out_of_range
            else "One report cannot confirm or rule out a condition. "
        )
        paragraphs.append(
            f"{lead}Do not change medicines or doses without medical advice. Compare with the original report."
        )
    return "\n\n".join(paragraphs)


def explanation_for_facts(facts: dict[str, Any], language: str) -> str:
    return explain(facts, language) + (
        "\n\nकुछ नतीजे छूट सकते हैं।" if language == "hi" else "\n\nSome results may have been missed."
    )


def category_from_facts(facts: dict[str, Any]) -> str | None:
    names = " ".join(t["name"] for t in facts["tests"])
    hba1c = re.search(r"\b(?:hba1c|hb\s*a1c|glycated\s+hemoglobin|glycosylated\s+haemoglobin)\b", names, I | A)
    glucose = re.search(
        r"\b(?:glucose|rbs|blood\s+sugar|fasting\s+(?:blood\s+)?sugar|post\s*prandial\s+(?:blood\s+)?sugar)\b",
        names,
        I | A,
    )
    if hba1c and glucose:
        return "GLUCOSE_HBA1C"
    if hba1c:
        return "HBA1C"
    if glucose:
        return "BLOOD_GLUCOSE"
    return None


def is_verified_report(row: MedicalReport) -> bool:
    facts = row.extracted_facts or {}
    if row.extraction_status != "EXTRACTED":
        return False
    if row.mime_type == "application/pdf":
        return facts.get("verification") in ("PDF_TEXT_LAYER_V1", "INDEPENDENT_OCR_V1")
    return facts.get("verification") == "INDEPENDENT_OCR_V1"


def view(row: MedicalReport, language: str = "hi") -> dict[str, Any]:
    verified = is_verified_report(row)
    hi = language == "hi"
    if verified:
        explanation = explanation_for_facts(row.extracted_facts, language)
    elif row.extraction_status == "EXTRACTED":
        explanation = (
            "पुरानी रिपोर्ट के नतीजों का स्रोत सत्यापित नहीं है। असली रिपोर्ट देखें।"
            if hi
            else "Earlier extracted results have no verifiable source. View the original report."
        )
    elif row.extraction_status == "EXTRACTION_FAILED":
        explanation = (
            "रिपोर्ट पढ़ने की सेवा अभी काम नहीं कर रही। कृपया थोड़ी देर बाद फिर कोशिश करें।"
            if hi
            else "Report processing failed. Please try again later."
        )
    else:
        explanation = (
            "इस रिपोर्ट से नतीजे भरोसे से नहीं पढ़े जा सकते। असली रिपोर्ट देखें और डॉक्टर से बात करें।"
            if hi
            else "Results cannot be read reliably from this report. View the original and discuss it with a clinician."
        )
    facts = row.extracted_facts or {}
    return {
        "id": str(row.id),
        "filename": row.filename,
        "mimeType": row.mime_type,
        "facts": facts if verified else {"reportName": None, "reportDate": None, "tests": []},
        "reportType": report_type(facts) if verified else None,
        "explanation": explanation,
        "extractionStatus": row.extraction_status,
        "readingCompleteness": ("POSSIBLY_PARTIAL" if facts.get("partialReading") else "UNCONFIRMED")
        if verified
        else "NOT_VERIFIED",
        "createdAt": js_iso(row.created_at),
        "category": row.category if verified else None,
        "isCurrent": row.is_current,
        "replacementOf": str(row.replacement_of) if row.replacement_of else None,
    }


async def _audit(**kwargs: Any) -> None:
    async with sessionmaker()() as audit_db:
        await log_event(audit_db, **kwargs)


async def upload(
    db: AsyncSession,
    session_id: str,
    identity: HostIdentity,
    file: UploadedFile | None,
    language: str,
    correlation_id: str,
) -> dict[str, Any]:
    subject, consent_id = await _scope(db, session_id, identity)
    mime = validate_file(file)
    assert file is not None
    if mime == "application/pdf":
        try:
            ocr.assert_pdf_page_limit(file.buffer)
        except ocr.OcrError as error:
            if str(error) == "REPORT_PDF_PAGE_LIMIT":
                raise bad_request("REPORT_PDF_PAGE_LIMIT") from None
        except Exception:  # noqa: S110 - an unreadable PDF goes down the extraction-failure path
            pass
    extracted = await extract(file, mime)
    facts = extracted["facts"]
    status = (
        "EXTRACTION_FAILED"
        if extracted["failed"]
        else "UNREADABLE"
        if not js_trim(extracted["text"]) or (extracted["source"] == "INDEPENDENT_OCR_V1" and not facts["tests"])
        else "EXTRACTED"
        if facts["tests"]
        else "REVIEW_REQUIRED"
    )
    category = None if facts.get("partialReading") else category_from_facts(facts)
    hi = language == "hi"
    if extracted["failed"]:
        explanation = (
            "रिपोर्ट पढ़ने की सेवा अभी काम नहीं कर रही। कृपया थोड़ी देर बाद फिर कोशिश करें।"
            if hi
            else "Report processing failed. Please try again later."
        )
    elif extracted["source"] and facts["tests"]:
        explanation = explanation_for_facts(facts, language)
    else:
        explanation = (
            "इस फोटो या स्कैन से नतीजे भरोसे से नहीं पढ़े जा सकते। असली रिपोर्ट देखें और डॉक्टर से बात करें।"
            if hi
            else "Results cannot be read reliably from this image or scan. "
            "View the original and discuss it with a clinician."
        )
    tid = uuid.UUID(identity.tenant_id)
    if category:
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"{identity.tenant_id}:{subject}:{category}"}
        )
    current = (
        (
            await db.execute(
                select(MedicalReport.id)
                .where(
                    MedicalReport.tenant_id == tid,
                    MedicalReport.patient_ref == subject,
                    MedicalReport.category == category,
                    MedicalReport.is_current.is_(True),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if category
        else None
    )
    report = MedicalReport(
        tenant_id=tid,
        patient_ref=subject,
        consent_artifact_id=consent_id,
        upload_consent_at=datetime.now(UTC),
        filename=safe_filename(file.originalname, mime),
        mime_type=mime,
        checksum=hashlib.sha256(file.buffer).hexdigest(),
        source_file=file.buffer,
        extracted_text=extracted["text"] or None,
        extracted_facts=facts,
        explanation=explanation,
        extraction_status=status,
        category=category,
        is_current=current is None,
        replacement_of=current,
    )
    db.add(report)
    await db.commit()
    await db.refresh(report, ["id", "created_at"])
    await _audit(
        tenant_id=identity.tenant_id,
        subject_abha_ref=subject,
        acting_principal=identity.external_id,
        correlation_id=correlation_id,
        action="medical_report_uploaded",
        entity_name="medical_report",
        entity_id=str(report.id),
        details={
            "mimeType": mime,
            "extractionStatus": status,
            "category": category,
            "replacementPending": bool(report.replacement_of),
        },
    )
    return view(report, language)


async def _owned(
    db: AsyncSession, session_id: str, rid: str, identity: HostIdentity, *, source: bool = False, lock: bool = False
) -> MedicalReport:
    subject, _ = await _scope(db, session_id, identity)
    q = select(MedicalReport).where(
        MedicalReport.id == uuid.UUID(rid),
        MedicalReport.tenant_id == uuid.UUID(identity.tenant_id),
        MedicalReport.patient_ref == subject,
    )
    if source:
        q = q.options(undefer(MedicalReport.source_file))
    if lock:
        q = q.with_for_update()
    row = (await db.execute(q)).scalar_one_or_none()
    if row is None:
        raise not_found("REPORT_NOT_FOUND", code="REPORT_NOT_FOUND")
    return row


async def list_reports(db: AsyncSession, session_id: str, identity: HostIdentity) -> list[dict[str, Any]]:
    subject, _ = await _scope(db, session_id, identity)
    rows = (
        await db.execute(
            select(MedicalReport)
            .where(MedicalReport.tenant_id == uuid.UUID(identity.tenant_id), MedicalReport.patient_ref == subject)
            .order_by(MedicalReport.created_at.desc())
        )
    ).scalars()
    return [view(r, identity.preferred_language or "hi") for r in rows]


async def detail(db: AsyncSession, session_id: str, rid: str, identity: HostIdentity) -> dict[str, Any]:
    return view(await _owned(db, session_id, rid, identity), identity.preferred_language or "hi")


async def source_file(
    db: AsyncSession, session_id: str, rid: str, identity: HostIdentity, correlation_id: str
) -> tuple[bytes, str, str]:
    row = await _owned(db, session_id, rid, identity, source=True)
    await _audit(
        tenant_id=identity.tenant_id,
        subject_abha_ref=row.patient_ref,
        acting_principal=identity.external_id,
        correlation_id=correlation_id,
        action="medical_report_source_opened",
        entity_name="medical_report",
        entity_id=str(row.id),
    )
    return row.source_file, row.mime_type, row.filename


async def confirm_replacement(
    db: AsyncSession, session_id: str, rid: str, identity: HostIdentity, correlation_id: str
) -> dict[str, Any]:
    subject, _ = await _scope(db, session_id, identity)
    tid = uuid.UUID(identity.tenant_id)
    pending = (
        await db.execute(
            select(MedicalReport).where(
                MedicalReport.id == uuid.UUID(rid), MedicalReport.tenant_id == tid, MedicalReport.patient_ref == subject
            )
        )
    ).scalar_one_or_none()
    if (
        pending is None
        or not pending.category
        or not pending.replacement_of
        or pending.is_current
        or not is_verified_report(pending)
        or (pending.extracted_facts or {}).get("partialReading") is True
    ):
        raise bad_request("REPORT_REPLACEMENT_NOT_PENDING")
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"{identity.tenant_id}:{subject}:{pending.category}"}
    )
    current = (
        await db.execute(
            select(MedicalReport)
            .where(
                MedicalReport.id == pending.replacement_of,
                MedicalReport.tenant_id == tid,
                MedicalReport.patient_ref == subject,
                MedicalReport.category == pending.category,
                MedicalReport.is_current.is_(True),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if current is None:
        raise bad_request("REPORT_REPLACEMENT_STALE")
    current.is_current = False
    await db.flush()  # the old code saves `current` before `pending` (one current report per category)
    pending.is_current = True
    pending.replacement_of = None
    await db.commit()
    await _audit(
        tenant_id=identity.tenant_id,
        subject_abha_ref=subject,
        acting_principal=identity.external_id,
        correlation_id=correlation_id,
        action="medical_report_replaced",
        entity_name="medical_report",
        entity_id=str(pending.id),
        details={"category": pending.category},
    )
    return view(pending, identity.preferred_language or "hi")


async def remove(
    db: AsyncSession, session_id: str, rid: str, identity: HostIdentity, correlation_id: str
) -> dict[str, Any]:
    subject, _ = await _scope(db, session_id, identity)
    row = (
        await db.execute(
            select(MedicalReport.id)
            .where(
                MedicalReport.id == uuid.UUID(rid),
                MedicalReport.tenant_id == uuid.UUID(identity.tenant_id),
                MedicalReport.patient_ref == subject,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        raise not_found("REPORT_NOT_FOUND", code="REPORT_NOT_FOUND")
    await db.execute(
        text(
            'UPDATE conversation_turns SET "inputText" = NULL, "outputText" = NULL, "reportId" = NULL, '
            '"selectedAgent" = NULL, "conversationRetentionGranted" = false, status = \'REDACTED\' '
            'WHERE "reportId" = :id AND "subjectRef" = :subject AND "sessionId" IN '
            '(SELECT id FROM sessions WHERE "tenantId" = :tenant AND "subjectAbhaRef" = :subject)'
        ),
        {"id": uuid.UUID(rid), "subject": subject, "tenant": uuid.UUID(identity.tenant_id)},
    )
    await db.execute(
        text('DELETE FROM medical_reports WHERE id = :id AND "tenantId" = :tenant AND "patientRef" = :subject'),
        {"id": uuid.UUID(rid), "tenant": uuid.UUID(identity.tenant_id), "subject": subject},
    )
    await db.commit()
    await _audit(
        tenant_id=identity.tenant_id,
        subject_abha_ref=subject,
        acting_principal=identity.external_id,
        correlation_id=correlation_id,
        action="medical_report_deleted",
        entity_name="medical_report",
        entity_id=rid,
    )
    return {"deleted": True}


# answerQuestion() is called only by the chat orchestrator; it is ported with group 6.


def _unit(test: dict[str, Any]) -> str | None:
    """test.unit?.toLowerCase() (null and undefined both give undefined)"""
    u = test.get("unit")
    return u.lower() if u is not None else None


def _with_unit(test: dict[str, Any]) -> str:
    return f"{test['value']}{' ' + test['unit'] if test.get('unit') else ''}"


_REPORT_ALIASES: list[tuple[str, str]] = [
    (r"hemoglobin|haemoglobin|हीमोग्लोबिन|हिमोग्लोबिन", r"hemoglobin|haemoglobin"),
    (r"\b(?:tsh|t3|t4|thyroid)\b|थायरॉयड", r"\b(?:tsh|t3|t4|thyroid)\b"),
    (r"\b(?:creatinine|urea|kidney)\b|किडनी", r"\b(?:creatinine|urea|egfr)\b"),
    (r"\b(?:alt|ast|bilirubin|liver)\b|लिवर", r"\b(?:alt|ast|bilirubin|albumin)\b"),
    (r"\b(?:cholesterol|hdl|ldl|triglycerides|lipid)\b|कोलेस्ट्रॉल", r"\b(?:cholesterol|hdl|ldl|triglycerides)\b"),
]


async def answer_question(
    db: AsyncSession, session_id: str, report_id: str, identity: HostIdentity, question: str
) -> dict[str, Any]:
    """MedicalReportService.answerQuestion: deterministic answers from verified report facts only."""
    from app.core.jsregex import js_re, js_test
    from app.core.jstext import js_str

    report = await _owned(db, session_id, report_id, identity)
    facts: dict[str, Any] = (
        report.extracted_facts if is_verified_report(report) else {"reportName": None, "reportDate": None, "tests": []}
    )
    hindi = (
        js_test(r"[ऀ-ॿ]", "u", question)
        or identity.preferred_language == "hi"
        or js_test(
            r"\b(kya|samjha|batao|hai|hain|nahi|mujhe|mera|meri|kaun|kitna|pichli|dikhana|chahiye)\b", "i", question
        )
    )
    unsupported = js_test(
        r"diagnos|disease|treat|medicin|dose|tablet|stop|start|change|danger|मुझे क्या हुआ|इलाज|दवा|खुराक", "i", question
    )
    focused = facts
    direct: str | None = None
    tests: list[dict[str, Any]] = facts.get("tests") or []
    if not unsupported and tests:
        if js_test(
            r"\b(?:compare|difference|previous|earlier|pichli|pichle|farq|antar)\b|पिछल|पहले|फर्क|अंतर", "i", question
        ):
            current_date = report_date_value(facts.get("reportDate"))
            owner = (
                f"mobile-user:{js_str(identity.mobile_user_id) if identity.mobile_user_id is not None else 'undefined'}"
            )
            previous: list[MedicalReport] = []
            if current_date is not None:
                rows = (
                    await db.execute(
                        select(MedicalReport)
                        .where(
                            MedicalReport.tenant_id == uuid.UUID(identity.tenant_id),
                            MedicalReport.patient_ref == owner,
                        )
                        .order_by(MedicalReport.created_at.desc())
                    )
                ).scalars()

                def older_date(row: MedicalReport) -> float:
                    v = report_date_value(row.extracted_facts.get("reportDate"))
                    return float("inf") if v is None else v

                previous = [
                    r for r in rows if r.id != report.id and is_verified_report(r) and older_date(r) < current_date
                ]
                previous.sort(key=lambda r: -(report_date_value(r.extracted_facts.get("reportDate")) or 0))
            strip = js_re(r"[^\p{L}\p{N}]", "gu")

            def key(test: dict[str, Any]) -> str:
                return strip.sub("", test["name"].lower())

            def same(a: dict[str, Any], b: dict[str, Any]) -> bool:
                return key(a) == key(b) and _unit(a) == _unit(b)

            nearest = next(
                (r for r in previous if any(same(t, c) for c in tests for t in r.extracted_facts["tests"])), None
            )
            numeric = r"^-?\d+(?:\.\d+)?$"
            matches = []
            if nearest is not None:
                for current in tests:
                    older = next(
                        (
                            t
                            for t in nearest.extracted_facts["tests"]
                            if same(t, current)
                            and js_test(numeric, "", t["value"])
                            and js_test(numeric, "", current["value"])
                        ),
                        None,
                    )
                    if older:
                        matches.append((current, older, nearest.extracted_facts.get("reportDate")))
            matches = matches[:6]
            if matches:
                lines = [
                    f"{c['name']}: {js_str(d)} को {_with_unit(o)}; {js_str(facts.get('reportDate'))} को {_with_unit(c)}।"
                    if hindi
                    else f"{c['name']}: {_with_unit(o)} on {js_str(d)}; {_with_unit(c)} on {js_str(facts.get('reportDate'))}."
                    for c, o, d in matches
                ]
                direct = "\n".join(lines) + (
                    "\nयह केवल एक ही जाँच की दो रिपोर्टों का अंतर है; मतलब डॉक्टर से पूछें।"
                    if hindi
                    else "\nThis compares the same test in two dated reports; discuss its meaning with a clinician."
                )
            else:
                direct = (
                    "भरोसे से तुलना करने के लिए अलग तारीखों की दो सत्यापित रिपोर्टों में वही जाँच और इकाई चाहिए।"
                    if hindi
                    else "Comparison needs the same test and unit in two verified reports with different printed dates."
                )
        else:
            requested = next((target for pattern, target in _REPORT_ALIASES if js_test(pattern, "i", question)), None)
            if requested:
                found = [t for t in tests if js_test(requested, "i", t["name"])]
            else:
                lowered = question.lower()
                found = [t for t in tests if _utf16_len(t["name"]) >= 3 and t["name"].lower() in lowered]
            if found:
                focused = {**facts, "tests": found}
            elif requested:
                direct = (
                    "इस चुनी हुई रिपोर्ट में यह जाँच सत्यापित नतीजों में नहीं मिली। असली रिपोर्ट देखें।"
                    if hindi
                    else "This test was not found among the verified results in the selected report. Check the original."
                )
            if js_test(r"\b(?:high|above|elevated)\b|ज्यादा|बढ़|ऊपर", "i", question):
                focused = {**focused, "tests": [t for t in focused["tests"] if range_position(t) == "above"]}
                if not focused["tests"]:
                    direct = (
                        "इस रिपोर्ट में कोई सत्यापित नतीजा अपनी छपी सीमा से ऊपर नहीं मिला। जिनकी सीमा साफ़ नहीं पढ़ी गई, उनकी तुलना नहीं हुई।"
                        if hindi
                        else "No verified result was found above its printed range. Results without a clear range were not compared."
                    )
            elif js_test(r"\b(?:doctor|clinician|dikhana)\b|डॉक्टर|दिखाना", "i", question):
                if any(range_position(t) in ("above", "below") for t in tests):
                    direct = (
                        "हाँ, इस रिपोर्ट में कुछ नतीजे लैब की छपी सीमा से बाहर हैं। असली रिपोर्ट लेकर डॉक्टर से बात करें।"
                        if hindi
                        else "Yes. Some results are outside the printed lab range. Take the original report to a clinician."
                    )
                elif any(range_position(t) for t in tests):
                    direct = (
                        "तुलना किए गए नतीजे छपी सीमा के भीतर हैं, लेकिन कुछ सीमाएँ छूट सकती हैं। चिंता या लक्षण हों तो डॉक्टर को रिपोर्ट दिखाएँ।"
                        if hindi
                        else "Compared results are within their printed ranges, but some ranges may be missing. If you have symptoms or concerns, show the report to a clinician."
                    )
                else:
                    direct = (
                        "लैब की छपी सीमाएँ साफ़ नहीं पढ़ी गईं, इसलिए मैं तुलना नहीं कर सकती। असली रिपोर्ट डॉक्टर को दिखाएँ।"
                        if hindi
                        else "The printed ranges were not read clearly, so I cannot compare results. Show the original report to a clinician."
                    )
    if unsupported:
        summary = (
            "मैं इस रिपोर्ट से बीमारी या इलाज तय नहीं कर सकती। कृपया डॉक्टर से बात करें।"
            if hindi
            else "I cannot diagnose or decide treatment from this report. Please speak to a clinician."
        )
    elif report.extraction_status == "EXTRACTED" and not is_verified_report(report):
        summary = (
            "इस पुरानी रिपोर्ट के नतीजों का स्रोत सत्यापित नहीं है। असली रिपोर्ट देखें।"
            if hindi
            else "The extracted results in this earlier report have no verifiable source. View the original."
        )
    elif not tests:
        summary = (
            "यह रिपोर्ट साफ़ पढ़ी नहीं जा सकी। कृपया साफ़ प्रति दें या डॉक्टर से बात करें।"
            if hindi
            else "This report could not be read clearly. Please provide a clearer copy or speak to a clinician."
        )
    else:
        summary = direct or explain(focused, "hi" if hindi else "en")
    if not unsupported and tests and facts.get("partialReading"):
        summary += (
            "\n\nरिपोर्ट का कुछ हिस्सा छूटा हो सकता है। असली रिपोर्ट देखें।"
            if hindi
            else "\n\nSome results may have been missed. Check the original report."
        )
    return {
        "responseType": "text",
        "content": {"summary": summary, "en": summary, "hi": summary, "sections": [], "report_id": str(report.id)},
        "intent": "REPORT_EDUCATION",
        "selectedAgent": "report-reader",
        "safetyStatus": "SAFE",
    }


def _utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2
