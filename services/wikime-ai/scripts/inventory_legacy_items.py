#!/usr/bin/env python3
"""Strictly read-only inventory CLI for active INDEXED legacy items.

Outputs redacted JSON metadata only — never note text, titles, summaries,
source content, or database credentials. Executes a single SELECT statement
inside a PostgreSQL ``readonly=True`` transaction.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

LEGACY_INVENTORY_SQL = r"""
SELECT
    i.id AS item_id,
    i.workspace_id,
    i.user_id,
    i.current_version_id,
    i.lifecycle_status,
    i.source_kind,
    COALESCE(char_length(iv.extracted_text), 0)::bigint AS extracted_text_chars,
    COALESCE(iv.extracted_text ~ '\S', FALSE) AS extracted_text_non_empty,
    COALESCE(mc.memory_chunks_count, 0)::bigint AS memory_chunks_count,
    (COALESCE(sr.source_revision_count, 0) > 0) AS has_source_revision,
    COALESCE(sr.source_revision_count, 0)::bigint AS source_revision_count
FROM items i
LEFT JOIN item_versions iv
  ON iv.id = i.current_version_id
 AND iv.item_id = i.id
 AND iv.workspace_id = i.workspace_id
 AND iv.user_id = i.user_id
LEFT JOIN (
    SELECT
        mc_inner.item_id,
        mc_inner.item_version_id,
        mc_inner.workspace_id,
        mc_inner.user_id,
        COUNT(*)::bigint AS memory_chunks_count
    FROM memory_chunks mc_inner
    GROUP BY
        mc_inner.item_id,
        mc_inner.item_version_id,
        mc_inner.workspace_id,
        mc_inner.user_id
) mc
  ON mc.item_id = i.id
 AND mc.item_version_id = i.current_version_id
 AND mc.workspace_id = i.workspace_id
 AND mc.user_id = i.user_id
LEFT JOIN (
    SELECT
        mvs.item_version_id,
        mvs.workspace_id,
        mvs.user_id,
        COUNT(DISTINCT ksr.id)::bigint AS source_revision_count
    FROM memory_version_sources mvs
    JOIN knowledge_source_revisions ksr
      ON ksr.id = mvs.source_revision_id
     AND ksr.workspace_id = mvs.workspace_id
     AND ksr.user_id = mvs.user_id
    WHERE ksr.deleted_at IS NULL
    GROUP BY
        mvs.item_version_id,
        mvs.workspace_id,
        mvs.user_id
) sr
  ON sr.item_version_id = i.current_version_id
 AND sr.workspace_id = i.workspace_id
 AND sr.user_id = i.user_id
WHERE i.lifecycle_status = 'INDEXED'
  AND i.deleted_at IS NULL
  AND ($1::uuid IS NULL OR i.workspace_id = $1::uuid)
ORDER BY i.created_at ASC, i.id ASC
"""

ALLOWED_ITEM_FIELDS = (
    "item_id",
    "workspace_id",
    "user_id",
    "current_version_id",
    "lifecycle_status",
    "source_kind",
    "extracted_text_chars",
    "extracted_text_non_empty",
    "memory_chunks_count",
    "has_source_revision",
    "source_revision_count",
    "reconstruction_eligible",
)


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def sanitize_item_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Convert a database record into strictly redacted metadata fields.

    Never emits ``extracted_text``, ``title``, ``summary``, ``exact_text``,
    ``content``, ``raw_text_input``, or any unexpected column.
    """
    raw_text_for_fallback = row.get("extracted_text")
    if "extracted_text_chars" in row and row["extracted_text_chars"] is not None:
        extracted_text_chars = max(0, int(row["extracted_text_chars"]))
    elif raw_text_for_fallback is not None:
        extracted_text_chars = len(str(raw_text_for_fallback))
    else:
        extracted_text_chars = 0

    if "extracted_text_non_empty" in row and row["extracted_text_non_empty"] is not None:
        extracted_text_non_empty = bool(row["extracted_text_non_empty"])
    elif raw_text_for_fallback is not None:
        extracted_text_non_empty = bool(str(raw_text_for_fallback).strip())
    else:
        extracted_text_non_empty = False

    if extracted_text_chars == 0:
        extracted_text_non_empty = False

    source_revision_count = max(0, int(row.get("source_revision_count") or 0))
    if "has_source_revision" in row and row["has_source_revision"] is not None:
        has_source_revision = bool(row["has_source_revision"])
    else:
        has_source_revision = source_revision_count > 0

    memory_chunks_count = max(0, int(row.get("memory_chunks_count") or 0))
    reconstruction_eligible = bool(extracted_text_non_empty)

    return {
        "item_id": _opt_str(row.get("item_id")),
        "workspace_id": _opt_str(row.get("workspace_id")),
        "user_id": _opt_str(row.get("user_id")),
        "current_version_id": _opt_str(row.get("current_version_id")),
        "lifecycle_status": _opt_str(row.get("lifecycle_status")),
        "source_kind": _opt_str(row.get("source_kind")),
        "extracted_text_chars": extracted_text_chars,
        "extracted_text_non_empty": extracted_text_non_empty,
        "memory_chunks_count": memory_chunks_count,
        "has_source_revision": has_source_revision,
        "source_revision_count": source_revision_count,
        "reconstruction_eligible": reconstruction_eligible,
    }


def build_inventory_report(
    rows: Sequence[Mapping[str, Any]],
    *,
    only_missing_revisions: bool = True,
) -> dict[str, Any]:
    """Build the redacted JSON summary report from DB rows."""
    all_items = [sanitize_item_row(row) for row in rows]
    missing_revision_count = sum(1 for item in all_items if not item["has_source_revision"])
    emitted_items = (
        [item for item in all_items if not item["has_source_revision"]]
        if only_missing_revisions
        else all_items
    )
    reconstruction_eligible_count = sum(
        1 for item in emitted_items if item["reconstruction_eligible"]
    )
    blocked_empty_text_count = sum(
        1 for item in emitted_items if not item["extracted_text_non_empty"]
    )
    return {
        "total_items_scanned": len(all_items),
        "missing_revision_count": missing_revision_count,
        "reconstruction_eligible_count": reconstruction_eligible_count,
        "blocked_empty_text_count": blocked_empty_text_count,
        "items": emitted_items,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only redacted inventory of active INDEXED legacy items.",
    )
    parser.add_argument(
        "--postgres-url",
        default=os.getenv("POSTGRES_URL"),
        help="PostgreSQL connection URL (defaults to POSTGRES_URL env var).",
    )
    parser.add_argument(
        "--workspace-id",
        default=None,
        help="Optional workspace UUID filter.",
    )
    parser.add_argument(
        "--only-missing-revisions",
        default=True,
        action=argparse.BooleanOptionalAction,
        help="Emit only items lacking active knowledge_source_revisions (default: true).",
    )
    return parser


async def fetch_inventory_rows(
    postgres_url: str,
    *,
    workspace_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    """Fetch metadata rows inside an engine-enforced read-only transaction."""
    import asyncpg

    conn = await asyncpg.connect(postgres_url)
    try:
        async with conn.transaction(readonly=True):
            records = await conn.fetch(LEGACY_INVENTORY_SQL, workspace_id)
        return [dict(record) for record in records]
    finally:
        await conn.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    postgres_url = (args.postgres_url or "").strip()
    if not postgres_url:
        sys.stderr.write("error: --postgres-url (or POSTGRES_URL) is required\n")
        return 2

    workspace_uuid: uuid.UUID | None = None
    if args.workspace_id is not None:
        try:
            workspace_uuid = uuid.UUID(args.workspace_id)
        except ValueError:
            sys.stderr.write("error: --workspace-id must be a valid UUID\n")
            return 2

    try:
        rows = asyncio.run(
            fetch_inventory_rows(postgres_url, workspace_id=workspace_uuid),
        )
    except Exception as exc:  # noqa: BLE001
        # Never print connection URLs, env vars, or raw driver messages that could leak credentials.
        sys.stderr.write(f"error: read-only inventory query failed ({type(exc).__name__})\n")
        return 1

    report = build_inventory_report(
        rows,
        only_missing_revisions=bool(args.only_missing_revisions),
    )
    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
