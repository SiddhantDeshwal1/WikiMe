"""Regression tests covering the RAG retrieval, chunking, follow-up, and reranker audit fixes."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

import pytest

from app.chunking.chunker import TokenAwareChunker
from app.chunking.v2_chunker import V2BoundedChunker
from app.config import settings
from app.extraction.lossless_parser import parse_lossless_blocks
from app.extraction.text_md import TextMarkdownExtractor
from app.nvidia.rerank import NvidiaRerankAdapter
from app.nvidia.schemas import RerankResult
from app.providers.cloudflare import CloudflareRerankAdapter
from app.rag.knowledge_first_retriever import (
    KnowledgeFirstRetriever,
    _has_role_modifier_conflict,
    _is_overlapping_sibling_heading,
    _span_char_bounds,
    extract_sections_from_source,
    score_section_against_query,
)
from app.rag.knowledge_query_analyzer import analyze_query
from app.rag.v2_pipeline import load_calibrated_rerank_threshold


class _FakeEmbedder:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[list[str]] = []

    async def embed_texts(
        self, texts: list[str], *, input_type: str = "query", model: str | None = None
    ) -> list[list[float]]:
        self.calls.append(list(texts))
        if self.fail:
            raise RuntimeError("embedding provider down")
        return [[0.1, 0.2, 0.3] for _ in texts]


class _FakeReranker:
    def __init__(self, score: float) -> None:
        self.score = score
        self.calls: list[tuple[str, list[str]]] = []

    async def rerank_passages(
        self,
        query: str,
        passages: list[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[RerankResult]:
        self.calls.append((query, list(passages)))
        return [
            RerankResult(
                index=i,
                text=passage,
                score=self.score,
                raw_score=self.score,
                raw_score_kind="probability",
            )
            for i, passage in enumerate(passages)
        ]


class _FakeMemoryStore:
    def __init__(self, items: list[dict[str, Any]], fts_rows: list[dict[str, Any]] | None = None) -> None:
        self._items = items
        self._fts_rows = fts_rows or []

    async def list_memories(self, **_: Any) -> tuple[list[dict[str, Any]], int]:
        return self._items, len(self._items)

    async def get_memory_detail(self, *, item_id: Any, **_: Any) -> dict[str, Any] | None:
        for item in self._items:
            if str(item["id"]) == str(item_id):
                return {
                    **item,
                    "version": {
                        "id": item.get("current_version_id"),
                        "extracted_text": item.get("extracted_text", ""),
                    },
                    "sources": [],
                }
        return None

    async def search_chunks_fts(self, **_: Any) -> list[dict[str, Any]]:
        return list(self._fts_rows)


class _FakeEvidenceStore:
    def __init__(self, headings: list[dict[str, Any]], text_by_rev: dict[str, dict[str, Any]]) -> None:
        self._headings = headings
        self._text_by_rev = text_by_rev

    async def list_active_section_headings(self, **_: Any) -> list[dict[str, Any]]:
        return list(self._headings)

    async def fetch_active_source_revision_text(
        self, *, source_revision_id: Any, **_: Any
    ) -> dict[str, Any] | None:
        return self._text_by_rev.get(str(source_revision_id))

    async def search_lexical_chunks(self, **_: Any) -> list[dict[str, Any]]:
        return []


class _FakeVectorHit:
    def __init__(self, chunk_id: str, item_version_id: str, score: float = 0.6) -> None:
        self.point_id = str(uuid.uuid4())
        self.score = score
        self.payload = {
            "chunk_id": chunk_id,
            "item_version_id": item_version_id,
            "vector_role": "chunk",
        }


class _FakeVectorIndex:
    def __init__(self, hits: list[_FakeVectorHit]) -> None:
        self._hits = hits

    async def search(self, **_: Any) -> list[_FakeVectorHit]:
        return list(self._hits)


def test_span_char_bounds_accepts_both_key_conventions() -> None:
    assert _span_char_bounds([{"char_start": 10, "char_end": 42}]) == (10, 42)
    assert _span_char_bounds([{"start": 5, "end": 18}]) == (5, 18)
    assert _span_char_bounds([{"char_start": 0, "char_end": 0}]) is None
    assert _span_char_bounds([]) is None


def test_overlapping_role_sibling_heading_not_merged() -> None:
    assert _is_overlapping_sibling_heading("AI Engineer", "Generative AI Engineer") is True
    assert _is_overlapping_sibling_heading("Metro City", "Malls") is False
    assert _has_role_modifier_conflict("ai engineer", "gen ai engineer", {"gen", "generative", "ai", "engineer"}) is True
    assert _has_role_modifier_conflict("generative ai engineer", "gen ai engineer", {"gen", "generative", "ai", "engineer"}) is False

    text = "## AI Engineer\n## Generative AI Engineer\n- Python\n- LLMs\n- RAG\n"
    secs = extract_sections_from_source(
        text,
        item_id="item-1",
        item_version_id="ver-1",
        build_id=None,
        source_revision_id=None,
        title="Roadmaps",
    )
    assert secs
    gen_sec = next(
        s for s in secs if any("Generative AI Engineer" in h for h in s.heading_path)
    )
    assert "AI Engineer" not in [h for h in gen_sec.heading_path[:-1]]
    assert "AI Engineer" not in gen_sec.sibling_headings
    gen_score, _ = score_section_against_query(gen_sec, "gen AI engineer", exact_terms=())
    assert gen_score >= 0.45


@pytest.mark.asyncio
async def test_no_hidden_025_floor_and_reranker_runs_when_embedding_fails() -> None:
    ws_id = str(uuid.uuid4())
    uid = str(uuid.uuid4())
    item_id = str(uuid.uuid4())
    ver_id = str(uuid.uuid4())
    chunk_id = str(uuid.uuid4())
    text = "# Workspace Tools\n- Shadcn\n- Framer\n- ui-ux-pro-max-skill\n"

    embedder = _FakeEmbedder(fail=True)
    reranker = _FakeReranker(score=0.05)  # below old hidden 0.25 floor, above 0.02 threshold
    mem_store = _FakeMemoryStore(
        items=[
            {
                "id": item_id,
                "current_version_id": ver_id,
                "title": "Notes",
                "lifecycle_status": "INDEXED",
                "extracted_text": text,
                "active_knowledge_build_id": None,
            }
        ],
        fts_rows=[
            {
                "id": chunk_id,
                "item_version_id": ver_id,
                "char_start": 0,
                "char_end": len(text),
            }
        ],
    )
    retriever = KnowledgeFirstRetriever(
        embedding_model=embedder,
        rerank_model=reranker,
        vector_index=_FakeVectorIndex([]),
        memory_store=mem_store,
        relevance_threshold=0.02,
    )
    analyzed = analyze_query("Tell me about the plugins I stored for claude")
    res = await retriever.retrieve(
        workspace_id=ws_id,
        user_id=uid,
        analyzed=analyzed,
    )
    assert reranker.calls, "Healthy reranker must still execute when embedding fails"
    assert res.sections, "Score 0.05 must pass when relevance_threshold=0.02 (no hidden 0.25 floor)"


@pytest.mark.asyncio
async def test_v1_items_not_shadowed_by_v2_items() -> None:
    ws_id = str(uuid.uuid4())
    uid = str(uuid.uuid4())
    v2_item_id = str(uuid.uuid4())
    v2_ver_id = str(uuid.uuid4())
    v2_rev_id = str(uuid.uuid4())
    v1_item_id = str(uuid.uuid4())
    v1_ver_id = str(uuid.uuid4())

    v2_text = "# Travel\n- Kyoto\n"
    v1_text = "# Claude Code Plugins\n- Shadcn\n- Framer\n"
    evidence_store = _FakeEvidenceStore(
        headings=[
            {
                "item_id": v2_item_id,
                "item_version_id": v2_ver_id,
                "build_id": str(uuid.uuid4()),
                "source_revision_id": v2_rev_id,
                "title": "Travel",
                "heading_display": "Travel",
                "heading_path": ["Travel"],
                "char_start": 0,
                "char_end": len(v2_text),
            }
        ],
        text_by_rev={
            v2_rev_id: {
                "item_id": v2_item_id,
                "item_version_id": v2_ver_id,
                "build_id": str(uuid.uuid4()),
                "source_revision_id": v2_rev_id,
                "item_title": "Travel",
                "exact_text": v2_text,
            }
        },
    )
    mem_store = _FakeMemoryStore(
        items=[
            {
                "id": v2_item_id,
                "current_version_id": v2_ver_id,
                "title": "Travel",
                "lifecycle_status": "INDEXED",
                "extracted_text": v2_text,
                "active_knowledge_build_id": str(uuid.uuid4()),
            },
            {
                "id": v1_item_id,
                "current_version_id": v1_ver_id,
                "title": "Claude Code Plugins",
                "lifecycle_status": "INDEXED",
                "extracted_text": v1_text,
                "active_knowledge_build_id": None,
            },
        ]
    )
    retriever = KnowledgeFirstRetriever(
        embedding_model=_FakeEmbedder(fail=False),
        rerank_model=_FakeReranker(score=0.5),
        vector_index=_FakeVectorIndex([]),
        memory_store=mem_store,
        evidence_store=evidence_store,
        relevance_threshold=0.02,
    )
    loaded = await retriever._load_active_workspace_sections(
        workspace_id=ws_id, user_id=uid
    )
    loaded_ids = {s.item_id for s in loaded}
    assert v2_item_id in loaded_ids
    assert v1_item_id in loaded_ids


def test_markdown_chunking_preserves_section_heading_and_whole_note_paths() -> None:
    md = "# Claude Code Plugins\n- Shadcn\n- Framer\n\n## Generative AI Engineer\n- Python\n- RAG\n"
    extractor = TextMarkdownExtractor()
    extracted = extractor.extract(md.encode("utf-8"), filename="notes.md", detected_mime="text/markdown")
    assert extracted.metadata.get("preserve_whitespace") is True

    chunker = TokenAwareChunker(target_tokens=80, overlap_tokens=10)
    chunks = chunker.chunk_extraction(extracted, source_filename="notes.md")
    assert any(c.section_heading for c in chunks)
    for c in chunks:
        if c.section_heading:
            first_line = c.text.lstrip().splitlines()[0] if c.text.strip() else ""
            if c.section_heading.casefold() not in first_line.casefold():
                assert c.retrieval_text and c.section_heading in c.retrieval_text

    parsed = parse_lossless_blocks(md, document_title="notes.md", file_extension=".md")
    v2_res = V2BoundedChunker(target_tokens=400, hard_max_tokens=600, overlap_tokens=50).chunk_document(parsed)
    assert len(v2_res.chunks) == 1
    meta = v2_res.chunks[0].structural_metadata
    assert len(meta.get("all_heading_paths") or []) >= 2


def test_followup_query_carries_prior_citations_and_sticky_personal_scope() -> None:
    history = [
        {"role": "user", "content": "What plugins did I store for Claude?"},
        {
            "role": "assistant",
            "content": "You saved Shadcn and Framer.",
            "citations": [
                {
                    "item_id": "item-claude",
                    "section_id": "sec-1",
                    "title": "Claude Code Plugins",
                    "section_heading_path": ["Claude Code Plugins"],
                }
            ],
        },
    ]
    analyzed = analyze_query("Tell me more about it", history=history)
    assert analyzed.is_followup is True
    assert analyzed.is_personal_question is True
    assert "item-claude" in analyzed.prior_item_ids
    assert "more" not in analyzed.exact_terms
    assert analyzed.needs_llm_rewrite is False

    no_cit_history = [
        {"role": "user", "content": "What did I save earlier?"},
        {"role": "assistant", "content": "Let me check."},
    ]
    analyzed_uncited = analyze_query("Tell me more about it", history=no_cit_history)
    assert analyzed_uncited.is_followup is True
    assert analyzed_uncited.needs_llm_rewrite is True


def test_load_calibrated_rerank_threshold_ignores_mismatched_model_or_format(tmp_path: Any) -> None:
    report = tmp_path / "calibration_dev_report.json"
    report.write_text(
        json.dumps(
            {
                "calibration": {
                    "selected_threshold": 0.8,
                    "model_id": "nvidia/nemotron-3.5-rerank-1b",
                    "score_format": "logit",
                }
            }
        ),
        encoding="utf-8",
    )
    val, source = load_calibrated_rerank_threshold(
        report_path=report,
        expected_model_id="@cf/baai/bge-reranker-base",
        expected_score_format="probability",
    )
    assert source == "settings_fallback"
    assert val == float(settings.RERANK_RELEVANCE_THRESHOLD)


@pytest.mark.asyncio
async def test_cloudflare_rerank_batches_and_nvidia_avoids_double_sigmoid() -> None:
    @dataclass
    class _FakeCfClient:
        calls: int = 0

        async def run_model(self, model: str, payload: dict[str, Any]) -> dict[str, Any]:
            self.calls += 1
            ctxs = payload["contexts"]
            assert all(len(c["text"]) <= CloudflareRerankAdapter.MAX_CONTEXT_CHARS for c in ctxs)
            return {
                "response": [{"id": i, "score": 0.5} for i in range(len(ctxs))]
            }

    cf_client = _FakeCfClient()
    cf_adapter = CloudflareRerankAdapter(cf_client)  # type: ignore[arg-type]
    res = await cf_adapter.rerank_passages("query", ["x" * 2500] * 45)
    assert cf_client.calls == 2
    assert len(res) == 45

    class _FakeNvClient:
        async def post_json(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
            return {"rankings": [{"index": 0, "score": 0.4}, {"index": 1, "score": 0.9}]}

    nv_adapter = NvidiaRerankAdapter(_FakeNvClient(), score_format="logit")  # type: ignore[arg-type]
    nv_res = await nv_adapter.rerank_passages("q", ["a", "b"])
    assert nv_res[0].score == pytest.approx(0.9)
    assert nv_res[1].score == pytest.approx(0.4)
