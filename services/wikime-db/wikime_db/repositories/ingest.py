"""Repository for ingest_drafts and upload_sources state transitions and queries."""

from __future__ import annotations

import contextlib
import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

import asyncpg

from wikime_db.repositories._base import (
    as_uuid,
    borrow_conn,
    decode_jsonb,
    encode_jsonb,
    utc_now,
)

VALID_DRAFT_TRANSITIONS: dict[str, frozenset[str]] = {
    "QUEUED": frozenset({"EXTRACTING", "FAILED", "DISCARDED"}),
    "EXTRACTING": frozenset({"ANALYZING", "FAILED", "DISCARDED"}),
    "ANALYZING": frozenset({"AWAITING_REVIEW", "FAILED", "DISCARDED"}),
    "AWAITING_REVIEW": frozenset({"AWAITING_REVIEW", "INDEXING", "FAILED", "DISCARDED"}),
    "INDEXING": frozenset({"INDEXED", "AWAITING_REVIEW", "FAILED", "DISCARDED"}),
    "FAILED": frozenset({"QUEUED", "DISCARDED"}),
    "INDEXED": frozenset(),
    "DISCARDED": frozenset(),
}

ACTIVE_DRAFT_STATUSES: tuple[str, ...] = (
    "QUEUED",
    "EXTRACTING",
    "ANALYZING",
    "AWAITING_REVIEW",
    "INDEXING",
)

VALID_SOURCE_STATES: frozenset[str] = frozenset(
    {"received", "source_searchable", "organizing", "needs_review", "failed"}
)
VALID_ENRICHMENT_STATUSES: frozenset[str] = frozenset(
    {"pending", "running", "completed", "degraded_unknown", "skipped", "failed"}
)
VALID_EXTRACTION_COMPLETENESS: frozenset[str] = frozenset(
    {"complete", "partial", "failed"}
)
MAX_SUGGESTED_TAGS = 10
_WS_RE = re.compile(r"\s+")


def _normalize_suggested_tags(tags: Sequence[str]) -> list[str]:
    """Strip, collapse whitespace, lowercase, dedupe preserving order, and cap at 10."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        if not isinstance(raw, str):
            raise TypeError("Suggested tags must be strings.")
        cleaned = _WS_RE.sub(" ", raw.strip()).lower()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
        if len(out) >= MAX_SUGGESTED_TAGS:
            break
    return out


class InvalidDraftTransitionError(ValueError):
    """Raised when an ingest_drafts status transition violates the state machine."""


class RevisionConflictError(RuntimeError):
    """Raised when optimistic concurrency on ingest_drafts.review_revision fails."""

    def __init__(self, message: str, latest_draft: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.latest_draft = latest_draft


def _row_to_draft(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    for json_field, fallback in (
        ("proposed_topics", []),
        ("proposed_entities", []),
        ("proposed_claims", []),
        ("warnings", []),
        ("needs_review_reasons", []),
    ):
        data[json_field] = decode_jsonb(data.get(json_field), default=fallback)
    raw_tags = data.get("suggested_tags")
    data["suggested_tags"] = list(raw_tags) if raw_tags is not None else []
    return data


def _row_to_source(row: asyncpg.Record) -> dict[str, Any]:
    data = dict(row)
    data["extraction_metadata"] = decode_jsonb(
        data.get("extraction_metadata"), default={}
    )
    data["unreadable_pages"] = decode_jsonb(
        data.get("unreadable_pages"), default=[]
    )
    data["extraction_warnings"] = decode_jsonb(
        data.get("extraction_warnings"), default=[]
    )
    return data


async def _load_draft_sources(
    db: asyncpg.Connection,
    ingest_id: uuid.UUID,
) -> list[dict[str, Any]]:
    rows = await db.fetch(
        """
        SELECT * FROM upload_sources
        WHERE ingest_id = $1 AND deleted_at IS NULL
        ORDER BY created_at ASC;
        """,
        ingest_id,
    )
    return [_row_to_source(s) for s in rows]


class IngestRepository:
    """Data access for ingest_drafts and upload_sources."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool

    async def create_draft(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        raw_text_input: str | None = None,
        sources: Sequence[Mapping[str, Any]] = (),
        source_revision_id: uuid.UUID | str | None = None,
        conversation_id: uuid.UUID | str | None = None,
        expires_in_days: int = 7,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Create a QUEUED ingest draft and associated upload_sources."""
        ts = utc_now(now)
        expires_at = ts + timedelta(days=expires_in_days)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        src_rev_id = as_uuid(source_revision_id) if source_revision_id is not None else None
        conv_id = as_uuid(conversation_id) if conversation_id is not None else None

        async with borrow_conn(self._pool, conn) as db:
            draft_row = await db.fetchrow(
                """
                INSERT INTO ingest_drafts (
                    workspace_id, user_id, status, review_revision,
                    raw_text_input, source_revision_id, conversation_id,
                    expires_at, created_at, updated_at
                )
                VALUES ($1, $2, 'QUEUED', 1, $3, $4, $5, $6, $7, $7)
                RETURNING *;
                """,
                ws_id,
                uid,
                raw_text_input,
                src_rev_id,
                conv_id,
                expires_at,
                ts,
            )
            assert draft_row is not None
            draft = _row_to_draft(draft_row)

            inserted_sources: list[dict[str, Any]] = []
            for src in sources:
                src_row = await db.fetchrow(
                    """
                    INSERT INTO upload_sources (
                        ingest_id, workspace_id, user_id, source_kind,
                        original_filename, declared_mime, detected_mime,
                        byte_size, sha256_hash, storage_key,
                        page_count, char_count, extraction_status,
                        extraction_metadata, expires_at, created_at
                    )
                    VALUES (
                        $1, $2, $3, $4,
                        $5, $6, $7,
                        $8, $9, $10,
                        $11, $12, $13,
                        $14::jsonb, $15, $16
                    )
                    RETURNING *;
                    """,
                    draft["id"],
                    ws_id,
                    uid,
                    src["source_kind"],
                    src.get("original_filename"),
                    src.get("declared_mime"),
                    src.get("detected_mime"),
                    int(src.get("byte_size", 0)),
                    src["sha256_hash"],
                    src.get("storage_key"),
                    src.get("page_count"),
                    int(src.get("char_count", 0)),
                    src.get("extraction_status", "PENDING"),
                    encode_jsonb(src.get("extraction_metadata"), default={}),
                    src.get("expires_at", expires_at),
                    ts,
                )
                if src_row is not None:
                    inserted_sources.append(_row_to_source(src_row))

            draft["sources"] = inserted_sources
            return draft

    async def create_batch_with_separate_sources(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        sources: Sequence[Mapping[str, Any]],
        conversation_id: uuid.UUID | str | None = None,
        rejected_files: Sequence[Any] = (),
        expires_in_days: int = 7,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Create one ingest_batches row and N independent ingest_drafts (never concatenating sources)."""
        ts = utc_now(now)
        expires_at = ts + timedelta(days=expires_in_days)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        conv_id = as_uuid(conversation_id) if conversation_id is not None else None

        async with borrow_conn(self._pool, conn) as db:
            tx = contextlib.nullcontext() if db.is_in_transaction() else db.transaction()
            async with tx:
                batch_row = await db.fetchrow(
                    """
                    INSERT INTO ingest_batches (
                        workspace_id, user_id, conversation_id,
                        source_count, rejected_files_json,
                        created_at, updated_at
                    )
                    VALUES ($1, $2, $3, $4, $5::jsonb, $6, $6)
                    RETURNING id;
                    """,
                    ws_id,
                    uid,
                    conv_id,
                    len(sources),
                    encode_jsonb(list(rejected_files), default=[]),
                    ts,
                )
                assert batch_row is not None
                batch_id: uuid.UUID = batch_row["id"]

                drafts: list[dict[str, Any]] = []
                for src in sources:
                    source_kind = src.get("source_kind") or (
                        "file" if src.get("original_filename") or src.get("storage_key") else "pasted_text"
                    )
                    raw_text = src.get("raw_text_input")
                    suggested_tags = (
                        _normalize_suggested_tags(src["suggested_tags"])
                        if src.get("suggested_tags") is not None
                        else []
                    )
                    src_rev_id = (
                        as_uuid(src["source_revision_id"])
                        if src.get("source_revision_id") is not None
                        else None
                    )
                    draft_row = await db.fetchrow(
                        """
                        INSERT INTO ingest_drafts (
                            workspace_id, user_id, batch_id, status, review_revision,
                            source_state, enrichment_status, suggested_tags,
                            raw_text_input, source_revision_id, conversation_id,
                            expires_at, created_at, updated_at
                        )
                        VALUES (
                            $1, $2, $3, 'QUEUED', 1,
                            'received', 'pending', $4::text[],
                            $5, $6, $7,
                            $8, $9, $9
                        )
                        RETURNING *;
                        """,
                        ws_id,
                        uid,
                        batch_id,
                        suggested_tags,
                        raw_text,
                        src_rev_id,
                        conv_id,
                        expires_at,
                        ts,
                    )
                    assert draft_row is not None
                    draft = _row_to_draft(draft_row)

                    inserted_sources: list[dict[str, Any]] = []
                    if src.get("sha256_hash") is not None:
                        completeness = src.get("extraction_completeness", "complete")
                        if completeness not in VALID_EXTRACTION_COMPLETENESS:
                            raise ValueError(
                                f"Invalid extraction_completeness: {completeness}"
                            )
                        src_row = await db.fetchrow(
                            """
                            INSERT INTO upload_sources (
                                ingest_id, workspace_id, user_id, source_kind,
                                original_filename, declared_mime, detected_mime,
                                byte_size, sha256_hash, storage_key,
                                page_count, char_count, extraction_status,
                                extraction_completeness, extracted_page_count,
                                unreadable_pages, extraction_warnings,
                                extractor_engine, extraction_metadata,
                                expires_at, created_at
                            )
                            VALUES (
                                $1, $2, $3, $4,
                                $5, $6, $7,
                                $8, $9, $10,
                                $11, $12, $13,
                                $14, $15,
                                $16::jsonb, $17::jsonb,
                                $18, $19::jsonb,
                                $20, $21
                            )
                            RETURNING *;
                            """,
                            draft["id"],
                            ws_id,
                            uid,
                            source_kind,
                            src.get("original_filename"),
                            src.get("declared_mime"),
                            src.get("detected_mime"),
                            int(src.get("byte_size", 0)),
                            src["sha256_hash"],
                            src.get("storage_key"),
                            src.get("page_count"),
                            int(src.get("char_count", len(raw_text) if isinstance(raw_text, str) else 0)),
                            src.get("extraction_status", "PENDING"),
                            completeness,
                            src.get("extracted_page_count"),
                            encode_jsonb(list(src.get("unreadable_pages") or ()), default=[]),
                            encode_jsonb(list(src.get("extraction_warnings") or ()), default=[]),
                            src.get("extractor_engine"),
                            encode_jsonb(src.get("extraction_metadata"), default={}),
                            src.get("expires_at", expires_at),
                            ts,
                        )
                        if src_row is not None:
                            inserted_sources.append(_row_to_source(src_row))
                    elif source_kind == "file":
                        raise ValueError(
                            "File sources in create_batch_with_separate_sources require sha256_hash."
                        )

                    draft["sources"] = inserted_sources
                    drafts.append(draft)

                return {"batch_id": batch_id, "drafts": drafts}

    async def transition_source_state(
        self,
        ingest_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_state: str,
        *,
        enrichment_status: str | None = None,
        needs_review_reasons: Sequence[Any] | None = None,
        suggested_tags: Sequence[str] | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Update three-layer UX source_state and optional enrichment/review/tag fields."""
        if source_state not in VALID_SOURCE_STATES:
            raise ValueError(f"Invalid source_state: {source_state}")
        if enrichment_status is not None and enrichment_status not in VALID_ENRICHMENT_STATUSES:
            raise ValueError(f"Invalid enrichment_status: {enrichment_status}")

        iid = as_uuid(ingest_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)
        reasons_json = (
            encode_jsonb(list(needs_review_reasons), default=[])
            if needs_review_reasons is not None
            else None
        )
        norm_tags = (
            _normalize_suggested_tags(suggested_tags)
            if suggested_tags is not None
            else None
        )

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                UPDATE ingest_drafts
                SET source_state = $4,
                    enrichment_status = COALESCE($5, enrichment_status),
                    needs_review_reasons = COALESCE($6::jsonb, needs_review_reasons),
                    suggested_tags = COALESCE($7::text[], suggested_tags),
                    updated_at = $8
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                RETURNING *;
                """,
                iid,
                ws_id,
                uid,
                source_state,
                enrichment_status,
                reasons_json,
                norm_tags,
                ts,
            )
            return _row_to_draft(row) if row is not None else None

    async def update_draft_suggested_tags(
        self,
        ingest_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        tags: Sequence[str],
        *,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Replace editable suggested_tags (deduped, lowercased, stripped, max 10)."""
        iid = as_uuid(ingest_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)
        norm_tags = _normalize_suggested_tags(tags)

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                UPDATE ingest_drafts
                SET suggested_tags = $4::text[],
                    updated_at = $5
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                RETURNING *;
                """,
                iid,
                ws_id,
                uid,
                norm_tags,
                ts,
            )
            return _row_to_draft(row) if row is not None else None

    async def update_source_completeness(
        self,
        source_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        *,
        extraction_completeness: str,
        extracted_page_count: int | None = None,
        unreadable_pages: Sequence[Any] = (),
        extraction_warnings: Sequence[Any] = (),
        extractor_engine: str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Update per-source extraction completeness and page-level warnings (tenant-scoped)."""
        if extraction_completeness not in VALID_EXTRACTION_COMPLETENESS:
            raise ValueError(
                f"Invalid extraction_completeness: {extraction_completeness}"
            )
        if extracted_page_count is not None and int(extracted_page_count) < 0:
            raise ValueError("extracted_page_count must be >= 0.")

        sid = as_uuid(source_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                UPDATE upload_sources
                SET extraction_completeness = $4,
                    extracted_page_count = COALESCE($5, extracted_page_count),
                    unreadable_pages = $6::jsonb,
                    extraction_warnings = $7::jsonb,
                    extractor_engine = COALESCE($8, extractor_engine)
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                RETURNING *;
                """,
                sid,
                ws_id,
                uid,
                extraction_completeness,
                int(extracted_page_count) if extracted_page_count is not None else None,
                encode_jsonb(list(unreadable_pages), default=[]),
                encode_jsonb(list(extraction_warnings), default=[]),
                extractor_engine,
            )
            return _row_to_source(row) if row is not None else None

    async def get_draft(
        self,
        *,
        ingest_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Fetch an ingest draft and its upload_sources scoped to tenant+user."""
        iid = as_uuid(ingest_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                SELECT * FROM ingest_drafts
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3;
                """,
                iid,
                ws_id,
                uid,
            )
            if row is None:
                return None

            draft = _row_to_draft(row)
            draft["sources"] = await _load_draft_sources(db, iid)
            return draft

    async def list_drafts(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        status_filter: str = "active",
        conversation_id: uuid.UUID | str | None = None,
        limit: int = 50,
        offset: int = 0,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """List ingest drafts for a workspace+user filtered by active, failed, or all."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        conv_id = as_uuid(conversation_id) if conversation_id is not None else None
        filter_key = (status_filter or "active").lower()

        if filter_key == "active":
            statuses = list(ACTIVE_DRAFT_STATUSES)
        elif filter_key == "failed":
            statuses = ["FAILED"]
        elif filter_key == "all":
            statuses = None
        else:
            raise ValueError(f"Unsupported status_filter: {status_filter}")

        async with borrow_conn(self._pool, conn) as db:
            if statuses is not None and conv_id is not None:
                rows = await db.fetch(
                    """
                    SELECT * FROM ingest_drafts
                    WHERE workspace_id = $1
                      AND user_id = $2
                      AND status = ANY($3::text[])
                      AND conversation_id = $4
                    ORDER BY updated_at DESC
                    LIMIT $5 OFFSET $6;
                    """,
                    ws_id,
                    uid,
                    statuses,
                    conv_id,
                    max(1, int(limit)),
                    max(0, int(offset)),
                )
            elif statuses is not None:
                rows = await db.fetch(
                    """
                    SELECT * FROM ingest_drafts
                    WHERE workspace_id = $1
                      AND user_id = $2
                      AND status = ANY($3::text[])
                    ORDER BY updated_at DESC
                    LIMIT $4 OFFSET $5;
                    """,
                    ws_id,
                    uid,
                    statuses,
                    max(1, int(limit)),
                    max(0, int(offset)),
                )
            elif conv_id is not None:
                rows = await db.fetch(
                    """
                    SELECT * FROM ingest_drafts
                    WHERE workspace_id = $1
                      AND user_id = $2
                      AND conversation_id = $3
                    ORDER BY updated_at DESC
                    LIMIT $4 OFFSET $5;
                    """,
                    ws_id,
                    uid,
                    conv_id,
                    max(1, int(limit)),
                    max(0, int(offset)),
                )
            else:
                rows = await db.fetch(
                    """
                    SELECT * FROM ingest_drafts
                    WHERE workspace_id = $1 AND user_id = $2
                    ORDER BY updated_at DESC
                    LIMIT $3 OFFSET $4;
                    """,
                    ws_id,
                    uid,
                    max(1, int(limit)),
                    max(0, int(offset)),
                )

            drafts = [_row_to_draft(row) for row in rows]
            if not drafts:
                return []

            draft_ids = [d["id"] for d in drafts]
            source_rows = await db.fetch(
                """
                SELECT * FROM upload_sources
                WHERE ingest_id = ANY($1::uuid[]) AND deleted_at IS NULL
                ORDER BY created_at ASC;
                """,
                draft_ids,
            )
            by_ingest: dict[uuid.UUID, list[dict[str, Any]]] = {}
            for s in source_rows:
                by_ingest.setdefault(s["ingest_id"], []).append(_row_to_source(s))
            for draft in drafts:
                draft["sources"] = by_ingest.get(draft["id"], [])
            return drafts

    async def attach_source_revision(
        self,
        *,
        ingest_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        expected_review_revision: int | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Atomically bind a new source_revision_id, advance review_revision, and clear stale analysis pointers."""
        iid = as_uuid(ingest_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        src_rev_id = as_uuid(source_revision_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db:
            tx = contextlib.nullcontext() if db.is_in_transaction() else db.transaction()
            async with tx:
                current = await db.fetchrow(
                    """
                    SELECT * FROM ingest_drafts
                    WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                    FOR UPDATE;
                    """,
                    iid,
                    ws_id,
                    uid,
                )
                if current is None:
                    raise LookupError(f"Ingest draft {iid} not found.")
                if current["status"] in {"INDEXED", "DISCARDED"}:
                    raise InvalidDraftTransitionError(
                        f"Cannot attach source revision to draft in status {current['status']}."
                    )
                if (
                    expected_review_revision is not None
                    and int(current["review_revision"]) != int(expected_review_revision)
                ):
                    raise RevisionConflictError(
                        f"Stale review_revision: expected {expected_review_revision}, "
                        f"current {current['review_revision']}.",
                        latest_draft=_row_to_draft(current),
                    )

                updated = await db.fetchrow(
                    """
                    UPDATE ingest_drafts
                    SET source_revision_id = $2,
                        review_revision = review_revision + 1,
                        analyzed_source_revision_id = NULL,
                        analyzed_manifest_fingerprint = NULL,
                        analyzed_knowledge_revision = NULL,
                        updated_at = $3
                    WHERE id = $1
                    RETURNING *;
                    """,
                    iid,
                    src_rev_id,
                    ts,
                )
                assert updated is not None

                await db.execute(
                    """
                    UPDATE conflicts
                    SET resolution_status = 'SUPERSEDED_BY_EDIT',
                        updated_at = $2
                    WHERE ingest_id = $1
                      AND review_revision < $3
                      AND resolution_status = 'PENDING';
                    """,
                    iid,
                    ts,
                    updated["review_revision"],
                )
                return _row_to_draft(updated)

    async def transition_status(
        self,
        *,
        ingest_id: uuid.UUID | str,
        to_status: str,
        expected_review_revision: int | None = None,
        expected_source_revision_id: uuid.UUID | str | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Transition ingest_drafts.status validating the state machine and optional revision guards."""
        iid = as_uuid(ingest_id)
        exp_source_rev = (
            as_uuid(expected_source_revision_id)
            if expected_source_revision_id is not None
            else None
        )
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db:
            tx = contextlib.nullcontext() if db.is_in_transaction() else db.transaction()
            async with tx:
                current = await db.fetchrow(
                    "SELECT * FROM ingest_drafts WHERE id = $1 FOR UPDATE;",
                    iid,
                )
                if current is None:
                    raise LookupError(f"Ingest draft {iid} not found.")
                if (
                    expected_review_revision is not None
                    and int(current["review_revision"]) != int(expected_review_revision)
                ):
                    raise RevisionConflictError(
                        f"Stale review_revision: expected {expected_review_revision}, "
                        f"current {current['review_revision']}.",
                        latest_draft=_row_to_draft(current),
                    )
                if (
                    exp_source_rev is not None
                    and current["source_revision_id"] != exp_source_rev
                ):
                    raise RevisionConflictError(
                        f"Stale source_revision_id: expected {exp_source_rev}, "
                        f"current {current['source_revision_id']}.",
                        latest_draft=_row_to_draft(current),
                    )

                from_status = current["status"]
                allowed = VALID_DRAFT_TRANSITIONS.get(from_status, frozenset())
                if to_status not in allowed:
                    raise InvalidDraftTransitionError(
                        f"Invalid ingest_drafts transition: {from_status} -> {to_status}."
                    )

                updated = await db.fetchrow(
                    """
                    UPDATE ingest_drafts
                    SET status = $2, updated_at = $3
                    WHERE id = $1
                    RETURNING *;
                    """,
                    iid,
                    to_status,
                    ts,
                )
                assert updated is not None
                return _row_to_draft(updated)

    async def save_analysis_result(
        self,
        *,
        ingest_id: uuid.UUID | str,
        proposed_title: str,
        proposed_summary: str,
        proposed_topics: Sequence[str] = (),
        proposed_entities: Sequence[str] = (),
        proposed_claims: Sequence[Any] = (),
        warnings: Sequence[Any] = (),
        item_id: uuid.UUID | str | None = None,
        item_version_id: uuid.UUID | str | None = None,
        expected_review_revision: int | None = None,
        expected_source_revision_id: uuid.UUID | str | None = None,
        analyzed_source_revision_id: uuid.UUID | str | None = None,
        analyzed_manifest_fingerprint: str | None = None,
        analyzed_knowledge_revision: int | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Persist extraction & summarization output and move draft to AWAITING_REVIEW."""
        iid = as_uuid(ingest_id)
        exp_source_rev = (
            as_uuid(expected_source_revision_id)
            if expected_source_revision_id is not None
            else None
        )
        ana_source_rev = (
            as_uuid(analyzed_source_revision_id)
            if analyzed_source_revision_id is not None
            else None
        )
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db:
            tx = contextlib.nullcontext() if db.is_in_transaction() else db.transaction()
            async with tx:
                current = await db.fetchrow(
                    "SELECT * FROM ingest_drafts WHERE id = $1 FOR UPDATE;",
                    iid,
                )
                if current is None:
                    raise LookupError(f"Ingest draft {iid} not found.")
                if (
                    expected_review_revision is not None
                    and int(current["review_revision"]) != int(expected_review_revision)
                ):
                    raise RevisionConflictError(
                        f"Stale review_revision: expected {expected_review_revision}, "
                        f"current {current['review_revision']}.",
                        latest_draft=_row_to_draft(current),
                    )
                if (
                    exp_source_rev is not None
                    and current["source_revision_id"] != exp_source_rev
                ):
                    raise RevisionConflictError(
                        f"Stale source_revision_id: expected {exp_source_rev}, "
                        f"current {current['source_revision_id']}.",
                        latest_draft=_row_to_draft(current),
                    )
                if (
                    current["source_revision_id"] is not None
                    and ana_source_rev is not None
                    and current["source_revision_id"] != ana_source_rev
                ):
                    raise RevisionConflictError(
                        f"Analyzed source_revision_id {ana_source_rev} does not match "
                        f"current draft source_revision_id {current['source_revision_id']}.",
                        latest_draft=_row_to_draft(current),
                    )
                if current["status"] not in {"ANALYZING", "EXTRACTING", "QUEUED"}:
                    raise InvalidDraftTransitionError(
                        f"Cannot save analysis result from status {current['status']}."
                    )

                row = await db.fetchrow(
                    """
                    UPDATE ingest_drafts
                    SET status = 'AWAITING_REVIEW',
                        proposed_title = $2,
                        proposed_summary = $3,
                        proposed_topics = $4::jsonb,
                        proposed_entities = $5::jsonb,
                        proposed_claims = $6::jsonb,
                        warnings = $7::jsonb,
                        item_id = COALESCE($8, item_id),
                        item_version_id = COALESCE($9, item_version_id),
                        analyzed_source_revision_id = COALESCE($10, analyzed_source_revision_id),
                        analyzed_manifest_fingerprint = COALESCE($11, analyzed_manifest_fingerprint),
                        analyzed_knowledge_revision = COALESCE($12, analyzed_knowledge_revision),
                        analyzed_at = $13,
                        failure_stage = NULL,
                        failure_code = NULL,
                        failure_message = NULL,
                        retryable = FALSE,
                        updated_at = $13
                    WHERE id = $1
                    RETURNING *;
                    """,
                    iid,
                    proposed_title,
                    proposed_summary,
                    encode_jsonb(list(proposed_topics), default=[]),
                    encode_jsonb(list(proposed_entities), default=[]),
                    encode_jsonb(list(proposed_claims), default=[]),
                    encode_jsonb(list(warnings), default=[]),
                    as_uuid(item_id) if item_id is not None else None,
                    as_uuid(item_version_id) if item_version_id is not None else None,
                    ana_source_rev,
                    analyzed_manifest_fingerprint,
                    int(analyzed_knowledge_revision)
                    if analyzed_knowledge_revision is not None
                    else None,
                    ts,
                )
                assert row is not None
                return _row_to_draft(row)

    async def update_draft_review(
        self,
        *,
        ingest_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        expected_revision: int,
        title: str | None = None,
        summary: str | None = None,
        topics: Sequence[str] | None = None,
        entities: Sequence[str] | None = None,
        claims: Sequence[Any] | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Update review fields with optimistic revision check and bump review_revision."""
        iid = as_uuid(ingest_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db:
            current = await db.fetchrow(
                """
                SELECT * FROM ingest_drafts
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                iid,
                ws_id,
                uid,
            )
            if current is None:
                raise LookupError(f"Ingest draft {iid} not found.")
            if current["status"] != "AWAITING_REVIEW":
                raise InvalidDraftTransitionError(
                    f"Cannot edit draft in status {current['status']}."
                )
            if current["review_revision"] != expected_revision:
                raise RevisionConflictError(
                    f"Stale review_revision: expected {expected_revision}, "
                    f"current {current['review_revision']}.",
                    latest_draft=_row_to_draft(current),
                )

            updated = await db.fetchrow(
                """
                UPDATE ingest_drafts
                SET proposed_title = COALESCE($2, proposed_title),
                    proposed_summary = COALESCE($3, proposed_summary),
                    proposed_topics = COALESCE($4::jsonb, proposed_topics),
                    proposed_entities = COALESCE($5::jsonb, proposed_entities),
                    proposed_claims = COALESCE($6::jsonb, proposed_claims),
                    review_revision = review_revision + 1,
                    updated_at = $7
                WHERE id = $1
                RETURNING *;
                """,
                iid,
                title,
                summary,
                encode_jsonb(list(topics)) if topics is not None else None,
                encode_jsonb(list(entities)) if entities is not None else None,
                encode_jsonb(list(claims)) if claims is not None else None,
                ts,
            )
            assert updated is not None

            await db.execute(
                """
                UPDATE conflicts
                SET resolution_status = 'SUPERSEDED_BY_EDIT',
                    updated_at = $2
                WHERE ingest_id = $1
                  AND review_revision < $3
                  AND resolution_status = 'PENDING';
                """,
                iid,
                ts,
                updated["review_revision"],
            )
            return _row_to_draft(updated)

    async def apply_draft_correction(
        self,
        *,
        ingest_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        expected_revision: int,
        new_source_revision_id: uuid.UUID | str,
        expires_in_days: int = 7,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Re-queue an AWAITING_REVIEW draft with a new source revision while keeping raw_text_input and analyzed_* intact."""
        iid = as_uuid(ingest_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        new_src_rev_id = as_uuid(new_source_revision_id)
        ts = utc_now(now)
        expires_at = ts + timedelta(days=expires_in_days)

        async with borrow_conn(self._pool, conn) as db:
            tx = contextlib.nullcontext() if db.is_in_transaction() else db.transaction()
            async with tx:
                current = await db.fetchrow(
                    """
                    SELECT * FROM ingest_drafts
                    WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                    FOR UPDATE;
                    """,
                    iid,
                    ws_id,
                    uid,
                )
                if current is None:
                    raise LookupError(f"Ingest draft {iid} not found.")
                if current["status"] != "AWAITING_REVIEW":
                    raise InvalidDraftTransitionError(
                        f"Cannot apply correction to draft in status {current['status']}."
                    )
                if int(current["review_revision"]) != int(expected_revision):
                    raise RevisionConflictError(
                        f"Stale review_revision: expected {expected_revision}, "
                        f"current {current['review_revision']}.",
                        latest_draft=_row_to_draft(current),
                    )

                updated = await db.fetchrow(
                    """
                    UPDATE ingest_drafts
                    SET source_revision_id = $2,
                        status = 'QUEUED',
                        review_revision = review_revision + 1,
                        failure_stage = NULL,
                        failure_code = NULL,
                        failure_message = NULL,
                        retryable = FALSE,
                        expires_at = $3,
                        updated_at = $4
                    WHERE id = $1
                    RETURNING *;
                    """,
                    iid,
                    new_src_rev_id,
                    expires_at,
                    ts,
                )
                assert updated is not None

                await db.execute(
                    """
                    UPDATE conflicts
                    SET resolution_status = 'SUPERSEDED_BY_EDIT',
                        updated_at = $2
                    WHERE ingest_id = $1
                      AND review_revision < $3
                      AND resolution_status = 'PENDING';
                    """,
                    iid,
                    ts,
                    updated["review_revision"],
                )
                draft = _row_to_draft(updated)
                draft["sources"] = await _load_draft_sources(db, iid)
                return draft

    async def create_correction_draft(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        raw_text_input: str,
        title: str | None = None,
        expires_in_days: int = 7,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Create a QUEUED correction draft linked to an existing item/version without modifying them."""
        ts = utc_now(now)
        expires_at = ts + timedelta(days=expires_in_days)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        iid = as_uuid(item_id)
        ivid = as_uuid(item_version_id)
        src_rev_id = as_uuid(source_revision_id)

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                INSERT INTO ingest_drafts (
                    workspace_id, user_id, item_id, item_version_id,
                    status, review_revision, raw_text_input, proposed_title,
                    source_revision_id, expires_at, created_at, updated_at
                )
                VALUES ($1, $2, $3, $4, 'QUEUED', 1, $5, $6, $7, $8, $9, $9)
                RETURNING *;
                """,
                ws_id,
                uid,
                iid,
                ivid,
                raw_text_input,
                title,
                src_rev_id,
                expires_at,
                ts,
            )
            assert row is not None
            draft = _row_to_draft(row)
            draft["sources"] = []
            return draft

    async def mark_failed(
        self,
        *,
        ingest_id: uuid.UUID | str,
        failure_stage: str,
        failure_code: str,
        failure_message: str,
        retryable: bool = True,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Transition draft to FAILED with structured failure metadata."""
        iid = as_uuid(ingest_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                UPDATE ingest_drafts
                SET status = 'FAILED',
                    failure_stage = $2,
                    failure_code = $3,
                    failure_message = $4,
                    retryable = $5,
                    updated_at = $6
                WHERE id = $1
                RETURNING *;
                """,
                iid,
                failure_stage,
                failure_code,
                failure_message,
                bool(retryable),
                ts,
            )
            if row is None:
                raise LookupError(f"Ingest draft {iid} not found.")
            return _row_to_draft(row)

    async def retry_draft(
        self,
        *,
        ingest_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Reset a FAILED draft back to QUEUED for worker reprocessing."""
        iid = as_uuid(ingest_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db:
            current = await db.fetchrow(
                """
                SELECT * FROM ingest_drafts
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                iid,
                ws_id,
                uid,
            )
            if current is None:
                raise LookupError(f"Ingest draft {iid} not found.")
            if current["status"] != "FAILED":
                raise InvalidDraftTransitionError(
                    f"Only FAILED drafts can be retried (current={current['status']})."
                )
            row = await db.fetchrow(
                """
                UPDATE ingest_drafts
                SET status = 'QUEUED',
                    failure_stage = NULL,
                    failure_code = NULL,
                    failure_message = NULL,
                    retryable = FALSE,
                    expires_at = $3,
                    updated_at = $2
                WHERE id = $1
                RETURNING *;
                """,
                iid,
                ts,
                ts + timedelta(days=7),
            )
            assert row is not None
            return _row_to_draft(row)

    async def discard_draft(
        self,
        *,
        ingest_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        expected_revision: int | None = None,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Discard a draft and mark pending conflicts as DISCARDED."""
        iid = as_uuid(ingest_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db:
            current = await db.fetchrow(
                """
                SELECT * FROM ingest_drafts
                WHERE id = $1 AND workspace_id = $2 AND user_id = $3
                FOR UPDATE;
                """,
                iid,
                ws_id,
                uid,
            )
            if current is None:
                raise LookupError(f"Ingest draft {iid} not found.")
            if current["status"] == "INDEXED":
                raise InvalidDraftTransitionError(
                    "Cannot discard an already INDEXED ingest draft."
                )
            if (
                expected_revision is not None
                and current["review_revision"] != expected_revision
            ):
                raise RevisionConflictError(
                    f"Stale review_revision: expected {expected_revision}, "
                    f"current {current['review_revision']}.",
                    latest_draft=_row_to_draft(current),
                )

            row = await db.fetchrow(
                """
                UPDATE ingest_drafts
                SET status = 'DISCARDED',
                    updated_at = $2
                WHERE id = $1
                RETURNING *;
                """,
                iid,
                ts,
            )
            assert row is not None
            await db.execute(
                """
                UPDATE conflicts
                SET resolution_status = 'DISCARDED',
                    updated_at = $2
                WHERE ingest_id = $1 AND resolution_status = 'PENDING';
                """,
                iid,
                ts,
            )
            return _row_to_draft(row)

    async def mark_indexed(
        self,
        *,
        ingest_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        now: datetime | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Mark an INDEXING draft as INDEXED and link item_id + item_version_id."""
        iid = as_uuid(ingest_id)
        ts = utc_now(now)

        async with borrow_conn(self._pool, conn) as db:
            current = await db.fetchrow(
                "SELECT id, status FROM ingest_drafts WHERE id = $1 FOR UPDATE;",
                iid,
            )
            if current is None:
                raise LookupError(f"Ingest draft {iid} not found.")
            if current["status"] not in {"INDEXING", "AWAITING_REVIEW"}:
                raise InvalidDraftTransitionError(
                    f"Cannot mark draft INDEXED from status {current['status']}."
                )
            row = await db.fetchrow(
                """
                UPDATE ingest_drafts
                SET status = 'INDEXED',
                    item_id = $2,
                    item_version_id = $3,
                    updated_at = $4
                WHERE id = $1
                RETURNING *;
                """,
                iid,
                as_uuid(item_id),
                as_uuid(item_version_id),
                ts,
            )
            assert row is not None
            return _row_to_draft(row)

    async def update_upload_source_extraction(
        self,
        *,
        source_id: uuid.UUID | str,
        extraction_status: str,
        page_count: int | None = None,
        char_count: int = 0,
        error_code: str | None = None,
        error_message: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        item_id: uuid.UUID | str | None = None,
        item_version_id: uuid.UUID | str | None = None,
        conn: asyncpg.Connection | None = None,
    ) -> dict[str, Any]:
        """Update extraction outcome and optional item/version links on upload_sources."""
        sid = as_uuid(source_id)
        async with borrow_conn(self._pool, conn) as db:
            row = await db.fetchrow(
                """
                UPDATE upload_sources
                SET extraction_status = $2,
                    page_count = COALESCE($3, page_count),
                    char_count = $4,
                    extraction_error_code = $5,
                    extraction_error_message = $6,
                    extraction_metadata = COALESCE($7::jsonb, extraction_metadata),
                    item_id = COALESCE($8, item_id),
                    item_version_id = COALESCE($9, item_version_id)
                WHERE id = $1
                RETURNING *;
                """,
                sid,
                extraction_status,
                page_count,
                max(0, int(char_count)),
                error_code,
                error_message,
                encode_jsonb(dict(metadata)) if metadata is not None else None,
                as_uuid(item_id) if item_id is not None else None,
                as_uuid(item_version_id) if item_version_id is not None else None,
            )
            if row is None:
                raise LookupError(f"Upload source {sid} not found.")
            return _row_to_source(row)

    async def expire_stale_drafts(
        self,
        *,
        now: datetime | None = None,
        limit: int = 100,
        conn: asyncpg.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """Mark expired drafts DISCARDED, collect storage_keys, soft-delete sources, and cancel jobs."""
        ts = utc_now(now)
        async with borrow_conn(self._pool, conn) as db:
            tx = contextlib.nullcontext() if db.is_in_transaction() else db.transaction()
            async with tx:
                rows = await db.fetch(
                    """
                    WITH target AS (
                        SELECT id
                        FROM ingest_drafts
                        WHERE expires_at IS NOT NULL
                          AND expires_at <= $1
                          AND status IN ('QUEUED', 'AWAITING_REVIEW', 'FAILED')
                        ORDER BY expires_at ASC
                        LIMIT $2
                        FOR UPDATE SKIP LOCKED
                    )
                    UPDATE ingest_drafts d
                    SET status = 'DISCARDED',
                        updated_at = $1
                    FROM target
                    WHERE d.id = target.id
                    RETURNING d.*;
                    """,
                    ts,
                    max(1, int(limit)),
                )
                if not rows:
                    return []
                expired_ids = [r["id"] for r in rows]

                key_rows = await db.fetch(
                    """
                    SELECT ingest_id, storage_key
                    FROM upload_sources
                    WHERE ingest_id = ANY($1::uuid[])
                      AND deleted_at IS NULL
                      AND storage_key IS NOT NULL
                    ORDER BY created_at ASC;
                    """,
                    expired_ids,
                )
                storage_keys_by_ingest: dict[uuid.UUID, list[str]] = {}
                for kr in key_rows:
                    key = kr["storage_key"]
                    if key:
                        storage_keys_by_ingest.setdefault(kr["ingest_id"], []).append(
                            str(key)
                        )

                await db.execute(
                    """
                    UPDATE upload_sources
                    SET deleted_at = $2
                    WHERE ingest_id = ANY($1::uuid[]) AND deleted_at IS NULL;
                    """,
                    expired_ids,
                    ts,
                )
                await db.execute(
                    """
                    UPDATE conflicts
                    SET resolution_status = 'DISCARDED',
                        updated_at = $2
                    WHERE ingest_id = ANY($1::uuid[]) AND resolution_status = 'PENDING';
                    """,
                    expired_ids,
                    ts,
                )
                await db.execute(
                    """
                    UPDATE knowledge_jobs
                    SET status = 'cancelled',
                        lease_expires_at = NULL,
                        updated_at = $2
                    WHERE ingest_id = ANY($1::uuid[])
                      AND status IN ('queued', 'failed');
                    """,
                    expired_ids,
                    ts,
                )
                result: list[dict[str, Any]] = []
                for r in rows:
                    draft = _row_to_draft(r)
                    draft["storage_keys"] = storage_keys_by_ingest.get(r["id"], [])
                    result.append(draft)
                return result
