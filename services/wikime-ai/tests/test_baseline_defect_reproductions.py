"""Minimal reproductions of the 4 documented v1 baseline defects (P00.S2.T5).

Each test asserts the target accuracy-first invariant and is marked `xfail(strict=True)`
while the v1 baseline defect remains present. Removing each marker happens in its
corresponding remediation phase (Phases 2, 3, 8, and 10).
"""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import pytest

from app.chunking.chunker import OfflineRegexTokenizer
from app.conflicts.rules import compute_normalized_content_hash
from app.rag.pipeline import _resolve_citations
from app.rag.retriever import HybridRetriever, RetrievedPassage
from wikime_db.vector_store import VectorSearchHit

_BACKEND_STORAGE_PATH = (
    Path(__file__).resolve().parents[2]
    / "wikime-backend"
    / "app"
    / "knowledge"
    / "storage.py"
)


def _load_backend_normalize_text_hash():
    # Load pure hash helper without importing FastAPI app dependencies cross-service
    import hashlib

    source = _BACKEND_STORAGE_PATH.read_text(encoding="utf-8")
    assert "def normalize_text_hash(" in source
    # Execute only the standalone function definition
    marker = "def normalize_text_hash(text: str) -> str:"
    start = source.index(marker)
    end = source.index("\n\ndef ", start)
    ns: dict[str, object] = {"hashlib": hashlib}
    exec(source[start:end], ns)
    return ns["normalize_text_hash"]


@pytest.mark.xfail(
    strict=True,
    reason="P00.S2.T5 reproduction: OfflineRegexTokenizer drops non-ASCII/emoji characters",
)
def test_repro_unicode_reconstruction_loss() -> None:
    sample = "Café résumé — दैनिक स्नैपशॉट 🚀"
    tokenizer = OfflineRegexTokenizer()
    reconstructed = " ".join(tokenizer.split_text_by_tokens(sample, max_tokens=100))
    assert "दैनिक" in reconstructed
    assert "स्नैपशॉट" in reconstructed
    assert "🚀" in reconstructed


@pytest.mark.xfail(
    strict=True,
    reason="P00.S2.T5 reproduction: AI and Backend hashes disagree on case/whitespace",
)
def test_repro_hash_disagreement_between_ai_and_backend() -> None:
    backend_hash = _load_backend_normalize_text_hash()
    upper_id = "ERR_WAL_CRC_801"
    lower_id = "err_wal_crc_801"

    # 1. Case-sensitive technical identifiers must not collide
    assert compute_normalized_content_hash(upper_id) != compute_normalized_content_hash(lower_id)
    # 2. Backend and AI must share one exact-source hash contract
    assert compute_normalized_content_hash(upper_id) == backend_hash(upper_id)


@pytest.mark.xfail(
    strict=True,
    reason="P00.S2.T5 reproduction: HybridRetriever._fuse_rrf maps summary hits to chunk_index=0",
)
def test_repro_summary_hit_maps_to_chunk_zero() -> None:
    ver_id = str(uuid.uuid4())
    summary_hit = VectorSearchHit(
        point_id=str(uuid.uuid4()),
        score=0.95,
        payload={
            "item_version_id": ver_id,
            "item_id": str(uuid.uuid4()),
            "vector_role": "summary",
            "chunk_index": None,
        },
    )
    fused = HybridRetriever._fuse_rrf([summary_hit], [], top_n=10)
    assert len(fused) == 1
    assert fused[0].is_summary_hit is True
    # Target invariant: summary routing must not collapse to chunk_index=0
    assert fused[0].chunk_index != 0


@pytest.mark.xfail(
    strict=True,
    reason="P00.S2.T5 reproduction: _resolve_citations attaches fallback passages when [E#] tags are absent",
)
def test_repro_citation_fallback_attaches_uncited_passages() -> None:
    passage = RetrievedPassage(
        chunk_id=str(uuid.uuid4()),
        item_id=str(uuid.uuid4()),
        item_version_id=str(uuid.uuid4()),
        chunk_index=0,
        title="Unrelated Note",
        filename=None,
        page_number=None,
        section_heading=None,
        chunk_text="Some stored text.",
        token_count=4,
        rerank_score=0.8,
        rrf_score=0.02,
        is_adjacent=False,
    )
    citations = _resolve_citations("Answer text with zero inline citation labels.", [passage])
    assert citations == []
