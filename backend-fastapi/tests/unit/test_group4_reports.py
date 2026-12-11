"""Phase 2 group 4 unit tests: patient medical reports.

Ported from src/reports/medical-report.service.spec.ts and src/reports/report-ocr.service.spec.ts.

The Jest specs mock the TypeORM repositories, the session/consent services, the OCR service and the AI provider.
Here the pure functions are called directly, and `upload` runs against a FakeDb with `_scope` / `_audit` replaced
and the OCR module / AI provider faked (fakes, not mocks). The DB-only flows (detail, list, source,
confirm-replacement, the consent form field + file signature, the stored-row masking) are in tests/integration/test_api_group4.py.
`answerQuestion` belongs to the chat orchestrator (group 6); those cases are skipped here.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.errors import HttpError
from app.core.security.identity import HostIdentity
from app.core.upload import UploadedFile
from app.integrations.ai import GenerateResult, ProviderHealth
from app.modules.reports import ocr
from app.modules.reports import service as reports
from parity.harness import OLD_BACKEND_DIR

TENANT = "00000000-0000-0000-0000-00000000000a"
SUBJECT = "mobile-user:patient-a"
IDENTITY = HostIdentity(
    partner_id="partner", tenant_id=TENANT, external_id="user-a", auth_type="MOBILE", mobile_user_id="patient-a"
)
FIXTURES = OLD_BACKEND_DIR / "src" / "reports" / "__fixtures__"
GROUP6 = "answerQuestion is ported with the chat orchestrator (group 6)"
TESSERACT = "Tesseract 5.5.1 + Pillow locally vs tesseract.js (Tesseract 5.1) + sharp; see known-quirks Q20"
JPEG = bytes([0xFF, 0xD8, 0xFF, 0x00])


class FakeDb:
    """The repository/transaction manager the Jest spec mocks: nothing current, save returns the row with an id."""

    def __init__(self) -> None:
        self.added: list[Any] = []

    async def execute(self, *_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(scalar_one_or_none=lambda: None)

    def add(self, row: Any) -> None:
        self.added.append(row)

    async def commit(self) -> None:
        return None

    async def refresh(self, row: Any, _attrs: Any = None) -> None:
        row.id = uuid.uuid4()
        row.created_at = datetime.now(UTC)


class FakeAi:
    def __init__(self) -> None:
        self.status = "UNAVAILABLE"
        self.reply: dict[str, Any] | None = None
        self.calls: list[str] = []

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(self.status)

    async def generate(self, prompt: str, options: Any = None) -> GenerateResult:
        self.calls.append(prompt)
        return GenerateResult(text="", provider="fake", model="fake", json=self.reply)


class Harness:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ai = FakeAi()
        self.audits: list[dict[str, Any]] = []
        self.db = FakeDb()
        self.read_result: dict[str, Any] | Exception = {"lines": [], "hasUncertainRows": False}
        self.text_layer: str | Exception = Exception("No text layer")
        self.page_limit: Exception | None = None

        async def scope(*_args: Any) -> tuple[str, uuid.UUID]:
            return SUBJECT, uuid.UUID("00000000-0000-0000-0000-0000000000c0")

        async def audit(**kwargs: Any) -> None:
            self.audits.append(kwargs)

        async def read(_data: bytes, _mime: str) -> dict[str, Any]:
            if isinstance(self.read_result, Exception):
                raise self.read_result
            return self.read_result

        def text_layer(_data: bytes) -> str:
            if isinstance(self.text_layer, Exception):
                raise self.text_layer
            return self.text_layer

        def page_limit(_data: bytes) -> None:
            if self.page_limit:
                raise self.page_limit

        monkeypatch.setattr(reports, "_scope", scope)
        monkeypatch.setattr(reports, "_audit", audit)
        monkeypatch.setattr(reports, "ai_provider", lambda: self.ai)
        monkeypatch.setattr(ocr, "read", read)
        monkeypatch.setattr(ocr, "read_pdf_text_layer", text_layer)
        monkeypatch.setattr(ocr, "assert_pdf_page_limit", page_limit)

    async def upload(self, data: bytes, name: str, mime: str, language: str = "en") -> dict[str, Any]:
        file = UploadedFile(buffer=data, originalname=name, mimetype=mime)
        return await reports.upload(self.db, "session-a", IDENTITY, file, language, "corr")  # type: ignore[arg-type]


@pytest.fixture
def h(monkeypatch: pytest.MonkeyPatch) -> Harness:
    return Harness(monkeypatch)


def text_facts(source: str, lines: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return reports.facts_from_text_layer(source, lines)


def subset(actual: dict[str, Any], expected: dict[str, Any]) -> bool:
    """expect.objectContaining (one level, nested dicts compared by containment too)."""
    for key, value in expected.items():
        if key not in actual:
            return False
        if isinstance(value, dict) and isinstance(actual[key], dict):
            if not subset(actual[key], value):
                return False
        elif actual[key] != value:
            return False
    return True


def assert_tests(actual: list[dict[str, Any]], expected: list[dict[str, Any]]) -> None:
    assert len(actual) == len(expected), actual
    for a, e in zip(actual, expected, strict=True):
        assert subset(a, e), (a, e)


# ==== src/reports/medical-report.service.spec.ts =========================================================


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "Hemoglobin 12.4 g/dL 12.0-15.5 g/dL\nWBC Count 6800 /uL 4000-11000 /uL\n"
            "Platelets 250000 /uL 150000-450000 /uL",
            [
                ["Hemoglobin", "12.4", "12.0-15.5 g/dL"],
                ["WBC Count", "6800", "4000-11000 /uL"],
                ["Platelets", "250000", "150000-450000 /uL"],
            ],
            id="CBC",
        ),
        pytest.param(
            "TSH 2.4 uIU/mL 0.4-4.0 uIU/mL\nT4 8.1 mcg/dL 5-12 mcg/dL",
            [["TSH", "2.4", "0.4-4.0 uIU/mL"], ["T4", "8.1", "5-12 mcg/dL"]],
            id="thyroid",
        ),
        pytest.param(
            "Creatinine 1.1 mg/dL 0.6-1.3 mg/dL\nUrea 28 mg/dL 15-40 mg/dL",
            [["Creatinine", "1.1", "0.6-1.3 mg/dL"], ["Urea", "28", "15-40 mg/dL"]],
            id="kidney",
        ),
        pytest.param(
            "ALT 32 U/L 7-56 U/L\nBilirubin 0.8 mg/dL 0.2-1.2 mg/dL",
            [["ALT", "32", "7-56 U/L"], ["Bilirubin", "0.8", "0.2-1.2 mg/dL"]],
            id="liver",
        ),
        pytest.param(
            "Total Cholesterol 180 mg/dL 125-200 mg/dL\nHDL 50 mg/dL 40-60 mg/dL\nLDL 110 mg/dL 0-130 mg/dL\n"
            "Triglycerides 140 mg/dL 0-150 mg/dL",
            [
                ["Total Cholesterol", "180", "125-200 mg/dL"],
                ["HDL", "50", "40-60 mg/dL"],
                ["LDL", "110", "0-130 mg/dL"],
                ["Triglycerides", "140", "0-150 mg/dL"],
            ],
            id="lipids",
        ),
        pytest.param("Mystery Marker 7.3 U/L 5-9 U/L", [["Mystery Marker", "7.3", "5-9 U/L"]], id="unknown"),
    ],
)
def test_reads_generic_rows_without_assuming_a_glucose_test(source: str, expected: list[list[str]]) -> None:
    facts = text_facts(source)
    assert [[t["name"], t["value"], t["referenceRange"]] for t in facts["tests"]] == expected


def test_reads_a_printed_urine_result_and_reference_category_without_a_numeric_comparison() -> None:
    assert_tests(
        text_facts("Urine Protein Negative Negative")["tests"],
        [{"name": "Urine Protein", "value": "Negative", "referenceRange": "Negative", "unit": None}],
    )


def test_retains_a_lab_printed_high_flag_without_using_it_as_the_measured_value() -> None:
    assert_tests(
        text_facts("GLUCOSE, FASTING 245.00 Very High 70.00-100.00 mg/dL")["tests"],
        [
            {
                "name": "GLUCOSE, FASTING",
                "value": "245.00",
                "unit": "mg/dL",
                "referenceRange": "70.00-100.00 mg/dL",
                "flag": "Very High",
            }
        ],
    )


@pytest.mark.skip(reason=GROUP6)
def test_answers_a_named_cbc_test_without_repeating_other_results_and_identifies_only_verified_high_rows() -> None:
    pass


@pytest.mark.skip(reason=GROUP6)
def test_compares_only_the_same_verified_test_and_unit_across_dated_reports_for_the_same_patient() -> None:
    pass


def test_reconstructs_one_ocr_table_row_from_aligned_column_boxes_with_page_provenance() -> None:
    boxes = [
        {"text": "Hemoglobin", "bbox": {"x0": 10, "y0": 100, "x1": 120, "y1": 120}},
        {"text": "12.4", "bbox": {"x0": 160, "y0": 101, "x1": 195, "y1": 120}},
        {"text": "g/dL", "bbox": {"x0": 210, "y0": 100, "x1": 245, "y1": 120}},
        {"text": "12.0-15.5", "bbox": {"x0": 270, "y0": 102, "x1": 350, "y1": 121}},
    ]
    lines = [{**b, "page": 2, "confidence": 94} for b in boxes]
    facts = text_facts("\n".join(ln["text"] for ln in lines), lines)
    assert_tests(
        facts["tests"],
        [
            {
                "name": "Hemoglobin",
                "value": "12.4",
                "unit": "g/dL",
                "referenceRange": "12.0-15.5",
                "source": {"page": 2, "confidence": 94, "bbox": {"x0": 10, "y0": 100, "x1": 350, "y1": 121}},
            }
        ],
    )


def test_does_not_merge_values_from_separate_ocr_table_rows() -> None:
    lines = [
        {"text": "Hemoglobin", "page": 1, "confidence": 95, "bbox": {"x0": 10, "y0": 100, "x1": 120, "y1": 120}},
        {"text": "12.4 g/dL", "page": 1, "confidence": 95, "bbox": {"x0": 150, "y0": 100, "x1": 230, "y1": 120}},
        {"text": "WBC Count", "page": 1, "confidence": 95, "bbox": {"x0": 10, "y0": 145, "x1": 120, "y1": 165}},
        {"text": "6800 /uL", "page": 1, "confidence": 95, "bbox": {"x0": 150, "y0": 145, "x1": 230, "y1": 165}},
    ]
    facts = text_facts("\n".join(ln["text"] for ln in lines), lines)
    assert [[t["name"], t["value"]] for t in facts["tests"]] == [["Hemoglobin", "12.4"], ["WBC Count", "6800"]]


def test_does_not_reconstruct_a_measured_value_from_aligned_interpretation_text() -> None:
    lines = [
        {"text": "Interpretation", "page": 1, "confidence": 96, "bbox": {"x0": 10, "y0": 200, "x1": 150, "y1": 220}},
        {"text": "Glucose", "page": 1, "confidence": 95, "bbox": {"x0": 10, "y0": 240, "x1": 110, "y1": 260}},
        {"text": "200 mg/dL", "page": 1, "confidence": 95, "bbox": {"x0": 150, "y0": 240, "x1": 290, "y1": 260}},
    ]
    assert text_facts("\n".join(ln["text"] for ln in lines), lines)["tests"] == []


async def test_rejects_an_overlong_pdf_before_extracting_or_storing_it(h: Harness) -> None:
    h.page_limit = ocr.OcrError("REPORT_PDF_PAGE_LIMIT")
    with pytest.raises(HttpError, match="REPORT_PDF_PAGE_LIMIT"):
        await h.upload(b"%PDF- synthetic", "six.pdf", "application/pdf")
    assert h.db.added == []


async def test_returns_a_transient_error_for_a_busy_ocr_worker_without_storing_a_failed_report(h: Harness) -> None:
    h.read_result = ocr.OcrError("REPORT_OCR_BUSY")
    with pytest.raises(HttpError, match="REPORT_OCR_BUSY"):
        await h.upload(JPEG, "a.jpg", "image/jpeg")
    assert h.db.added == []


def test_reads_an_english_test_line_following_a_hindi_label_without_changing_the_printed_value() -> None:
    assert_tests(
        text_facts("रक्त शर्करा / Fasting Blood Glucose 110 mg/dL 70-99 mg/dL")["tests"],
        [{"name": "Fasting Blood Glucose", "value": "110", "unit": "mg/dL", "referenceRange": "70-99 mg/dL"}],
    )


async def test_reads_a_split_rbs_pdf_table_but_never_treats_interpretation_thresholds_as_measured_results(
    h: Harness,
) -> None:
    h.text_layer = "\n".join(
        [
            "Random Blood Sugar, RBS (Glucose), Fluoride Plasma",
            "Date \t03/Apr/2023",
            "Unit \tBio Ref Interval",
            "Random Glucose",
            "Hexokinase",
            "84 \tmg/dL \t74 - 140",
            "Interpretation A random plasma glucose of > 200 mg/dL may need follow-up.",
        ]
    )
    h.ai.status = "AVAILABLE"
    result = await h.upload(b"%PDF- synthetic RBS table", "synthetic.pdf", "application/pdf", "hi")
    assert result["extractionStatus"] == "EXTRACTED"
    assert result["facts"]["reportDate"] == "03/Apr/2023"
    assert_tests(
        result["facts"]["tests"],
        [{"name": "Random Glucose", "value": "84", "unit": "mg/dL", "referenceRange": "74 - 140"}],
    )
    explanation = result["explanation"]
    assert "84 mg/dL" in explanation
    assert "74–140 mg/dL" in explanation
    assert "इस सीमा के भीतर है" in explanation
    assert "एक रिपोर्ट से बीमारी की पुष्टि या खारिज नहीं होती" in explanation
    assert "200" not in explanation
    assert h.ai.calls == []
    # detail() on the stored row (Jest re-reads it through the mocked query builder)
    row = h.db.added[0]
    detail = reports.view(row, "hi")
    assert "84 mg/dL" in detail["explanation"]
    assert "इस सीमा के भीतर है" in detail["explanation"]
    # the answerQuestion() part of this Jest case is ported with group 6


def test_rejects_an_ai_candidate_taken_from_an_interpretation_threshold() -> None:
    evidence = "Interpretation A random plasma glucose of > 200 mg/dL may need follow-up."
    raw = {"tests": [{"name": "glucose", "value": "200", "unit": "mg/dL", "evidence": evidence}]}
    assert reports.facts_from_ocr(raw, evidence, None)["tests"] == []


@pytest.mark.parametrize(
    ("name", "value", "unit", "reference_range", "comparison"),
    [
        pytest.param("GLUCOSE, FASTING", "245.00", "mg/dL", "70.00-100.00", "इससे ज्यादा है", id="GLUCOSE, FASTING"),
        pytest.param("HbA1c", "6.2", "%", "4.0-5.6", "इससे ज्यादा है", id="HbA1c"),
        pytest.param("Random Glucose", "84", "mg/dL", "74-140", "इस सीमा के भीतर है", id="Random Glucose"),
    ],
)
async def test_explains_verified_test_against_its_printed_lab_range(
    h: Harness, name: str, value: str, unit: str, reference_range: str, comparison: str
) -> None:
    h.text_layer = f"{name} {value} {unit} {reference_range}"
    result = await h.upload(b"%PDF- synthetic measurement", "synthetic.pdf", "application/pdf", "hi")
    assert result["extractionStatus"] == "EXTRACTED"
    assert subset(
        result["facts"]["tests"][0], {"name": name, "value": value, "unit": unit, "referenceRange": reference_range}
    ), result["facts"]["tests"][0]
    explanation = result["explanation"]
    assert (f"{value}%" if unit == "%" else f"{value} {unit}") in explanation
    assert comparison in explanation
    assert "इस लैब की छपी सीमा" in explanation
    if comparison == "इससे ज्यादा है":
        assert "डॉक्टर से बात करें" in explanation
    assert "दवा या खुराक डॉक्टर की सलाह के बिना न बदलें" in explanation


async def test_stores_an_unreadable_source_without_inventing_results_when_ocr_fails(h: Harness) -> None:
    result = await h.upload(JPEG, "a.jpg", "image/jpeg")
    assert result["extractionStatus"] == "UNREADABLE"
    assert result["facts"] == {"reportName": None, "reportDate": None, "tests": []}
    assert "sourceFile" not in result
    [row] = h.db.added
    assert row.patient_ref == SUBJECT and row.source_file == JPEG
    [audit] = h.audits
    assert subset(audit["details"], {"mimeType": "image/jpeg", "extractionStatus": "UNREADABLE"})


async def test_does_not_expose_ai_only_image_facts_without_independent_ocr_evidence(h: Harness) -> None:
    h.ai.status = "AVAILABLE"
    result = await h.upload(JPEG, "synthetic-camera.jpg", "image/jpeg", "hi")
    assert result["facts"]["tests"] == []
    assert result["category"] is None
    assert result["extractionStatus"] == "UNREADABLE"
    assert h.ai.calls == []


async def test_does_not_count_pdf_page_markers_as_report_text_for_a_scanned_pdf(h: Harness) -> None:
    h.text_layer = "-- 1 of 1 --"
    h.ai.status = "AVAILABLE"
    result = await h.upload(b"%PDF- synthetic scan", "scan.pdf", "application/pdf")
    assert result["extractionStatus"] == "UNREADABLE"
    assert result["facts"]["tests"] == []
    assert h.ai.calls == []


async def test_distinguishes_a_local_ocr_failure_from_an_unreadable_image(h: Harness) -> None:
    h.read_result = Exception("synthetic OCR worker failure")
    result = await h.upload(JPEG, "report.jpg", "image/jpeg")
    assert result["extractionStatus"] == "EXTRACTION_FAILED"
    assert result["facts"]["tests"] == []
    assert "processing failed" in result["explanation"]


GLUCOSE_LINE = {
    "text": "Glucose 110 mg/dL",
    "page": 1,
    "confidence": 96,
    "bbox": {"x0": 1, "y0": 2, "x1": 100, "y1": 20},
}


async def test_uses_deterministic_ocr_evidence_without_making_a_gemini_call(h: Harness) -> None:
    h.read_result = {"lines": [GLUCOSE_LINE], "hasUncertainRows": False}
    h.ai.status = "AVAILABLE"
    h.ai.reply = {"tests": [{"name": "Glucose", "value": "180", "unit": "mg/dL", "evidence": "Glucose 110 mg/dL"}]}
    result = await h.upload(JPEG, "report.jpg", "image/jpeg")
    assert result["extractionStatus"] == "EXTRACTED"
    assert_tests(
        result["facts"]["tests"],
        [{"name": "Glucose", "value": "110", "unit": "mg/dL", "source": {"page": 1, "confidence": 96}}],
    )
    assert result["facts"]["verification"] == "INDEPENDENT_OCR_V1"
    assert h.ai.calls == []


async def test_flags_a_partial_reading_and_does_not_classify_it_for_replacement(h: Harness) -> None:
    h.read_result = {"lines": [GLUCOSE_LINE], "hasUncertainRows": True}
    result = await h.upload(JPEG, "partial.jpg", "image/jpeg")
    assert_tests(result["facts"]["tests"], [{"name": "Glucose", "value": "110"}])
    assert result["category"] is None
    assert result["readingCompleteness"] == "POSSIBLY_PARTIAL"
    assert "Some results may have been missed" in result["explanation"]


async def test_shows_a_verified_table_value_while_withholding_its_uncertain_reference_range(h: Harness) -> None:
    h.read_result = {
        "lines": [
            {
                "text": "GLUCOSE, FASTING, 245.00",
                "page": 1,
                "confidence": 95,
                "bbox": {"x0": 1, "y0": 2, "x1": 100, "y1": 20},
                "measurement": {"name": "GLUCOSE, FASTING", "value": "245.00", "unit": "mg/dL", "referenceRange": None},
            }
        ],
        "hasUncertainRows": True,
    }
    result = await h.upload(JPEG, "table.jpg", "image/jpeg")
    assert result["extractionStatus"] == "EXTRACTED"
    assert_tests(
        result["facts"]["tests"],
        [
            {
                "name": "GLUCOSE, FASTING",
                "value": "245.00",
                "unit": "mg/dL",
                "referenceRange": None,
                "evidence": "GLUCOSE, FASTING, 245.00",
            }
        ],
    )
    assert result["readingCompleteness"] == "POSSIBLY_PARTIAL"
    assert result["category"] is None
    explanation = result["explanation"]
    assert "245.00 mg/dL" in explanation
    assert "lab range was not read reliably" in explanation
    assert "cannot be called normal, high, or low" in explanation
    assert "70–100" not in explanation
    assert h.ai.calls == []
    hindi = reports.explain(result["facts"], "hi")
    assert "इसे सामान्य, ज्यादा या कम नहीं कह सकते" in hindi
    assert "इससे ज्यादा है" not in hindi


async def test_uses_an_independently_read_hemoglobin_row_and_rejects_a_conflicting_model_value(h: Harness) -> None:
    line = {**GLUCOSE_LINE, "text": "Hemoglobin 13.2 g/dL"}
    h.read_result = {"lines": [line], "hasUncertainRows": False}
    h.ai.status = "AVAILABLE"
    model = {"tests": [{"name": "Hemoglobin", "value": "13.9", "unit": "g/dL", "evidence": "Hemoglobin 13.2 g/dL"}]}
    h.ai.reply = model
    result = await h.upload(JPEG, "report.jpg", "image/jpeg")
    assert h.ai.calls == []
    assert result["extractionStatus"] == "EXTRACTED"
    assert_tests(result["facts"]["tests"], [{"name": "Hemoglobin", "value": "13.2", "unit": "g/dL"}])
    assert reports.facts_from_ocr(model, "Hemoglobin 13.2 g/dL", None)["tests"] == []


def test_keeps_missing_units_and_unsupported_values_absent() -> None:
    raw = {
        "tests": [
            {"name": "Glucose", "value": "110", "unit": "mg/dL", "evidence": "Glucose 110"},
            {"name": "HbA1c", "value": "7.2", "unit": "%", "evidence": "HbA1c 6.2 %"},
        ]
    }
    facts = reports.facts_from_ocr(raw, "Glucose 110\nHbA1c 6.2 %", None)
    assert facts["tests"] == [
        {"name": "Glucose", "value": "110", "unit": None, "referenceRange": None, "evidence": "Glucose 110"}
    ]


def test_does_not_treat_a_substring_or_reference_range_number_as_the_measured_value() -> None:
    raw = {
        "tests": [
            {"name": "Glucose", "value": "110", "evidence": "Glucose 1100 mg/dL"},
            {"name": "Glucose", "value": "70", "evidence": "Glucose 110 mg/dL 70-99 mg/dL"},
            {"name": "Glucose", "value": "110", "unit": "mg/dL", "evidence": "Glucose 110 180 mg/dL"},
        ]
    }
    text = "Glucose 1100 mg/dL\nGlucose 110 mg/dL 70-99 mg/dL\nGlucose 110 180 mg/dL"
    assert reports.facts_from_ocr(raw, text, None)["tests"] == []


def test_distinguishes_blood_glucose_hba1c_combined_and_unclassified_evidence() -> None:
    def facts(names: list[str]) -> dict[str, Any]:
        return {
            "reportName": "Sugar",
            "reportDate": None,
            "tests": [
                {"name": n, "value": "1", "unit": None, "referenceRange": None, "evidence": f"{n} 1"} for n in names
            ],
        }

    assert reports.category_from_facts(facts(["Fasting Blood Glucose"])) == "BLOOD_GLUCOSE"
    assert reports.category_from_facts(facts(["HbA1c"])) == "HBA1C"
    assert reports.category_from_facts(facts(["Glucose", "HbA1c"])) == "GLUCOSE_HBA1C"
    assert reports.category_from_facts(facts(["Hemoglobin"])) is None


def test_reads_only_literal_supported_values_and_ranges_from_a_pdf_text_layer() -> None:
    facts = text_facts("Fasting Blood Glucose 110 mg/dL 70-99 mg/dL\nHbA1c 6.2 % 4.0-5.6 %\nDiagnosis: diabetes")
    assert_tests(
        facts["tests"],
        [
            {"name": "Fasting Blood Glucose", "value": "110", "unit": "mg/dL", "referenceRange": "70-99 mg/dL"},
            {"name": "HbA1c", "value": "6.2", "unit": "%", "referenceRange": "4.0-5.6 %"},
        ],
    )


# ==== src/reports/report-ocr.service.spec.ts =============================================================
# The fixture uploads run the real local OCR (pytesseract) through upload(), with the DB faked as in Jest.


@pytest.fixture
def real_ocr(monkeypatch: pytest.MonkeyPatch) -> Harness:
    """The Jest OCR spec wires a real ReportOcrService; only the repositories and AI (UNAVAILABLE) are fakes."""
    real = (ocr.read, ocr.read_pdf_text_layer, ocr.assert_pdf_page_limit)
    harness = Harness(monkeypatch)
    monkeypatch.setattr(ocr, "read", real[0])
    monkeypatch.setattr(ocr, "read_pdf_text_layer", real[1])
    monkeypatch.setattr(ocr, "assert_pdf_page_limit", real[2])
    return harness


async def fixture_upload(h: Harness, name: str) -> dict[str, Any]:
    mime = "application/pdf" if name.endswith(".pdf") else "image/jpeg" if name.endswith(".jpg") else "image/png"
    return await h.upload((FIXTURES / name).read_bytes(), name, mime, "hi")


def _cbc_png() -> bytes:
    """The Jest case renders an SVG with sharp; Pillow draws the same text at the same positions (Arial-like
    font, 40px, baseline y)."""
    import io

    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (1800, 700), "white")
    draw = ImageDraw.Draw(image)
    font: Any
    for candidate in (
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if Path(candidate).exists():
            font = ImageFont.truetype(candidate, 40)
            break
    else:
        font = ImageFont.load_default(size=40)
    rows = [
        (80, 100, "Complete Blood Count"),
        (80, 240, "Hemoglobin"),
        (700, 240, "12.4"),
        (900, 240, "g/dL"),
        (1180, 240, "12.0-15.5"),
        (80, 330, "WBC Count"),
        (700, 330, "6800"),
        (900, 330, "/uL"),
        (1180, 330, "4000-11000"),
        (80, 420, "Platelets"),
        (700, 420, "250000"),
        (900, 420, "/uL"),
        (1180, 420, "150000-450000"),
    ]
    for x, y, text in rows:
        draw.text((x, y), text, fill="black", font=font, anchor="ls")
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.xfail(
    reason=TESSERACT + " (also fails on the reference commit, known-quirks Q2): only the Hemoglobin row is read "
    "strongly; the WBC Count row is weak and not rescued, so facts.tests has 1 row instead of 2",
    strict=True,
)
async def test_keeps_clear_cbc_rows_and_marks_an_uncertain_platelet_row_partial_in_a_multi_column_png(
    real_ocr: Harness,
) -> None:
    result = await real_ocr.upload(_cbc_png(), "synthetic-cbc.png", "image/png", "hi")
    assert result["extractionStatus"] == "EXTRACTED"
    assert result["reportType"] == "CBC"
    assert_tests(
        result["facts"]["tests"],
        [
            {
                "name": "Hemoglobin",
                "value": "12.4",
                "unit": "g/dL",
                "referenceRange": "12.0-15.5",
                "source": {"page": 1},
            },
            {"name": "WBC Count", "value": "6800", "unit": "/uL", "referenceRange": "4000-11000"},
        ],
    )
    assert isinstance(result["facts"]["tests"][0]["source"]["confidence"], int | float)
    assert result["readingCompleteness"] == "POSSIBLY_PARTIAL"
    assert "कुछ नतीजे छूट सकते हैं" in result["explanation"]


def test_accepts_only_a_clearly_read_glucose_table_value_and_omits_an_uncertain_range() -> None:
    text = "GLUCOSE, FASTING, 245.00 Very High 70.00 - 100.00 mg/dL"
    tokens = ["GLUCOSE,", "FASTING,", "245.00", "Very", "High", "70.00", "-", "100.00", "mg/dL"]
    words = [ocr.Word(w, 71 if i in (5, 6) else 95) for i, w in enumerate(tokens)]
    bbox = {"x0": 0, "y0": 0, "x1": 1, "y1": 1}
    assert ocr.partial_table_measurement(ocr.RawLine(text, 90, bbox, words)) == {
        "evidence": "GLUCOSE, FASTING, 245.00",
        "name": "GLUCOSE, FASTING",
        "value": "245.00",
        "unit": "mg/dL",
        "referenceRange": None,
    }
    words[2].confidence = 70
    assert ocr.partial_table_measurement(ocr.RawLine(text, 90, bbox, words)) is None
    words[2].confidence = 95
    other = text.replace("245.00", "245.00 or 425.00")
    assert ocr.partial_table_measurement(ocr.RawLine(other, 90, bbox, words)) is None


def test_does_not_treat_printable_bytes_in_a_malformed_pdf_as_a_verified_text_layer() -> None:
    with pytest.raises(Exception):  # noqa: B017 - Jest: rejects.toThrow() with no message
        ocr.read_pdf_text_layer(b"%PDF- Glucose 110 mg/dL 70-99 mg/dL")


def test_rejects_a_pdf_beyond_the_five_page_report_limit_before_rendering() -> None:
    with pytest.raises(ocr.OcrError, match="REPORT_PDF_PAGE_LIMIT"):
        ocr.assert_pdf_page_limit((FIXTURES / "six-page.pdf").read_bytes())


async def test_bounds_concurrent_ocr_work_rather_than_starting_another_worker() -> None:
    blank = (FIXTURES / "blank.png").read_bytes()
    first = asyncio.ensure_future(ocr.read(blank, "image/png"))
    await asyncio.sleep(0)  # let the first read take the only slot, as the Jest promise does synchronously
    with pytest.raises(ocr.OcrError, match="REPORT_OCR_BUSY"):
        await ocr.read(blank, "image/png")
    await first


GLUCOSE_FACT = {"name": "Fasting Blood Glucose", "value": "110", "unit": "mg/dL", "referenceRange": "70-99 mg/dL"}
HBA1C_FACT = {"name": "HbA1c", "value": "6.2", "unit": "%", "referenceRange": "4.0-5.6 %"}


@pytest.mark.parametrize(
    "name", ["glucose-photo.png", "glucose-photo.jpg", "scanned-glucose.pdf", "rotated-glucose.png"]
)
async def test_extracts_the_printed_glucose_result_from_fixture(real_ocr: Harness, name: str) -> None:
    result = await fixture_upload(real_ocr, name)
    assert result["extractionStatus"] == "EXTRACTED"
    assert result["category"] == "BLOOD_GLUCOSE"
    assert_tests(result["facts"]["tests"], [{**GLUCOSE_FACT, "source": {"page": 1}}])
    source = result["facts"]["tests"][0]["source"]
    assert isinstance(source["confidence"], int | float) and isinstance(source["bbox"], dict)
    assert result["facts"]["verification"] == "INDEPENDENT_OCR_V1"


async def test_extracts_the_printed_hba1c_result(real_ocr: Harness) -> None:
    result = await fixture_upload(real_ocr, "hba1c-photo.png")
    assert result["extractionStatus"] == "EXTRACTED"
    assert result["category"] == "HBA1C"
    assert_tests(result["facts"]["tests"], [HBA1C_FACT])


@pytest.mark.parametrize(
    "name",
    [
        "table-glucose.png",
        pytest.param(
            "small-text-glucose.png",
            marks=pytest.mark.xfail(
                reason="Tesseract 5.5.1 + Pillow vs tesseract.js 5.1 + sharp (known-quirks Q20): the HbA1c row is weak and not rescued, so only Fasting Blood Glucose is "
                "read, the reading is POSSIBLY_PARTIAL and category is None instead of GLUCOSE_HBA1C",
                strict=True,
            ),
        ),
    ],
)
async def test_recovers_both_supported_rows_using_independently_checked_ocr_evidence(
    real_ocr: Harness, name: str
) -> None:
    result = await fixture_upload(real_ocr, name)
    assert result["extractionStatus"] == "EXTRACTED"
    assert result["category"] == "GLUCOSE_HBA1C"
    assert result["readingCompleteness"] == "UNCONFIRMED"
    assert "छूट सकते हैं" in result["explanation"]
    assert_tests(result["facts"]["tests"], [GLUCOSE_FACT, HBA1C_FACT])
    for test in result["facts"]["tests"]:
        assert isinstance(test["source"]["confidence"], int | float)


async def test_reads_both_printed_values_in_a_mixed_hindi_and_english_report(real_ocr: Harness) -> None:
    result = await fixture_upload(real_ocr, "mixed-hindi-english.png")
    assert result["extractionStatus"] == "EXTRACTED"
    assert result["category"] == "GLUCOSE_HBA1C"
    assert_tests(result["facts"]["tests"], [GLUCOSE_FACT, HBA1C_FACT])
    assert "रक्त शर्करा" in result["facts"]["tests"][0]["evidence"]


@pytest.mark.parametrize(
    "name", ["blank.png", "blurry-glucose.png", "conflict-photo.png", "no-values-large.png", "hindi-glucose.png"]
)
async def test_does_not_claim_unverified_values_from_fixture(real_ocr: Harness, name: str) -> None:
    result = await fixture_upload(real_ocr, name)
    assert result["extractionStatus"] == "UNREADABLE"
    assert result["category"] is None
    assert result["facts"]["tests"] == []


async def test_keeps_text_based_pdf_extraction_working(real_ocr: Harness) -> None:
    result = await fixture_upload(real_ocr, "text.pdf")
    assert result["extractionStatus"] == "EXTRACTED"
    assert_tests(result["facts"]["tests"], [GLUCOSE_FACT, HBA1C_FACT])
