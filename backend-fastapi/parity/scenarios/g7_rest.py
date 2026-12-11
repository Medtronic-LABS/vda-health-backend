"""Group 7: escalations, evaluation, voice, observability, ABDM callbacks."""

from pathlib import Path

from parity.harness import Scenario, Step

WAV_SILENCE = (
    b"RIFF$\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80>\x00\x00\x00}\x00\x00\x02\x00\x10\x00"
    b"data\x00\x00\x00\x00"
)
# "नमस्ते" spoken by Sarvam bulbul:v3 (taken from a recorded TTS reply), used as real speech for STT.
SPEECH = Path(__file__).resolve().parents[1] / "fixtures" / "hindi-namaste.mp3"

PATIENT = {
    "fullName": "Parity Escalation",
    "phone": "9800000050",
    "pin": "1234",
    "age": 66,
    "gender": "male",
    "state": "Haryana",
    "district": "Faridabad",
    "language": "hi",
}

ESC = "33333333-0000-0000-0000-000000000001"  # open escalation from parity/fixtures.sql

escalations = Scenario(
    "escalations",
    "Clinical review, teleconsultation fallback and clinician actions",
    [
        Step("signup", "POST", "/auth/signup", json=PATIENT, capture={"tok": lambda b: b["token"]}),
        Step(
            "session",
            "POST",
            "/api/v1/sessions",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-esc-s1"},
            json={"speaker": "self", "locale_hint": "hi"},
            capture={"sid": lambda b: b["session_id"]},
        ),
        Step(
            "emergency-turn",
            "POST",
            "/sessions/{sid}/turns",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-esc-t1"},
            json={"input_text": "मुझे सीने में दर्द है और साँस नहीं आ रही।", "speaker": "self", "language": "hi"},
            tags=("ai", "safety"),
        ),
        Step("clinical-review", "GET", "/sessions/{sid}/clinical-review", auth="{tok}"),
        Step("teleconsultation", "POST", "/sessions/{sid}/clinical-review/teleconsultation", auth="{tok}"),
        Step("clinical-review-after", "GET", "/sessions/{sid}/clinical-review", auth="{tok}"),
        Step(
            "clinical-review-unknown",
            "GET",
            "/sessions/00000000-0000-0000-0000-000000000001/clinical-review",
            auth="{tok}",
        ),
        Step("list", "GET", "/admin/escalations", auth="doctor"),
        Step(
            "list-filters",
            "GET",
            "/admin/escalations",
            auth="doctor",
            params={"status": "OPEN", "tier": "T1", "ruleId": "x"},
        ),
        Step("list-admin-token", "GET", "/admin/escalations", auth="admin"),
        Step("list-patient-token", "GET", "/admin/escalations", auth="{tok}"),
        Step("open-count", "GET", "/admin/escalations/open-count", auth="doctor"),
        Step("get", "GET", f"/admin/escalations/{ESC}", auth="doctor"),
        Step("get-unknown", "GET", "/admin/escalations/00000000-0000-0000-0000-000000000001", auth="doctor"),
        Step(
            "message",
            "POST",
            f"/admin/escalations/{ESC}/messages",
            auth="doctor",
            headers={"Idempotency-Key": "parity-esc-m1"},
            json={"message": "Please go to the nearest CHC now."},
        ),
        Step(
            "message-empty",
            "POST",
            f"/admin/escalations/{ESC}/messages",
            auth="doctor",
            headers={"Idempotency-Key": "parity-esc-m2"},
            json={"message": ""},
        ),
        Step("review-invalid", "PATCH", f"/admin/escalations/{ESC}/review", auth="doctor", json={"outcome": "MAYBE"}),
        Step(
            "review",
            "PATCH",
            f"/admin/escalations/{ESC}/review",
            auth="doctor",
            json={"outcome": "TRUE_POSITIVE", "note": "parity"},
        ),
        Step(
            "response-review",
            "PATCH",
            f"/admin/escalations/{ESC}/response-review",
            auth="doctor",
            json={"decision": "CORRECTED", "correctedResponse": "Call 108 now.", "note": "parity"},
        ),
        Step(
            "end-chat",
            "POST",
            f"/admin/escalations/{ESC}/end-clinical-chat",
            auth="doctor",
            headers={"Idempotency-Key": "parity-esc-e1"},
        ),
        Step("get-after", "GET", f"/admin/escalations/{ESC}", auth="doctor"),
    ],
)

evaluation = Scenario(
    "evaluation",
    "RAG quality dashboard",
    [
        Step("rag-quality", "GET", "/admin/evaluation/rag-quality", auth="admin"),
        Step("dashboard-summary", "GET", "/admin/evaluation/dashboard-summary", auth="admin"),
        Step("run-controlled", "POST", "/admin/evaluation/rag-quality/run-controlled", auth="admin", tags=("ai",)),
        Step("rag-quality-after", "GET", "/admin/evaluation/rag-quality", auth="admin", tags=("ai",)),
        Step("no-auth", "GET", "/admin/evaluation/rag-quality"),
    ],
)

voice = Scenario(
    "voice",
    "Speech to text and text to speech",
    [
        Step(
            "signup",
            "POST",
            "/auth/signup",
            json={**PATIENT, "phone": "9800000051"},
            capture={"tok": lambda b: b["token"]},
        ),
        Step("stt-no-file", "POST", "/voice/stt", auth="{tok}", form={"language_code": "hi-IN"}),
        # The upload part is named "audio" (FileInterceptor('audio')), as the patient app sends it.
        Step(
            "stt",
            "POST",
            "/voice/stt",
            auth="{tok}",
            files={"audio": ("namaste.mp3", SPEECH.read_bytes(), "audio/mpeg")},
            form={"language_code": "hi-IN", "duration_ms": "1500"},
            tags=("ai",),
        ),
        Step(
            "stt-silence",
            "POST",
            "/voice/stt",
            auth="{tok}",
            files={"audio": ("a.wav", WAV_SILENCE, "audio/wav")},
            form={"language_code": "hi-IN", "duration_ms": "1000"},
            tags=("ai",),
        ),
        Step(
            "stt-wrong-field-name",
            "POST",
            "/voice/stt",
            auth="{tok}",
            files={"file": ("a.wav", WAV_SILENCE, "audio/wav")},
            form={"language_code": "hi-IN"},
        ),
        Step(
            "tts",
            "POST",
            "/voice/tts",
            auth="{tok}",
            json={"text": "नमस्ते", "language_code": "hi-IN"},
            tags=("ai", "binary"),
        ),
        Step("tts-invalid-language", "POST", "/voice/tts", auth="{tok}", json={"text": "hi", "language_code": "fr-FR"}),
        Step("tts-no-auth", "POST", "/voice/tts", json={"text": "hi", "language_code": "en-IN"}),
    ],
)

observability = Scenario(
    "observability",
    "Metrics and telemetry (open today; see docs/migration-guide.md §9)",
    [
        Step("metrics", "GET", "/metrics", tags=("nondeterministic",)),
        Step("traces", "GET", "/telemetry/traces", params={"limit": "5"}, tags=("nondeterministic",)),
        Step("cost-summary", "GET", "/telemetry/cost-summary", tags=("nondeterministic",)),
    ],
)

ABDM = "/api/v1/api/v3/hiu"
abdm = Scenario(
    "abdm",
    "ABDM HIU gateway callbacks (served under the doubled prefix, see known-quirks Q7)",
    [
        Step(
            "on-init",
            "POST",
            f"{ABDM}/consent/request/on-init",
            headers={"request-id": "parity-req-1"},
            json={"consentRequest": {"id": "parity-consent-1"}, "response": {"requestId": "parity-req-0"}},
        ),
        Step(
            "notify",
            "POST",
            f"{ABDM}/consent/request/notify",
            headers={"request-id": "parity-req-2"},
            json={
                "notification": {"consentRequestId": "parity-consent-1", "status": "GRANTED", "consentArtefacts": []}
            },
        ),
        Step(
            "on-fetch", "POST", f"{ABDM}/consent/on-fetch", headers={"request-id": "parity-req-3"}, json={"consent": {}}
        ),
        Step(
            "on-request",
            "POST",
            f"{ABDM}/health-information/on-request",
            headers={"request-id": "parity-req-4"},
            json={"hiRequest": {"transactionId": "parity-tx-1", "sessionStatus": "REQUESTED"}},
        ),
        Step(
            "data-notification",
            "POST",
            f"{ABDM}/data/notification",
            headers={"request-id": "parity-req-5"},
            json={"transactionId": "parity-tx-1", "pageNumber": 1, "pageCount": 1, "entries": []},
        ),
        Step("on-init-no-header", "POST", f"{ABDM}/consent/request/on-init", json={}),
        Step(
            "unprefixed-path",
            "POST",
            "/api/v3/hiu/consent/request/on-init",
            headers={"request-id": "parity-req-6"},
            json={},
        ),
    ],
)

SCENARIOS = [escalations, evaluation, voice, observability, abdm]
