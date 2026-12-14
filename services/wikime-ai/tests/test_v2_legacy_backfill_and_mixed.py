"""Tests for Phase 12 Stage 12.1 legacy backfill, mixed-corpus adapter, and rollback safety."""

from __future__ import annotations

import copy
import sys
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
_WIKIME_DB_ROOT = _SERVICE_ROOT.parent / "wikime-db"
for _p in (_SERVICE_ROOT, _TESTS_DIR, _WIKIME_DB_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.publication.legacy_backfill import (
    LegacyBackfillRunner,
    LegacyProvenanceQuality,
    UnsafeBuildRollbackError,
    classify_legacy_memory,
)
from app.publication.v2_builder import V2BuildArtifactBuilder
from app.rag.legacy_mixed_adapter import (
    AdaptedMixedCandidate,
    LegacyBaselineChunkAdapter,
    merge_mixed_corpus_candidates,
    verify_legacy_citation_for_release,
)
from app.rag.v2_retriever import V2RetrievedCandidate
from wikime_db.repositories.evidence import BUILD_STATE_TRANSITIONS
from wikime_db.vector_store import WIKIME_POINT_NAMESPACE, VectorPoint, VectorSearchHit

TEST_DIM = 8


class DeterministicTestEmbeddingModel:
    """Deterministic unit-vector embedding test double."""

    def __init__(self, *, dimension: int = TEST_DIM) -> None:
        self.dimension = dimension
        self.calls: list[list[str]] = []

    def _embed_one(self, text: str) -> list[float]:
        digest = uuid.uuid5(WIKIME_POINT_NAMESPACE, text).bytes
        raw = [((digest[i % len(digest)] / 255.0) * 2.0 - 1.0) for i in range(self.dimension)]
        norm = sum(v * v for v in raw) ** 0.5 or 1.0
        return [v / norm for v in raw]

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: str = "passage",
    ) -> list[list[float]]:
        self.calls.append(list(texts))
        return [self._embed_one(t) for t in texts]


class InMemoryBackfillAndBuildStore:
    """In-memory fake implementing both LegacyBackfillStore and V2BuildArtifactBuilder repo methods."""

    def __init__(self, *, items: list[dict[str, Any]]) -> None:
        self.items: list[dict[str, Any]] = copy.deepcopy(items)
        self.source_revisions: dict[str, dict[str, Any]] = {}
        self.checkpoints: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        self.builds: dict[str, dict[str, Any]] = {}
        self.chunks_by_build: dict[str, list[dict[str, Any]]] = {}
        self.identifiers_by_build: dict[str, list[dict[str, Any]]] = {}
        self.qdrant_points: dict[str, dict[str, Any]] = {}
        self.fail_on_build_item_id: str | None = None
        self.active_build_by_item: dict[str, str] = {}
        self.current_correction_rev_by_item: dict[str, int] = {}
        self.deleted_source_revisions: set[str] = set()
        self.rollback_calls: list[str] = []

    async def list_legacy_items_for_backfill(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 500,
        after_item_id: uuid.UUID | str | None = None,
    ) -> list[dict[str, Any]]:
        ws = str(workspace_id)
        uid = str(user_id)
        filtered = [
            copy.deepcopy(row)
            for row in self.items
            if str(row["workspace_id"]) == ws and str(row["user_id"]) == uid
        ]
        if after_item_id is not None:
            after_str = str(after_item_id)
            filtered = [r for r in filtered if str(r.get("item_id") or r.get("id")) > after_str]
        return filtered[:limit]

    async def create_backfill_source_revision(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        ingest_id: uuid.UUID | str | None,
        source_kind: str,
        exact_text: str,
        exact_sha256: str,
        approx_fingerprint: str | None,
        provenance_quality: str,
        metadata: Mapping[str, Any] | None = None,
        source_revision_id: uuid.UUID | str | None = None,
    ) -> dict[str, Any]:
        rev_id = str(source_revision_id or uuid.uuid4())
        row = {
            "id": rev_id,
            "workspace_id": str(workspace_id),
            "user_id": str(user_id),
            "item_id": str(item_id),
            "item_version_id": str(item_version_id),
            "ingest_id": str(ingest_id) if ingest_id is not None else None,
            "source_kind": source_kind,
            "exact_text": exact_text,
            "exact_sha256": exact_sha256,
            "approx_fingerprint": approx_fingerprint,
            "provenance_quality": provenance_quality,
            "metadata": dict(metadata or {}),
            "deleted_at": None,
            "created_at": datetime.now(UTC),
        }
        self.source_revisions[rev_id] = row
        return copy.deepcopy(row)

    async def get_backfill_checkpoint(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        manifest_fingerprint: str,
    ) -> dict[str, Any] | None:
        key = (str(workspace_id), str(user_id), str(item_version_id), manifest_fingerprint)
        found = self.checkpoints.get(key)
        return copy.deepcopy(found) if found is not None else None

    async def save_backfill_checkpoint(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        manifest_fingerprint: str,
        source_revision_id: uuid.UUID | str | None,
        build_id: uuid.UUID | str | None,
        status: str,
        provenance_quality: str,
        action: str,
        details: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        key = (str(workspace_id), str(user_id), str(item_version_id), manifest_fingerprint)
        cp = {
            "workspace_id": str(workspace_id),
            "user_id": str(user_id),
            "item_id": str(item_id),
            "item_version_id": str(item_version_id),
            "manifest_fingerprint": manifest_fingerprint,
            "source_revision_id": str(source_revision_id) if source_revision_id else None,
            "build_id": str(build_id) if build_id else None,
            "status": status,
            "provenance_quality": provenance_quality,
            "action": action,
            "details": dict(details or {}),
        }
        self.checkpoints[key] = cp
        return copy.deepcopy(cp)

    async def rollback_build_safely(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        target_build_id: uuid.UUID | str,
        expected_manifest_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        bid = str(target_build_id)
        build = self.builds.get(bid)
        if build is None:
            raise LookupError(f"Target build {bid} not found.")
        if str(build["workspace_id"]) != str(workspace_id) or str(build["user_id"]) != str(user_id):
            raise LookupError("Tenant mismatch.")
        if build["state"] != "VALIDATED":
            raise UnsafeBuildRollbackError(f"Build {bid} state is {build['state']}.")
        if (
            expected_manifest_fingerprint is not None
            and build.get("manifest_fingerprint") != expected_manifest_fingerprint
        ):
            raise UnsafeBuildRollbackError("Manifest fingerprint mismatch.")
        for sid in build.get("source_revision_ids", ()):
            if str(sid) in self.deleted_source_revisions:
                raise UnsafeBuildRollbackError(f"Source revision {sid} is deleted.")
        item_id = str(build["item_id"])
        curr_corr = self.current_correction_rev_by_item.get(item_id, 0)
        target_rev = int(build.get("revision_number", 0))
        if target_rev < curr_corr:
            raise UnsafeBuildRollbackError(
                f"Target build revision {target_rev} precedes correction revision {curr_corr}."
            )

        prev_active = self.active_build_by_item.get(item_id)
        if prev_active and prev_active in self.builds:
            self.builds[prev_active]["state"] = "VALIDATED"
        build["state"] = "ACTIVE"
        self.active_build_by_item[item_id] = bid
        self.rollback_calls.append(bid)
        return copy.deepcopy(build)

    # --- V2BuildArtifactBuilder evidence_repo methods ---

    async def find_index_build_by_manifest(
        self,
        *,
        item_id: uuid.UUID,
        item_version_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        manifest_fingerprint: str,
        states: Sequence[str],
        conn: Any | None = None,
    ) -> dict[str, Any] | None:
        for b in self.builds.values():
            if (
                str(b["item_id"]) == str(item_id)
                and str(b["item_version_id"]) == str(item_version_id)
                and str(b["workspace_id"]) == str(workspace_id)
                and str(b["user_id"]) == str(user_id)
                and b["manifest_fingerprint"] == manifest_fingerprint
                and b["state"] in states
            ):
                return copy.deepcopy(b)
        return None

    async def create_index_build(
        self,
        *,
        item_id: uuid.UUID,
        item_version_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        manifest_fingerprint: str,
        manifest_json: Mapping[str, Any],
        expected_summary_count: int,
        expected_chunk_count: int,
        expected_identifier_count: int,
        conn: Any | None = None,
    ) -> dict[str, Any]:
        if self.fail_on_build_item_id and str(item_id) == self.fail_on_build_item_id:
            raise RuntimeError("Simulated crash before build creation!")
        bid = str(uuid.uuid4())
        row = {
            "id": bid,
            "item_id": str(item_id),
            "item_version_id": str(item_version_id),
            "workspace_id": str(workspace_id),
            "user_id": str(user_id),
            "manifest_fingerprint": manifest_fingerprint,
            "manifest_json": dict(manifest_json),
            "expected_summary_count": expected_summary_count,
            "expected_chunk_count": expected_chunk_count,
            "expected_identifier_count": expected_identifier_count,
            "state": "PENDING",
            "created_at": datetime.now(UTC),
        }
        self.builds[bid] = row
        self.chunks_by_build[bid] = []
        self.identifiers_by_build[bid] = []
        return copy.deepcopy(row)

    async def get_index_build(
        self,
        *,
        build_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        conn: Any | None = None,
    ) -> dict[str, Any] | None:
        b = self.builds.get(str(build_id))
        if b and str(b["workspace_id"]) == str(workspace_id) and str(b["user_id"]) == str(user_id):
            return copy.deepcopy(b)
        return None

    async def transition_build_state(
        self,
        *,
        build_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        to_state: str,
        failure_code: str | None = None,
        failure_message: str | None = None,
        conn: Any | None = None,
    ) -> dict[str, Any]:
        b = self.builds[str(build_id)]
        assert str(b["workspace_id"]) == str(workspace_id)
        assert str(b["user_id"]) == str(user_id)
        assert to_state in BUILD_STATE_TRANSITIONS[b["state"]]
        b["state"] = to_state
        if failure_code:
            b["failure_code"] = failure_code
        if failure_message:
            b["failure_message"] = failure_message
        return copy.deepcopy(b)

    async def insert_build_chunks(
        self,
        *,
        build_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        chunks: Sequence[Mapping[str, Any]],
        conn: Any | None = None,
    ) -> list[dict[str, Any]]:
        bid = str(build_id)
        build = self.builds[bid]
        staged_chunks = self.chunks_by_build.setdefault(bid, [])
        inserted: list[dict[str, Any]] = []
        for ch in chunks:
            cid = str(uuid.uuid4())
            row = {
                "id": cid,
                "build_id": bid,
                "item_id": build["item_id"],
                "item_version_id": build["item_version_id"],
                "source_revision_id": str(ch["source_revision_id"]),
                "workspace_id": str(workspace_id),
                "user_id": str(user_id),
                "chunk_index": int(ch["chunk_index"]),
                "exact_text": ch["exact_text"],
                "contextual_prefix": ch["contextual_prefix"],
                "retrieval_text": ch["retrieval_text"],
                "qdrant_point_id": str(ch["qdrant_point_id"]),
                "section_heading_path": list(ch.get("section_heading_path", [])),
                "source_spans": list(ch.get("source_spans", [])),
            }
            staged_chunks.append(row)
            inserted.append(copy.deepcopy(row))
        return inserted

    async def insert_chunk_identifiers(
        self,
        *,
        build_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        identifiers: Sequence[Mapping[str, Any]],
        conn: Any | None = None,
    ) -> list[dict[str, Any]]:
        bid = str(build_id)
        staged_idents = self.identifiers_by_build.setdefault(bid, [])
        inserted: list[dict[str, Any]] = []
        for ident in identifiers:
            row = {
                "id": str(uuid.uuid4()),
                "build_id": bid,
                "chunk_id": str(ident["chunk_id"]),
                "source_revision_id": str(ident["source_revision_id"]),
                "workspace_id": str(workspace_id),
                "user_id": str(user_id),
                "exact_identifier": ident["exact_identifier"],
                "folded_identifier": ident["folded_identifier"],
                "char_start": int(ident["char_start"]),
                "char_end": int(ident["char_end"]),
            }
            staged_idents.append(row)
            inserted.append(copy.deepcopy(row))
        return inserted

    async def list_build_chunks(
        self,
        *,
        build_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        conn: Any | None = None,
    ) -> list[dict[str, Any]]:
        return copy.deepcopy(self.chunks_by_build.get(str(build_id), []))

    async def list_chunk_identifiers(
        self,
        *,
        build_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        conn: Any | None = None,
    ) -> list[dict[str, Any]]:
        return copy.deepcopy(self.identifiers_by_build.get(str(build_id), []))

    # --- V2BuildArtifactBuilder vector_store methods ---

    async def upsert_version_points(
        self,
        *,
        points: Sequence[VectorPoint],
        wait: bool = True,
    ) -> list[uuid.UUID]:
        ids: list[uuid.UUID] = []
        for pt in points:
            pid = pt.resolved_point_id()
            self.qdrant_points[str(pid)] = {
                "id": str(pid),
                "vector": list(pt.vector),
                "payload": pt.to_payload(),
            }
            ids.append(pid)
        return ids

    async def count_build_points(
        self,
        *,
        workspace_id: str,
        user_id: str,
        build_id: str,
        status: str = "BUILDING",
    ) -> int:
        return sum(
            1
            for pt in self.qdrant_points.values()
            if str(pt["payload"].get("workspace_id")) == workspace_id
            and str(pt["payload"].get("user_id")) == user_id
            and str(pt["payload"].get("build_id")) == build_id
            and str(pt["payload"].get("status")) == status
        )

    async def retrieve_points_by_ids(
        self,
        *,
        point_ids: Sequence[uuid.UUID | str],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for pid in point_ids:
            rec = self.qdrant_points.get(str(pid))
            if rec and str(rec["payload"].get("workspace_id")) == str(workspace_id):
                out.append(copy.deepcopy(rec))
        return out

    async def search(
        self,
        *,
        query_vector: Sequence[float],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        status: str = "BUILDING",
        limit: int = 1,
    ) -> list[VectorSearchHit]:
        hits: list[VectorSearchHit] = []
        for pid, rec in self.qdrant_points.items():
            pl = rec["payload"]
            if (
                str(pl.get("workspace_id")) == str(workspace_id)
                and str(pl.get("user_id")) == str(user_id)
                and str(pl.get("build_id")) == str(build_id)
                and str(pl.get("status")) == status
            ):
                score = sum(a * b for a, b in zip(query_vector, rec["vector"]))
                hits.append(
                    VectorSearchHit(
                        point_id=pid,
                        score=float(score),
                        payload=dict(pl),
                    )
                )
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:limit]


class FakeLegacyMemoryStore:
    """Fake PG MemoriesRepository implementing verify_indexed_chunks."""

    def __init__(self, rows: Sequence[Mapping[str, Any]]) -> None:
        self._rows = [dict(r) for r in rows]

    async def verify_indexed_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        chunk_ids: Sequence[uuid.UUID | str] = (),
        item_version_ids: Sequence[uuid.UUID | str] = (),
    ) -> list[dict[str, Any]]:
        ws = str(workspace_id)
        uid = str(user_id)
        cid_set = {str(c) for c in chunk_ids}
        ver_set = {str(v) for v in item_version_ids}
        matched: list[dict[str, Any]] = []
        for row in self._rows:
            if str(row.get("workspace_id")) != ws or str(row.get("user_id")) != uid:
                continue
            if row.get("deleted_at") is not None:
                continue
            if row.get("lifecycle_status", "INDEXED") != "INDEXED":
                continue
            if row.get("version_status", "INDEXED") != "INDEXED":
                continue
            curr_ver = row.get("current_version_id")
            if curr_ver is not None and str(curr_ver) != str(row.get("item_version_id")):
                continue
            if str(row.get("id") or row.get("chunk_id")) in cid_set or str(
                row.get("item_version_id")
            ) in ver_set:
                matched.append(dict(row))
        return matched


# ---------------------------------------------------------------------------
# 1. Inventory classification tests
# ---------------------------------------------------------------------------


def test_classify_legacy_memory_all_four_provenance_classes() -> None:
    ws_id = str(uuid.uuid4())
    uid = str(uuid.uuid4())

    # 1) Authoritative pasted text
    pasted = classify_legacy_memory(
        {
            "item_id": str(uuid.uuid4()),
            "item_version_id": str(uuid.uuid4()),
            "workspace_id": ws_id,
            "user_id": uid,
            "source_kind": "pasted_text",
            "title": "Approved Pasted Title",
            "summary": "Approved short summary.",
            "raw_text_input": "  Line 1 exact whitespace\nLine 2: SKU-404 = 42 mg  ",
            "extracted_text": "Line 1 exact whitespace Line 2: SKU-404 = 42 mg",
        }
    )
    assert pasted.classification == LegacyProvenanceQuality.AUTHORITATIVE_PASTED_TEXT
    assert pasted.provenance_quality == "exact_original"
    assert pasted.is_reconstructed is False
    assert pasted.recoverable_source_text == "  Line 1 exact whitespace\nLine 2: SKU-404 = 42 mg  "
    assert pasted.preserved_title == "Approved Pasted Title"
    assert pasted.preserved_summary == "Approved short summary."

    # 2) Reconstructed extracted text (raw_text_input unavailable)
    reconstructed = classify_legacy_memory(
        {
            "item_id": str(uuid.uuid4()),
            "item_version_id": str(uuid.uuid4()),
            "workspace_id": ws_id,
            "user_id": uid,
            "source_kind": "pasted_text",
            "title": "Legacy Note Title",
            "summary": "Legacy note summary.",
            "raw_text_input": None,
            "extracted_text": "Recovered extracted body for note.",
        }
    )
    assert (
        reconstructed.classification
        == LegacyProvenanceQuality.RECONSTRUCTED_EXTRACTED_TEXT
    )
    assert reconstructed.provenance_quality == "reconstructed"
    assert reconstructed.is_reconstructed is True
    assert reconstructed.ksr_provenance_quality == "reconstructed"
    assert reconstructed.recoverable_source_text == "Recovered extracted body for note."
    assert reconstructed.preserved_title == "Legacy Note Title"
    assert reconstructed.preserved_summary == "Legacy note summary."

    # 3) File upload (even with extracted_text, remains on verified baseline adapter)
    file_entry = classify_legacy_memory(
        {
            "item_id": str(uuid.uuid4()),
            "item_version_id": str(uuid.uuid4()),
            "workspace_id": ws_id,
            "user_id": uid,
            "source_kind": "file",
            "original_filename": "architecture_spec.pdf",
            "title": "Architecture Spec PDF",
            "summary": "Approved PDF summary.",
            "raw_text_input": None,
            "extracted_text": "Page 1 extracted PDF text",
        }
    )
    assert file_entry.classification == LegacyProvenanceQuality.FILE_BASELINE_ADAPTER
    assert file_entry.provenance_quality == "file_baseline"
    assert file_entry.recoverable_source_text is None
    assert file_entry.preserved_title == "Architecture Spec PDF"

    # 4) Summary-only unrecoverable (MUST NEVER treat generated summary as source text)
    summary_only = classify_legacy_memory(
        {
            "item_id": str(uuid.uuid4()),
            "item_version_id": str(uuid.uuid4()),
            "workspace_id": ws_id,
            "user_id": uid,
            "title": "Generated Title Only",
            "summary": "Old generated summary that must never become source text.",
            "raw_text_input": "   ",
            "extracted_text": "",
        }
    )
    assert (
        summary_only.classification
        == LegacyProvenanceQuality.SUMMARY_ONLY_UNRECOVERABLE
    )
    assert summary_only.provenance_quality == "unavailable"
    assert summary_only.is_reconstructed is False
    assert summary_only.recoverable_source_text is None
    assert summary_only.preserved_title == "Generated Title Only"
    assert (
        summary_only.preserved_summary
        == "Old generated summary that must never become source text."
    )


# ---------------------------------------------------------------------------
# 2. Checkpoint-resumable side-by-side backfill tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resumable_side_by_side_backfill_preserves_v1_and_skips_checkpointed() -> None:
    ws_id = str(uuid.uuid4())
    uid = str(uuid.uuid4())

    pasted_item_id = str(uuid.uuid4())
    pasted_ver_id = str(uuid.uuid4())
    recon_item_id = str(uuid.uuid4())
    recon_ver_id = str(uuid.uuid4())
    file_item_id = str(uuid.uuid4())
    file_ver_id = str(uuid.uuid4())
    summary_item_id = str(uuid.uuid4())
    summary_ver_id = str(uuid.uuid4())

    records = [
        {
            "item_id": pasted_item_id,
            "item_version_id": pasted_ver_id,
            "workspace_id": ws_id,
            "user_id": uid,
            "source_kind": "pasted_text",
            "title": "Approved Pasted Title",
            "summary": "Approved pasted summary.",
            "raw_text_input": "# Budget\nMax travel limit is 450 USD per day (SKU-99).",
            "extracted_text": "Max travel limit is 450 USD per day",
        },
        {
            "item_id": recon_item_id,
            "item_version_id": recon_ver_id,
            "workspace_id": ws_id,
            "user_id": uid,
            "source_kind": "pasted_text",
            "title": "Approved Reconstructed Title",
            "summary": "Approved reconstructed summary.",
            "raw_text_input": None,
            "extracted_text": "Server alpha-home-01 runs Neon Postgres 18.7.",
        },
        {
            "item_id": file_item_id,
            "item_version_id": file_ver_id,
            "workspace_id": ws_id,
            "user_id": uid,
            "source_kind": "file",
            "original_filename": "handbook.docx",
            "title": "Employee Handbook",
            "summary": "Approved handbook summary.",
            "extracted_text": "Legacy docx extracted text",
        },
        {
            "item_id": summary_item_id,
            "item_version_id": summary_ver_id,
            "workspace_id": ws_id,
            "user_id": uid,
            "title": "Summary Only Item",
            "summary": "Never use this summary as source text.",
            "raw_text_input": None,
            "extracted_text": "",
        },
    ]

    store = InMemoryBackfillAndBuildStore(items=records)
    # Simulate a crash right before building the reconstructed item on the first run.
    store.fail_on_build_item_id = recon_item_id

    embedder = DeterministicTestEmbeddingModel(dimension=TEST_DIM)
    builder = V2BuildArtifactBuilder(
        evidence_repo=store,
        embedding_model=embedder,
        vector_store=store,
        expected_dimension=TEST_DIM,
    )
    runner = LegacyBackfillRunner(
        store=store,
        builder=builder,
        embedding_dimension=TEST_DIM,
    )

    with pytest.raises(RuntimeError, match="Simulated crash"):
        await runner.backfill_workspace(workspace_id=ws_id, user_id=uid)

    # First item succeeded and was checkpointed; second item created source_revision + in_progress checkpoint.
    assert len(store.builds) == 1
    assert len(store.source_revisions) == 2
    first_build_id = next(iter(store.builds))
    assert store.builds[first_build_id]["state"] == "VALIDATED"
    assert store.builds[first_build_id]["item_id"] == pasted_item_id
    embed_calls_after_crash = len(embedder.calls)

    # Clear fault and resume.
    store.fail_on_build_item_id = None
    report = await runner.backfill_workspace(workspace_id=ws_id, user_id=uid)

    assert report.total_scanned == 4
    assert report.resumed_count == 1
    assert report.staged_count == 1
    assert report.file_adapter_kept_count == 1
    assert report.summary_skipped_count == 1

    by_item = {r.item_id: r for r in report.results}
    assert by_item[pasted_item_id].action == "resumed_from_checkpoint"
    assert by_item[pasted_item_id].build_id == first_build_id
    assert by_item[recon_item_id].action == "staged_v2_beside_v1"
    assert by_item[recon_item_id].is_reconstructed is True
    assert by_item[recon_item_id].provenance_quality == "reconstructed"
    assert by_item[file_item_id].action == "kept_on_verified_baseline_adapter"
    assert by_item[summary_item_id].action == "skipped_summary_not_source"

    # No duplicate source revisions were created for either pasted or crashed-midway reconstructed item!
    assert len(store.source_revisions) == 2
    assert len(store.builds) == 2
    # Item 1 was not re-embedded on resume; only item 2 was embedded on resume.
    assert len(embedder.calls) > embed_calls_after_crash

    # Approved v1 titles & summaries remain strictly untouched!
    assert store.items[0]["title"] == "Approved Pasted Title"
    assert store.items[0]["summary"] == "Approved pasted summary."
    assert store.items[3]["title"] == "Summary Only Item"
    assert store.items[3]["summary"] == "Never use this summary as source text."

    # Running a second time with same manifest skips both completed items idempotently.
    second_report = await runner.backfill_workspace(workspace_id=ws_id, user_id=uid)
    assert second_report.resumed_count == 2
    assert second_report.staged_count == 0
    assert len(store.source_revisions) == 2
    assert len(store.builds) == 2

    # Different manifest_fingerprint (e.g. upgraded chunker_version) must NOT hit old checkpoint.
    upgraded_runner = LegacyBackfillRunner(
        store=store,
        builder=builder,
        embedding_dimension=TEST_DIM,
        chunker_version="v2_chunker_300_500_50",
    )
    upgraded_report = await upgraded_runner.backfill_workspace(
        workspace_id=ws_id, user_id=uid, dry_run=True
    )
    assert upgraded_report.dry_run_ready_count == 2
    assert upgraded_report.resumed_count == 0


# ---------------------------------------------------------------------------
# 3. Mixed-corpus retrieval & baseline verification tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mixed_corpus_keeps_file_memory_prefers_v2_and_rejects_unverified() -> None:
    ws_id = str(uuid.uuid4())
    uid = str(uuid.uuid4())

    file_item_id = str(uuid.uuid4())
    file_ver_id = str(uuid.uuid4())
    file_chunk_id = str(uuid.uuid4())

    upgraded_item_id = str(uuid.uuid4())
    upgraded_ver_id = str(uuid.uuid4())
    upgraded_legacy_chunk_id = str(uuid.uuid4())
    upgraded_v2_chunk_id = str(uuid.uuid4())

    deleted_chunk_id = str(uuid.uuid4())
    wrong_ver_chunk_id = str(uuid.uuid4())

    pg_rows = [
        {
            "id": file_chunk_id,
            "item_id": file_item_id,
            "item_version_id": file_ver_id,
            "current_version_id": file_ver_id,
            "workspace_id": ws_id,
            "user_id": uid,
            "upload_source_id": str(uuid.uuid4()),
            "source_filename": "q4_report.pdf",
            "source_kind": "file",
            "chunk_index": 0,
            "page_number": 3,
            "section_heading": "Revenue",
            "char_start": 0,
            "char_end": 43,
            "token_count": 9,
            "chunk_text": "Q4 operating margin reached 24.5% in APAC.",
            "item_title": "Q4 Financial Report",
            "lifecycle_status": "INDEXED",
            "version_status": "INDEXED",
            "deleted_at": None,
        },
        {
            "id": upgraded_legacy_chunk_id,
            "item_id": upgraded_item_id,
            "item_version_id": upgraded_ver_id,
            "current_version_id": upgraded_ver_id,
            "workspace_id": ws_id,
            "user_id": uid,
            "source_kind": "pasted_text",
            "chunk_index": 0,
            "char_start": None,
            "char_end": None,
            "token_count": 8,
            "chunk_text": "Legacy chunk text for upgraded memory.",
            "item_title": "Deployment Policy",
            "lifecycle_status": "INDEXED",
            "version_status": "INDEXED",
            "deleted_at": None,
        },
        {
            "id": deleted_chunk_id,
            "item_id": str(uuid.uuid4()),
            "item_version_id": str(uuid.uuid4()),
            "workspace_id": ws_id,
            "user_id": uid,
            "source_kind": "file",
            "chunk_index": 0,
            "chunk_text": "Deleted document text.",
            "lifecycle_status": "DELETED",
            "deleted_at": datetime.now(UTC),
        },
        {
            "id": wrong_ver_chunk_id,
            "item_id": str(uuid.uuid4()),
            "item_version_id": str(uuid.uuid4()),
            "current_version_id": str(uuid.uuid4()),
            "workspace_id": ws_id,
            "user_id": uid,
            "source_kind": "file",
            "chunk_index": 0,
            "chunk_text": "Stale version text.",
            "lifecycle_status": "INDEXED",
            "deleted_at": None,
        },
    ]

    adapter = LegacyBaselineChunkAdapter(memory_store=FakeLegacyMemoryStore(pg_rows))
    legacy_candidates = await adapter.verify_and_adapt(
        workspace_id=ws_id,
        user_id=uid,
        raw_candidates=[
            {"chunk_id": file_chunk_id, "item_version_id": file_ver_id, "chunk_index": 0, "rrf_score": 0.72, "best_rank": 1},
            {"chunk_id": upgraded_legacy_chunk_id, "item_version_id": upgraded_ver_id, "chunk_index": 0, "rrf_score": 0.90, "best_rank": 1},
            {"chunk_id": deleted_chunk_id, "rrf_score": 0.99, "best_rank": 1},
            {"chunk_id": wrong_ver_chunk_id, "rrf_score": 0.98, "best_rank": 1},
            {"chunk_id": str(uuid.uuid4()), "rrf_score": 0.97, "best_rank": 1},
        ],
    )
    assert len(legacy_candidates) == 2
    by_chunk = {c.chunk_id: c for c in legacy_candidates}
    assert by_chunk[file_chunk_id].provenance_quality == "legacy_baseline_file"
    assert by_chunk[file_chunk_id].is_legacy is True
    assert by_chunk[file_chunk_id].has_exact_span is True
    assert by_chunk[upgraded_legacy_chunk_id].provenance_quality == "legacy_reconstructed"
    assert by_chunk[upgraded_legacy_chunk_id].has_exact_span is False

    # Now combine with v2 authoritative candidate for upgraded_ver_id chunk_index=0.
    v2_cand = V2RetrievedCandidate(
        chunk_id=upgraded_v2_chunk_id,
        build_id=str(uuid.uuid4()),
        item_id=upgraded_item_id,
        item_version_id=upgraded_ver_id,
        source_revision_id=str(uuid.uuid4()),
        chunk_index=0,
        title="Deployment Policy",
        exact_text="Authoritative v2 exact text for deployment policy.",
        contextual_prefix="Context: Deployment Policy",
        retrieval_text="Context: Deployment Policy\n\nAuthoritative v2 exact text for deployment policy.",
        source_spans=[{"block_id": "blk_0000", "block_type": "paragraph", "start": 0, "end": 50}],
        rrf_score=0.80,
        best_rank=2,
    )

    merged = merge_mixed_corpus_candidates([v2_cand], legacy_candidates, max_total=10)
    assert len(merged) == 2
    merged_by_ver = {c.item_version_id: c for c in merged}

    # File memory remains discoverable via verified baseline adapter.
    assert file_ver_id in merged_by_ver
    assert merged_by_ver[file_ver_id].provenance_quality == "legacy_baseline_file"
    assert merged_by_ver[file_ver_id].is_legacy is True

    # Upgraded memory deduplicated on (item_version_id, chunk_index) prefers v2_authoritative even when legacy scored higher.
    assert merged_by_ver[upgraded_ver_id].chunk_id == upgraded_v2_chunk_id
    assert merged_by_ver[upgraded_ver_id].provenance_quality == "v2_authoritative"
    assert merged_by_ver[upgraded_ver_id].is_legacy is False


def test_legacy_adapter_and_citation_verification_reject_invalid_and_fabricated_chunks() -> None:
    ws_id = str(uuid.uuid4())
    uid = str(uuid.uuid4())
    adapter = LegacyBaselineChunkAdapter()

    valid_id = str(uuid.uuid4())
    valid_item = str(uuid.uuid4())
    valid_ver = str(uuid.uuid4())

    valid_row = {
        "id": valid_id,
        "item_id": valid_item,
        "item_version_id": valid_ver,
        "current_version_id": valid_ver,
        "workspace_id": ws_id,
        "user_id": uid,
        "source_kind": "file",
        "source_filename": "policy.pdf",
        "chunk_index": 0,
        "char_start": 0,
        "char_end": 36,
        "chunk_text": "Incident SLA is 15 minutes for SEV1.",
        "lifecycle_status": "INDEXED",
        "version_status": "INDEXED",
        "deleted_at": None,
    }

    bad_rows = [
        {**valid_row, "id": str(uuid.uuid4()), "chunk_index": 1, "verified_against_pg": False},
        {**valid_row, "id": str(uuid.uuid4()), "chunk_index": 2, "deleted_at": datetime.now(UTC)},
        {**valid_row, "id": str(uuid.uuid4()), "chunk_index": 3, "current_version_id": str(uuid.uuid4())},
        {**valid_row, "id": str(uuid.uuid4()), "chunk_index": 4, "chunk_text": "   "},
        {**valid_row, "id": str(uuid.uuid4()), "chunk_index": True},
        {**valid_row, "id": str(uuid.uuid4()), "chunk_index": -1},
        {**valid_row, "id": str(uuid.uuid4()), "chunk_index": 5, "char_start": 10, "char_end": None},
        {**valid_row, "id": str(uuid.uuid4()), "chunk_index": 6, "char_start": 20, "char_end": 10},
        {**valid_row, "id": str(uuid.uuid4()), "chunk_index": 7, "workspace_id": str(uuid.uuid4())},
    ]

    adapted = adapter.adapt_verified_rows([valid_row, *bad_rows], workspace_id=ws_id, user_id=uid)
    assert [c.chunk_id for c in adapted] == [valid_id]
    cand = adapted[0]

    # Supported citation passes release verification.
    assert (
        verify_legacy_citation_for_release(
            cand,
            claim_text="The SEV1 incident SLA is 15 minutes.",
            quoted_span="Incident SLA is 15 minutes for SEV1.",
            verified_chunk_rows=[valid_row],
            expected_workspace_id=ws_id,
            expected_user_id=uid,
        )
        is True
    )

    # Unsupported numeric / identifier claims fail release verification.
    assert (
        verify_legacy_citation_for_release(
            cand,
            claim_text="The SEV1 incident SLA is 5 minutes.",
            verified_chunk_rows=[valid_row],
        )
        is False
    )
    assert (
        verify_legacy_citation_for_release(
            cand,
            claim_text="The SEV2 incident SLA is 15 minutes.",
            verified_chunk_rows=[valid_row],
        )
        is False
    )
    # Fabricated quote fails release verification.
    assert (
        verify_legacy_citation_for_release(
            cand,
            quoted_span="Fabricated quotation not in chunk",
            verified_chunk_rows=[valid_row],
        )
        is False
    )
    # Missing PG verification row fails release verification.
    assert (
        verify_legacy_citation_for_release(
            cand,
            verified_chunk_rows=[],
        )
        is False
    )
    # Fabricated span on raw mapping fails release verification.
    assert (
        verify_legacy_citation_for_release(
            AdaptedMixedCandidate(
                chunk_id=valid_id,
                item_id=valid_item,
                item_version_id=valid_ver,
                chunk_index=0,
                title="Policy",
                exact_text="Incident SLA is 15 minutes for SEV1.",
                retrieval_text="Incident SLA is 15 minutes for SEV1.",
                provenance_quality="legacy_baseline_file",
                is_legacy=True,
                has_exact_span=True,
                char_start=None,
                char_end=None,
            )
        )
        is False
    )


# ---------------------------------------------------------------------------
# 4. Rollback safety tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rollback_generation_enforces_tombstone_correction_and_manifest_guards() -> None:
    ws_id = str(uuid.uuid4())
    uid = str(uuid.uuid4())
    item_id = str(uuid.uuid4())
    ver_id = str(uuid.uuid4())
    src_rev_1 = str(uuid.uuid4())
    src_rev_2 = str(uuid.uuid4())
    deleted_rev = str(uuid.uuid4())

    fp_a = "a" * 64
    fp_b = "b" * 64
    build_compatible_id = str(uuid.uuid4())
    build_active_id = str(uuid.uuid4())
    build_deleted_src_id = str(uuid.uuid4())
    build_pre_corr_id = str(uuid.uuid4())

    store = InMemoryBackfillAndBuildStore(items=[])
    store.current_correction_rev_by_item[item_id] = 2
    store.deleted_source_revisions.add(deleted_rev)
    store.active_build_by_item[item_id] = build_active_id

    store.builds = {
        build_active_id: {
            "id": build_active_id,
            "item_id": item_id,
            "item_version_id": ver_id,
            "workspace_id": ws_id,
            "user_id": uid,
            "manifest_fingerprint": fp_a,
            "state": "ACTIVE",
            "revision_number": 2,
            "source_revision_ids": [src_rev_2],
        },
        build_compatible_id: {
            "id": build_compatible_id,
            "item_id": item_id,
            "item_version_id": ver_id,
            "workspace_id": ws_id,
            "user_id": uid,
            "manifest_fingerprint": fp_a,
            "state": "VALIDATED",
            "revision_number": 2,
            "source_revision_ids": [src_rev_2],
        },
        build_deleted_src_id: {
            "id": build_deleted_src_id,
            "item_id": item_id,
            "item_version_id": ver_id,
            "workspace_id": ws_id,
            "user_id": uid,
            "manifest_fingerprint": fp_a,
            "state": "VALIDATED",
            "revision_number": 2,
            "source_revision_ids": [deleted_rev],
        },
        build_pre_corr_id: {
            "id": build_pre_corr_id,
            "item_id": item_id,
            "item_version_id": ver_id,
            "workspace_id": ws_id,
            "user_id": uid,
            "manifest_fingerprint": fp_a,
            "state": "VALIDATED",
            "revision_number": 1,
            "source_revision_ids": [src_rev_1],
        },
    }

    runner = LegacyBackfillRunner(store=store, embedding_dimension=TEST_DIM)

    # 1) Refuses deletion tombstone target.
    with pytest.raises(UnsafeBuildRollbackError):
        await runner.rollback_generation(
            workspace_id=ws_id,
            user_id=uid,
            target_build_id=build_deleted_src_id,
            target_build=store.builds[build_deleted_src_id],
            expected_manifest_fingerprint=fp_a,
            current_correction_revision=2,
            deleted_source_revision_ids=[deleted_rev],
        )

    # 2) Refuses pre-correction superseded source revision.
    with pytest.raises(UnsafeBuildRollbackError):
        await runner.rollback_generation(
            workspace_id=ws_id,
            user_id=uid,
            target_build_id=build_pre_corr_id,
            target_build=store.builds[build_pre_corr_id],
            expected_manifest_fingerprint=fp_a,
            current_correction_revision=2,
        )

    # 3) Refuses mismatched manifest_fingerprint.
    with pytest.raises(UnsafeBuildRollbackError):
        await runner.rollback_generation(
            workspace_id=ws_id,
            user_id=uid,
            target_build_id=build_compatible_id,
            target_build=store.builds[build_compatible_id],
            expected_manifest_fingerprint=fp_b,
            current_correction_revision=2,
        )

    # 4) Refuses rolling back to already-ACTIVE build.
    with pytest.raises(UnsafeBuildRollbackError):
        await runner.rollback_generation(
            workspace_id=ws_id,
            user_id=uid,
            target_build_id=build_active_id,
            target_build=store.builds[build_active_id],
            expected_manifest_fingerprint=fp_a,
        )

    # Active build remained intact after all rejected rollback attempts.
    assert store.active_build_by_item[item_id] == build_active_id
    assert store.rollback_calls == []

    # 5) Compatible VALIDATED prior build with matching manifest & current correction succeeds.
    rolled = await runner.rollback_generation(
        workspace_id=ws_id,
        user_id=uid,
        target_build_id=build_compatible_id,
        target_build=store.builds[build_compatible_id],
        expected_manifest_fingerprint=fp_a,
        current_correction_revision=2,
        deleted_source_revision_ids=[deleted_rev],
    )
    assert rolled["id"] == build_compatible_id
    assert rolled["state"] == "ACTIVE"
    assert store.active_build_by_item[item_id] == build_compatible_id
    assert store.builds[build_active_id]["state"] == "VALIDATED"
