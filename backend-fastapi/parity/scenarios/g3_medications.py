"""Group 3: medications (dev demo patients) and push devices."""

from parity.harness import Scenario, Step

P = "11111111-0000-0000-0000-000000000001"  # synthetic patient from parity/fixtures.sql
MED_UNVERIFIED = "22222222-0000-0000-0000-000000000001"
MED_VERIFIED = "22222222-0000-0000-0000-000000000002"
BASE = f"/dev/demo/patients/{P}/medications"

medications = Scenario(
    "medications",
    "Medication list, confirm, adherence and prompt eligibility",
    [
        Step("list", "GET", BASE, auth="admin"),
        Step(
            "list-unknown-patient",
            "GET",
            "/dev/demo/patients/00000000-0000-0000-0000-000000000009/medications",
            auth="admin",
        ),
        Step("list-no-auth", "GET", BASE),
        Step("events-empty", "GET", f"{BASE}/adherence/events", auth="admin"),
        Step("confirm-unverified", "POST", f"{BASE}/{MED_UNVERIFIED}/confirm", auth="admin"),
        Step("confirm-again", "POST", f"{BASE}/{MED_UNVERIFIED}/confirm", auth="admin"),
        Step("confirm-unknown", "POST", f"{BASE}/00000000-0000-0000-0000-000000000009/confirm", auth="admin"),
        Step(
            "eligibility-before",
            "GET",
            f"{BASE}/{MED_VERIFIED}/adherence/prompt-eligibility/{{date-3}}/morning",
            auth="admin",
        ),
        Step(
            "record-taken",
            "POST",
            f"{BASE}/{MED_VERIFIED}/adherence",
            auth="admin",
            json={"scheduledDate": "{date-3}", "scheduleSlot": "morning", "status": "TAKEN", "notes": "parity"},
        ),
        Step(
            "eligibility-after",
            "GET",
            f"{BASE}/{MED_VERIFIED}/adherence/prompt-eligibility/{{date-3}}/morning",
            auth="admin",
        ),
        Step(
            "eligibility-none-slot",
            "GET",
            f"{BASE}/{MED_VERIFIED}/adherence/prompt-eligibility/{{date-3}}/none",
            auth="admin",
        ),
        Step(
            "record-missed-no-slot",
            "POST",
            f"{BASE}/{MED_VERIFIED}/adherence",
            auth="admin",
            json={"scheduledDate": "{date-4}", "status": "MISSED"},
        ),
        Step(
            "record-invalid-status",
            "POST",
            f"{BASE}/{MED_VERIFIED}/adherence",
            auth="admin",
            json={"scheduledDate": "{date-4}", "status": "SOMETIMES"},
        ),
        Step(
            "record-unverified-med",
            "POST",
            f"{BASE}/22222222-0000-0000-0000-000000000003/adherence",
            auth="admin",
            json={"scheduledDate": "{date-4}", "status": "TAKEN"},
        ),
        Step("events-after", "GET", f"{BASE}/adherence/events", auth="admin"),
        Step("list-after", "GET", BASE, auth="admin"),
    ],
)

push = Scenario(
    "push_devices",
    "Register and remove push device tokens",
    [
        Step(
            "signup",
            "POST",
            "/auth/signup",
            json={
                "fullName": "Parity Push",
                "phone": "9800000020",
                "pin": "1234",
                "age": 30,
                "gender": "male",
                "state": "Haryana",
                "district": "Faridabad",
            },
            capture={"tok": lambda b: b["token"]},
        ),
        Step("register", "POST", "/mobile/push/devices", auth="{tok}", json={"token": "parity-fcm-token-000000000001"}),
        Step(
            "register-again",
            "POST",
            "/mobile/push/devices",
            auth="{tok}",
            json={"token": "parity-fcm-token-000000000001"},
        ),
        Step("register-missing-token", "POST", "/mobile/push/devices", auth="{tok}", json={}),
        Step(
            "register-staff-token", "POST", "/mobile/push/devices", auth="admin", json={"token": "parity-fcm-token-2"}
        ),
        Step("register-no-auth", "POST", "/mobile/push/devices", json={"token": "x"}),
        Step("remove", "DELETE", "/mobile/push/devices", auth="{tok}"),
        Step("remove-again", "DELETE", "/mobile/push/devices", auth="{tok}"),
    ],
)

SCENARIOS = [medications, push]
