"""Tests for V1_053 ingress hardening, idempotency release, 5-state/unit contracts, and chat hydration."""

from __future__ import annotations

import io
import json
import random
import struct
import uuid
import zipfile
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from app.auth.deps import AuthContext
from app.chat.schemas import ChatMessageDTO
from app.knowledge.schemas import project_ingest_display
from app.knowledge.service import IngestService
from app.knowledge.storage import (
    DEFAULT_MAX_SOURCE_CHARS,
    MAX_DOCX_ARCHIVE_ENTRIES,
    MAX_DOCX_DOCUMENT_XML_BYTES,
    UploadValidationError,
    _validate_docx_archive,
    sanitize_filename,
    stream_and_validate_uploads_partial,
    validate_pasted_text_limit,
)
from httpx import AsyncClient
from starlette.datastructures import Headers, UploadFile
from wikime_db.repositories import (
    ConflictRepository,
    ConversationRepository,
    IdempotencyRepository,
    IngestRepository,
    MemoryRepository,
    compute_request_hash,
)

from tests.conftest import KnowledgeTestHarness


def _auth_headers(harness: KnowledgeTestHarness, user: dict[str, Any]) -> dict[str, str]:
    token = harness.issue_token(
        user_id=user["user_id"],
        email=user["email"],
        org_id=user["org_id"],
        workspace_id=user["workspace_id"],
    )
    return {"Authorization": f"Bearer {token}"}


def _make_docx(entries: dict[str, bytes], *, compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_forged_header_docx(
    xml_payload: bytes,
    *,
    forged_file_size: int = 100,
    forged_compress_size: int | None = None,
) -> bytes:
    """Build a valid ZIP stream whose local/central directory lies about file_size/compress_size."""
    filename = b"word/document.xml"
    compressor = zlib.compressobj(level=9, wbits=-zlib.MAX_WBITS)
    compressed = compressor.compress(xml_payload) + compressor.flush()
    crc = zlib.crc32(xml_payload) & 0xFFFFFFFF
    declared_comp = len(compressed) if forged_compress_size is None else forged_compress_size

    # Local file header
    lfh = struct.pack(
        "<IHHHHHIIIHH",
        0x04034B50,
        20,  # version needed
        0,  # flags
        8,  # deflate
        0,
        0,
        crc,
        declared_comp,
        forged_file_size,
        len(filename),
        0,
    )
    local_part = lfh + filename + compressed

    # Central directory header
    cdh = struct.pack(
        "<IHHHHHHIIIHHHHHII",
        0x02014B50,
        20,
        20,
        0,
        8,
        0,
        0,
        crc,
        declared_comp,
        forged_file_size,
        len(filename),
        0,
        0,
        0,
        0,
        0,
        0,
    )
    cd_part = cdh + filename
    eocd = struct.pack(
        "<IHHHHIIH",
        0x06054B50,
        0,
        0,
        1,
        1,
        len(cd_part),
        len(local_part),
        0,
    )
    return local_part + cd_part + eocd


async def _seed_review_draft(
    db_pool: asyncpg.Pool,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    title: str = "Review Draft",
    summary: str = "Summary",
    raw_text: str = "Raw body text",
) -> dict[str, Any]:
    repo = IngestRepository()
    async with db_pool.acquire() as conn:
        draft = await repo.create_draft(
            workspace_id=workspace_id,
            user_id=user_id,
            raw_text_input=raw_text,
            conn=conn,
        )
        await repo.transition_status(ingest_id=draft["id"], to_status="EXTRACTING", conn=conn)
        await repo.transition_status(ingest_id=draft["id"], to_status="ANALYZING", conn=conn)
        return await repo.save_analysis_result(
            ingest_id=draft["id"],
            proposed_title=title,
            proposed_summary=summary,
            proposed_topics=["Engineering"],
            proposed_entities=["WikiMe"],
            proposed_claims=["Claim 1"],
            conn=conn,
        )


def test_sanitize_filename_preserves_extension_when_truncated() -> None:
    long_name = ("a" * 250) + ".markdown"
    cleaned = sanitize_filename(long_name)
    assert len(cleaned) == 200
    assert cleaned.endswith(".markdown")

    # Extension itself >= 200 chars must not crash or exceed 200 chars
    huge_ext = "x." + ("e" * 250)
    cleaned_huge = sanitize_filename(huge_ext)
    assert len(cleaned_huge) == 200


def test_validate_pasted_text_limit_helper() -> None:
    validate_pasted_text_limit("a" * DEFAULT_MAX_SOURCE_CHARS)
    with pytest.raises(UploadValidationError) as exc_info:
        validate_pasted_text_limit("a" * (DEFAULT_MAX_SOURCE_CHARS + 1))
    assert exc_info.value.status_code == 413
    assert exc_info.value.code == "TEXT_TOO_LARGE"


def test_docx_zip_bomb_and_xxe_guards(tmp_path: Path) -> None:
    # 1. Compression ratio > 100:1
    high_ratio_xml = b"<w:document>" + (b"A" * 250_000) + b"</w:document>"
    p_ratio = tmp_path / "ratio.docx"
    p_ratio.write_bytes(_make_docx({"word/document.xml": high_ratio_xml}))
    with pytest.raises(UploadValidationError) as exc:
        _validate_docx_archive(path=p_ratio, original_filename="ratio.docx")
    assert exc.value.status_code == 413
    assert exc.value.code == "DOCX_ZIP_BOMB"

    # 2. Entry count > 500
    entries = {"word/document.xml": b"<w:document/>"}
    for i in range(MAX_DOCX_ARCHIVE_ENTRIES):
        entries[f"word/part_{i}.xml"] = b"<p/>"
    p_entries = tmp_path / "entries.docx"
    p_entries.write_bytes(_make_docx(entries))
    with pytest.raises(UploadValidationError) as exc:
        _validate_docx_archive(path=p_entries, original_filename="entries.docx")
    assert exc.value.status_code == 413
    assert exc.value.code == "DOCX_TOO_MANY_ENTRIES"

    # 3. Path traversal ('..') and absolute path inside ZIP
    p_trav = tmp_path / "traversal.docx"
    p_trav.write_bytes(
        _make_docx({"word/document.xml": b"<w:document/>", "../evil.xml": b"<x/>"})
    )
    with pytest.raises(UploadValidationError) as exc:
        _validate_docx_archive(path=p_trav, original_filename="traversal.docx")
    assert exc.value.status_code == 415
    assert exc.value.code == "INVALID_DOCX_PATH"

    p_abs = tmp_path / "abs.docx"
    p_abs.write_bytes(
        _make_docx({"word/document.xml": b"<w:document/>", "/etc/passwd": b"root"})
    )
    with pytest.raises(UploadValidationError) as exc:
        _validate_docx_archive(path=p_abs, original_filename="abs.docx")
    assert exc.value.status_code == 415
    assert exc.value.code == "INVALID_DOCX_PATH"

    # 4. Zero compress_size with file_size > 0
    p_zero = tmp_path / "zero.docx"
    p_zero.write_bytes(
        _make_forged_header_docx(
            b"<w:document>hi</w:document>",
            forged_file_size=128,
            forged_compress_size=0,
        )
    )
    with pytest.raises(UploadValidationError) as exc:
        _validate_docx_archive(path=p_zero, original_filename="zero.docx")
    assert exc.value.status_code == 413
    assert exc.value.code == "DOCX_ZIP_BOMB"

    # 5. Forged central directory header rejected safely during bounded streaming read
    huge_payload = b"<w:document>" + (b"x" * (MAX_DOCX_DOCUMENT_XML_BYTES + 1024)) + b"</w:document>"
    p_forged = tmp_path / "forged.docx"
    p_forged.write_bytes(_make_forged_header_docx(huge_payload, forged_file_size=50))
    with pytest.raises(UploadValidationError) as exc:
        _validate_docx_archive(path=p_forged, original_filename="forged.docx")
    assert exc.value.status_code in {413, 415}
    assert exc.value.code in {"DOCX_ARCHIVE_TOO_LARGE", "DOCX_ZIP_BOMB", "CORRUPT_DOCX"}

    # 5b. Uncompressed (1:1 ratio) word/document.xml > 20 MiB rejected with 413
    p_huge = tmp_path / "huge.docx"
    p_huge.write_bytes(
        _make_docx({"word/document.xml": huge_payload}, compression=zipfile.ZIP_STORED)
    )
    with pytest.raises(UploadValidationError) as exc:
        _validate_docx_archive(path=p_huge, original_filename="huge.docx")
    assert exc.value.status_code == 413
    assert exc.value.code == "DOCX_ARCHIVE_TOO_LARGE"

    # 6. XXE <!DOCTYPE and <!ENTITY rejected (including inside .rels & across 64 KiB boundary)
    p_doctype = tmp_path / "doctype.docx"
    p_doctype.write_bytes(
        _make_docx(
            {
                "word/document.xml": b'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><w:document/>'
            }
        )
    )
    with pytest.raises(UploadValidationError) as exc:
        _validate_docx_archive(path=p_doctype, original_filename="doctype.docx")
    assert exc.value.status_code == 415
    assert exc.value.code == "DOCX_UNSAFE_XML"

    p_rels = tmp_path / "rels.docx"
    p_rels.write_bytes(
        _make_docx(
            {
                "word/document.xml": b"<w:document/>",
                "_rels/.rels": b'<!entity evil "boom"><Relationships/>',
            }
        )
    )
    with pytest.raises(UploadValidationError) as exc:
        _validate_docx_archive(path=p_rels, original_filename="rels.docx")
    assert exc.value.status_code == 415
    assert exc.value.code == "DOCX_UNSAFE_XML"

    # Split <!ENTITY across 65536-byte chunk boundary (high-entropy ASCII avoids compression bomb ratio)
    rng = random.Random(42)
    pad = b"<w:p>" + bytes(rng.choice(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") for _ in range(65530))
    split_xml = pad + b"<!ENTITY lol 'ha'></w:p>"
    p_split = tmp_path / "split.docx"
    p_split.write_bytes(_make_docx({"word/document.xml": split_xml}))
    with pytest.raises(UploadValidationError) as exc:
        _validate_docx_archive(path=p_split, original_filename="split.docx")
    assert exc.value.status_code == 415
    assert exc.value.code == "DOCX_UNSAFE_XML"


@pytest.mark.asyncio
async def test_ingest_text_limit_magic_guards_form_limits_and_partial_batch(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
    tmp_path: Path,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    too_long = "a" * (DEFAULT_MAX_SOURCE_CHARS + 1)

    # 1. JSON 200k text cap -> 413 TEXT_TOO_LARGE
    r_json = await client.post("/api/v1/ingest", headers=headers, json={"text": too_long})
    assert r_json.status_code == 413
    assert r_json.json()["code"] == "TEXT_TOO_LARGE"

    # 2. Multipart 200k text cap -> 413 TEXT_TOO_LARGE
    r_mp = await client.post(
        "/api/v1/ingest",
        headers=headers,
        data={"text": too_long},
        files=[("files", ("note.txt", b"ok", "text/plain"))],
    )
    assert r_mp.status_code == 413
    assert r_mp.json()["code"] == "TEXT_TOO_LARGE"

    # 3. Service layer 200k text cap -> UploadValidationError(413, TEXT_TOO_LARGE)
    svc = IngestService(cfg=knowledge_harness.cfg, ai_client=knowledge_harness.ai_client)
    auth = AuthContext(
        user_id=seeded_user["user_id"],
        email=seeded_user["email"],
        display_name="Test",
        workspace_id=seeded_user["workspace_id"],
        org_id=seeded_user["org_id"],
        workspace_name="Personal",
        role="owner",
    )
    async with db_pool.acquire() as conn:
        with pytest.raises(UploadValidationError) as exc_info:
            await svc.submit_ingest(
                conn,
                auth=auth,
                text=too_long,
                title="Too big",
                staged_files=[],
                idempotency_key=None,
            )
    assert exc_info.value.status_code == 413
    assert exc_info.value.code == "TEXT_TOO_LARGE"

    # 4. %PDF- disguised as .txt/.md/.py -> 415
    for fname in ("fake.txt", "fake.md", "fake.py"):
        r_pdf = await client.post(
            "/api/v1/ingest",
            headers=headers,
            files=[("files", (fname, b"%PDF-1.7\nbody", "text/plain"))],
        )
        assert r_pdf.status_code == 415
        assert r_pdf.json()["code"] == "BINARY_CONTENT_IN_TEXT_FILE"

    # 5. Invalid UTF-8 rejected -> 415
    r_utf8 = await client.post(
        "/api/v1/ingest",
        headers=headers,
        files=[("files", ("bad.txt", b"\xff\xfe\xfd", "text/plain"))],
    )
    assert r_utf8.status_code == 415
    assert r_utf8.json()["code"] == "INVALID_TEXT_ENCODING"

    # 6. Excessive multipart fields rejected -> 413 TOO_MANY_FIELDS
    too_many_fields = {f"extra_{i}": "v" for i in range(25)}
    r_fields = await client.post(
        "/api/v1/ingest",
        headers=headers,
        data=too_many_fields,
        files=[("files", ("note.txt", b"ok", "text/plain"))],
    )
    assert r_fields.status_code == 413
    assert r_fields.json()["code"] == "TOO_MANY_FIELDS"

    # 7. Partial batch helper & opt-in endpoint keep valid files and report rejected ones
    good_up = UploadFile(
        file=io.BytesIO(b"Valid UTF-8 note"),
        filename="good.txt",
        headers=Headers({"content-type": "text/plain"}),
    )
    bad_up = UploadFile(
        file=io.BytesIO(b"%PDF-1.4\nnot text"),
        filename="disguised.txt",
        headers=Headers({"content-type": "text/plain"}),
    )
    staged, rejected = await stream_and_validate_uploads_partial(
        files=[good_up, bad_up],
        storage_root=tmp_path,
        workspace_id=seeded_user["workspace_id"],
        staging_batch_id=uuid.uuid4(),
        max_files=5,
        max_file_bytes=1024 * 1024,
        max_total_bytes=2 * 1024 * 1024,
    )
    assert len(staged) == 1
    assert staged[0].original_filename == "good.txt"
    assert len(rejected) == 1
    assert rejected[0]["filename"] == "disguised.txt"
    assert rejected[0]["code"] == "BINARY_CONTENT_IN_TEXT_FILE"

    r_partial = await client.post(
        "/api/v1/ingest",
        headers=headers,
        data={"allow_partial": "true"},
        files=[
            ("files", ("ok.txt", b"Keep this note", "text/plain")),
            ("files", ("bad.txt", b"abc\x00def", "text/plain")),
        ],
    )
    assert r_partial.status_code == 202
    body = r_partial.json()
    assert len(body["rejected_files"]) == 1
    assert body["rejected_files"][0]["filename"] == "bad.txt"
    assert body["rejected_files"][0]["code"] == "BINARY_CONTENT_IN_TEXT_FILE"


@pytest.mark.asyncio
async def test_confirm_and_resolve_idempotency_never_wedge_on_errors(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    draft = await _seed_review_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
    )
    ingest_id = draft["id"]

    # 1. confirm_draft with stale revision + Idempotency-Key -> 409 REVIEW_REVISION_CONFLICT
    #    Reusing the SAME key with the valid payload MUST succeed (not wedge as in_progress)!
    confirm_key = "confirm-retry-key"
    bad_confirm = await client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        headers={**headers, "Idempotency-Key": confirm_key},
        json={"review_revision": 99},
    )
    assert bad_confirm.status_code == 409
    assert bad_confirm.json()["code"] == "REVIEW_REVISION_CONFLICT"

    ok_confirm = await client.post(
        f"/api/v1/ingest/{ingest_id}/confirm",
        headers={**headers, "Idempotency-Key": confirm_key},
        json={"review_revision": 1},
    )
    assert ok_confirm.status_code == 202
    assert ok_confirm.json()["status"] == "INDEXING"

    # 2. confirm_draft failing on UNRESOLVED_CONFLICTS must also release key
    draft2 = await _seed_review_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
    )
    async with db_pool.acquire() as conn:
        existing = await MemoryRepository().publish_item_version(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Existing",
            summary="Existing summary",
            extracted_text="Existing text",
            conn=conn,
        )
        conflict = await ConflictRepository().create_conflict(
            ingest_id=draft2["id"],
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            existing_item_id=existing["item"]["id"],
            existing_version_id=existing["version"]["id"],
            review_revision=1,
            match_kind="HIGH_SIMILARITY",
            similarity_score=0.95,
            requires_resolution=True,
            conn=conn,
        )

    c2_key = "confirm-unresolved-key"
    c2_fail = await client.post(
        f"/api/v1/ingest/{draft2['id']}/confirm",
        headers={**headers, "Idempotency-Key": c2_key},
        json={"review_revision": 1},
    )
    assert c2_fail.status_code == 409
    assert c2_fail.json()["code"] == "UNRESOLVED_CONFLICTS"

    async with db_pool.acquire() as conn:
        leftover = await conn.fetchval(
            "SELECT COUNT(*) FROM api_idempotency_keys WHERE idempotency_key = $1;",
            c2_key,
        )
        assert leftover == 0

    # 3. resolve_conflict failing with 409 REVIEW_REVISION_CONFLICT must release key so retry works
    res_key = "resolve-retry-key"
    res_fail = await client.post(
        f"/api/v1/conflicts/{conflict['id']}/resolve",
        headers={**headers, "Idempotency-Key": res_key},
        json={"action": "KEEP_BOTH", "review_revision": 42},
    )
    assert res_fail.status_code == 409
    assert res_fail.json()["code"] == "REVIEW_REVISION_CONFLICT"

    res_ok = await client.post(
        f"/api/v1/conflicts/{conflict['id']}/resolve",
        headers={**headers, "Idempotency-Key": res_key},
        json={"action": "KEEP_BOTH", "review_revision": 1},
    )
    assert res_ok.status_code == 200
    assert res_ok.json()["status"] == "RESOLVED"

    # 4. resolve_conflict explicitly reports 409 IDEMPOTENCY_IN_PROGRESS when reservation is active
    in_prog_key = "resolve-in-progress-key"
    payload = {"action": "KEEP_BOTH", "review_revision": 1}
    req_hash = compute_request_hash(
        {
            "action": "KEEP_BOTH",
            "review_revision": 1,
            "target_scope": "memory",
            "target_assertion_id": None,
            "incoming_assertion_id": None,
            "relationship_id": None,
            "expected_version_id": None,
        }
    )
    async with db_pool.acquire() as conn:
        await IdempotencyRepository().get_or_reserve(
            user_id=seeded_user["user_id"],
            workspace_id=seeded_user["workspace_id"],
            scope=f"conflict_resolve:{conflict['id']}",
            idempotency_key=in_prog_key,
            request_hash=req_hash,
            conn=conn,
        )
    res_prog = await client.post(
        f"/api/v1/conflicts/{conflict['id']}/resolve",
        headers={**headers, "Idempotency-Key": in_prog_key},
        json=payload,
    )
    assert res_prog.status_code == 409
    assert res_prog.json()["code"] == "IDEMPOTENCY_IN_PROGRESS"


def test_project_ingest_display_five_states_and_backward_compat() -> None:
    # Backward compatible 1-3 arg calls
    assert project_ingest_display("QUEUED") == ("Parsing", "Preparing your review", False, False)
    assert project_ingest_display("AWAITING_REVIEW") == ("Review", "Ready for your review", True, False)
    assert project_ingest_display("FAILED", "boom", True) == ("Could not finish", "boom", False, True)

    # New 5-state projections
    assert project_ingest_display("QUEUED", source_state="received")[0] == "Received"
    stage, msg, can_review, can_retry = project_ingest_display(
        "QUEUED", source_state="source_searchable", enrichment_status="pending"
    )
    assert (stage, can_review, can_retry) == ("Searchable", False, False)
    assert "searchable" in msg.lower()

    stage_deg, msg_deg, _, _ = project_ingest_display(
        "QUEUED", source_state="source_searchable", enrichment_status="degraded_unknown"
    )
    assert stage_deg == "Searchable"
    assert "incomplete" in msg_deg.lower()

    assert project_ingest_display("QUEUED", source_state="organizing")[0] == "Organizing"
    assert project_ingest_display("AWAITING_REVIEW", source_state="needs_review") == (
        "Needs review",
        "Ready for your review",
        True,
        False,
    )
    assert project_ingest_display("FAILED", "parse err", True, source_state="failed") == (
        "Could not finish",
        "parse err",
        False,
        True,
    )


@pytest.mark.asyncio
async def test_assertions_deprecation_units_endpoints_and_patch_tags(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    draft = await _seed_review_draft(
        db_pool,
        workspace_id=seeded_user["workspace_id"],
        user_id=seeded_user["user_id"],
    )
    ingest_id = draft["id"]

    # 1. Deprecation header on GET /assertions
    a_resp = await client.get(f"/api/v1/ingest/{ingest_id}/assertions", headers=headers)
    assert a_resp.status_code == 200
    assert a_resp.headers.get("deprecation") == "true"

    # 2. PATCH accepts optional tags and stores normalized suggested_tags
    p_resp = await client.patch(
        f"/api/v1/ingest/{ingest_id}",
        headers=headers,
        json={"review_revision": 1, "tags": ["Alpha", "  beta  ", "alpha"]},
    )
    assert p_resp.status_code == 200
    async with db_pool.acquire() as conn:
        saved_tags = await conn.fetchval(
            "SELECT suggested_tags FROM ingest_drafts WHERE id = $1;",
            ingest_id,
        )
        assert list(saved_tags) == ["alpha", "beta"]

    # 3. GET /units returns empty cleanly before indexing, then supports decisions when seeded
    u_empty = await client.get(f"/api/v1/ingest/{ingest_id}/units", headers=headers)
    assert u_empty.status_code == 200
    assert u_empty.json() == {"ingest_id": str(ingest_id), "items": [], "total": 0}

    ws_id = seeded_user["workspace_id"]
    uid = seeded_user["user_id"]
    async with db_pool.acquire() as conn:
        mem = await MemoryRepository().publish_item_version(
            workspace_id=ws_id,
            user_id=uid,
            title="Unit Host",
            summary="Host",
            extracted_text="Host text",
            conn=conn,
        )
        item_id = mem["item"]["id"]
        ver_id = mem["version"]["id"]
        src_rev_id = await conn.fetchval(
            """
            INSERT INTO knowledge_source_revisions (
                workspace_id, user_id, ingest_id, source_kind,
                exact_text, exact_sha256
            )
            VALUES ($1, $2, $3, 'pasted_text', 'Host text', 'sha256-unit-host')
            RETURNING id;
            """,
            ws_id,
            uid,
            ingest_id,
        )
        build_id = await conn.fetchval(
            """
            INSERT INTO knowledge_index_builds (
                workspace_id, user_id, item_id, item_version_id,
                manifest_fingerprint, state
            )
            VALUES ($1, $2, $3, $4, 'fp-unit-host', 'ACTIVE')
            RETURNING id;
            """,
            ws_id,
            uid,
            item_id,
            ver_id,
        )
        await conn.execute(
            "UPDATE ingest_drafts SET item_id = $2, source_revision_id = $3 WHERE id = $1;",
            ingest_id,
            item_id,
            src_rev_id,
        )
        unit_id = await conn.fetchval(
            """
            INSERT INTO knowledge_units (
                build_id, item_id, item_version_id, source_revision_id,
                workspace_id, user_id, extraction_origin, unit_type,
                subject_scope, exact_text, publication_state, retrieval_text
            )
            VALUES (
                $1, $2, $3, $4,
                $5, $6, 'bounded_ai', 'fact',
                'self_personal', 'Original unit text', 'NEEDS_REVIEW', 'Original unit text'
            )
            RETURNING id;
            """,
            build_id,
            item_id,
            ver_id,
            src_rev_id,
            ws_id,
            uid,
        )

    u_list = await client.get(f"/api/v1/ingest/{ingest_id}/units", headers=headers)
    assert u_list.status_code == 200
    assert u_list.json()["total"] == 1
    assert u_list.json()["items"][0]["id"] == str(unit_id)

    # mark_not_personal
    d_np = await client.post(
        f"/api/v1/ingest/{ingest_id}/units/{unit_id}/decision",
        headers=headers,
        json={"action": "mark_not_personal"},
    )
    assert d_np.status_code == 200
    assert d_np.json()["subject_scope"] == "general_reference"
    assert d_np.json()["publication_state"] == "USER_CONFIRMED"

    # edit_correction
    d_edit = await client.post(
        f"/api/v1/ingest/{ingest_id}/units/{unit_id}/decision",
        headers=headers,
        json={"action": "edit_correction", "corrected_text": "Corrected unit text"},
    )
    assert d_edit.status_code == 200
    assert d_edit.json()["superseded_by_unit_id"] is not None
    assert d_edit.json()["unit"]["exact_text"] == "Corrected unit text"


@pytest.mark.asyncio
async def test_chat_hydration_hides_empty_streaming_and_clears_fallback_citations(
    client: AsyncClient,
    db_pool: asyncpg.Pool,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    conv_repo = ConversationRepository()
    now = datetime.now(UTC)

    # Verify ChatMessageDTO exposes client_request_id
    dto = ChatMessageDTO(
        id=uuid.uuid4(),
        role="user",
        content="hi",
        timestamp=now,
        created_at=now,
        client_request_id="req-123",
    )
    assert dto.client_request_id == "req-123"

    async with db_pool.acquire() as conn:
        conv = await conv_repo.create_conversation(
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            title="Hydration Test",
            now=now,
            conn=conn,
        )
        await conv_repo.append_message(
            conversation_id=conv["id"],
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            role="user",
            content="Hello",
            status="completed",
            client_request_id="turn-1",
            now=now,
            conn=conn,
        )
        # Ghost empty streaming placeholder row
        await conv_repo.append_message(
            conversation_id=conv["id"],
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            role="assistant",
            content="",
            status="streaming",
            client_request_id="turn-1:assistant",
            now=now + timedelta(microseconds=1),
            conn=conn,
        )
        # Completed fallback answer with stale citation that replay must clear
        await conv_repo.append_message(
            conversation_id=conv["id"],
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            role="user",
            content="Fallback q",
            status="completed",
            client_request_id="turn-2",
            now=now + timedelta(seconds=1),
            conn=conn,
        )
        await conv_repo.append_message(
            conversation_id=conv["id"],
            workspace_id=seeded_user["workspace_id"],
            user_id=seeded_user["user_id"],
            role="assistant",
            content="Outside notes answer",
            status="completed",
            citations=[{"item_id": str(uuid.uuid4()), "title": "Stale"}],
            retrieval_metadata={"knowledge_status": "general_fallback"},
            client_request_id="turn-2:assistant",
            now=now + timedelta(seconds=1, microseconds=1),
            conn=conn,
        )

    # 1. GET conversation hides empty streaming placeholder and exposes client_request_id
    resp = await client.get(f"/api/v1/conversations/{conv['id']}", headers=headers)
    assert resp.status_code == 200
    messages = resp.json()["messages"]
    assert all(
        not (m["status"] == "streaming" and m["content"] == "") for m in messages
    )
    assert any(m["client_request_id"] == "turn-1" for m in messages)

    # 2. Replay of general_fallback message clears citations
    replay = await client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "conversation_id": str(conv["id"]),
            "query": "Fallback q",
            "client_request_id": "turn-2",
        },
    )
    assert replay.status_code == 200
    events = []
    cur_evt = "message"
    cur_data: list[str] = []
    for line in replay.text.splitlines():
        if not line:
            if cur_data:
                events.append((cur_evt, json.loads("\n".join(cur_data))))
            cur_evt = "message"
            cur_data = []
        elif line.startswith("event:"):
            cur_evt = line[6:].strip()
        elif line.startswith("data:"):
            cur_data.append(line[5:].lstrip())
    assert not any(name == "citation" for name, _ in events)


@pytest.mark.asyncio
async def test_partial_multi_source_batch_rejects_excess_files_per_file(
    client: AsyncClient,
    seeded_user: dict[str, Any],
    knowledge_harness: KnowledgeTestHarness,
) -> None:
    headers = _auth_headers(knowledge_harness, seeded_user)
    max_files = knowledge_harness.cfg.MAX_UPLOAD_FILES
    files = [
        ("files", (f"note_{i}.txt", f"Valid note {i}".encode(), "text/plain"))
        for i in range(max_files + 1)
    ]

    resp = await client.post(
        "/api/v1/ingest",
        headers=headers,
        data={"multi_source_batch": "true", "allow_partial": "true"},
        files=files,
    )
    assert resp.status_code == 202
    body = resp.json()
    assert len(body["items"]) == max_files
    assert len(body["rejected_files"]) == 1
    assert body["rejected_files"][0]["filename"] == f"note_{max_files}.txt"
    assert body["rejected_files"][0]["code"] == "TOO_MANY_FILES"
