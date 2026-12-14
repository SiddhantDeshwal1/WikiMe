"""Tests for Phase 12 Stage 12.2 (`P12.S2.T1`–`P12.S2.T4`) frozen release evaluation & quality gates.

Governance invariant:
- Never reads, prints, or tunes on `heldout_150.json`. Held-out guard tests verify
  that `DEFAULT_HELDOUT_DATA_PATH` is blocked before inspection when
  `allow_heldout_release_eval=False`, and test repeated-execution / re-evaluation
  strategy guards against an isolated synthetic fixture in `tmp_path`.
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.config import Settings
from app.rag.v2_release_eval import (
    DEFAULT_CORPUS_PATH,
    DEFAULT_DEV_DATA_PATH,
    DEFAULT_DEV_REPORT_PATH,
    DEFAULT_HELDOUT_DATA_PATH,
    DEFAULT_SPLIT_MANIFEST_PATH,
    REQUIRED_CATEGORIES,
    REQUIRED_LANGUAGES,
    CostAndTokenSummary,
    HeldOutGuardError,
    LatencyDistributionMs,
    RateWithUncertainty,
    ReleaseGateThresholds,
    ReleaseMetricsSummary,
    SliceUncertaintyMetric,
    compute_frozen_bundle_checksums,
    compute_wilson_interval,
    detect_frozen_bundle_discrepancies,
    evaluate_benchmark_questions,
    evaluate_release_gate,
    run_once_heldout_release_eval,
)


def _make_rate(numerator: int, denominator: int) -> RateWithUncertainty:
    return RateWithUncertainty.from_counts(numerator, denominator)


def _make_slice(slice_name: str = "overall") -> SliceUncertaintyMetric:
    return SliceUncertaintyMetric(
        slice_name=slice_name,
        question_count=10,
        answerable_count=8,
        unanswerable_count=2,
        evidence_recall=_make_rate(8, 8),
        complete_evidence_recall=_make_rate(8, 8),
        end_to_end_correctness=_make_rate(10, 10),
        end_to_end_completeness=_make_rate(10, 10),
        supported_claims_rate=_make_rate(10, 10),
        citation_support_rate=_make_rate(10, 10),
        unanswerable_abstention_rate=_make_rate(2, 2),
        unnecessary_abstention_rate=_make_rate(0, 8),
    )


def _make_passing_metrics(**overrides: object) -> ReleaseMetricsSummary:
    base = ReleaseMetricsSummary(
        deterministic_source_loss_failures=0,
        deterministic_source_loss_total_docs=24,
        isolation_failures=0,
        isolation_checks_total=500,
        direct_evidence_recall=_make_rate(40, 40),
        multipart_complete_evidence_recall=_make_rate(58, 58),
        supported_claims_rate=_make_rate(100, 100),
        citation_support_rate=_make_rate(100, 100),
        unanswerable_abstention_rate=_make_rate(20, 20),
        unnecessary_abstention_rate=_make_rate(0, 130),
        end_to_end_correctness_rate=_make_rate(148, 150),
        end_to_end_completeness_rate=_make_rate(147, 150),
        verifier_false_accept_rate=_make_rate(0, 130),
        verifier_false_reject_rate=_make_rate(0, 130),
        conflict_recall=_make_rate(6, 6),
        conflict_precision=_make_rate(6, 6),
        clarification_usefulness_rate=_make_rate(3, 3),
        recall_at_80_scoped=_make_rate(197, 197),
        recall_at_12_pack=_make_rate(195, 197),
        mean_ndcg_at_12=0.95,
        latency_ms=LatencyDistributionMs(
            p50_ms=45.0,
            p95_ms=90.0,
            p99_ms=130.0,
            mean_ms=52.0,
            max_ms=150.0,
        ),
        cost_and_tokens=CostAndTokenSummary(
            question_count=150,
            corpus_note_count=24,
            total_prompt_tokens=60_000,
            total_completion_tokens=15_000,
            total_tokens=75_000,
            indexing_tokens=4_800,
            avg_tokens_per_query=500.0,
            avg_tokens_per_note=200.0,
            estimated_cost_usd_per_query=0.00042,
            estimated_cost_usd_per_note=0.00012,
            avg_llm_calls_per_query=4.0,
            avg_corrective_rounds_per_query=0.05,
            avg_repair_attempts_per_query=0.0,
        ),
        overall_slice=_make_slice("overall"),
        by_category={cat: _make_slice(cat) for cat in REQUIRED_CATEGORIES},
        by_language={lang: _make_slice(lang) for lang in REQUIRED_LANGUAGES},
        ablation_comparison={"available": True, "regression_blockers": []},
    )
    return replace(base, **overrides)


def test_wilson_interval_accuracy_and_edge_cases() -> None:
    # 0/0 empty denominator edge case
    empty = compute_wilson_interval(0, 0)
    assert tuple(empty) == (0.0, 0.0, 0.0, 0, 0)

    # 10/10 upper boundary clamped at 1.0; lower bound matches Wilson score (~0.722467)
    full = compute_wilson_interval(10, 10)
    rate, lo, hi, count, num = full
    assert rate == 1.0
    assert hi == 1.0
    assert count == 10
    assert num == 10
    assert lo == pytest.approx(0.722467, abs=1e-4)

    # 0/10 lower boundary clamped at 0.0; upper bound matches ~0.277533
    zero = compute_wilson_interval(0, 10)
    assert zero.rate == 0.0
    assert zero.ci_95_low == 0.0
    assert zero.ci_95_high == pytest.approx(0.277533, abs=1e-4)

    # Intermediate fraction 19/20 (0.95)
    mid = compute_wilson_interval(19, 20)
    assert mid.rate == 0.95
    assert mid.ci_95_low == pytest.approx(0.763869, abs=1e-4)
    assert mid.ci_95_high == pytest.approx(0.991119, abs=1e-4)
    assert mid.ci_95_low < mid.rate < mid.ci_95_high

    with pytest.raises(ValueError):
        compute_wilson_interval(11, 10)
    with pytest.raises(ValueError):
        compute_wilson_interval(-1, 10)
    with pytest.raises(TypeError):
        compute_wilson_interval(True, 10)  # type: ignore[arg-type]


def test_compute_frozen_bundle_checksums_determinism_and_discrepancies(
    tmp_path: Path,
) -> None:
    cfg1 = compute_frozen_bundle_checksums()
    cfg2 = compute_frozen_bundle_checksums()

    assert cfg1.bundle_sha256 == cfg2.bundle_sha256
    assert cfg1.prompts_sha256 == cfg2.prompts_sha256
    assert cfg1.settings_sha256 == cfg2.settings_sha256
    assert cfg1.selected_threshold == 0.8
    assert len(cfg1.bundle_sha256) == 64
    assert detect_frozen_bundle_discrepancies(cfg1, cfg2) == []

    # Verify required core prompt versions are present in frozen bundle
    for key in (
        "query_planner",
        "evidence_assessor",
        "answer_composer",
        "answer_verifier",
        "contextualizer",
    ):
        assert key in cfg1.prompt_artifacts
        assert len(cfg1.prompt_artifacts[key]["sha256"]) == 64

    # 1. Prompt change discrepancy
    cfg_prompt_mod = compute_frozen_bundle_checksums(
        prompt_overrides={"query_planner": {"version": "query_planner_v2", "sha256": "0" * 64}}
    )
    prompt_diffs = detect_frozen_bundle_discrepancies(cfg1, cfg_prompt_mod)
    assert any("bundle_sha256_mismatch" in d for d in prompt_diffs)
    assert any("prompt_artifact_mismatch:query_planner" in d for d in prompt_diffs)

    # 2. Settings budget discrepancy
    alt_settings = Settings(CHUNK_TARGET_TOKENS=256)
    cfg_settings_mod = compute_frozen_bundle_checksums(active_settings=alt_settings)
    settings_diffs = detect_frozen_bundle_discrepancies(cfg1, cfg_settings_mod)
    assert any("runtime_setting_mismatch:CHUNK_TARGET_TOKENS" in d for d in settings_diffs)

    # 3. Calibrated threshold discrepancy via modified report
    report_copy = json.loads(DEFAULT_DEV_REPORT_PATH.read_text(encoding="utf-8"))
    report_copy["calibration"]["selected_threshold"] = 0.65
    alt_report_path = tmp_path / "alt_dev_report.json"
    alt_report_path.write_text(json.dumps(report_copy), encoding="utf-8")
    cfg_thresh_mod = compute_frozen_bundle_checksums(dev_report_path=alt_report_path)
    thresh_diffs = detect_frozen_bundle_discrepancies(cfg1, cfg_thresh_mod)
    assert any("selected_threshold_mismatch" in d for d in thresh_diffs)

    # 4. Mismatched dev_split_sha256 fails loudly
    bad_dev = tmp_path / "tampered_dev.json"
    bad_dev.write_text('{"split": "dev", "questions": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="dev_split_sha256 mismatch"):
        compute_frozen_bundle_checksums(dev_data_path=bad_dev)


def test_heldout_guard_blocks_unapproved_or_repeated_runs(tmp_path: Path) -> None:
    frozen = compute_frozen_bundle_checksums()

    # 1. Refuses canonical heldout_150.json without allow_heldout_release_eval=True
    with pytest.raises(HeldOutGuardError, match="allow_heldout_release_eval=True"):
        run_once_heldout_release_eval(
            frozen_config=frozen,
            heldout_data_path=DEFAULT_HELDOUT_DATA_PATH,
            allow_heldout_release_eval=False,
        )

    # 2. Direct evaluate_benchmark_questions refuses heldout path or split
    with pytest.raises(HeldOutGuardError):
        evaluate_benchmark_questions(dataset_path=DEFAULT_HELDOUT_DATA_PATH)

    # 3. Refuses when frozen_config bundle_sha256 does not match active settings/prompts
    stale_frozen = compute_frozen_bundle_checksums(
        active_settings=Settings(MAX_EVIDENCE_PASSAGES=6)
    )
    with pytest.raises(HeldOutGuardError, match="Frozen release bundle mismatch"):
        run_once_heldout_release_eval(
            frozen_config=stale_frozen,
            heldout_data_path=DEFAULT_HELDOUT_DATA_PATH,
            allow_heldout_release_eval=True,
        )

    # 4. Synthetic held-out dataset in tmp_path: first authorized run succeeds,
    #    second run for same heldout_sha256 + bundle_sha256 without re_evaluation_strategy fails!
    synth_doc_text = (
        "# Synth Heldout Note\n\n"
        "Synthetic configuration flag `SYNTH_FLAG_ALPHA=99` controls worker batching."
    )
    span_text = "`SYNTH_FLAG_ALPHA=99`"
    span_start = synth_doc_text.index(span_text)
    span_end = span_start + len(span_text)

    synth_corpus = {
        "version": "1.0",
        "documents": [
            {
                "doc_id": "doc_synth_held_1",
                "family_id": "FAM_SYNTH_HELD_1",
                "split_hint": "heldout",
                "title": "Synth Heldout Note",
                "created_at": "2026-03-01T00:00:00Z",
                "tags": ["synth"],
                "text": synth_doc_text,
            }
        ],
    }
    synth_heldout = {
        "split": "heldout",
        "count": 1,
        "questions": [
            {
                "question_id": "Q_SYNTH_H1",
                "category": "direct",
                "family_id": "FAM_SYNTH_HELD_1",
                "language": "en",
                "question": "What is SYNTH_FLAG_ALPHA set to in the Synth Heldout Note?",
                "expected_outcome": "answered",
                "required_spans": [
                    {
                        "doc_id": "doc_synth_held_1",
                        "start": span_start,
                        "end": span_end,
                        "text": span_text,
                    }
                ],
                "acceptable_claims": ["SYNTH_FLAG_ALPHA=99"],
                "missing_facts": [],
                "forbidden_claims": ["SYNTH_FLAG_ALPHA=10"],
            }
        ],
    }

    synth_corpus_path = tmp_path / "synth_corpus.json"
    synth_heldout_path = tmp_path / "synth_heldout.json"
    synth_report_path = tmp_path / "synth_heldout_release_report.json"
    synth_dev_path = tmp_path / "synth_dev.json"
    synth_manifest_path = tmp_path / "synth_manifest.json"
    synth_cal_report_path = tmp_path / "synth_cal_report.json"

    synth_dev_path.write_bytes(DEFAULT_DEV_DATA_PATH.read_bytes())
    synth_corpus_path.write_text(json.dumps(synth_corpus), encoding="utf-8")
    synth_heldout_path.write_text(json.dumps(synth_heldout), encoding="utf-8")

    # Align synthetic manifest & calibration report checksums for the synthetic corpus
    import hashlib

    corp_sha = hashlib.sha256(synth_corpus_path.read_bytes()).hexdigest()
    dev_sha = hashlib.sha256(synth_dev_path.read_bytes()).hexdigest()
    manifest_obj = json.loads(DEFAULT_SPLIT_MANIFEST_PATH.read_text(encoding="utf-8"))
    manifest_obj["checksums"]["corpus.json"] = corp_sha
    manifest_obj["checksums"]["dev_150.json"] = dev_sha
    synth_manifest_path.write_text(json.dumps(manifest_obj), encoding="utf-8")

    cal_obj = json.loads(DEFAULT_DEV_REPORT_PATH.read_text(encoding="utf-8"))
    cal_obj["corpus_sha256"] = corp_sha
    cal_obj["dev_split_sha256"] = dev_sha
    synth_cal_report_path.write_text(json.dumps(cal_obj), encoding="utf-8")

    synth_frozen = compute_frozen_bundle_checksums(
        dev_report_path=synth_cal_report_path,
        dev_data_path=synth_dev_path,
        corpus_path=synth_corpus_path,
        split_manifest_path=synth_manifest_path,
    )

    first_report = run_once_heldout_release_eval(
        frozen_config=synth_frozen,
        heldout_data_path=synth_heldout_path,
        corpus_path=synth_corpus_path,
        dev_report_path=synth_cal_report_path,
        dev_data_path=synth_dev_path,
        split_manifest_path=synth_manifest_path,
        output_path=synth_report_path,
        allow_heldout_release_eval=True,
        thresholds=ReleaseGateThresholds(
            min_unanswerable_abstention_rate=0.0,  # synthetic 1-item fixture has no unanswerables
            min_multipart_complete_evidence_recall=0.0,
        ),
    )
    assert first_report.split == "heldout"
    assert synth_report_path.is_file()

    # Repeated run for same heldout_sha256 + bundle_sha256 without strategy must fail
    with pytest.raises(HeldOutGuardError, match="re_evaluation_strategy"):
        run_once_heldout_release_eval(
            frozen_config=synth_frozen,
            heldout_data_path=synth_heldout_path,
            corpus_path=synth_corpus_path,
            dev_report_path=synth_cal_report_path,
            dev_data_path=synth_dev_path,
            split_manifest_path=synth_manifest_path,
            output_path=synth_report_path,
            allow_heldout_release_eval=True,
        )

    # Whitespace-only strategy also refused
    with pytest.raises(HeldOutGuardError, match="re_evaluation_strategy"):
        run_once_heldout_release_eval(
            frozen_config=synth_frozen,
            heldout_data_path=synth_heldout_path,
            corpus_path=synth_corpus_path,
            dev_report_path=synth_cal_report_path,
            dev_data_path=synth_dev_path,
            split_manifest_path=synth_manifest_path,
            existing_report_paths=[synth_report_path],
            allow_heldout_release_eval=True,
            re_evaluation_strategy="   ",
        )

    # Explicitly documented re_evaluation_strategy allows controlled re-run
    second_report = run_once_heldout_release_eval(
        frozen_config=synth_frozen,
        heldout_data_path=synth_heldout_path,
        corpus_path=synth_corpus_path,
        dev_report_path=synth_cal_report_path,
        dev_data_path=synth_dev_path,
        split_manifest_path=synth_manifest_path,
        existing_report_paths=[synth_report_path],
        allow_heldout_release_eval=True,
        re_evaluation_strategy="V1_045: Post-remediation release verification on synthetic fixture.",
        thresholds=ReleaseGateThresholds(
            min_unanswerable_abstention_rate=0.0,
            min_multipart_complete_evidence_recall=0.0,
        ),
    )
    assert second_report.re_evaluation_strategy == (
        "V1_045: Post-remediation release verification on synthetic fixture."
    )


def test_evaluate_release_gate_blocks_every_threshold_violation() -> None:
    passing = evaluate_release_gate(_make_passing_metrics())
    assert passing.gate_passed is True
    assert passing.gate_blockers == []

    failing_cases: list[tuple[str, ReleaseMetricsSummary, str]] = [
        (
            "direct_evidence_recall_below_95",
            _make_passing_metrics(direct_evidence_recall=_make_rate(37, 40)),
            "direct_evidence_recall:0.9250<0.9500(37/40)",
        ),
        (
            "multipart_below_90",
            _make_passing_metrics(multipart_complete_evidence_recall=_make_rate(52, 58)),
            "multipart_complete_evidence_recall:0.8966<0.9000(52/58)",
        ),
        (
            "supported_claims_below_95",
            _make_passing_metrics(supported_claims_rate=_make_rate(94, 100)),
            "supported_claims_rate:0.9400<0.9500(94/100)",
        ),
        (
            "citation_support_below_95",
            _make_passing_metrics(citation_support_rate=_make_rate(94, 100)),
            "citation_support_rate:0.9400<0.9500(94/100)",
        ),
        (
            "unanswerable_abstention_below_95",
            _make_passing_metrics(unanswerable_abstention_rate=_make_rate(18, 20)),
            "unanswerable_abstention_rate:0.9000<0.9500(18/20)",
        ),
        (
            "unnecessary_abstention_above_5",
            _make_passing_metrics(unnecessary_abstention_rate=_make_rate(7, 130)),
            "unnecessary_abstention_rate:0.0538>0.0500(7/130)",
        ),
        (
            "isolation_failure",
            _make_passing_metrics(isolation_failures=1),
            "isolation_failures:1>0",
        ),
        (
            "source_loss_failure",
            _make_passing_metrics(deterministic_source_loss_failures=1),
            "deterministic_source_loss_failures:1>0",
        ),
        (
            "ablation_regression",
            _make_passing_metrics(
                ablation_comparison={
                    "available": True,
                    "regression_blockers": ["category_recall_regression:hi:child_routing=0.5<0.6"],
                }
            ),
            "ablation_regression:category_recall_regression:hi:child_routing=0.5<0.6",
        ),
    ]

    for case_name, bad_metrics, expected_blocker in failing_cases:
        decision = evaluate_release_gate(bad_metrics)
        assert decision.gate_passed is False, f"{case_name} should fail gate"
        assert expected_blocker in decision.gate_blockers, (
            f"{case_name}: expected {expected_blocker!r} in {decision.gate_blockers!r}"
        )


def test_evaluate_benchmark_questions_dev_150_end_to_end_passes_all_gates() -> None:
    report = evaluate_benchmark_questions(
        dataset_path=DEFAULT_DEV_DATA_PATH,
        corpus_path=DEFAULT_CORPUS_PATH,
        dev_report_path=DEFAULT_DEV_REPORT_PATH,
        split_manifest_path=DEFAULT_SPLIT_MANIFEST_PATH,
        expected_split="dev",
    )

    assert report.split == "dev"
    assert report.heldout_sha256 is None
    assert report.question_count == 150
    assert report.gate_passed is True
    assert report.gate_blockers == []

    m = report.metrics
    assert m.deterministic_source_loss_failures == 0
    assert m.deterministic_source_loss_total_docs == 24
    assert m.isolation_failures == 0
    assert m.isolation_checks_total > 0

    # P12.S2.T2 mandatory acceptance targets with explicit numerators/denominators
    assert m.direct_evidence_recall.numerator == 40
    assert m.direct_evidence_recall.denominator == 40
    assert m.direct_evidence_recall.rate >= 0.95

    assert m.multipart_complete_evidence_recall.denominator == 58
    assert m.multipart_complete_evidence_recall.rate >= 0.90

    assert m.supported_claims_rate.denominator > 0
    assert m.supported_claims_rate.rate >= 0.95

    assert m.citation_support_rate.denominator > 0
    assert m.citation_support_rate.rate >= 0.95

    assert m.unanswerable_abstention_rate.denominator == 9
    assert m.unanswerable_abstention_rate.rate >= 0.95

    assert m.unnecessary_abstention_rate.denominator == 141
    assert m.unnecessary_abstention_rate.rate <= 0.05

    # Category & language breakdowns with Wilson 95% CIs
    assert set(m.by_category.keys()) == set(REQUIRED_CATEGORIES)
    assert set(m.by_language.keys()) == set(REQUIRED_LANGUAGES)
    for slice_metric in [*m.by_category.values(), *m.by_language.values()]:
        assert slice_metric.question_count > 0
        for rate_obj in (
            slice_metric.evidence_recall,
            slice_metric.complete_evidence_recall,
            slice_metric.end_to_end_correctness,
            slice_metric.end_to_end_completeness,
        ):
            assert 0.0 <= rate_obj.ci_95_low <= rate_obj.rate <= rate_obj.ci_95_high <= 1.0

    # P12.S2.T3 operational, verifier, conflict, clarification, latency, cost & ablation metrics
    assert m.end_to_end_correctness_rate.rate >= 0.95
    assert m.end_to_end_completeness_rate.rate >= 0.95
    assert m.verifier_false_accept_rate.rate <= 0.05
    assert m.verifier_false_reject_rate.rate <= 0.05
    assert m.conflict_recall.numerator == 6
    assert m.conflict_recall.denominator == 6
    assert m.conflict_precision.rate == 1.0
    assert m.clarification_usefulness_rate.numerator == 3
    assert m.clarification_usefulness_rate.denominator == 3
    assert 0.0 <= m.mean_ndcg_at_12 <= 1.0
    assert m.latency_ms.p50_ms > 0.0
    assert m.latency_ms.p95_ms >= m.latency_ms.p50_ms
    assert m.latency_ms.p99_ms >= m.latency_ms.p95_ms
    assert m.cost_and_tokens.total_tokens > 0
    assert m.cost_and_tokens.avg_tokens_per_query > 0.0
    assert m.cost_and_tokens.avg_tokens_per_note > 0.0
    assert m.ablation_comparison.get("available") is True
    assert m.ablation_comparison.get("regression_blockers") == []

    # JSON serialization round-trip must succeed cleanly
    serialized = json.dumps(report.to_dict())
    assert '"gate_passed": true' in serialized
