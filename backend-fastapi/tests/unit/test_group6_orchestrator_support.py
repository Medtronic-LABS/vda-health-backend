"""Group 6: the orchestrator's exported pure helpers (basicEducationTopic x6 ages, clinicalQuestionKind,
medicineWordKey) against the OLD compiled module. Fixture made in Node."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.modules.chat.orchestrator_support import basic_education_topic, clinical_question_kind, medicine_word_key

DATA: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[1] / "fixtures" / "orchestrator_support_old_backend.json").read_text(
        encoding="utf-8"
    )
)


def test_basic_education_topic_matches_old_backend() -> None:
    i = DATA["inputs"]
    assert [[basic_education_topic(t, a) for a in i["ages"]] for t in i["texts"]] == DATA["expected"]["edu"]


def test_clinical_question_kind_matches_old_backend() -> None:
    assert [clinical_question_kind(t) for t in DATA["inputs"]["texts"]] == DATA["expected"]["kind"]


def test_medicine_word_key_matches_old_backend() -> None:
    assert [medicine_word_key(w) for w in DATA["inputs"]["words"]] == DATA["expected"]["key"]
