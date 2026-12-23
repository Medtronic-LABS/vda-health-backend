"""Group 1: health, staff auth, patient auth, sessions, dev demo patients, follow-ups."""

from parity.harness import Scenario, Step

# Fixed inputs so record and replay send identical requests. The DB is reset before each run,
# so reusing the same phone numbers and refresh tokens is safe.
PHONE_A = "9800000001"
PHONE_B = "9800000002"
NEXT_REFRESH_1 = "parityNextRefreshToken000000000000000000001"  # 43 chars, [A-Za-z0-9_-]
NEXT_REFRESH_2 = "parityNextRefreshToken000000000000000000002"
assert len(NEXT_REFRESH_1) == 43

SIGNUP_A = {
    "fullName": "Parity Patient A",
    "phone": PHONE_A,
    "pin": "1234",
    "age": 45,
    "gender": "female",
    "state": "Haryana",
    "district": "Faridabad",
    "language": "hi",
}

health = Scenario(
    "health",
    "Root, health and liveness/readiness",
    [
        Step("root", "GET", "/api/v1"),
        Step("health", "GET", "/api/v1/health"),
        Step("liveness", "GET", "/api/v1/health/liveness", tags=("nondeterministic",)),
        Step("readiness", "GET", "/api/v1/health/readiness"),
        Step("unknown-route", "GET", "/api/v1/does-not-exist"),
    ],
)

staff_auth = Scenario(
    "staff_auth",
    "Dev admin login and token endpoint",
    [
        Step(
            "admin-login-ok",
            "POST",
            "/dev/auth/admin-login",
            json={"identifier": "admin", "password": "{admin_password}"},
        ),
        Step(
            "doctor-login-ok",
            "POST",
            "/dev/auth/admin-login",
            json={"identifier": "Doctor@vdahealth.org", "password": "{doctor_password}"},
        ),
        Step(
            "admin-login-wrong-password",
            "POST",
            "/dev/auth/admin-login",
            json={"identifier": "admin", "password": "wrong"},
        ),
        Step(
            "admin-login-unknown-user", "POST", "/dev/auth/admin-login", json={"identifier": "nobody", "password": "x"}
        ),
        Step("admin-login-empty-body", "POST", "/dev/auth/admin-login", json={}),
        Step("dev-token", "GET", "/dev/auth/token"),
    ],
)

patient_auth = Scenario(
    "patient_auth",
    "Signup, login, profile, refresh rotation, logout, lockout",
    [
        Step(
            "signup-ok",
            "POST",
            "/auth/signup",
            json=SIGNUP_A,
            capture={"tok_a": lambda b: b["token"], "refresh_a": lambda b: b["refreshToken"]},
        ),
        Step("signup-duplicate-phone", "POST", "/auth/signup", json=SIGNUP_A),
        Step("signup-invalid-pin", "POST", "/auth/signup", json={**SIGNUP_A, "phone": PHONE_B, "pin": "12"}),
        Step("signup-missing-fields", "POST", "/auth/signup", json={"phone": PHONE_B}),
        Step("signup-bad-gender", "POST", "/auth/signup", json={**SIGNUP_A, "phone": PHONE_B, "gender": "x"}),
        Step(
            "login-ok",
            "POST",
            "/auth/login",
            json={"phone": PHONE_A, "pin": "1234"},
            capture={"tok_a2": lambda b: b["token"], "refresh_a2": lambda b: b["refreshToken"]},
        ),
        Step("profile-get", "GET", "/auth/profile", auth="{tok_a}"),
        Step("profile-no-token", "GET", "/auth/profile"),
        Step("profile-bad-token", "GET", "/auth/profile", headers={"Authorization": "Bearer not-a-jwt"}),
        Step("profile-with-staff-token", "GET", "/auth/profile", auth="admin"),
        Step(
            "profile-update",
            "PUT",
            "/auth/profile",
            auth="{tok_a}",
            json={
                "fullName": "Parity Patient A Updated",
                "age": 46,
                "preferredLanguage": "en",
                "abhaNumber": "91-1234-5678-9012",
            },
        ),
        Step("profile-update-invalid", "PUT", "/auth/profile", auth="{tok_a}", json={"age": 500}),
        Step("profile-update-clear-abha", "PUT", "/auth/profile", auth="{tok_a}", json={"abhaNumber": None}),
        Step(
            "refresh-ok",
            "POST",
            "/auth/refresh",
            json={"refreshToken": "{refresh_a2}", "nextRefreshToken": NEXT_REFRESH_1},
            capture={"tok_a3": lambda b: b["token"], "refresh_a3": lambda b: b["refreshToken"]},
        ),
        Step(
            "refresh-reuse-old-token",
            "POST",
            "/auth/refresh",
            json={"refreshToken": "{refresh_a2}", "nextRefreshToken": NEXT_REFRESH_2},
            note="Reusing a rotated refresh token should revoke the family",
        ),
        Step(
            "refresh-after-family-revoked",
            "POST",
            "/auth/refresh",
            json={"refreshToken": "{refresh_a3}", "nextRefreshToken": NEXT_REFRESH_2},
        ),
        Step("refresh-malformed", "POST", "/auth/refresh", json={"refreshToken": "short", "nextRefreshToken": "short"}),
        Step("logout-ok", "POST", "/auth/logout", json={"refreshToken": "{refresh_a}"}),
        Step("logout-malformed", "POST", "/auth/logout", json={}),
        *[
            Step(f"login-wrong-pin-{i}", "POST", "/auth/login", json={"phone": PHONE_A, "pin": "9999"})
            for i in range(1, 6)
        ],
        Step("login-after-lockout", "POST", "/auth/login", json={"phone": PHONE_A, "pin": "1234"}),
        Step("login-unknown-phone", "POST", "/auth/login", json={"phone": "9800000099", "pin": "1234"}),
    ],
)

sessions = Scenario(
    "sessions",
    "Create and close sessions as patient and staff",
    [
        Step(
            "signup",
            "POST",
            "/auth/signup",
            json={**SIGNUP_A, "phone": PHONE_B},
            capture={"tok_b": lambda b: b["token"]},
        ),
        Step(
            "create-patient-session",
            "POST",
            "/api/v1/sessions",
            auth="{tok_b}",
            headers={"Idempotency-Key": "parity-session-1"},
            json={"speaker": "self", "locale_hint": "hi", "device_class": "android-pilot"},
            capture={"sid": lambda b: b["session_id"]},
        ),
        Step(
            "create-patient-session-same-key",
            "POST",
            "/api/v1/sessions",
            auth="{tok_b}",
            headers={"Idempotency-Key": "parity-session-1"},
            json={"speaker": "self", "locale_hint": "hi", "device_class": "android-pilot"},
            note="Same Idempotency-Key should return the stored response",
        ),
        Step("create-session-no-idempotency-key", "POST", "/api/v1/sessions", auth="{tok_b}", json={"speaker": "self"}),
        Step(
            "create-session-missing-speaker",
            "POST",
            "/api/v1/sessions",
            auth="{tok_b}",
            headers={"Idempotency-Key": "parity-session-2"},
            json={},
        ),
        Step(
            "create-session-no-auth",
            "POST",
            "/api/v1/sessions",
            headers={"Idempotency-Key": "parity-session-3"},
            json={"speaker": "self"},
        ),
        Step(
            "create-staff-session",
            "POST",
            "/api/v1/sessions",
            auth="dev",
            headers={"Idempotency-Key": "parity-session-4"},
            json={"speaker": "self"},
            capture={"sid_dev": lambda b: b["session_id"]},
        ),
        Step("close-session", "POST", "/api/v1/sessions/{sid}/close", auth="{tok_b}"),
        Step("close-session-again", "POST", "/api/v1/sessions/{sid}/close", auth="{tok_b}"),
        Step(
            "close-unknown-session",
            "POST",
            "/api/v1/sessions/00000000-0000-0000-0000-000000000001/close",
            auth="{tok_b}",
        ),
        Step("close-other-users-session", "POST", "/api/v1/sessions/{sid_dev}/close", auth="{tok_b}"),
    ],
)

dev_demo = Scenario(
    "dev_demo",
    "Synthetic patients used by the admin portal",
    [
        Step(
            "list-patients",
            "GET",
            "/api/v1/dev/demo/patients",
            auth="admin",
            capture={"first_patient": lambda b: b[0]["id"]},
        ),
        Step(
            "patient-selection",
            "GET",
            "/api/v1/dev/demo/patient-selection",
            auth="admin",
            capture={"sel_id": lambda b: b[0].get("id") if isinstance(b, list) else b["patients"][0]["id"]},
        ),
        Step(
            "create-patient",
            "POST",
            "/api/v1/dev/demo/patients",
            auth="admin",
            json={
                "name": "Parity Synthetic",
                "age": 52,
                "gender": "male",
                "state": "Haryana",
                "district": "Faridabad",
                "language": "hi",
                "conditions": ["Hypertension"],
                "clinicalProfile": {"bp": "150/95"},
            },
            capture={"pid": lambda b: b["id"]},
        ),
        Step("create-patient-empty", "POST", "/api/v1/dev/demo/patients", auth="admin", json={}),
        Step("get-patient", "GET", "/api/v1/dev/demo/patients/{pid}", auth="admin"),
        Step(
            "get-unknown-patient", "GET", "/api/v1/dev/demo/patients/00000000-0000-0000-0000-000000000001", auth="admin"
        ),
        Step("update-patient", "PATCH", "/api/v1/dev/demo/patients/{pid}", auth="admin", json={"age": 53}),
        Step(
            "start-session-for-patient",
            "POST",
            "/api/v1/dev/demo/patients/{pid}/session",
            auth="admin",
            capture={"demo_sid": lambda b: b.get("session_id") or b.get("sessionId")},
        ),
        Step("patient-context", "GET", "/api/v1/dev/demo/sessions/{demo_sid}/patient-context", auth="admin"),
        Step("start-selection-session", "POST", "/api/v1/dev/demo/patient-selection/{sel_id}/session", auth="admin"),
        Step("demo-session", "POST", "/api/v1/dev/demo/session", auth="admin"),
        Step(
            "feedback-ok",
            "POST",
            "/api/v1/dev/demo/feedback",
            auth="admin",
            json={"syntheticPatientId": "{pid}", "sessionId": "{demo_sid}", "helpful": True, "reason": "parity"},
        ),
        Step(
            "feedback-wrong-shape",
            "POST",
            "/api/v1/dev/demo/feedback",
            auth="admin",
            json={"syntheticPatientId": "{pid}", "sessionId": "{demo_sid}", "rating": 4},
            note="Old backend returns 500 for this body (no validation on the inline type)",
        ),
        Step("list-patients-no-auth", "GET", "/api/v1/dev/demo/patients"),
        Step("delete-patient", "DELETE", "/api/v1/dev/demo/patients/{pid}", auth="admin"),
        Step("get-deleted-patient", "GET", "/api/v1/dev/demo/patients/{pid}", auth="admin"),
    ],
)

follow_ups = Scenario(
    "follow_ups",
    "Follow-up list and attendance for a session",
    [
        Step(
            "signup",
            "POST",
            "/auth/signup",
            json={**SIGNUP_A, "phone": "9800000003"},
            capture={"tok": lambda b: b["token"]},
        ),
        Step(
            "session",
            "POST",
            "/api/v1/sessions",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-fu-1"},
            json={"speaker": "self", "locale_hint": "hi"},
            capture={"sid": lambda b: b["session_id"]},
        ),
        Step(
            "list-follow-ups",
            "GET",
            "/api/v1/sessions/{sid}/follow-ups",
            auth="{tok}",
            capture={"fu": lambda b: (b if isinstance(b, list) else b.get("followUps") or b.get("items"))[0]["id"]},
        ),
        Step(
            "attendance-invalid",
            "POST",
            "/api/v1/sessions/{sid}/follow-ups/00000000-0000-0000-0000-000000000001/attendance",
            auth="{tok}",
            json={"attended": "yes"},
        ),
        Step(
            "attendance-unknown",
            "POST",
            "/api/v1/sessions/{sid}/follow-ups/00000000-0000-0000-0000-000000000001/attendance",
            auth="{tok}",
            json={"attended": True},
        ),
        Step(
            "attendance-ok",
            "POST",
            "/api/v1/sessions/{sid}/follow-ups/{fu}/attendance",
            auth="{tok}",
            json={"attended": True},
        ),
        Step(
            "list-follow-ups-other-session",
            "GET",
            "/api/v1/sessions/00000000-0000-0000-0000-000000000001/follow-ups",
            auth="{tok}",
        ),
    ],
)

SCENARIOS = [health, staff_auth, patient_auth, sessions, dev_demo, follow_ups]


# Follow-ups with real dates (relative to the run day). Demo patients carry the clinical profile; the patient app's
# mobile profile has none, so this is the only way to exercise the follow-up rules end to end.
_FU_PROFILE = {
    "scheduledEvents": [
        {"type": "CHECKUP", "title": "BP check", "dueDate": "{date+0}"},
        {
            "type": "LAB_REVIEW",
            "title": "HbA1c test",
            "dueDate": "{date+3}",
            "condition": "Diabetes",
            "guidance": "Bring your last report.",
        },
        {
            "id": "visit-77",
            "type": "CLINICAL_REVIEW",
            "title": "Monthly review",
            "dueDate": "{date-1}",
            "guidance": "Please visit the CHC this week.",
        },
        {"type": "CHECKUP", "title": "Eye check", "dueDate": "{date+10}"},
        {"type": "CHECKUP", "title": "Bad date", "dueDate": "2026-02-30"},
        {"type": "MEDICATION_REVIEW", "title": "Medicine review", "dueDate": "{date+1}T09:00:00"},
    ],
    "encounters": [{"status": "finished", "end": "{date-25}", "type": "Hypertension"}],
}
_FU_DERIVED = {
    "encounters": [
        {"status": "finished", "end": "{date-25}", "type": "Hypertension"},
        {"status": "planned", "start": "{date-2}", "type": "Diabetes"},
    ]
}


def _patient(name: str, profile: dict) -> dict:
    return {
        "name": name,
        "age": 60,
        "gender": "female",
        "state": "Haryana",
        "district": "Faridabad",
        "language": "hi",
        "clinicalProfile": profile,
    }


def _attendance_id(body: dict) -> str:
    return next(f["id"] for f in body["followUps"] if f["status"] == "ATTENDANCE_CHECK")


def _upcoming_id(body: dict) -> str:
    return next(f["id"] for f in body["followUps"] if f["status"] != "ATTENDANCE_CHECK")


follow_ups_dated = Scenario(
    "follow_ups_dated",
    "Follow-up window, attendance check and derived 30-day review",
    [
        Step(
            "create-patient",
            "POST",
            "/api/v1/dev/demo/patients",
            auth="admin",
            json=_patient("Parity Follow-up", _FU_PROFILE),
            capture={"pid": lambda b: b["id"]},
        ),
        Step(
            "session",
            "POST",
            "/api/v1/dev/demo/patients/{pid}/session",
            auth="admin",
            capture={"sid": lambda b: b["session_id"]},
        ),
        Step(
            "list",
            "GET",
            "/api/v1/sessions/{sid}/follow-ups",
            auth="admin",
            capture={"due": _attendance_id, "upcoming": _upcoming_id},
        ),
        Step(
            "attendance-not-eligible",
            "POST",
            "/api/v1/sessions/{sid}/follow-ups/{upcoming}/attendance",
            auth="admin",
            json={"attended": True},
        ),
        Step(
            "attendance-missed",
            "POST",
            "/api/v1/sessions/{sid}/follow-ups/{due}/attendance",
            auth="admin",
            json={"attended": False},
        ),
        Step(
            "attendance-same-again",
            "POST",
            "/api/v1/sessions/{sid}/follow-ups/{due}/attendance",
            auth="admin",
            json={"attended": False},
        ),
        Step(
            "attendance-contradicts",
            "POST",
            "/api/v1/sessions/{sid}/follow-ups/{due}/attendance",
            auth="admin",
            json={"attended": True},
        ),
        Step("list-after", "GET", "/api/v1/sessions/{sid}/follow-ups", auth="admin"),
        Step("patient-context", "GET", "/api/v1/dev/demo/sessions/{sid}/patient-context", auth="admin"),
        Step(
            "create-derived",
            "POST",
            "/api/v1/dev/demo/patients",
            auth="admin",
            json=_patient("Parity Derived Review", _FU_DERIVED),
            capture={"pid2": lambda b: b["id"]},
        ),
        Step(
            "session-derived",
            "POST",
            "/api/v1/dev/demo/patients/{pid2}/session",
            auth="admin",
            capture={"sid2": lambda b: b["session_id"]},
        ),
        Step("list-derived", "GET", "/api/v1/sessions/{sid2}/follow-ups", auth="admin"),
        Step("list-wrong-user", "GET", "/api/v1/sessions/{sid}/follow-ups", auth="doctor"),
        Step(
            "synth-001-session",
            "POST",
            "/api/v1/dev/demo/patients/synth-patient-001/session",
            auth="admin",
            capture={"sid3": lambda b: b["session_id"]},
        ),
        Step("synth-001-context", "GET", "/api/v1/dev/demo/sessions/{sid3}/patient-context", auth="admin"),
        Step(
            "patch-unknown-field",
            "PATCH",
            "/api/v1/dev/demo/patients/{pid2}",
            auth="admin",
            json={"city": "Ballabgarh", "favouriteColour": "blue"},
        ),
    ],
)

SCENARIOS.append(follow_ups_dated)
