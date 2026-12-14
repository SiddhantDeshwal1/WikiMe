"""Offline integrity checks for the frozen 300-question v2 text-knowledge benchmark."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

_BENCH_DIR = Path(__file__).resolve().parent / "eval" / "v2_benchmark"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_v2_benchmark_corpus_splits_spans_and_checksums() -> None:
    manifest = json.loads((_BENCH_DIR / "split_manifest.json").read_text(encoding="utf-8"))
    corpus = json.loads((_BENCH_DIR / "corpus.json").read_text(encoding="utf-8"))
    q300 = json.loads((_BENCH_DIR / "questions_300.json").read_text(encoding="utf-8"))
    dev = json.loads((_BENCH_DIR / "dev_150.json").read_text(encoding="utf-8"))
    held = json.loads((_BENCH_DIR / "heldout_150.json").read_text(encoding="utf-8"))

    # 1. Frozen checksums match exactly
    for filename, expected_hash in manifest["checksums"].items():
        assert _sha256(_BENCH_DIR / filename) == expected_hash

    # 2. Exact counts & category distribution
    expected_full_counts = {
        "direct": 80,
        "paraphrase_language": 50,
        "cross_note": 50,
        "temporal_conflict": 40,
        "unsupported_partial": 40,
        "ambiguity_adversarial_exact_id": 40,
    }
    expected_half_counts = {k: v // 2 for k, v in expected_full_counts.items()}

    assert q300["total"] == 300
    assert len(q300["questions"]) == 300
    assert Counter(q["category"] for q in q300["questions"]) == expected_full_counts
    assert len(dev["questions"]) == 150
    assert len(held["questions"]) == 150
    assert Counter(q["category"] for q in dev["questions"]) == expected_half_counts
    assert Counter(q["category"] for q in held["questions"]) == expected_half_counts

    # 3. Zero family, document, or question leakage across splits
    dev_fams = {q["family_id"] for q in dev["questions"]}
    held_fams = {q["family_id"] for q in held["questions"]}
    assert dev_fams.isdisjoint(held_fams)

    dev_docs = {s["doc_id"] for q in dev["questions"] for s in q["required_spans"]}
    held_docs = {s["doc_id"] for q in held["questions"] for s in q["required_spans"]}
    assert dev_docs.isdisjoint(held_docs)

    all_ids = [q["question_id"] for q in q300["questions"]]
    assert len(set(all_ids)) == 300
    assert len({q["question"].strip().casefold() for q in q300["questions"]}) == 300

    def _tokens(text: str) -> set[str]:
        return set(re.findall(r"\w+", text.casefold()))

    for dq in dev["questions"]:
        dt = _tokens(dq["question"])
        for hq in held["questions"]:
            ht = _tokens(hq["question"])
            union = dt | ht
            jaccard = len(dt & ht) / len(union) if union else 0.0
            assert jaccard < 0.75

    # 4. Every required span resolves identically to corpus text
    docs_by_id = {d["doc_id"]: d for d in corpus["documents"]}
    for q in q300["questions"]:
        for sp in q["required_spans"]:
            doc_text = docs_by_id[sp["doc_id"]]["text"]
            assert doc_text[sp["start"] : sp["end"]] == sp["text"]


def test_live_benchmark_runner_refuses_accidental_execution_and_redacts_traces() -> None:
    import sys

    import pytest

    scripts_dir = Path(__file__).resolve().parent.parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import run_benchmark  # noqa: E402

    # Missing --run-live-provider
    assert run_benchmark.main(["--split", "dev"]) == 2

    # Missing WIKIME_RUN_LIVE_BENCHMARK=1
    with pytest.raises(run_benchmark.BenchmarkOptInError, match="WIKIME_RUN_LIVE_BENCHMARK=1"):
        run_benchmark.validate_opt_in(
            run_live_provider=True,
            split="dev",
            allow_heldout_release_eval=False,
            env={"NVIDIA_API_KEY": "nvapi-test"},
        )

    # Missing NVIDIA_API_KEY
    with pytest.raises(run_benchmark.BenchmarkOptInError, match="NVIDIA_API_KEY"):
        run_benchmark.validate_opt_in(
            run_live_provider=True,
            split="dev",
            allow_heldout_release_eval=False,
            env={"WIKIME_RUN_LIVE_BENCHMARK": "1"},
        )

    # Held-out guard
    with pytest.raises(run_benchmark.BenchmarkOptInError, match="Held-out evaluation"):
        run_benchmark.validate_opt_in(
            run_live_provider=True,
            split="heldout",
            allow_heldout_release_eval=False,
            env={"WIKIME_RUN_LIVE_BENCHMARK": "1", "NVIDIA_API_KEY": "nvapi-test"},
        )

    # Redaction never includes note/answer prose
    trace = run_benchmark.redact_retrieval_trace(
        question_id="Q001",
        category="direct",
        expected_outcome="answered",
        observed_outcome="answered",
        citations=[{"chunk_id": "c1", "snippet": "SECRET PERSONAL TEXT"}],
        retrieval_metadata={"dense_hits": 4, "fts_hits": 2},
        required_doc_ids=["doc_dev_01_a"],
        chunk_doc_map={"c1": "doc_dev_01_a"},
        stage_timings_ms={"first_token_ms": 120.0, "total_ms": 250.0},
        usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
    )
    serialized = json.dumps(trace)
    assert "SECRET PERSONAL TEXT" not in serialized
    assert trace["required_doc_recall"] == 1.0
