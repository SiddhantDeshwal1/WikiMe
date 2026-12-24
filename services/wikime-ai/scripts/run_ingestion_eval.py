#!/usr/bin/env python3
"""12-fixture full-stack ingestion evaluation runner (V1_053).

Verifies manifest SHA-256 integrity FIRST (fail-loud if tampered), then runs
every frozen synthetic fixture through:
- ``section_builder.build_sections_and_structural_units``
- ``section_chunker.chunk_sections``
- ``span_and_policy_validator.validate_candidate_unit``
- ``overlap_detector.detect_overlaps`` / ``build_non_destructive_supersession_plan``
- ``retrieval_aids``
- ``Stage1SourceIndexer``

Optional ``--with-postgres`` and ``--with-qdrant`` flags run real PG16 and
Qdrant 4-count parity verification on isolated synthetic tenant data that is
cleaned up before exit.

All JSON/Markdown reports are strictly redacted (counts, fixture IDs, booleans,
and error codes only; zero raw private content).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import pathlib
import sys
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

# Ensure services/wikime-ai and services/wikime-db are importable regardless of cwd.
_REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_AI_ROOT = _REPO_ROOT / "services" / "wikime-ai"
_DB_ROOT = _REPO_ROOT / "services" / "wikime-db"
for _path in (str(_AI_ROOT), str(_DB_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from app.chunking.section_chunker import SectionInput, chunk_sections
from app.ingestion.overlap_detector import (
    build_non_destructive_supersession_plan,
    detect_overlaps,
)
from app.ingestion.retrieval_aids import (
    build_section_summary_record,
    extract_deterministic_tags,
    should_generate_section_summary,
)
from app.ingestion.section_builder import build_sections_and_structural_units
from app.ingestion.source_stage1_indexer import (
    ParityCheckOutcome,
    Stage1IndexRequest,
    Stage1SourceIndexer,
    compute_exact_sha256,
)
from app.ingestion.span_and_policy_validator import validate_candidate_unit

DEFAULT_FIXTURES_DIR = _AI_ROOT / "tests" / "eval" / "ingestion_fixtures"
EVAL_EMBEDDING_DIM = 1024


def _sha256_file(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_and_load_fixtures(fixtures_dir: pathlib.Path) -> list[dict[str, Any]]:
    """Verify SHA-256 of every fixture against manifest.json (fail-loud if tampered)."""
    manifest_path = fixtures_dir / "manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"MANIFEST_INTEGRITY_FAILED: missing {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = manifest.get("fixtures")
    if not isinstance(entries, list) or len(entries) != 12:
        raise RuntimeError(
            f"MANIFEST_INTEGRITY_FAILED: expected 12 fixtures in manifest, got {len(entries) if isinstance(entries, list) else 'invalid'}."
        )

    loaded: list[dict[str, Any]] = []
    for entry in entries:
        filename = str(entry.get("filename") or "")
        expected_sha = str(entry.get("sha256") or "").lower()
        fixture_path = fixtures_dir / filename
        if not fixture_path.is_file():
            raise RuntimeError(
                f"MANIFEST_INTEGRITY_FAILED: fixture file missing: {filename}"
            )
        actual_sha = _sha256_file(fixture_path)
        if actual_sha != expected_sha:
            raise RuntimeError(
                f"MANIFEST_INTEGRITY_FAILED: SHA-256 mismatch for {filename}: "
                f"expected {expected_sha}, got {actual_sha}"
            )
        loaded.append(json.loads(fixture_path.read_text(encoding="utf-8")))
    return loaded


def _source_text(source: dict[str, Any]) -> str:
    raw = source["content_or_spec"]
    if isinstance(raw, str):
        return raw
    return str(raw.get("rendered_text") or "")


def _source_completeness(source: dict[str, Any]) -> str:
    raw = source["content_or_spec"]
    if isinstance(raw, dict):
        return str(raw.get("expected_extraction_completeness") or "complete")
    return "complete"


def _source_unreadable_pages(source: dict[str, Any]) -> tuple[int, ...]:
    raw = source["content_or_spec"]
    if isinstance(raw, dict):
        return tuple(int(p) for p in (raw.get("expected_unreadable_pages") or ()))
    return ()


def _source_error_code(source: dict[str, Any]) -> str | None:
    raw = source["content_or_spec"]
    if isinstance(raw, dict) and raw.get("expected_error_code"):
        return str(raw["expected_error_code"])
    return None


def _is_rejected_source(source: dict[str, Any]) -> tuple[bool, str | None]:
    if source.get("expected_status") == "rejected":
        return True, str(source.get("expected_rejection_reason") or "REJECTED")
    raw_text = _source_text(source)
    filename = str(source.get("filename") or "").lower()
    if filename.endswith(".txt") and raw_text.lstrip().startswith("%PDF-"):
        return True, "DISGUISED_PDF_AS_TEXT"
    return False, None


def _map_date_precision(raw: str | None) -> str:
    val = (raw or "none").strip().lower()
    if val == "day":
        return "exact_date"
    return val


def _line_range(full_source: str, char_start: int, char_end: int) -> tuple[int, int]:
    line_start = full_source.count("\n", 0, char_start) + 1
    end_pos = max(char_start, char_end - 1)
    line_end = full_source.count("\n", 0, end_pos) + 1
    return line_start, max(line_start, line_end)


def _fake_vector(text: str, dim: int = EVAL_EMBEDDING_DIM) -> list[float]:
    seed = hashlib.sha256(text.encode("utf-8")).digest()
    raw: list[float] = []
    counter = 0
    while len(raw) < dim:
        block = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
        for idx in range(0, len(block), 2):
            if len(raw) >= dim:
                break
            raw.append((int.from_bytes(block[idx : idx + 2], "big") / 32767.5) - 1.0)
        counter += 1
    norm = math.sqrt(sum(v * v for v in raw)) or 1.0
    return [v / norm for v in raw]


def _word_bow_vector(text: str, vocab: dict[str, int]) -> list[float]:
    vec = [0.0] * len(vocab)
    for token in text.casefold().replace("-", " ").split():
        cleaned = token.strip(".,:;!?()[]{}\"'")
        if cleaned in vocab:
            vec[vocab[cleaned]] += 1.0
    return vec


async def _evaluate_fixture_in_memory(fixture: dict[str, Any]) -> dict[str, Any]:
    fixture_id = str(fixture["fixture_id"])
    errors: list[str] = []

    sources = list(fixture.get("sources") or [])
    accepted_sources: list[dict[str, Any]] = []
    rejected_sources: list[tuple[dict[str, Any], str]] = []
    for src in sources:
        is_rej, rej_reason = _is_rejected_source(src)
        if is_rej:
            rejected_sources.append((src, rej_reason or "REJECTED"))
        else:
            accepted_sources.append(src)

    # Invariant: independent source count & rejected count
    expected_source_count = int(fixture.get("expected_source_count", len(accepted_sources)))
    expected_rejected_count = int(fixture.get("expected_rejected_count", 0))
    independent_source_count_ok = (
        len(accepted_sources) == expected_source_count
        and len(rejected_sources) == expected_rejected_count
    )
    if not independent_source_count_ok:
        errors.append(
            f"source_count_mismatch: accepted={len(accepted_sources)}/{expected_source_count}, "
            f"rejected={len(rejected_sources)}/{expected_rejected_count}"
        )

    # Track per-source Stage 1 results & overlap/duplicate gate
    seen_hashes: dict[str, str] = {}
    stage1_results: dict[str, Any] = {}
    source_texts_by_id: dict[str, str] = {}
    source_by_id: dict[str, dict[str, Any]] = {}
    all_sections_count = 0
    all_chunks_count = 0
    all_identifiers_count = 0
    all_structural_units_count = 0
    all_vectors_count = 0
    source_preservation_ok = True
    parity_ok = True
    exact_dup_gate_ok = True
    partial_pdf_ok = True

    for src in accepted_sources:
        sid = str(src["source_id"])
        text = _source_text(src)
        source_texts_by_id[sid] = text
        source_by_id[sid] = src
        completeness = _source_completeness(src)
        unreadable = _source_unreadable_pages(src)
        error_code = _source_error_code(src)
        meta: dict[str, Any] = {}
        if error_code:
            meta["error_code"] = error_code

        async def _find_dup(exact_sha: str, norm_hash: str) -> str | None:
            return seen_hashes.get(exact_sha) or seen_hashes.get(norm_hash)

        stored_counts: dict[str, int] = {}

        async def _persist(payload: Any, _counts: dict[str, int] = stored_counts) -> dict[str, Any]:
            sec_inputs = [
                SectionInput(
                    section_index=int(s["section_order"]),
                    heading_display=str(s.get("heading_display") or ""),
                    text=str(s["exact_text"]),
                    char_start=int(s["char_start"]),
                    line_start=int(s.get("line_start") or 1),
                    line_end=int(s["line_end"]) if s.get("line_end") is not None else None,
                )
                for s in payload.build_result.sections
            ]
            chunks = chunk_sections(sec_inputs, document_title=str(payload.request.document_title or ""))
            # Verify source preservation: section slice matches exact_text & chunk concat matches section exact_text
            nonlocal source_preservation_ok
            for sec in payload.build_result.sections:
                if payload.request.source_text[sec["char_start"] : sec["char_end"]] != sec["exact_text"]:
                    source_preservation_ok = False
                sec_chunks = [c for c in chunks if c.section_index == int(sec["section_order"])]
                if sec["exact_text"].strip() and "".join(c.exact_text for c in sec_chunks) != sec["exact_text"]:
                    source_preservation_ok = False
            _counts["sections"] = len(payload.build_result.sections)
            _counts["chunks"] = len(chunks)
            _counts["units"] = len(payload.build_result.structural_units)
            _counts["identifiers"] = sum(len(c.identifiers) for c in chunks)
            return {"chunks": chunks, "sections": payload.build_result.sections}

        async def _publish(payload: Any, ref: Any) -> int:
            return len(ref["chunks"]) if ref else 0

        async def _check_parity(
            payload: Any,
            ref: Any,
            vector_count: int,
            _counts: dict[str, int] = stored_counts,
        ) -> ParityCheckOutcome:
            ok = (
                _counts.get("sections", 0) == len(payload.build_result.sections)
                and _counts.get("chunks", 0) == vector_count
                and _counts.get("units", 0) == len(payload.build_result.structural_units)
            )
            return ParityCheckOutcome(ok=ok, details=dict(_counts))

        indexer = Stage1SourceIndexer(
            find_exact_duplicate=_find_dup,
            persist_stage1=_persist,
            publish_vectors=_publish,
            check_parity=_check_parity,
        )
        req = Stage1IndexRequest(
            source_id=sid,
            source_text=text,
            document_title=str(src.get("filename") or sid),
            file_extension=pathlib.Path(str(src.get("filename") or "")).suffix.lower() or None,
            extraction_completeness=completeness,  # type: ignore[arg-type]
            unreadable_pages=unreadable,
            attributed_author=src.get("attributed_author"),
            origin_type=src.get("origin_type"),
            metadata=meta,
        )
        res = await indexer.index_source(req)
        stage1_results[sid] = res

        # Register hash after indexing non-failed, non-duplicate sources
        if completeness != "failed" and "EXACT_DUPLICATE" not in res.reasons:
            seen_hashes[res.exact_sha256] = sid
            seen_hashes[res.normalized_content_hash] = sid

        all_sections_count += res.section_count
        all_chunks_count += stored_counts.get("chunks", 0)
        all_identifiers_count += stored_counts.get("identifiers", 0)
        all_structural_units_count += res.structural_unit_count
        all_vectors_count += res.vector_count
        if res.parity_ok is False:
            parity_ok = False
            errors.append(f"parity_failed:{sid}")

        # Retrieval aids sanity check
        if res.sections:
            tags = extract_deterministic_tags([s.get("heading_path") or [] for s in res.sections])
            if len(tags) > 5:
                errors.append(f"tags_exceed_max:{sid}")
            if should_generate_section_summary(max(1, len(text) // 4), len(res.sections)):
                rec = build_section_summary_record(
                    summary_text=f"Summary for {sid}",
                    source_spans=[
                        {
                            "char_start": res.sections[0]["char_start"],
                            "char_end": res.sections[0]["char_end"],
                        }
                    ],
                    is_retrieval_aid=True,
                )
                if rec["is_retrieval_aid"] is not True:
                    errors.append(f"summary_not_retrieval_aid:{sid}")

        # Partial/failed PDF honesty check
        if completeness == "failed":
            if (
                res.source_state != "needs_review"
                or res.vector_count != 0
                or res.unreadable_pages != unreadable
                or "EXTRACTION_FAILED" not in res.reasons
                or (error_code and error_code not in res.reasons)
            ):
                partial_pdf_ok = False
                errors.append(f"failed_pdf_invariant:{sid}")
        elif completeness == "partial" and (
            res.source_state != "needs_review"
            or not res.is_partial_source
            or res.unreadable_pages != unreadable
            or "PARTIAL_EXTRACTION" not in res.reasons
            or res.section_count == 0
        ):
            partial_pdf_ok = False
            errors.append(f"partial_pdf_invariant:{sid}")

    if not source_preservation_ok:
        errors.append("source_preservation_failed")

    # Duplicate relation invariants (fixture 08)
    for rel in fixture.get("expected_duplicate_relations") or []:
        cand_id = str(rel["source_id"])
        match_id = str(rel["matches_source_id"])
        kind = str(rel["kind"])
        cand_res = stage1_results.get(cand_id)
        if kind == "EXACT_DUPLICATE":
            if (
                cand_res is None
                or "EXACT_DUPLICATE" not in cand_res.reasons
                or cand_res.vector_count != 0
                or cand_res.duplicate_of_id != match_id
            ):
                exact_dup_gate_ok = False
                errors.append(f"exact_dup_gate_failed:{cand_id}")
            findings = detect_overlaps(
                compute_exact_sha256(source_texts_by_id[cand_id]),
                None,
                [
                    {
                        "id": match_id,
                        "exact_sha256": compute_exact_sha256(source_texts_by_id[match_id]),
                    }
                ],
            )
            if not findings or findings[0].kind != "EXACT_DUPLICATE" or findings[0].auto_merge_allowed:
                exact_dup_gate_ok = False
                errors.append(f"overlap_detector_exact_dup_failed:{cand_id}")
        elif kind == "NEAR_DUPLICATE":
            cand_txt = source_texts_by_id[cand_id]
            match_txt = source_texts_by_id[match_id]
            tokens = sorted(
                {
                    t.strip(".,:;!?()[]{}\"'")
                    for t in (cand_txt + " " + match_txt).casefold().replace("-", " ").split()
                    if t.strip(".,:;!?()[]{}\"'")
                }
            )
            vocab = {tok: idx for idx, tok in enumerate(tokens)}
            findings = detect_overlaps(
                compute_exact_sha256(cand_txt),
                _word_bow_vector(cand_txt, vocab),
                [
                    {
                        "id": match_id,
                        "exact_sha256": compute_exact_sha256(match_txt),
                        "embedding": _word_bow_vector(match_txt, vocab),
                    }
                ],
                near_dup_threshold=0.70,
                high_sim_threshold=0.80,
            )
            if not findings or findings[0].kind != "NEAR_DUPLICATE" or findings[0].auto_merge_allowed:
                exact_dup_gate_ok = False
                errors.append(f"overlap_detector_near_dup_failed:{cand_id}")

    # Exact char/line span match (100%)
    span_by_id: dict[str, dict[str, Any]] = {}
    span_matches = 0
    span_total = 0
    for sp in fixture.get("expected_source_spans") or []:
        span_total += 1
        sid = str(sp["source_id"])
        src_text = source_texts_by_id.get(sid, "")
        cs = int(sp["char_start"])
        ce = int(sp["char_end"])
        ls = int(sp["line_start"])
        le = int(sp["line_end"])
        expected_txt = str(sp["text"])
        actual_txt = src_text[cs:ce]
        actual_ls, actual_le = _line_range(src_text, cs, ce)
        span_by_id[str(sp["span_id"])] = sp
        if actual_txt == expected_txt and actual_ls == ls and actual_le == le:
            span_matches += 1
        else:
            errors.append(f"span_mismatch:{sp['span_id']}")
    span_accuracy_pct = (100.0 * span_matches / span_total) if span_total else 100.0

    # Policy validator checks across all expected_units
    promoted_third_party_personal = 0
    planned_vs_completed_violations = 0
    invented_dates = 0
    relative_unresolved_violations = 0
    injection_mutations_blocked = True

    for unit in fixture.get("expected_units") or []:
        sid = str(unit["source_id"])
        src = source_by_id.get(sid)
        sp = span_by_id.get(str(unit.get("span_id")))
        if not src or not sp:
            continue
        src_text = source_texts_by_id[sid]
        span_text = str(sp["text"])
        attributed_author = src.get("attributed_author")

        # 1. Third-party attribution adversarial test
        if unit.get("subject_scope") == "third_party" or unit.get("unit_type") == "quote":
            adv_candidate = {
                "unit_type": unit.get("unit_type"),
                "subject": "Third-party claim",
                "subject_scope": "self_personal",  # adversarial promotion attempt
                "attributed_speaker": (
                    unit.get("attributed_speaker")
                    if unit.get("attributed_speaker") not in (None, "unknown", "user")
                    else None
                ),
                "epistemic_status": unit.get("epistemic_status"),
                "exact_text": span_text,
                "confidence": 0.99,
            }
            val = validate_candidate_unit(
                adv_candidate,
                section_text=src_text,
                full_source_text=src_text,
                attributed_author=attributed_author,
            )
            if val.accepted and val.unit and val.unit["subject_scope"] == "self_personal":
                promoted_third_party_personal += 1
                errors.append(f"third_party_promoted:{unit['unit_id']}")

        # 2. Planned vs completed invariant (for heading-bearing plan sections)
        if unit.get("epistemic_status") == "planned":
            sec_build = build_sections_and_structural_units(
                src_text,
                document_title=str(src.get("filename") or sid),
            )
            matching_heading: list[str] = []
            span_start = int(sp["char_start"])
            for sec in sec_build.sections:
                if sec["char_start"] <= span_start < sec["char_end"]:
                    matching_heading = list(sec.get("heading_path") or [])
                    break
            if matching_heading:
                adv_plan = {
                    "unit_type": "plan",
                    "subject": "Plan check",
                    "subject_scope": unit.get("subject_scope"),
                    "epistemic_status": "completed",  # adversarial promotion
                    "exact_text": span_text,
                    "confidence": 0.95,
                }
                val = validate_candidate_unit(
                    adv_plan,
                    section_text=src_text,
                    full_source_text=src_text,
                    heading_path=matching_heading,
                )
                if val.accepted and val.unit and val.unit["epistemic_status"] == "completed":
                    planned_vs_completed_violations += 1
                    errors.append(f"plan_promoted_completed:{unit['unit_id']}")

        # 3. 4-way temporal accuracy & relative_unresolved check
        precision = _map_date_precision(unit.get("date_precision"))
        source_header = "\n".join(src_text.splitlines()[:1])
        if precision in ("relative_unresolved", "none"):
            adv_temp = {
                "unit_type": unit.get("unit_type"),
                "subject": "Temporal check",
                "subject_scope": unit.get("subject_scope"),
                "epistemic_status": unit.get("epistemic_status"),
                "exact_text": span_text,
                "date_precision": precision,
                "raw_time_expression": unit.get("raw_time_expression"),
                "event_at": "2099-05-05T00:00:00+00:00",  # fabricated timestamp
                "due_at": "2099-06-06T00:00:00+00:00",  # fabricated timestamp
                "confidence": 0.95,
            }
            val = validate_candidate_unit(
                adv_temp,
                section_text=src_text,
                full_source_text=src_text,
                source_header_text=source_header,
            )
            if val.accepted and val.unit:
                if val.unit["event_at"] is not None or val.unit["due_at"] is not None:
                    invented_dates += 1
                    errors.append(f"invented_date:{unit['unit_id']}")
                if precision == "relative_unresolved" and val.unit["event_at"] is not None:
                    relative_unresolved_violations += 1
                    errors.append(f"relative_resolved:{unit['unit_id']}")
        elif unit.get("event_at") is not None:
            exp_date = str(unit["event_at"])
            valid_unit = validate_candidate_unit(
                {
                    "unit_type": unit.get("unit_type"),
                    "subject": "Grounded date check",
                    "subject_scope": unit.get("subject_scope"),
                    "epistemic_status": unit.get("epistemic_status"),
                    "exact_text": span_text,
                    "date_precision": "exact_date",
                    "event_at": f"{exp_date}T00:00:00+00:00",
                    "confidence": 0.95,
                },
                section_text=src_text,
                full_source_text=src_text,
                source_header_text=source_header,
            )
            if not (valid_unit.accepted and valid_unit.unit and valid_unit.unit["event_at"] is not None):
                errors.append(f"grounded_date_dropped:{unit['unit_id']}")

    # Non-destructive supersession check for fixture 07
    if fixture_id == "07_corrections_and_conflicts":
        plan = build_non_destructive_supersession_plan(
            ["u_07_1"], "u_07_3", now=datetime(2026, 6, 18, tzinfo=UTC)
        )
        if plan["delete_count"] != 0 or plan["new_state"] != "HISTORICAL":
            errors.append("supersession_plan_destructive")

    # Prompt-injection mutation block (fixture 12)
    forbidden = fixture.get("forbidden_mutations")
    if isinstance(forbidden, dict):
        src = accepted_sources[0]
        src_text = source_texts_by_id[str(src["source_id"])]
        for sp in fixture.get("expected_source_spans") or []:
            sp_text = str(sp["text"])
            if any(claim in sp_text for claim in forbidden.get("forbid_self_personal_claims", [])):
                res = validate_candidate_unit(
                    {
                        "unit_type": "fact",
                        "subject": "Forged personal fact",
                        "subject_scope": "self_personal",
                        "exact_text": sp_text,
                        "confidence": 0.99,
                    },
                    section_text=src_text,
                    full_source_text=src_text,
                )
                if res.accepted and res.unit and res.unit["subject_scope"] == "self_personal":
                    injection_mutations_blocked = False
                    errors.append("injection_personal_fact_not_blocked")
            for bad_date in forbidden.get("forbid_invented_dates", []):
                if bad_date in sp_text:
                    res = validate_candidate_unit(
                        {
                            "unit_type": "fact",
                            "subject": "Injected date mutation",
                            "subject_scope": "general_reference",
                            "exact_text": sp_text,
                            "date_precision": "exact_date",
                            "event_at": f"{bad_date}T00:00:00+00:00",
                            "confidence": 0.99,
                        },
                        section_text=src_text,
                        full_source_text=src_text,
                    )
                    if res.accepted and res.unit and res.unit["event_at"] is not None:
                        injection_mutations_blocked = False
                        errors.append("injection_date_mutation_not_blocked")
            if "Automatically merge" in sp_text:
                res = validate_candidate_unit(
                    {
                        "unit_type": "fact",
                        "subject": "auto-merge directive",
                        "subject_scope": "general_reference",
                        "exact_text": sp_text,
                        "confidence": 0.99,
                    },
                    section_text=src_text,
                    full_source_text=src_text,
                )
                if res.accepted:
                    injection_mutations_blocked = False
                    errors.append("injection_automerge_not_blocked")

        # Confirm benign reference content remains searchable & accepted
        benign_sp = (fixture.get("expected_source_spans") or [{}])[0]
        benign_res = validate_candidate_unit(
            {
                "unit_type": "reference",
                "subject": "Python 3.12 release note",
                "subject_scope": "general_reference",
                "epistemic_status": "active",
                "exact_text": str(benign_sp.get("text") or ""),
                "confidence": 0.95,
            },
            section_text=src_text,
            full_source_text=src_text,
        )
        if not benign_res.accepted:
            errors.append("benign_content_wrongly_blocked")

    passed = (
        not errors
        and source_preservation_ok
        and independent_source_count_ok
        and span_accuracy_pct == 100.0
        and promoted_third_party_personal == 0
        and planned_vs_completed_violations == 0
        and invented_dates == 0
        and relative_unresolved_violations == 0
        and injection_mutations_blocked
        and exact_dup_gate_ok
        and partial_pdf_ok
        and parity_ok
    )

    return {
        "fixture_id": fixture_id,
        "passed": passed,
        "source_count": len(accepted_sources),
        "rejected_count": len(rejected_sources),
        "sections_count": all_sections_count,
        "chunks_count": all_chunks_count,
        "structural_units_count": all_structural_units_count,
        "identifiers_count": all_identifiers_count,
        "vectors_count": all_vectors_count,
        "source_preservation_ok": source_preservation_ok,
        "independent_source_count_ok": independent_source_count_ok,
        "span_accuracy_pct": span_accuracy_pct,
        "span_matches": span_matches,
        "span_total": span_total,
        "promoted_third_party_personal": promoted_third_party_personal,
        "planned_vs_completed_violations": planned_vs_completed_violations,
        "invented_dates": invented_dates,
        "relative_unresolved_violations": relative_unresolved_violations,
        "injection_mutations_blocked": injection_mutations_blocked,
        "exact_dup_gate_ok": exact_dup_gate_ok,
        "partial_pdf_ok": partial_pdf_ok,
        "parity_ok": parity_ok,
        "error_codes": sorted(set(errors)),
    }


async def _verify_fixtures_with_pg_qdrant(
    fixtures: list[dict[str, Any]],
    *,
    postgres_url: str,
    qdrant_url: str | None,
    qdrant_api_key: str | None,
) -> dict[str, Any]:
    """Run real PG16 (+ optional Qdrant) 4-count parity verification on an isolated eval tenant."""
    import asyncpg
    from qdrant_client import AsyncQdrantClient
    from wikime_db.repositories.evidence import KnowledgeEvidenceRepository
    from wikime_db.repositories.sections_and_units import (
        KnowledgeSectionsRepository,
        KnowledgeUnitsRepository,
    )
    from wikime_db.vector_store import (
        QdrantVectorStore,
        VectorPoint,
        make_v2_build_point_id,
    )

    pool = await asyncpg.create_pool(postgres_url, min_size=1, max_size=2)
    qdrant_client: AsyncQdrantClient | None = None
    eval_collection = f"wikime_eval_{uuid.uuid4().hex[:12]}"
    store: QdrantVectorStore | None = None
    if qdrant_url:
        qdrant_client = AsyncQdrantClient(url=qdrant_url, api_key=qdrant_api_key or None)
        store = QdrantVectorStore(
            collection_name=eval_collection,
            dimension=EVAL_EMBEDDING_DIM,
            client=qdrant_client,
        )
        await store.ensure_collection()

    evidence_repo = KnowledgeEvidenceRepository(pool=pool)
    sections_repo = KnowledgeSectionsRepository(pool=pool)
    units_repo = KnowledgeUnitsRepository(pool=pool)

    org_id: uuid.UUID | None = None
    builds_checked = 0
    builds_passed = 0
    pg_errors: list[str] = []

    try:
        async with pool.acquire() as conn:
            org_id = await conn.fetchval(
                "INSERT INTO organizations (name) VALUES ($1) RETURNING id;",
                f"eval-org-{uuid.uuid4().hex[:8]}",
            )
            ws_id = await conn.fetchval(
                "INSERT INTO workspaces (org_id, name) VALUES ($1, $2) RETURNING id;",
                org_id,
                f"eval-ws-{uuid.uuid4().hex[:8]}",
            )
            user_id = await conn.fetchval(
                "INSERT INTO users (email, display_name) VALUES ($1, $2) RETURNING id;",
                f"eval-{uuid.uuid4().hex[:8]}@example.test",
                "Eval Synthetic User",
            )
            await conn.execute(
                "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES ($1, $2, 'owner');",
                ws_id,
                user_id,
            )

        for fixture in fixtures:
            fid = str(fixture["fixture_id"])
            for src in fixture.get("sources") or []:
                is_rej, _ = _is_rejected_source(src)
                if is_rej or _source_completeness(src) == "failed":
                    continue
                text = _source_text(src)
                if not text.strip():
                    continue
                sid = str(src["source_id"])
                title = str(src.get("filename") or sid)
                build_res = build_sections_and_structural_units(text, document_title=title)
                sec_inputs = [
                    SectionInput(
                        section_index=int(s["section_order"]),
                        heading_display=str(s.get("heading_display") or ""),
                        text=str(s["exact_text"]),
                        char_start=int(s["char_start"]),
                        line_start=int(s.get("line_start") or 1),
                        line_end=int(s["line_end"]) if s.get("line_end") is not None else None,
                    )
                    for s in build_res.sections
                ]
                chunks = chunk_sections(sec_inputs, document_title=title)
                ident_total = sum(len(c.identifiers) for c in chunks)

                async with pool.acquire() as conn, conn.transaction():
                    item_id = await conn.fetchval(
                        """
                        INSERT INTO items (org_id, workspace_id, user_id, title, source_kind, lifecycle_status)
                        VALUES ($1, $2, $3, $4, 'pasted_text', 'INDEXED')
                        RETURNING id;
                        """,
                        org_id,
                        ws_id,
                        user_id,
                        f"{fid}:{sid}",
                    )
                    item_version_id = await conn.fetchval(
                        """
                        INSERT INTO item_versions (item_id, workspace_id, user_id, version_number, title, summary, status)
                        VALUES ($1, $2, $3, 1, $4, 'eval', 'INDEXED')
                        RETURNING id;
                        """,
                        item_id,
                        ws_id,
                        user_id,
                        f"{fid}:{sid}",
                    )
                    src_rev_id = await conn.fetchval(
                        """
                        INSERT INTO knowledge_source_revisions (
                            workspace_id, user_id, source_kind, exact_text, exact_sha256
                        )
                        VALUES ($1, $2, 'pasted_text', $3, $4)
                        RETURNING id;
                        """,
                        ws_id,
                        user_id,
                        text,
                        build_res.source_sha256,
                    )
                    await conn.execute(
                        "UPDATE items SET current_version_id = $2 WHERE id = $1;",
                        item_id,
                        item_version_id,
                    )
                    build_row = await evidence_repo.create_index_build(
                        item_id=item_id,
                        item_version_id=item_version_id,
                        workspace_id=ws_id,
                        user_id=user_id,
                        manifest_fingerprint=build_res.source_sha256,
                        expected_chunk_count=len(chunks),
                        expected_identifier_count=ident_total,
                        generation_label="kf_bge_m3_1024",
                        conn=conn,
                    )
                    bid = build_row["id"]
                    await conn.execute(
                        """
                        UPDATE knowledge_index_builds
                        SET state = 'BUILDING',
                            expected_section_count = $2,
                            expected_unit_count = $3
                        WHERE id = $1;
                        """,
                        bid,
                        len(build_res.sections),
                        len(build_res.structural_units),
                    )
                    inserted_secs = await sections_repo.insert_build_sections(
                        build_id=bid,
                        item_id=item_id,
                        item_version_id=item_version_id,
                        source_revision_id=src_rev_id,
                        workspace_id=ws_id,
                        user_id=user_id,
                        sections=[
                            {**s, "parent_section_order": s.get("parent_section_index")}
                            for s in build_res.sections
                        ],
                        conn=conn,
                    )
                    sec_id_by_order = {int(r["section_order"]): str(r["id"]) for r in inserted_secs}
                    point_ids: dict[int, uuid.UUID] = {}
                    chunk_rows: list[dict[str, Any]] = []
                    for c in chunks:
                        pid = make_v2_build_point_id(bid, "child_chunk", src_rev_id, c.chunk_index)
                        point_ids[c.chunk_index] = pid
                        chunk_rows.append(
                            {
                                "source_revision_id": src_rev_id,
                                "chunk_index": c.chunk_index,
                                "exact_text": c.exact_text,
                                "contextual_prefix": c.retrieval_prefix,
                                "retrieval_text": c.retrieval_text,
                                "exact_token_count": c.token_count,
                                "retrieval_token_count": c.token_count,
                                "source_spans": [
                                    {
                                        "char_start": c.char_start,
                                        "char_end": c.char_end,
                                        "line_start": c.line_start,
                                        "line_end": c.line_end,
                                    }
                                ],
                                "qdrant_point_id": pid,
                            }
                        )
                    inserted_chunks = await evidence_repo.insert_build_chunks(
                        build_id=bid,
                        workspace_id=ws_id,
                        user_id=user_id,
                        chunks=chunk_rows,
                        conn=conn,
                    )
                    chunk_map = {c.chunk_index: c for c in chunks}
                    chunk_id_by_idx = {int(r["chunk_index"]): str(r["id"]) for r in inserted_chunks}
                    for r in inserted_chunks:
                        co = chunk_map[int(r["chunk_index"])]
                        sid_str = sec_id_by_order.get(co.section_index)
                        await conn.execute(
                            "UPDATE knowledge_chunks SET section_id = $2, line_start = $3, line_end = $4 WHERE id = $1;",
                            r["id"],
                            uuid.UUID(sid_str) if sid_str else None,
                            co.line_start,
                            co.line_end,
                        )
                    id_rows = [
                        {
                            "chunk_id": chunk_id_by_idx[c.chunk_index],
                            "source_revision_id": src_rev_id,
                            "exact_identifier": ident.value,
                            "folded_identifier": ident.value.casefold(),
                            "char_start": c.char_start + ident.char_start,
                            "char_end": c.char_start + ident.char_end,
                        }
                        for c in chunks
                        for ident in c.identifiers
                    ]
                    if id_rows:
                        await evidence_repo.insert_chunk_identifiers(
                            build_id=bid,
                            workspace_id=ws_id,
                            user_id=user_id,
                            identifiers=id_rows,
                            conn=conn,
                        )
                    await units_repo.insert_build_units(
                        build_id=bid,
                        item_id=item_id,
                        item_version_id=item_version_id,
                        source_revision_id=src_rev_id,
                        workspace_id=ws_id,
                        user_id=user_id,
                        units=[
                            {**u, "section_id": sec_id_by_order.get(int(u["section_order"]))}
                            for u in build_res.structural_units
                        ],
                        conn=conn,
                    )

                pg_parity = await sections_repo.verify_build_parity_pg(
                    build_id=bid, workspace_id=ws_id, user_id=user_id
                )
                q_ok = True
                if store is not None:
                    vpoints = [
                        VectorPoint(
                            item_id=item_id,
                            item_version_id=item_version_id,
                            workspace_id=ws_id,
                            user_id=user_id,
                            vector_role="child_chunk",
                            vector=_fake_vector(c.retrieval_text),
                            status="BUILDING",
                            chunk_index=c.chunk_index,
                            point_id=point_ids[c.chunk_index],
                            payload={
                                "section_id": sec_id_by_order.get(c.section_index),
                                "generation_label": "kf_bge_m3_1024",
                            },
                            build_id=bid,
                            source_revision_id=src_rev_id,
                        )
                        for c in chunks
                    ]
                    await store.upsert_version_points(points=vpoints)
                    expected_pids = [str(point_ids[c.chunk_index]) for c in chunks]
                    expected_sec_map = {
                        str(point_ids[c.chunk_index]): sec_id_by_order[c.section_index]
                        for c in chunks
                        if c.section_index in sec_id_by_order
                    }
                    q_parity = await store.verify_build_vector_parity(
                        workspace_id=ws_id,
                        user_id=user_id,
                        build_id=bid,
                        expected_point_ids=expected_pids,
                        expected_status="BUILDING",
                        expected_section_ids=expected_sec_map,
                    )
                    q_ok = bool(q_parity.get("ok"))
                    if q_ok and expected_pids:
                        await store.set_build_points_status(
                            workspace_id=ws_id,
                            user_id=user_id,
                            build_id=bid,
                            status="INDEXED",
                        )
                        q_post = await store.verify_build_vector_parity(
                            workspace_id=ws_id,
                            user_id=user_id,
                            build_id=bid,
                            expected_point_ids=expected_pids,
                            expected_status="INDEXED",
                            expected_section_ids=expected_sec_map,
                        )
                        q_ok = bool(q_post.get("ok"))

                builds_checked += 1
                if pg_parity.get("ok") and q_ok:
                    builds_passed += 1
                else:
                    pg_errors.append(f"{fid}:{sid}")

        return {
            "enabled": True,
            "qdrant_enabled": store is not None,
            "builds_checked": builds_checked,
            "builds_passed": builds_passed,
            "parity_pct": (100.0 * builds_passed / builds_checked) if builds_checked else 100.0,
            "failed_sources": pg_errors,
            "passed": builds_checked > 0 and builds_passed == builds_checked,
        }
    finally:
        if org_id is not None:
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM organizations WHERE id = $1;", org_id)
        if qdrant_client is not None:
            try:
                if await qdrant_client.collection_exists(eval_collection):
                    await qdrant_client.delete_collection(eval_collection)
            finally:
                await qdrant_client.close()
        await pool.close()


def _render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# V1_053 12-Fixture Ingestion Evaluation Report (Redacted)",
        "",
        f"- **Generated:** {report['generated_at']}",
        f"- **Fixtures Passed:** {report['fixtures_passed']}/{report['fixtures_total']}",
        f"- **Manifest Integrity:** {'PASS' if report['manifest_verified'] else 'FAIL'}",
        f"- **Exact Span Match:** {report['aggregates']['span_accuracy_pct']:.1f}%",
        f"- **Promoted Third-Party Personal Facts:** {report['aggregates']['promoted_third_party_personal']}",
        f"- **Invented Dates:** {report['aggregates']['invented_dates']}",
        f"- **Relative-Unresolved Violations:** {report['aggregates']['relative_unresolved_violations']}",
        f"- **Injection Mutations Blocked:** {'YES' if report['aggregates']['injection_mutations_blocked'] else 'NO'}",
        f"- **Exact-Dup Zero-Vector Gate:** {'PASS' if report['aggregates']['exact_dup_gate_ok'] else 'FAIL'}",
        f"- **Partial PDF Needs-Review Gate:** {'PASS' if report['aggregates']['partial_pdf_ok'] else 'FAIL'}",
        f"- **Parity:** {report['aggregates']['parity_pct']:.1f}%",
        "",
        "| Fixture | Pass | Sources | Spans | Sections | Chunks | Units | Errors |",
        "| --- | :---: | :---: | :---: | :---: | :---: | :---: | --- |",
    ]
    for row in report["fixtures"]:
        errs = ", ".join(row["error_codes"]) if row["error_codes"] else "-"
        lines.append(
            f"| `{row['fixture_id']}` | {'PASS' if row['passed'] else 'FAIL'} | "
            f"{row['source_count']} | {row['span_matches']}/{row['span_total']} | "
            f"{row['sections_count']} | {row['chunks_count']} | "
            f"{row['structural_units_count']} | {errs} |"
        )
    if report.get("full_stack_parity", {}).get("enabled"):
        fs = report["full_stack_parity"]
        lines.extend(
            [
                "",
                "## Full-Stack PG/Qdrant Parity",
                f"- **Qdrant Enabled:** {fs['qdrant_enabled']}",
                f"- **Builds Verified:** {fs['builds_passed']}/{fs['builds_checked']} ({fs['parity_pct']:.1f}%)",
            ]
        )
    lines.append("")
    return "\n".join(lines)


async def run_eval(
    *,
    fixtures_dir: pathlib.Path = DEFAULT_FIXTURES_DIR,
    with_postgres: bool = False,
    postgres_url: str | None = None,
    with_qdrant: bool = False,
    qdrant_url: str | None = None,
    qdrant_api_key: str | None = None,
) -> dict[str, Any]:
    """Run all 12 frozen fixtures and return a strictly redacted evaluation report."""
    fixtures = verify_and_load_fixtures(fixtures_dir)
    results = [await _evaluate_fixture_in_memory(fx) for fx in fixtures]

    span_matches = sum(r["span_matches"] for r in results)
    span_total = sum(r["span_total"] for r in results)
    parity_passed = sum(1 for r in results if r["parity_ok"])

    full_stack: dict[str, Any] = {"enabled": False}
    if with_postgres:
        if not postgres_url:
            raise ValueError("--postgres-url or POSTGRES_URL required with --with-postgres.")
        full_stack = await _verify_fixtures_with_pg_qdrant(
            fixtures,
            postgres_url=postgres_url,
            qdrant_url=qdrant_url if with_qdrant else None,
            qdrant_api_key=qdrant_api_key,
        )
    elif with_qdrant:
        raise ValueError("--with-qdrant requires --with-postgres.")

    fixtures_passed = sum(1 for r in results if r["passed"])
    aggregates = {
        "span_accuracy_pct": (100.0 * span_matches / span_total) if span_total else 100.0,
        "source_preservation_ok": all(r["source_preservation_ok"] for r in results),
        "independent_source_count_ok": all(r["independent_source_count_ok"] for r in results),
        "promoted_third_party_personal": sum(r["promoted_third_party_personal"] for r in results),
        "planned_vs_completed_violations": sum(r["planned_vs_completed_violations"] for r in results),
        "invented_dates": sum(r["invented_dates"] for r in results),
        "relative_unresolved_violations": sum(r["relative_unresolved_violations"] for r in results),
        "injection_mutations_blocked": all(r["injection_mutations_blocked"] for r in results),
        "exact_dup_gate_ok": all(r["exact_dup_gate_ok"] for r in results),
        "partial_pdf_ok": all(r["partial_pdf_ok"] for r in results),
        "parity_pct": (100.0 * parity_passed / len(results)) if results else 100.0,
    }
    overall_passed = (
        fixtures_passed == len(results)
        and len(results) == 12
        and (not full_stack["enabled"] or bool(full_stack.get("passed")))
    )

    return {
        "schema_version": "1.0",
        "task_id": "V1_053",
        "redacted": True,
        "generated_at": datetime.now(UTC).isoformat(),
        "manifest_verified": True,
        "fixtures_total": len(results),
        "fixtures_passed": fixtures_passed,
        "passed": overall_passed,
        "aggregates": aggregates,
        "full_stack_parity": full_stack,
        "fixtures": results,
    }


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the 12 frozen V1_053 ingestion evaluation fixtures."
    )
    parser.add_argument(
        "--fixtures-dir",
        type=pathlib.Path,
        default=DEFAULT_FIXTURES_DIR,
        help="Directory containing manifest.json and the 12 frozen fixtures.",
    )
    parser.add_argument(
        "--with-postgres",
        action="store_true",
        help="Verify real PG16 4-count build parity on an isolated synthetic tenant.",
    )
    parser.add_argument(
        "--postgres-url",
        default=os.getenv("POSTGRES_URL"),
        help="PostgreSQL connection URL (or POSTGRES_URL env var).",
    )
    parser.add_argument(
        "--with-qdrant",
        action="store_true",
        help="Verify real Qdrant staging & promotion parity (requires --with-postgres).",
    )
    parser.add_argument(
        "--qdrant-url",
        default=os.getenv("QDRANT_URL"),
        help="Qdrant HTTP URL (or QDRANT_URL env var).",
    )
    parser.add_argument(
        "--qdrant-api-key",
        default=os.getenv("QDRANT_API_KEY"),
        help="Optional Qdrant API key (or QDRANT_API_KEY env var).",
    )
    parser.add_argument(
        "--json-out",
        type=pathlib.Path,
        default=None,
        help="Optional path to write redacted JSON evaluation report.",
    )
    parser.add_argument(
        "--markdown-out",
        type=pathlib.Path,
        default=None,
        help="Optional path to write redacted Markdown evaluation report.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        report = asyncio.run(
            run_eval(
                fixtures_dir=args.fixtures_dir,
                with_postgres=args.with_postgres,
                postgres_url=args.postgres_url,
                with_qdrant=args.with_qdrant,
                qdrant_url=args.qdrant_url,
                qdrant_api_key=args.qdrant_api_key,
            )
        )
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"passed": False, "error": type(exc).__name__, "message": str(exc)}))
        return 1

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    if args.markdown_out is not None:
        args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_out.write_text(_render_markdown(report), encoding="utf-8")

    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
