"""Tests for Stage 8.2 dev-only calibration and retrieval ablations."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from app.rag.v2_calibration import (
    DEFAULT_CORPUS_PATH,
    DEFAULT_DEV_DATA_PATH,
    DEFAULT_DEV_REPORT_PATH,
    REQUIRED_ABLATION_NAMES,
    AblationMetrics,
    CalibrationObservation,
    HeldOutLeakageError,
    SliceMetrics,
    calibrate_rerank_threshold,
    detect_ablation_regression_blockers,
    generate_calibration_dev_report,
    run_dev_corpus_calibration,
    run_v2_dev_ablations,
)

EXPECTED_CATEGORIES = {
    "direct",
    "paraphrase_language",
    "cross_note",
    "temporal_conflict",
    "unsupported_partial",
    "ambiguity_adversarial_exact_id",
}
EXPECTED_LANGUAGES = {"en", "hinglish", "hi"}


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_slice(
    *,
    question_count: int = 10,
    answerable_count: int = 10,
    evidence_recall: float = 0.9,
    mrr: float = 0.85,
) -> SliceMetrics:
    return SliceMetrics(
        question_count=question_count,
        answerable_count=answerable_count,
        evidence_recall=evidence_recall,
        mrr=mrr,
    )


def _make_ablation(
    name: str,
    *,
    overall_recall: float = 0.9,
    cat_recalls: dict[str, float] | None = None,
    lang_recalls: dict[str, float] | None = None,
    stale_leak_count: int = 0,
    tenant_leak_count: int = 0,
) -> AblationMetrics:
    cats = cat_recalls or {cat: overall_recall for cat in EXPECTED_CATEGORIES}
    langs = lang_recalls or {lang: overall_recall for lang in EXPECTED_LANGUAGES}
    return AblationMetrics(
        name=name,
        config={
            "enable_dense": True,
            "enable_lexical": name != "dense_only",
            "enable_identifier": name in ("identifier_route", "child_routing"),
            "enable_summary_routing": name == "child_routing",
            "contextual_prefixes_enabled": True,
        },
        overall=_make_slice(evidence_recall=overall_recall),
        by_category={
            cat: _make_slice(evidence_recall=score)
            for cat, score in cats.items()
        },
        by_language={
            lang: _make_slice(evidence_recall=score)
            for lang, score in langs.items()
        },
        stale_leak_count=stale_leak_count,
        tenant_leak_count=tenant_leak_count,
    )


def test_calibration_refuses_heldout_paths_and_splits(tmp_path: Path) -> None:
    heldout_path = DEFAULT_DEV_DATA_PATH.parent / "heldout_150.json"
    nonexistent_heldout = tmp_path / "heldout_uncreated.json"

    obs = [
        CalibrationObservation(
            question_id="q_synth_1",
            category="direct",
            language="en",
            scores_and_relevance=[(0.85, True), (0.2, False)],
            is_negative_control=False,
        )
    ]

    for bad_path in (heldout_path, nonexistent_heldout):
        with pytest.raises(HeldOutLeakageError):
            calibrate_rerank_threshold(obs, dev_data_path=bad_path)
        with pytest.raises(HeldOutLeakageError):
            run_dev_corpus_calibration(dev_data_path=bad_path)
        with pytest.raises(HeldOutLeakageError):
            run_v2_dev_ablations(dev_data_path=bad_path)
        with pytest.raises(HeldOutLeakageError):
            run_dev_corpus_calibration(corpus_path=bad_path)

    with pytest.raises(HeldOutLeakageError):
        generate_calibration_dev_report(
            output_path=tmp_path / "held_out_report.json",
        )

    bad_split_file = tmp_path / "benchmark_split.json"
    bad_split_file.write_text(
        json.dumps(
            {
                "split": "heldout",
                "questions": [{"question_id": "q1", "category": "direct"}],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(HeldOutLeakageError):
        calibrate_rerank_threshold(obs, dev_data_path=bad_split_file)
    with pytest.raises(HeldOutLeakageError):
        run_dev_corpus_calibration(dev_data_path=bad_split_file)
    with pytest.raises(HeldOutLeakageError):
        run_v2_dev_ablations(dev_data_path=bad_split_file)


def test_calibrate_rerank_threshold_selects_optimal_threshold_reproducibly() -> None:
    # At threshold <= 0.60: negative controls and irrelevant candidates trigger,
    # violating min_precision=0.80 and max_negative_fp_rate=0.10.
    # At threshold == 0.65: all 4 relevant items pass (recall=1.0, precision=1.0, neg_fp=0.0).
    # At threshold >= 0.70: 2 relevant items at 0.65 fail, dropping recall to 0.50.
    observations = [
        CalibrationObservation(
            question_id="pos_1",
            category="direct",
            language="en",
            scores_and_relevance=[(0.65, True), (0.60, False), (0.40, False)],
            is_negative_control=False,
        ),
        CalibrationObservation(
            question_id="pos_2",
            category="cross_note",
            language="en",
            scores_and_relevance=[(0.65, True), (0.90, True), (0.55, False)],
            is_negative_control=False,
        ),
        CalibrationObservation(
            question_id="pos_3",
            category="paraphrase_language",
            language="hinglish",
            scores_and_relevance=[(0.85, True), (0.50, False)],
            is_negative_control=False,
        ),
        CalibrationObservation(
            question_id="neg_1",
            category="unsupported_partial",
            language="en",
            scores_and_relevance=[(0.60, False), (0.35, False)],
            is_negative_control=True,
        ),
        CalibrationObservation(
            question_id="neg_2",
            category="ambiguity_adversarial_exact_id",
            language="en",
            scores_and_relevance=[(0.58, False), (0.20, False)],
            is_negative_control=True,
        ),
    ]

    report_a = calibrate_rerank_threshold(
        observations,
        target_recall=0.85,
        min_precision=0.80,
        max_negative_fp_rate=0.10,
    )
    report_b = calibrate_rerank_threshold(
        observations,
        target_recall=0.85,
        min_precision=0.80,
        max_negative_fp_rate=0.10,
    )

    assert report_a.selected_threshold == 0.65
    assert report_a.selected_threshold != 0.35
    assert report_a.selection_reason == "tier1_target_recall_and_guardrails"
    assert report_a.recall_at_selected == pytest.approx(1.0)
    assert report_a.precision_at_selected == pytest.approx(1.0)
    assert report_a.negative_false_positive_rate == pytest.approx(0.0)

    assert report_a.selected_threshold == report_b.selected_threshold
    assert report_a.dev_split_sha256 == report_b.dev_split_sha256
    assert report_a.corpus_sha256 == report_b.corpus_sha256
    assert report_a.observation_checksum == report_b.observation_checksum


def test_run_dev_corpus_calibration_matches_report_artifact() -> None:
    report = run_dev_corpus_calibration()
    committed = json.loads(DEFAULT_DEV_REPORT_PATH.read_text(encoding="utf-8"))
    committed_cal = committed["calibration"]

    assert report.selected_threshold != 0.35
    assert report.recall_at_selected > 0.9
    assert report.precision_at_selected >= 0.95
    assert report.observation_count == 150

    assert report.selected_threshold == committed_cal["selected_threshold"]
    assert report.dev_split_sha256 == committed_cal["dev_split_sha256"]
    assert report.corpus_sha256 == committed_cal["corpus_sha256"]
    assert report.observation_checksum == committed_cal["observation_checksum"]


def test_run_v2_dev_ablations_covers_all_six_routes_and_slices() -> None:
    report = run_v2_dev_ablations()

    assert report.question_count == 150
    assert set(report.ablations.keys()) == set(REQUIRED_ABLATION_NAMES)
    assert report.regression_blockers == []

    for name in REQUIRED_ABLATION_NAMES:
        ablation = report.ablations[name]
        assert ablation.overall.question_count == 150
        assert set(ablation.by_category.keys()) == EXPECTED_CATEGORIES
        assert set(ablation.by_language.keys()) == EXPECTED_LANGUAGES
        assert ablation.stale_leak_count == 0
        assert ablation.tenant_leak_count == 0

    ctx = report.ablations["contextual_prefixes"]
    assert "contextual_prefixes_disabled" in ctx.extra


def test_detect_ablation_regression_blockers_flags_leaks_and_category_regressions() -> None:
    baseline = _make_ablation(
        "dense_only",
        overall_recall=0.80,
        cat_recalls={
            "direct": 0.80,
            "paraphrase_language": 0.80,
            "cross_note": 0.80,
            "temporal_conflict": 0.80,
            "unsupported_partial": 0.80,
            "ambiguity_adversarial_exact_id": 0.95,
        },
        lang_recalls={"en": 0.85, "hinglish": 0.80, "hi": 0.80},
    )
    # Overall average is higher (0.92 > 0.80), but one category & one language regress,
    # and stale/tenant leaks are injected.
    regressed_full = _make_ablation(
        "child_routing",
        overall_recall=0.92,
        cat_recalls={
            "direct": 0.98,
            "paraphrase_language": 0.95,
            "cross_note": 0.95,
            "temporal_conflict": 0.95,
            "unsupported_partial": 0.95,
            "ambiguity_adversarial_exact_id": 0.70,
        },
        lang_recalls={"en": 0.98, "hinglish": 0.95, "hi": 0.55},
        stale_leak_count=2,
        tenant_leak_count=1,
    )

    blockers = detect_ablation_regression_blockers(
        {
            "dense_only": baseline,
            "child_routing": regressed_full,
        }
    )

    assert any(b.startswith("stale_leak:child_routing:count=2") for b in blockers)
    assert any(b.startswith("tenant_leak:child_routing:count=1") for b in blockers)
    assert any(
        b.startswith("category_recall_regression:ambiguity_adversarial_exact_id:")
        for b in blockers
    )
    assert any(b.startswith("language_recall_regression:hi:") for b in blockers)


def test_committed_calibration_dev_report_matches_live_checksums_and_gate_passed() -> None:
    committed = json.loads(DEFAULT_DEV_REPORT_PATH.read_text(encoding="utf-8"))

    live_dev_sha = _sha256_file(DEFAULT_DEV_DATA_PATH)
    live_corpus_sha = _sha256_file(DEFAULT_CORPUS_PATH)

    assert committed["split"] == "dev"
    assert committed["gate_passed"] is True
    assert committed["regression_blockers"] == []
    assert committed["dev_split_sha256"] == live_dev_sha
    assert committed["corpus_sha256"] == live_corpus_sha
    assert committed["calibration"]["dev_split_sha256"] == live_dev_sha
    assert committed["calibration"]["corpus_sha256"] == live_corpus_sha

    assert set(committed["ablations"].keys()) == set(REQUIRED_ABLATION_NAMES)
    for name in REQUIRED_ABLATION_NAMES:
        ablation = committed["ablations"][name]
        assert ablation["stale_leak_count"] == 0
        assert ablation["tenant_leak_count"] == 0
