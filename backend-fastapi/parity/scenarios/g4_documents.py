"""Group 4: prescriptions, prescription session context and medical reports (file uploads).

Prescription and report extraction call Gemini (vision) and OCR. Steps whose response depends on the model
are tagged "ai"; check 3 compares them through the record/replay layer instead of exact JSON.
"""

from parity.harness import OLD_BACKEND_DIR, Scenario, Step

FIX = OLD_BACKEND_DIR / "src" / "reports" / "__fixtures__"


def _file(name: str, ctype: str) -> dict[str, tuple[str, bytes, str]]:
    return {"file": (name, (FIX / name).read_bytes(), ctype)}


PNG_HBA1C = _file("hba1c-photo.png", "image/png")
PNG_BLANK = _file("blank.png", "image/png")
PDF_TEXT = _file("text.pdf", "application/pdf")
TXT_FILE = {"file": ("notes.txt", b"not an image", "text/plain")}

PATIENT = {
    "fullName": "Parity Documents",
    "phone": "9800000030",
    "pin": "1234",
    "age": 50,
    "gender": "female",
    "state": "Haryana",
    "district": "Faridabad",
    "language": "hi",
}
SYNTH = "11111111-0000-0000-0000-000000000001"

prescriptions = Scenario(
    "prescriptions",
    "Patient upload, current prescription, worker review",
    [
        Step("signup", "POST", "/auth/signup", json=PATIENT, capture={"tok": lambda b: b["token"]}),
        Step(
            "session",
            "POST",
            "/api/v1/sessions",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-rx-s1"},
            json={"speaker": "self", "locale_hint": "hi"},
            capture={"sid": lambda b: b["session_id"]},
        ),
        Step("list-empty", "GET", "/sessions/{sid}/prescriptions", auth="{tok}"),
        Step("current-empty", "GET", "/sessions/{sid}/prescriptions/current", auth="{tok}"),
        Step("upload-no-file", "POST", "/sessions/{sid}/prescriptions", auth="{tok}", form={"x": "1"}),
        Step("upload-text-file", "POST", "/sessions/{sid}/prescriptions", auth="{tok}", files=TXT_FILE),
        Step(
            "upload-image",
            "POST",
            "/sessions/{sid}/prescriptions",
            auth="{tok}",
            files=PNG_HBA1C,
            tags=("ai",),
            capture={"rx": lambda b: b["id"], "rx_pid": lambda b: b["prescriptionId"]},
        ),
        Step("list-after-upload", "GET", "/sessions/{sid}/prescriptions", auth="{tok}", tags=("ai",)),
        Step("current-after-upload", "GET", "/sessions/{sid}/prescriptions/current", auth="{tok}", tags=("ai",)),
        Step(
            "context-unknown-rx",
            "POST",
            "/sessions/{sid}/prescription-context",
            auth="{tok}",
            json={"prescription_id": "00000000-0000-0000-0000-000000000001", "plan_revision": 1},
        ),
        Step(
            "context-invalid", "POST", "/sessions/{sid}/prescription-context", auth="{tok}", json={"plan_revision": "x"}
        ),
        Step(
            "context-ok",
            "POST",
            "/sessions/{sid}/prescription-context",
            auth="{tok}",
            json={
                "prescription_id": "{rx_pid}",
                "plan_revision": 1,
                "reminders": [{"medicine_name": "Metformin", "reminder_times": ["08:00", "20:00"]}],
            },
        ),
        Step("worklist", "GET", "/admin/prescriptions", auth="doctor", tags=("ai",)),
        Step(
            "worklist-status",
            "GET",
            "/admin/prescriptions",
            auth="doctor",
            params={"status": "PENDING_VERIFICATION"},
            tags=("ai",),
        ),
        Step("worklist-admin-token", "GET", "/admin/prescriptions", auth="admin"),
        Step("worklist-patient-token", "GET", "/admin/prescriptions", auth="{tok}"),
        Step("detail", "GET", "/admin/prescriptions/{rx}", auth="doctor", tags=("ai",)),
        Step("detail-unknown", "GET", "/admin/prescriptions/00000000-0000-0000-0000-000000000001", auth="doctor"),
        Step("source", "GET", "/admin/prescriptions/{rx}/source", auth="doctor", tags=("binary",)),
        Step("verify-invalid", "POST", "/admin/prescriptions/{rx}/verify", auth="doctor", json={"medications": "x"}),
        Step(
            "verify",
            "POST",
            "/admin/prescriptions/{rx}/verify",
            auth="doctor",
            json={
                "medications": [
                    {"medicationName": "Metformin", "strength": "500 mg", "frequency": "BD", "timing": "after food"}
                ],
                "investigations": [{"rawName": "HbA1c", "reason": "follow-up"}],
                "note": "parity verify",
            },
        ),
        Step(
            "verify-again",
            "POST",
            "/admin/prescriptions/{rx}/verify",
            auth="doctor",
            json={"medications": [], "investigations": []},
        ),
        Step(
            "reject-after-verify",
            "POST",
            "/admin/prescriptions/{rx}/reject",
            auth="doctor",
            json={"reason": "Not legible"},
        ),
        Step(
            "upload-image-2",
            "POST",
            "/sessions/{sid}/prescriptions",
            auth="{tok}",
            files=PNG_HBA1C,
            tags=("ai",),
            capture={"rx2": lambda b: b["id"]},
        ),
        Step(
            "request-clearer",
            "POST",
            "/admin/prescriptions/{rx2}/request-clearer-image",
            auth="doctor",
            json={"reason": "Image is blurred", "note": "parity"},
        ),
        Step("reject-missing-reason", "POST", "/admin/prescriptions/{rx2}/reject", auth="doctor", json={}),
        Step(
            "upload-image-3",
            "POST",
            "/sessions/{sid}/prescriptions",
            auth="{tok}",
            files=PNG_HBA1C,
            tags=("ai",),
            capture={"rx3": lambda b: b["id"]},
        ),
        Step(
            "reject",
            "POST",
            "/admin/prescriptions/{rx3}/reject",
            auth="doctor",
            json={"reason": "Wrong patient", "note": "parity"},
        ),
        Step(
            "current-after-verify",
            "GET",
            "/sessions/{sid}/prescriptions/current",
            auth="{tok}",
            tags=("ai",),
            capture={"plan_id": lambda b: b["activePlan"]["id"], "plan_rev": lambda b: b["activePlan"]["planRevision"]},
        ),
        Step(
            "context-after-verify",
            "POST",
            "/sessions/{sid}/prescription-context",
            auth="{tok}",
            json={
                "prescription_id": "{plan_id}",
                "plan_revision": "{plan_rev}",
                "reminders": [{"medicine_name": "Metformin", "reminder_times": ["08:00", "20:00"]}],
            },
        ),
        Step(
            "context-wrong-revision",
            "POST",
            "/sessions/{sid}/prescription-context",
            auth="{tok}",
            json={"prescription_id": "{plan_id}", "plan_revision": 99},
        ),
        Step(
            "demo-upload",
            "POST",
            f"/dev/demo/patients/{SYNTH}/prescriptions",
            auth="admin",
            files=PNG_HBA1C,
            tags=("ai",),
            capture={"demo_rx": lambda b: b.get("id") or b["prescription"]["id"]},
        ),
        Step("demo-list", "GET", f"/dev/demo/patients/{SYNTH}/prescriptions", auth="admin", tags=("ai",)),
        Step(
            "demo-approve",
            "POST",
            f"/dev/demo/patients/{SYNTH}/prescriptions/{{demo_rx}}/approve",
            auth="admin",
            tags=("ai",),
        ),
        Step(
            "demo-approve-unknown",
            "POST",
            f"/dev/demo/patients/{SYNTH}/prescriptions/00000000-0000-0000-0000-000000000001/approve",
            auth="admin",
        ),
    ],
)

reports = Scenario(
    "reports",
    "Medical report upload, read, source, replacement, delete",
    [
        Step(
            "signup",
            "POST",
            "/auth/signup",
            json={**PATIENT, "phone": "9800000031"},
            capture={"tok": lambda b: b["token"]},
        ),
        Step(
            "session",
            "POST",
            "/api/v1/sessions",
            auth="{tok}",
            headers={"Idempotency-Key": "parity-rep-s1"},
            json={"speaker": "self", "locale_hint": "hi"},
            capture={"sid": lambda b: b["session_id"]},
        ),
        Step("list-empty", "GET", "/sessions/{sid}/reports", auth="{tok}"),
        Step(
            "upload-no-consent",
            "POST",
            "/sessions/{sid}/reports",
            auth="{tok}",
            files=PNG_HBA1C,
            form={"language": "en"},
        ),
        Step("upload-no-file", "POST", "/sessions/{sid}/reports", auth="{tok}", form={"report_consent": "true"}),
        Step(
            "upload-text-file",
            "POST",
            "/sessions/{sid}/reports",
            auth="{tok}",
            files=TXT_FILE,
            form={"report_consent": "true"},
        ),
        Step(
            "upload-photo",
            "POST",
            "/sessions/{sid}/reports",
            auth="{tok}",
            files=PNG_HBA1C,
            form={"report_consent": "true", "language": "en"},
            tags=("ai",),
            capture={"rep": lambda b: b.get("id") or b["report"]["id"]},
        ),
        Step(
            "upload-blank",
            "POST",
            "/sessions/{sid}/reports",
            auth="{tok}",
            files=PNG_BLANK,
            form={"report_consent": "true"},
            tags=("ai",),
            capture={"rep_blank": lambda b: b.get("id") or b["report"]["id"]},
        ),
        Step(
            "upload-pdf",
            "POST",
            "/sessions/{sid}/reports",
            auth="{tok}",
            files=PDF_TEXT,
            form={"report_consent": "true", "language": "hi"},
            tags=("ai",),
            capture={"rep_pdf": lambda b: b.get("id") or b["report"]["id"]},
        ),
        Step("list", "GET", "/sessions/{sid}/reports", auth="{tok}", tags=("ai",)),
        Step("get", "GET", "/sessions/{sid}/reports/{rep}", auth="{tok}", tags=("ai",)),
        Step("get-unknown", "GET", "/sessions/{sid}/reports/00000000-0000-0000-0000-000000000001", auth="{tok}"),
        Step("source", "GET", "/sessions/{sid}/reports/{rep}/source", auth="{tok}", tags=("binary",)),
        Step(
            "confirm-replacement",
            "POST",
            "/sessions/{sid}/reports/{rep_pdf}/confirm-replacement",
            auth="{tok}",
            tags=("ai",),
        ),
        Step("delete", "DELETE", "/sessions/{sid}/reports/{rep_blank}", auth="{tok}"),
        Step("get-deleted", "GET", "/sessions/{sid}/reports/{rep_blank}", auth="{tok}"),
        Step("list-staff-token", "GET", "/sessions/{sid}/reports", auth="admin"),
        Step("list-no-auth", "GET", "/sessions/{sid}/reports"),
    ],
)

SCENARIOS = [prescriptions, reports]
