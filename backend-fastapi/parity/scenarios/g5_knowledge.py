"""Group 5: knowledge base admin (upload, process, approve, publish, supersede, reindex, search)."""

from parity.harness import Scenario, Step

TXT = (
    b"Hypertension care at the CHC. Blood pressure should be checked at every visit. "
    b"Patients with readings above 140/90 should be referred to the medical officer. "
    b"Salt intake should be reduced and regular walking is advised."
)
TXT2 = TXT + b" Version two adds follow-up every month."
ACTIVE_DOC = "bda9c82c-3626-4eb1-b051-fb4cedcdf670"

FIELDS = {
    "title": "Parity Hypertension Note",
    "source": "Parity",
    "version": "1",
    "language": "en",
    "domain": "clinical",
    "category": "general_education",
    "state": "Haryana",
    "metadata": '{"owner":"parity"}',
}

knowledge = Scenario(
    "knowledge",
    "Knowledge document lifecycle and retrieval",
    [
        Step("list", "GET", "/admin/knowledge/documents", auth="admin"),
        Step(
            "list-filter",
            "GET",
            "/admin/knowledge/documents",
            auth="admin",
            params={"domain": "clinical", "status": "ACTIVE"},
        ),
        Step("get-active", "GET", f"/admin/knowledge/documents/{ACTIVE_DOC}", auth="admin"),
        Step("get-unknown", "GET", "/admin/knowledge/documents/00000000-0000-0000-0000-000000000001", auth="admin"),
        Step(
            "create-bad-metadata",
            "POST",
            "/admin/knowledge/documents",
            auth="admin",
            form={**FIELDS, "metadata": "{not json"},
            files={"file": ("note.txt", TXT, "text/plain")},
        ),
        Step(
            "create",
            "POST",
            "/admin/knowledge/documents",
            auth="admin",
            form=FIELDS,
            files={"file": ("note.txt", TXT, "text/plain")},
            capture={"doc": lambda b: b["id"]},
        ),
        Step(
            "create-duplicate",
            "POST",
            "/admin/knowledge/documents",
            auth="admin",
            form=FIELDS,
            files={"file": ("note.txt", TXT, "text/plain")},
        ),
        Step(
            "create-no-file",
            "POST",
            "/admin/knowledge/documents",
            auth="admin",
            json={"title": "Parity text only", "description": "Plain description used as content"},
            capture={"doc_text": lambda b: b["id"]},
        ),
        Step(
            "update",
            "PATCH",
            "/admin/knowledge/documents/{doc}",
            auth="admin",
            json={"title": "Parity Hypertension Note v1"},
        ),
        Step("process", "POST", "/admin/knowledge/documents/{doc}/process", auth="admin"),
        Step("approve", "POST", "/admin/knowledge/documents/{doc}/approve", auth="admin"),
        Step("publish", "POST", "/admin/knowledge/documents/{doc}/publish", auth="admin"),
        Step("publish-again", "POST", "/admin/knowledge/documents/{doc}/publish", auth="admin"),
        Step("approve-unprocessed", "POST", "/admin/knowledge/documents/{doc_text}/approve", auth="admin"),
        Step(
            "create-v2",
            "POST",
            "/admin/knowledge/documents",
            auth="admin",
            form={**FIELDS, "version": "2"},
            files={"file": ("note-v2.txt", TXT2, "text/plain")},
            capture={"doc2": lambda b: b["id"]},
        ),
        Step("process-v2", "POST", "/admin/knowledge/documents/{doc2}/process", auth="admin"),
        Step("approve-v2", "POST", "/admin/knowledge/documents/{doc2}/approve", auth="admin"),
        Step("publish-v2", "POST", "/admin/knowledge/documents/{doc2}/publish", auth="admin"),
        Step(
            "supersede",
            "POST",
            "/admin/knowledge/documents/{doc}/supersede",
            auth="admin",
            json={"newVersionId": "{doc2}"},
        ),
        Step("supersede-missing-id", "POST", "/admin/knowledge/documents/{doc}/supersede", auth="admin", json={}),
        Step("get-superseded", "GET", "/admin/knowledge/documents/{doc}", auth="admin"),
        Step("search", "GET", "/admin/knowledge/search", auth="admin", params={"query": "blood pressure referral"}),
        Step(
            "search-filters",
            "GET",
            "/admin/knowledge/search",
            auth="admin",
            params={
                "query": "labour room equipment",
                "domain": "clinical",
                "language": "en",
                "limit": "3",
                "minRelevanceScore": "0.2",
            },
        ),
        Step("search-hindi", "GET", "/admin/knowledge/search", auth="admin", params={"query": "रक्तचाप"}),
        *[
            Step(
                f"search-low-threshold-{i}",
                "GET",
                "/admin/knowledge/search",
                auth="admin",
                params={"query": q, "minRelevanceScore": "0.1", "limit": "5"},
                tags=("rag",),
            )
            for i, q in enumerate(
                [
                    "labour room equipment at CHC",
                    "blood pressure referral",
                    "staffing norms for a sub health centre",
                    "emergency services at district hospital",
                    "प्रसव कक्ष उपकरण",
                ],
                1,
            )
        ],
        Step("search-empty", "GET", "/admin/knowledge/search", auth="admin", params={"query": ""}),
        Step("delete", "DELETE", "/admin/knowledge/documents/{doc_text}", auth="admin"),
        Step("delete-again", "DELETE", "/admin/knowledge/documents/{doc_text}", auth="admin"),
        Step("list-no-auth", "GET", "/admin/knowledge/documents"),
        Step("reindex", "POST", "/admin/knowledge/reindex", auth="admin", tags=("slow",)),
        Step(
            "search-after-reindex",
            "GET",
            "/admin/knowledge/search",
            auth="admin",
            params={"query": "blood pressure referral"},
        ),
    ],
)

SCENARIOS = [knowledge]
