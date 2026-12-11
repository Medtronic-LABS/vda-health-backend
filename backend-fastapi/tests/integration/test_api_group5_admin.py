"""Knowledge document lifecycle (group 5) on the parity database. The old admin service has no Jest spec; these pin the
behaviour the golden replay showed, including the TypeORM quirks (known-quirks Q24)."""

from __future__ import annotations

import secrets
import uuid

import httpx
import pytest
from sqlalchemy import text

from app.core.db import sessionmaker

ADMIN = {"Authorization": "Bearer dev-token:admin"}
BASE = "/api/v1/admin/knowledge/documents"


@pytest.fixture
async def cleanup() -> list[str]:
    ids: list[str] = []
    yield ids
    async with sessionmaker()() as db:
        for doc_id in ids:
            await db.execute(text("DELETE FROM knowledge_documents WHERE id = :id"), {"id": uuid.UUID(doc_id)})
        await db.commit()


def note(tag: str) -> bytes:
    return (
        f"Integration note {tag}. Blood pressure should be checked at every visit. "
        "Patients with high readings should be referred to the medical officer."
    ).encode()


async def test_document_lifecycle(client: httpx.AsyncClient, cleanup: list[str]) -> None:
    tag = secrets.token_hex(4)
    r = await client.post(
        BASE,
        headers=ADMIN,
        data={"title": f"IT {tag}", "language": "en", "metadata": '{"owner":"it"}'},
        files={"file": ("note.txt", note(tag), "text/plain")},
    )
    assert r.status_code == 201, r.text
    created = r.json()
    cleanup.append(created["id"])
    # TypeORM returns the object saved before processing ran: status stays UPLOADED (Q24)
    assert created["status"] == "UPLOADED"
    assert list(created)[-3:] == ["id", "createdAt", "updatedAt"]
    assert created["metadata"]["owner"] == "it" and created["metadata"]["rawContent"].startswith("Integration note")

    stored = (await client.get(f"{BASE}/{created['id']}", headers=ADMIN)).json()
    assert stored["status"] == "REVIEW_REQUIRED"
    assert stored["chunks"] and len(stored["chunks"][0]["embedding"]["embedding"]) == 384

    dup = await client.post(BASE, headers=ADMIN, files={"file": ("note.txt", note(tag), "text/plain")})
    assert dup.status_code == 409

    patched = (await client.patch(f"{BASE}/{created['id']}", headers=ADMIN, json={"title": "Renamed", "x": 1})).json()
    assert patched["title"] == "Renamed" and patched["x"] == 1  # unknown keys are echoed (Q24)

    for step, status in (("approve", "APPROVED"), ("publish", "ACTIVE")):
        r = await client.post(f"{BASE}/{created['id']}/{step}", headers=ADMIN)
        assert r.status_code == 201 and r.json()["status"] == status
    again = await client.post(f"{BASE}/{created['id']}/publish", headers=ADMIN)
    assert again.json()["error"]["detail"]["message"] == "Only approved documents can be published."

    sup = await client.post(f"{BASE}/{created['id']}/supersede", headers=ADMIN, json={"newVersionId": "v2"})
    assert sup.json()["status"] == "SUPERSEDED" and sup.json()["metadata"]["supersededBy"] == "v2"

    gone = await client.delete(f"{BASE}/{created['id']}", headers=ADMIN)
    assert gone.json() == {"status": "DELETED", "id": created["id"]}
    assert (await client.get(f"{BASE}/{created['id']}", headers=ADMIN)).status_code == 404


async def test_bad_metadata_and_text_only_documents(client: httpx.AsyncClient, cleanup: list[str]) -> None:
    bad = await client.post(BASE, headers=ADMIN, data={"title": "x", "metadata": "{not json"})
    assert bad.status_code == 400
    assert bad.json()["error"]["detail"]["message"] == "metadata must be valid JSON."

    plain = (
        await client.post(BASE, headers=ADMIN, json={"title": "IT plain", "description": "Short description."})
    ).json()
    cleanup.append(plain["id"])
    assert plain["checksum"] is None and plain["source"] == "Admin Upload" and plain["version"] == "unspecified"

    empty = (await client.post(BASE, headers=ADMIN, json={"title": "IT empty"})).json()
    cleanup.append(empty["id"])
    failed = await client.post(f"{BASE}/{empty['id']}/process", headers=ADMIN)
    assert failed.status_code == 400
    assert failed.json()["error"]["detail"]["message"] == "Ingestion failed: Document contains no indexable text."
    assert (await client.get(f"{BASE}/{empty['id']}", headers=ADMIN)).json()["status"] == "FAILED"
