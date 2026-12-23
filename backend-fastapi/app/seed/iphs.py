"""IPHS 2022 knowledge seed. Port of the NestJS `scripts/iphs-seed/seed-ec2.cjs` (commit bd54f35).

One-time, tenant-scoped import of the three already-indexed IPHS 2022 guideline documents (928 chunks with their
embeddings) from `iphs-2022-records.json`, the same file the NestJS tool used (its SHA-256 is checked). It does not
parse PDFs, generate embeddings, run migrations, or automatically delete destination records.

Usage (IPHS_SEED_TENANT_ID = an existing ACTIVE tenant; it must equal MOBILE_AUTH_TENANT_ID when that is set):

    python -m app.seed.iphs check                     # what is already there; readyToApply
    python -m app.seed.iphs apply                     # insert, in one transaction, after a conflict check
    python -m app.seed.iphs verify                    # the three documents are ACTIVE with all chunks embedded
    python -m app.seed.iphs remove-conflict <document-id> <checksum> [--backend-stopped]
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import sys
import uuid
from pathlib import Path
from typing import Any

import asyncpg

from app.seed._db import connect, environment

DATA_FILE = Path(__file__).resolve().parent / "iphs-2022-records.json"
DATA_SHA256 = "137c860076fed02469df0f255336ccc35dd460d179c12730bdaaefce88e6b335"
SOURCE_TENANT = "00000000-0000-0000-0000-000000000000"
SOURCE = "Ministry of Health and Family Welfare, Government of India - Indian Public Health Standards (IPHS) 2022"
EXPECTED: list[dict[str, Any]] = [
    {
        "id": "bda9c82c-3626-4eb1-b051-fb4cedcdf670",
        "title": "IPHS 2022 - CHC Guidelines",
        "checksum": "db31a48990178bcee23a9bbabb6bf18343ff5ec74340f3ec76cbe73925cee41b",
        "chunks": 295,
    },
    {
        "id": "cd70d9e2-2fb5-4dfa-9dfa-508abd58e27d",
        "title": "IPHS 2022 - SDH DH Guidelines",
        "checksum": "cea84bdee30f844e227987ed4be6f0a30967d245a44f0dc9a3835a9befe1cb71",
        "chunks": 451,
    },
    {
        "id": "69f57553-8baf-4ac8-890e-3fef8231ef0c",
        "title": "IPHS 2022 - SHC HWC UHWC Guidelines",
        "checksum": "f6756aca4729c731c62952ab8a60c9ed1b090717b9eea7255bf9187bb2fbe2ae",
        "chunks": 182,
    },
]
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
USAGE = "Usage: python -m app.seed.iphs check|apply|verify|remove-conflict [document-id checksum [--backend-stopped]]"


class SeedStoppedError(Exception):
    """fail(message) in the NestJS tool."""


def fail(message: str) -> None:
    raise SeedStoppedError(message)


def _json(value: Any) -> str:
    """JSON.stringify (compact)."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _print_json(value: Any) -> None:
    """console.log(JSON.stringify(value, null, 2))."""
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _text(value: Any) -> str | None:
    """A parameter as node-postgres sends it: text, or NULL."""
    return None if value is None else str(value)


def _rows(records: list[asyncpg.Record]) -> list[dict[str, Any]]:
    return [{k: (str(v) if isinstance(v, uuid.UUID) else v) for k, v in r.items()} for r in records]


def load_data() -> dict[str, Any]:
    buffer = DATA_FILE.read_bytes()
    actual_hash = hashlib.sha256(buffer).hexdigest()
    if actual_hash != DATA_SHA256:
        fail(f"Seed data checksum mismatch: {actual_hash}")
    data: dict[str, Any] = json.loads(buffer.decode("utf-8"))
    if data.get("format") != "vda-iphs-2022-records-v1" or data.get("sourceTenantId") != SOURCE_TENANT:
        fail("Unexpected seed data format or source tenant.")
    if (
        not isinstance(data.get("documents"), list)
        or not isinstance(data.get("chunks"), list)
        or not isinstance(data.get("embeddings"), list)
        or len(data["documents"]) != 3
    ):
        fail("Incomplete IPHS seed data.")
    docs = {d["id"]: d for d in data["documents"]}
    chunks = {c["id"]: c for c in data["chunks"]}
    if len(docs) != 3 or len(chunks) != 928 or len(data["chunks"]) != 928 or len(data["embeddings"]) != 928:
        fail("Unexpected document, chunk, or embedding count.")
    for expected in EXPECTED:
        doc = docs.get(expected["id"])
        metadata = (doc or {}).get("metadata") or {}
        if (
            not doc
            or doc.get("title") != expected["title"]
            or doc.get("checksum") != expected["checksum"]
            or doc.get("status") != "ACTIVE"
            or doc.get("tenantId") != SOURCE_TENANT
            or doc.get("source") != SOURCE
            or doc.get("version") != "2022"
            or doc.get("language") != "en"
            or doc.get("domain") != "healthcare_facilities"
            or doc.get("category") != "iphs_2022_facility_standards"
            or metadata.get("standard") != "IPHS"
            or metadata.get("standardYear") != 2022
        ):
            fail(f"Invalid source document: {expected['title']}")
        matching = [c for c in data["chunks"] if c.get("documentId") == expected["id"]]
        if len(matching) != expected["chunks"] or len({c.get("chunkIndex") for c in matching}) != expected["chunks"]:
            fail(f"Incomplete source chunks: {expected['title']}")
    for chunk in data["chunks"]:
        if (
            chunk.get("documentId") not in docs
            or chunk.get("tenantId") != SOURCE_TENANT
            or chunk.get("documentVersion") != "2022"
            or chunk.get("domain") != "healthcare_facilities"
            or chunk.get("category") != "iphs_2022_facility_standards"
            or chunk.get("source") != SOURCE
        ):
            fail(f"Invalid chunk: {chunk.get('id')}")
    embedding_chunk_ids: set[str] = set()
    for emb in data["embeddings"]:
        vector = emb.get("embedding")
        if (
            emb.get("chunkId") not in chunks
            or emb.get("chunkId") in embedding_chunk_ids
            or emb.get("embeddingModel") != "all-MiniLM-L6-v2"
            or emb.get("embeddingDimension") != 384
            or not isinstance(vector, str)
            or not vector.startswith("[")
            or not vector.endswith("]")
            or len(vector[1:-1].split(",")) != 384
        ):
            fail(f"Invalid embedding: {emb.get('id')}")
        embedding_chunk_ids.add(emb["chunkId"])
    return data


async def inspect(conn: asyncpg.Connection, tenant_id: str) -> list[dict[str, Any]]:
    tenant = await conn.fetch("SELECT id, status FROM tenants WHERE id = $1::text::uuid", tenant_id)
    if len(tenant) != 1 or tenant[0]["status"] != "ACTIVE":
        fail(f"Target tenant {tenant_id} does not exist or is not ACTIVE.")
    result = await conn.fetch(
        """
    SELECT d.id, d."tenantId" AS "tenantId", d.title, d.status, d.checksum,
           (SELECT count(*)::int FROM knowledge_chunks c WHERE c."documentId" = d.id) AS chunks,
           (SELECT count(*)::int FROM knowledge_embeddings e JOIN knowledge_chunks c ON c.id = e."chunkId" WHERE c."documentId" = d.id) AS embeddings
    FROM knowledge_documents d
    WHERE (d."tenantId" = $1::text::uuid AND (d.checksum = ANY($2::varchar[]) OR d.title = ANY($3::varchar[])))
       OR d.id = ANY($4::text[]::uuid[])
    ORDER BY d.title, d.id""",  # noqa: E501 - kept as in the NestJS tool
        tenant_id,
        [e["checksum"] for e in EXPECTED],
        [e["title"] for e in EXPECTED],
        [e["id"] for e in EXPECTED],
    )
    return _rows(result)


async def verify(conn: asyncpg.Connection, tenant_id: str) -> None:
    result = _rows(
        await conn.fetch(
            """
    SELECT d.id, d.title, d.version, d.status, d.checksum, d.source, d.domain, d.category,
           count(DISTINCT c.id)::int AS chunks, count(DISTINCT e.id)::int AS embeddings,
           count(DISTINCT c.id) FILTER (WHERE e.id IS NOT NULL AND c.content ~* '(^|[^[:alpha:]])(ECG|electrocardiogram)([^[:alpha:]]|$)')::int AS "ecgEvidenceChunks"
    FROM knowledge_documents d
    LEFT JOIN knowledge_chunks c ON c."documentId" = d.id AND c."tenantId" = d."tenantId"
    LEFT JOIN knowledge_embeddings e ON e."chunkId" = c.id
    WHERE d."tenantId" = $1::text::uuid AND d.checksum = ANY($2::varchar[])
    GROUP BY d.id ORDER BY d.title""",  # noqa: E501 - kept as in the NestJS tool
            tenant_id,
            [e["checksum"] for e in EXPECTED],
        )
    )
    by_checksum = {row["checksum"]: row for row in result}
    for expected in EXPECTED:
        row = by_checksum.get(expected["checksum"])
        if (
            not row
            or row["title"] != expected["title"]
            or row["status"] != "ACTIVE"
            or row["version"] != "2022"
            or row["source"] != SOURCE
            or row["domain"] != "healthcare_facilities"
            or row["category"] != "iphs_2022_facility_standards"
            or row["chunks"] != expected["chunks"]
            or row["embeddings"] != expected["chunks"]
        ):
            fail(f"Verification failed for {expected['title']}.")
    if not any(row["ecgEvidenceChunks"] > 0 for row in result):
        fail("No indexed ECG evidence was found in the three active IPHS documents.")
    _print_json(
        {
            "targetTenantId": tenant_id,
            "documents": result,
            "allThreeActiveAndEmbedded": True,
            "note": "ecgEvidenceChunks verifies indexed source text; run a patient ECG facility query for end-to-end "
            "resolver validation.",
        }
    )


async def insert(conn: asyncpg.Connection, data: dict[str, Any], tenant_id: str) -> None:
    # Every value is sent as text and converted by Postgres, as node-postgres does.
    for d in data["documents"]:
        await conn.execute(
            """INSERT INTO knowledge_documents
      (id, "tenantId", title, description, source, "sourceUrl", version, language, domain, category,
       role, state, district, status, "effectiveDate", "reviewDate", checksum, metadata, "createdAt", "updatedAt")
      VALUES ($1::text::uuid,$2::text::uuid,$3::text,$4::text,$5::text,$6::text,$7::text,$8::text,$9::text,$10::text,
       $11::text,$12::text,$13::text,$14::text,$15::text::timestamp,$16::text::timestamp,$17::text,$18::text::jsonb,
       $19::text::timestamp,$20::text::timestamp)""",
            *[
                _text(v)
                for v in (
                    d.get("id"),
                    tenant_id,
                    d.get("title"),
                    d.get("description"),
                    d.get("source"),
                    d.get("sourceUrl"),
                    d.get("version"),
                    d.get("language"),
                    d.get("domain"),
                    d.get("category"),
                    d.get("role"),
                    d.get("state"),
                    d.get("district"),
                    d.get("status"),
                    d.get("effectiveDate"),
                    d.get("reviewDate"),
                    d.get("checksum"),
                )
            ],
            _json(d.get("metadata")),
            _text(d.get("createdAt")),
            _text(d.get("updatedAt")),
        )
    for c in data["chunks"]:
        await conn.execute(
            """INSERT INTO knowledge_chunks
      (id, "documentId", "tenantId", "documentVersion", content, "chunkIndex", language, domain,
       category, role, state, district, source, metadata, "createdAt")
      VALUES ($1::text::uuid,$2::text::uuid,$3::text::uuid,$4::text,$5::text,$6::text::int4,$7::text,$8::text,
       $9::text,$10::text,$11::text,$12::text,$13::text,$14::text::jsonb,$15::text::timestamp)""",
            *[
                _text(v)
                for v in (
                    c.get("id"),
                    c.get("documentId"),
                    tenant_id,
                    c.get("documentVersion"),
                    c.get("content"),
                    c.get("chunkIndex"),
                    c.get("language"),
                    c.get("domain"),
                    c.get("category"),
                    c.get("role"),
                    c.get("state"),
                    c.get("district"),
                    c.get("source"),
                )
            ],
            _json(c.get("metadata")),
            _text(c.get("createdAt")),
        )
    for e in data["embeddings"]:
        await conn.execute(
            """INSERT INTO knowledge_embeddings
      (id, "chunkId", embedding, "embeddingModel", "embeddingDimension", "createdAt")
      VALUES ($1::text::uuid,$2::text::uuid,$3::text::vector,$4::text,$5::text::int4,$6::text::timestamp)""",
            *[
                _text(v)
                for v in (
                    e.get("id"),
                    e.get("chunkId"),
                    e.get("embedding"),
                    e.get("embeddingModel"),
                    e.get("embeddingDimension"),
                    e.get("createdAt"),
                )
            ],
        )
    for expected in EXPECTED:
        row = await conn.fetchrow(
            """SELECT count(DISTINCT c.id)::int AS chunks, count(DISTINCT e.id)::int AS embeddings
      FROM knowledge_documents d
      JOIN knowledge_chunks c ON c."documentId" = d.id AND c."tenantId" = d."tenantId"
      LEFT JOIN knowledge_embeddings e ON e."chunkId" = c.id
      WHERE d.id = $1::text::uuid AND d."tenantId" = $2::text::uuid AND d.status = 'ACTIVE'""",
            expected["id"],
            tenant_id,
        )
        if row is None or row["chunks"] != expected["chunks"] or row["embeddings"] != expected["chunks"]:
            fail(f"Post-insert verification failed: {expected['title']}")


async def run(argv: list[str]) -> None:
    mode, doc_id, supplied_checksum, flag = (argv + [None] * 4)[:4]
    if mode not in ("check", "apply", "verify", "remove-conflict"):
        fail(USAGE)
    env = environment()
    tenant_id = env.get("IPHS_SEED_TENANT_ID")
    if not tenant_id or not UUID_RE.match(tenant_id):
        fail("IPHS_SEED_TENANT_ID must be an existing tenant UUID.")
    assert tenant_id is not None
    if env.get("MOBILE_AUTH_TENANT_ID") and env["MOBILE_AUTH_TENANT_ID"] != tenant_id:
        fail("IPHS_SEED_TENANT_ID differs from MOBILE_AUTH_TENANT_ID.")
    data = load_data()
    conn = await connect(password_default=None)
    try:
        if mode == "check":
            existing = await inspect(conn, tenant_id)
            _print_json(
                {
                    "targetTenantId": tenant_id,
                    "sourceDocuments": [
                        {"title": e["title"], "checksum": e["checksum"], "chunks": e["chunks"]} for e in EXPECTED
                    ],
                    "existing": existing,
                    "readyToApply": len(existing) == 0,
                }
            )
            return
        if mode == "verify":
            await verify(conn, tenant_id)
            return
        if mode == "remove-conflict":
            expected = next((e for e in EXPECTED if e["checksum"] == supplied_checksum), None)
            if not UUID_RE.match(doc_id or "") or not expected:
                fail("Supply an exact conflicting document ID and one of the three expected PDF checksums.")
            assert expected is not None
            await conn.execute("BEGIN")
            found = _rows(
                await conn.fetch(
                    'SELECT id, title, status, checksum FROM knowledge_documents WHERE id = $1::text::uuid AND "tenantId" = $2::text::uuid FOR UPDATE',  # noqa: E501
                    doc_id,
                    tenant_id,
                )
            )
            row = found[0] if found else None
            if (
                not row
                or row["title"] != expected["title"]
                or row["checksum"] != supplied_checksum
                or row["status"] not in ("FAILED", "PROCESSING")
            ):
                fail(
                    "Refusing removal: ID, tenant, title, checksum, or status does not match a failed/stale IPHS "
                    "upload."
                )
            assert row is not None
            if row["status"] == "PROCESSING" and flag != "--backend-stopped":
                fail(
                    "Refusing to remove a PROCESSING record until the backend is stopped; rerun with "
                    "--backend-stopped after confirming it is stopped."
                )
            await conn.execute(
                'DELETE FROM knowledge_documents WHERE id = $1::text::uuid AND "tenantId" = $2::text::uuid AND status = $3 AND checksum = $4',  # noqa: E501
                doc_id,
                tenant_id,
                row["status"],
                supplied_checksum,
            )
            await conn.execute("COMMIT")
            print(
                _json(
                    {
                        "removed": {"id": row["id"], "title": row["title"], "status": row["status"]},
                        "note": "Only this document and its cascading chunks/embeddings were removed.",
                    }
                )
            )
            return
        await conn.execute("BEGIN")
        existing = await inspect(conn, tenant_id)
        if existing:
            fail(
                "Destination conflicts; no records were inserted. Run check and resolve exact IDs first: "
                + _json(existing)
            )
        await insert(conn, data, tenant_id)
        await conn.execute("COMMIT")
        _print_json(
            {
                "seeded": [
                    {
                        "id": e["id"],
                        "title": e["title"],
                        "chunks": e["chunks"],
                        "embeddings": e["chunks"],
                        "status": "ACTIVE",
                    }
                    for e in EXPECTED
                ],
                "targetTenantId": tenant_id,
            }
        )
    except BaseException:
        with contextlib.suppress(Exception):  # as `.catch(() => {})`
            await conn.execute("ROLLBACK")
        raise
    finally:
        await conn.close()


def main() -> None:
    try:
        asyncio.run(run(sys.argv[1:]))
    except Exception as error:
        message = str(error)
        print(f"IPHS seed stopped: {message}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
