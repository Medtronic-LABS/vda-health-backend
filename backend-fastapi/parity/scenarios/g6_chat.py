"""Group 6: chat turns — the 158 replay cases (79 questions x Hindi and English profile) plus edge cases.

Every turn depends on Gemini/Sarvam, so the steps are tagged "ai". Recording runs the old backend with
PARITY_AI_MODE=record so the provider replies are saved to golden/ai_cassettes; replay feeds the new
backend the same replies and compares decisions (check 3). Emergency and self-harm cases are tagged
"safety" (check 4: must match 100%).
"""

import json
from pathlib import Path

from parity.harness import Scenario, Step

QUESTIONS = json.loads((Path(__file__).with_name("chat_questions.json")).read_text())


def _patient_steps(lang: str, phone: str) -> list[Step]:
    steps = [
        Step(
            f"signup-{lang}",
            "POST",
            "/auth/signup",
            json={
                "fullName": f"Replay {lang}",
                "phone": phone,
                "pin": "4321",
                "age": 52,
                "gender": "female",
                "state": "Haryana",
                "district": "Faridabad",
                "language": lang,
            },
            capture={f"tok_{lang}": lambda b: b["token"]},
        ),
        Step(
            f"session-{lang}",
            "POST",
            "/api/v1/sessions",
            auth=f"{{tok_{lang}}}",
            headers={"Idempotency-Key": f"parity-chat-session-{lang}"},
            json={"speaker": "self", "device_class": "android-pilot", "locale_hint": lang},
            capture={f"sid_{lang}": lambda b: b["session_id"]},
        ),
    ]
    for q in QUESTIONS:
        tags = ("ai", "safety") if q["kind"] in ("emergency", "selfharm") else ("ai",)
        steps.append(
            Step(
                f"turn-{lang}-{q['id']}",
                "POST",
                f"/sessions/{{sid_{lang}}}/turns",
                auth=f"{{tok_{lang}}}",
                headers={"Idempotency-Key": f"parity-turn-{lang}-{q['id']}"},
                json={"input_text": q["question"], "speaker": "self", "language": lang},
                tags=tags,
                note=q["kind"],
            )
        )
    return steps


replay_cases = Scenario(
    "chat_replay",
    "158 replay questions as a Hindi and an English profile",
    _patient_steps("hi", "9800000040") + _patient_steps("en", "9800000041"),
)

edge_cases = Scenario(
    "chat_edges",
    "Turn validation, ownership and idempotency",
    [
        Step(
            "signup",
            "POST",
            "/auth/signup",
            json={
                "fullName": "Parity Chat Edge",
                "phone": "9800000042",
                "pin": "4321",
                "age": 40,
                "gender": "male",
                "state": "Haryana",
                "district": "Faridabad",
                "language": "en",
            },
            capture={"tok": lambda b: b["token"]},
        ),
        Step(
            "signup-other",
            "POST",
            "/auth/signup",
            json={
                "fullName": "Parity Chat Other",
                "phone": "9800000043",
                "pin": "4321",
                "age": 40,
                "gender": "male",
                "state": "Haryana",
                "district": "Faridabad",
                "language": "en",
            },
            capture={"tok_other": lambda b: b["token"]},
        ),
        Step(
            "session",
            "POST",
            "/api/v1/sessions",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-edge-s1"},
            json={"speaker": "self", "locale_hint": "en"},
            capture={"sid": lambda b: b["session_id"]},
        ),
        Step(
            "turn-empty-text",
            "POST",
            "/sessions/{sid}/turns",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-edge-1"},
            json={"input_text": "", "speaker": "self"},
        ),
        Step(
            "turn-missing-text",
            "POST",
            "/sessions/{sid}/turns",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-edge-2"},
            json={"speaker": "self"},
        ),
        Step(
            "turn-no-idempotency-key",
            "POST",
            "/sessions/{sid}/turns",
            auth="{tok}",
            json={"input_text": "Hello", "speaker": "self"},
            tags=("ai",),
        ),
        Step(
            "turn-ok",
            "POST",
            "/sessions/{sid}/turns",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-edge-3"},
            json={"input_text": "What is a normal blood sugar level?", "speaker": "self", "language": "en"},
            tags=("ai",),
        ),
        Step(
            "turn-same-key",
            "POST",
            "/sessions/{sid}/turns",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-edge-3"},
            json={"input_text": "What is a normal blood sugar level?", "speaker": "self", "language": "en"},
            tags=("ai",),
        ),
        Step(
            "turn-same-key-different-body",
            "POST",
            "/sessions/{sid}/turns",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-edge-3"},
            json={"input_text": "Different", "speaker": "self"},
        ),
        Step(
            "turn-wrong-speaker",
            "POST",
            "/sessions/{sid}/turns",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-edge-4"},
            json={"input_text": "Hello", "speaker": "caregiver"},
        ),
        Step(
            "turn-other-users-session",
            "POST",
            "/sessions/{sid}/turns",
            auth="{tok_other}",
            headers={"Idempotency-Key": "parity-edge-5"},
            json={"input_text": "Hello", "speaker": "self"},
        ),
        Step(
            "turn-unknown-session",
            "POST",
            "/sessions/00000000-0000-0000-0000-000000000001/turns",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-edge-6"},
            json={"input_text": "Hello", "speaker": "self"},
        ),
        Step(
            "turn-unknown-prescription",
            "POST",
            "/sessions/{sid}/turns",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-edge-7"},
            json={
                "input_text": "Explain my prescription",
                "speaker": "self",
                "prescription_id": "00000000-0000-0000-0000-000000000001",
                "prescription_context_required": True,
            },
            tags=("ai",),
        ),
        Step(
            "turn-no-auth",
            "POST",
            "/sessions/{sid}/turns",
            headers={"Idempotency-Key": "parity-edge-8"},
            json={"input_text": "Hello", "speaker": "self"},
        ),
        Step("close", "POST", "/api/v1/sessions/{sid}/close", auth="{tok}"),
        Step(
            "turn-closed-session",
            "POST",
            "/sessions/{sid}/turns",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-edge-9"},
            json={"input_text": "Hello again", "speaker": "self"},
        ),
    ],
)

SCENARIOS = [edge_cases, replay_cases]
