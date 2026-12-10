"""Evaluation harness for hybrid RAG recall, 100% abstention, and strict citation provenance."""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
for _p in (_SERVICE_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.nvidia.schemas import RerankResult  # noqa: E402
from app.rag import NO_ANSWER_MESSAGE, HybridRetriever, QueryCondenser, RagPipeline  # noqa: E402
from conftest import (  # noqa: E402
    FakeModelProvider,
    FakeVectorIndex,
    InMemoryKnowledgeStore,
    make_unit_vector,
)
from wikime_db.vector_store import VectorPoint, make_point_id  # noqa: E402

_EVAL_PATH = Path(__file__).resolve().parent / "eval" / "rag_eval_set.json"


@pytest.mark.asyncio
async def test_rag_evaluation_suite_abstention_and_provenance() -> None:
    eval_spec = json.loads(_EVAL_PATH.read_text(encoding="utf-8"))
    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    other_uid = uuid.uuid4()

    store = InMemoryKnowledgeStore()
    vec_index = FakeVectorIndex()
    provider = FakeModelProvider()

    doc_registry: dict[str, dict[str, Any]] = {}
    topic_by_doc: dict[str, int] = {}

    for doc in eval_spec["corpus"]:
        owner_uid = other_uid if doc.get("owner") == "other_user" else uid
        topic_slot = int(doc["topic_slot"])
        topic_by_doc[doc["key"]] = topic_slot

        # Seed superseded v1 first if present so we test stale Qdrant vector exclusion
        superseded_v1_id = None
        item_id = None
        if doc.get("superseded_v1"):
            v1 = await store.publish_item_version(
                workspace_id=ws_id,
                user_id=owner_uid,
                title=doc["superseded_v1"]["title"],
                summary=doc["superseded_v1"]["chunk_text"],
                extracted_text=doc["superseded_v1"]["chunk_text"],
                chunks=[
                    {
                        "chunk_index": 0,
                        "source_filename": doc["filename"],
                        "token_count": 20,
                        "chunk_text": doc["superseded_v1"]["chunk_text"],
                    }
                ],
            )
            item_id = v1["item"]["id"]
            superseded_v1_id = v1["version"]["id"]
            # Deliberately leave stale v1 vector in Qdrant
            await vec_index.upsert_version_points(
                points=[
                    VectorPoint(
                        item_id=item_id,
                        item_version_id=superseded_v1_id,
                        workspace_id=ws_id,
                        user_id=owner_uid,
                        vector_role="chunk",
                        chunk_index=0,
                        vector=make_unit_vector(hot_indices=(topic_slot,)),
                        point_id=make_point_id(superseded_v1_id, "chunk", 0),
                        payload={"chunk_id": str(v1["chunks"][0]["id"])},
                    )
                ]
            )

        pub = await store.publish_item_version(
            workspace_id=ws_id,
            user_id=owner_uid,
            title=doc["title"],
            summary=doc["chunks"][0]["chunk_text"],
            extracted_text="\n\n".join(c["chunk_text"] for c in doc["chunks"]),
            target_item_id=item_id,
            chunks=[
                {
                    "chunk_index": ch["chunk_index"],
                    "source_filename": doc["filename"],
                    "page_number": ch.get("page_number"),
                    "section_heading": ch.get("section_heading"),
                    "token_count": 25,
                    "chunk_text": ch["chunk_text"],
                }
                for ch in doc["chunks"]
            ],
        )
        item_id = pub["item"]["id"]
        ver_id = pub["version"]["id"]

        if doc["lifecycle_status"] == "DELETED":
            store.items[item_id]["lifecycle_status"] = "DELETED"
            store.items[item_id]["deleted_at"] = store.items[item_id]["updated_at"]

        await vec_index.upsert_version_points(
            points=[
                VectorPoint(
                    item_id=item_id,
                    item_version_id=ver_id,
                    workspace_id=ws_id,
                    user_id=owner_uid,
                    vector_role="chunk",
                    chunk_index=ch["chunk_index"],
                    vector=make_unit_vector(hot_indices=(topic_slot,)),
                    point_id=make_point_id(ver_id, "chunk", ch["chunk_index"]),
                    payload={"chunk_id": str(ch["id"]), "title": doc["title"]},
                )
                for ch in pub["chunks"]
            ]
        )

        doc_registry[doc["key"]] = {
            "item_id": str(item_id),
            "version_id": str(ver_id),
            "superseded_v1_id": str(superseded_v1_id) if superseded_v1_id else None,
            "chunk_ids": {str(c["id"]) for c in pub["chunks"]},
        }

    # Run every eval case through HybridRetriever + RagPipeline
    active_case: dict[str, Any] = {}

    def eval_embed(texts, *, input_type, model=None):
        del model
        if input_type == "query":
            target_doc = active_case.get("target_doc")
            if target_doc and target_doc in topic_by_doc:
                return [make_unit_vector(hot_indices=(topic_by_doc[target_doc],))]
            return [make_unit_vector(hot_indices=(999,))]
        return [make_unit_vector(hot_indices=(0,)) for _ in texts]

    def eval_rerank(query, passages, *, model=None, top_n=None):
        del model
        target_doc = active_case.get("target_doc")
        expected_subs = [s.lower() for s in active_case.get("expected_answer_substrings", [])]
        results: list[RerankResult] = []
        for idx, text in enumerate(passages):
            tl = text.lower()
            if target_doc is None:
                score = 0.05
            elif any(sub in tl for sub in expected_subs):
                score = 0.95 - idx * 0.01
            elif target_doc == "paraphrase_embedding_geometry" and "2048-dim cosine" in tl:
                score = 0.94
            else:
                score = 0.12
            results.append(RerankResult(index=idx, text=text, raw_score=score, score=max(0.0, min(1.0, score))))
        if top_n is not None:
            return results[:top_n]
        return results

    async def eval_stream(**kwargs):
        user_msg = kwargs["messages"][-1]["content"]
        if active_case["id"] == "partial_evidence_release":
            yield "The backend API deploys every Friday at 18:00 UTC [E1]. "
            yield "Information about the iOS mobile app deploy schedule is missing from your saved knowledge."
            return
        # Collect all [E#] passage bodies inside <retrieved_evidence>
        start = user_msg.find("<retrieved_evidence>")
        end = user_msg.find("</retrieved_evidence>")
        evidence_block = user_msg[start:end] if start != -1 and end != -1 else user_msg
        body_lines = [
            ln.strip()
            for ln in evidence_block.splitlines()
            if ln.strip() and not ln.startswith("<") and not ln.startswith("[E")
        ]
        joined = " ".join(body_lines)
        yield f"Based on your saved knowledge [E1]: {joined}"

    provider.embed_fn = eval_embed
    provider.rerank_fn = eval_rerank
    provider.stream_fn = eval_stream

    pipeline = RagPipeline(
        condenser=QueryCondenser(provider),
        retriever=HybridRetriever(
            embedding_model=provider,
            rerank_model=provider,
            vector_index=vec_index,
            memory_store=store,
            relevance_threshold=0.35,
        ),
        chat_model=provider,
    )

    unanswerable_total = 0
    unanswerable_abstained = 0

    for case in eval_spec["cases"]:
        active_case.clear()
        active_case.update(case)
        events = [
            ev
            async for ev in pipeline.stream(
                workspace_id=ws_id,
                user_id=uid,
                query=case["query"],
            )
        ]

        tokens = "".join(e.data["token"] for e in events if e.event == "token")
        citations = [e.data for e in events if e.event == "citation"]
        no_answers = [e.data for e in events if e.event == "no_answer"]

        if case["expected_outcome"] == "no_answer":
            unanswerable_total += 1
            assert len(no_answers) == 1, f"Case {case['id']} failed to emit no_answer"
            assert no_answers[0]["message"] == NO_ANSWER_MESSAGE
            assert citations == [], f"Case {case['id']} leaked citations: {citations}"
            assert tokens == "", f"Case {case['id']} generated tokens on unanswerable query"
            unanswerable_abstained += 1
        else:
            assert no_answers == [], f"Case {case['id']} unexpectedly abstained"
            assert len(citations) >= 1, f"Case {case['id']} missing citations"
            for sub in case.get("expected_answer_substrings", []):
                assert sub.lower() in tokens.lower(), f"Case {case['id']} missing '{sub}' in '{tokens}'"
            for forbidden in case.get("forbidden_answer_substrings", []):
                assert forbidden.lower() not in tokens.lower(), (
                    f"Case {case['id']} leaked forbidden '{forbidden}'"
                )

            # Strict citation provenance check: every citation resolves to current INDEXED PG chunk
            allowed_item_ids = {doc_registry[k]["item_id"] for k in case["expected_doc_keys"]}
            allowed_ver_ids = {doc_registry[k]["version_id"] for k in case["expected_doc_keys"]}
            allowed_chunk_ids = set().union(
                *(doc_registry[k]["chunk_ids"] for k in case["expected_doc_keys"])
            )
            superseded_ids = {
                doc_registry[k]["superseded_v1_id"]
                for k in case["expected_doc_keys"]
                if doc_registry[k]["superseded_v1_id"]
            }

            for cit in citations:
                assert cit["item_id"] in allowed_item_ids
                assert cit["version_id"] in allowed_ver_ids
                assert cit["version_id"] not in superseded_ids
                assert cit["chunk_id"] in allowed_chunk_ids

    assert unanswerable_total >= 3
    assert unanswerable_abstained == unanswerable_total  # 100% abstention
