"""Unit tests for Qwen3 reranker threshold calibration CLI and helpers."""

from __future__ import annotations

import importlib.util
import io
import json
import math
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "calibrate_qwen3_rerank.py"
_SPEC = importlib.util.spec_from_file_location("calibrate_qwen3_rerank", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_CAL = importlib.util.module_from_spec(_SPEC)
sys.modules["calibrate_qwen3_rerank"] = _CAL
_SPEC.loader.exec_module(_CAL)


def _cand(
    doc_id: str,
    *,
    relevant: bool,
    raw_score: float | None = None,
    probability: float | None = None,
    pre_rerank_rank: int = 1,
    text: str = "passage text",
) -> _CAL.CandidateRecord:
    return _CAL.CandidateRecord(
        document_id=doc_id,
        text=text,
        relevant=relevant,
        pre_rerank_rank=pre_rerank_rank,
        raw_score=raw_score,
        probability=probability,
    )


class TestCalibrateQwen3Rerank(unittest.TestCase):
    def test_sigmoid_clamping_and_exact_zero(self) -> None:
        self.assertEqual(_CAL.sigmoid(0.0), 0.5)

        low = _CAL.sigmoid(-1000.0)
        high = _CAL.sigmoid(1000.0)
        expected_low = 1.0 / (1.0 + math.exp(60.0))
        expected_high = 1.0 / (1.0 + math.exp(-60.0))

        self.assertTrue(math.isfinite(low))
        self.assertTrue(math.isfinite(high))
        self.assertEqual(low, expected_low)
        self.assertEqual(high, expected_high)
        self.assertGreater(low, 0.0)
        self.assertLessEqual(high, 1.0)

        with self.assertRaises(_CAL.CalibrationError):
            _CAL.sigmoid(float("nan"))
        with self.assertRaises(_CAL.CalibrationError):
            _CAL.sigmoid(float("inf"))

    def test_raw_logit_descending_ranking_and_deterministic_tie_break(self) -> None:
        candidates = [
            _cand("d0", relevant=False, raw_score=18.0, probability=1.0),
            _cand("d1", relevant=True, raw_score=1.5, probability=0.82),
            _cand("d2", relevant=True, raw_score=25.0, probability=1.0),
            _cand("d3", relevant=False, raw_score=1.5, probability=0.82),
        ]
        ranked = _CAL.rank_candidates(candidates)
        # Even though d0 and d2 saturate probability=1.0, raw_score breaks order;
        # d1 and d3 tie on raw_score, so lower original index (d1) must come first.
        self.assertEqual([c.document_id for c in ranked], ["d2", "d0", "d1", "d3"])

    def test_threshold_metrics_exact_math(self) -> None:
        # 2 positives (0.9, 0.4), 2 negatives (0.6, 0.2)
        pairs = [(0.9, True), (0.6, False), (0.4, True), (0.2, False)]

        m_05 = _CAL.compute_threshold_metrics(pairs, 0.5)
        self.assertEqual(m_05["tp"], 1)
        self.assertEqual(m_05["fp"], 1)
        self.assertEqual(m_05["tn"], 1)
        self.assertEqual(m_05["fn"], 1)
        self.assertAlmostEqual(m_05["precision"], 0.5, places=6)
        self.assertAlmostEqual(m_05["recall"], 0.5, places=6)
        self.assertAlmostEqual(m_05["f1"], 0.5, places=6)
        self.assertAlmostEqual(m_05["fpr"], 0.5, places=6)

        m_04 = _CAL.compute_threshold_metrics(pairs, 0.4)
        self.assertEqual((m_04["tp"], m_04["fp"], m_04["tn"], m_04["fn"]), (2, 1, 1, 0))
        self.assertAlmostEqual(m_04["precision"], 2.0 / 3.0, places=6)
        self.assertAlmostEqual(m_04["recall"], 1.0, places=6)
        self.assertAlmostEqual(m_04["f1"], 0.8, places=6)
        self.assertAlmostEqual(m_04["fpr"], 0.5, places=6)

    def test_threshold_tie_break_prefers_recall_then_lower_fpr_then_center(self) -> None:
        # Same F1 -> higher recall wins
        choice_recall = _CAL.select_best_threshold(
            [
                {"threshold": 0.6, "f1": 0.8, "recall": 0.7, "fpr": 0.1},
                {"threshold": 0.4, "f1": 0.8, "recall": 0.9, "fpr": 0.2},
            ],
            center=0.5,
        )
        self.assertEqual(choice_recall["threshold"], 0.4)

        # Same F1 & recall -> lower FPR wins
        choice_fpr = _CAL.select_best_threshold(
            [
                {"threshold": 0.5, "f1": 0.8, "recall": 0.8, "fpr": 0.3},
                {"threshold": 0.7, "f1": 0.8, "recall": 0.8, "fpr": 0.1},
            ],
            center=0.5,
        )
        self.assertEqual(choice_fpr["threshold"], 0.7)

        # Same F1, recall & FPR -> closer to center (0.5) wins
        choice_center = _CAL.select_best_threshold(
            [
                {"threshold": 0.2, "f1": 0.8, "recall": 0.8, "fpr": 0.1},
                {"threshold": 0.45, "f1": 0.8, "recall": 0.8, "fpr": 0.1},
            ],
            center=0.5,
        )
        self.assertEqual(choice_center["threshold"], 0.45)

    def test_pre_rerank_recall_50_vs_80(self) -> None:
        dataset = _CAL.CalibrationDataset(
            dataset_name="cap-eval",
            queries=(
                _CAL.QueryRecord(
                    query_id="q1",
                    query="cap comparison",
                    candidates=(
                        _cand("d1", relevant=True, raw_score=2.0, pre_rerank_rank=10),
                        _cand("d2", relevant=True, raw_score=1.5, pre_rerank_rank=50),
                        _cand("d3", relevant=True, raw_score=1.2, pre_rerank_rank=65),
                        _cand("d4", relevant=True, raw_score=1.0, pre_rerank_rank=80),
                        _cand("d5", relevant=True, raw_score=0.8, pre_rerank_rank=85),
                        _cand("d6", relevant=False, raw_score=-1.0, pre_rerank_rank=5),
                    ),
                ),
            ),
        )
        self.assertAlmostEqual(_CAL.compute_pre_rerank_recall(dataset, 50), 2 / 5, places=6)
        self.assertAlmostEqual(_CAL.compute_pre_rerank_recall(dataset, 80), 4 / 5, places=6)

        report_50 = _CAL.calibrate(dataset, max_candidates=50)
        report_80 = _CAL.calibrate(dataset, max_candidates=80)
        self.assertEqual(report_50["candidate_cap"], 50)
        self.assertEqual(report_80["candidate_cap"], 80)
        self.assertAlmostEqual(report_50["recall_at_50_pre_rerank"], 0.4, places=6)
        self.assertAlmostEqual(report_50["recall_at_80_pre_rerank"], 0.8, places=6)
        # Under cap=50 only 2/5 relevant docs are eligible; under cap=80 4/5 are eligible.
        self.assertAlmostEqual(report_50["recall_at_5"], 0.4, places=6)
        self.assertAlmostEqual(report_80["recall_at_5"], 0.8, places=6)

    def test_offline_cli_end_to_end_and_omitted_probability(self) -> None:
        payload = {
            "dataset_name": "offline-smoke",
            "queries": [
                {
                    "query_id": "q1",
                    "query": "what is wikime",
                    "candidates": [
                        {"document_id": "d1", "text": "a", "relevant": True, "raw_score": 2.41, "probability": 0.918, "pre_rerank_rank": 1},
                        {"document_id": "d2", "text": "b", "relevant": False, "raw_score": -1.5, "pre_rerank_rank": 2},
                    ],
                },
                {
                    "query_id": "q2",
                    "query": "how does rerank work",
                    "candidates": [
                        {"document_id": "d3", "text": "c", "relevant": False, "raw_score": 0.5, "pre_rerank_rank": 1},
                        {"document_id": "d4", "text": "d", "relevant": True, "raw_score": 3.0, "probability": 0.9526, "pre_rerank_rank": 55},
                    ],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            input_path = Path(tmp) / "scores.json"
            output_path = Path(tmp) / "report.json"
            input_path.write_text(json.dumps(payload), encoding="utf-8")

            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                code = _CAL.main(
                    [
                        "--input-scores",
                        str(input_path),
                        "--output",
                        str(output_path),
                        "--max-candidates",
                        "80",
                        "--reranker-version",
                        "qwen3-4b-test-rev",
                    ]
                )

            self.assertEqual(code, 0, msg=stderr_buf.getvalue())
            self.assertEqual(stderr_buf.getvalue(), "")
            self.assertIn("Qwen3 Reranker Calibration Summary", stdout_buf.getvalue())

            report = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(report["reranker_model"], "Qwen/Qwen3-Reranker-4B")
            self.assertEqual(report["reranker_version"], "qwen3-4b-test-rev")
            self.assertEqual(report["scoring_method"], "yes_no_logit_diff_v1")
            self.assertEqual(report["threshold_version"], "qwen3-rerank-4b-cal-v1")
            self.assertEqual(report["candidate_cap"], 80)
            self.assertAlmostEqual(report["recall_at_50_pre_rerank"], 0.5, places=6)
            self.assertAlmostEqual(report["recall_at_80_pre_rerank"], 1.0, places=6)
            self.assertAlmostEqual(report["mrr"], 1.0, places=6)
            self.assertAlmostEqual(report["recall_at_5"], 1.0, places=6)
            self.assertAlmostEqual(report["recall_at_10"], 1.0, places=6)
            self.assertEqual(len(report["probability_sweep"]), 19)
            self.assertEqual(len(report["raw_score_sweep"]), 21)
            self.assertGreaterEqual(report["recommended_probability_threshold"], 0.65)
            self.assertLessEqual(report["recommended_probability_threshold"], 0.90)

    def test_live_mode_rejects_missing_env_without_traceback_or_secrets(self) -> None:
        payload = {
            "dataset_name": "live-test",
            "queries": [
                {
                    "query_id": "q1",
                    "query": "alpha",
                    "candidates": [
                        {"document_id": "d1", "text": "doc 1", "relevant": True, "pre_rerank_rank": 1}
                    ],
                }
            ],
        }
        secret_value = "do-not-print-this-secret-token"
        with tempfile.TemporaryDirectory() as tmp:
            input_path = Path(tmp) / "queries.json"
            input_path.write_text(json.dumps(payload), encoding="utf-8")

            cases = [
                {},
                {"RERANK_API_BASE_URL": "https://rerank.example.test"},
                {"RERANK_API_KEY": secret_value},
            ]
            for env_vars in cases:
                stderr_buf = io.StringIO()
                with mock.patch.dict(os.environ, env_vars, clear=True):
                    with redirect_stderr(stderr_buf):
                        code = _CAL.main(["--input-queries", str(input_path)])
                err = stderr_buf.getvalue()
                self.assertEqual(code, 2)
                self.assertIn("Error:", err)
                self.assertNotIn("Traceback", err)
                self.assertNotIn(secret_value, err)

    def test_live_mode_batches_by_50_and_preserves_unscored_for_pre_rerank_recall(self) -> None:
        candidates = tuple(
            _cand(f"d{i}", relevant=(i in (10, 60)), pre_rerank_rank=i, text=f"text {i}")
            for i in range(1, 85)
        )
        dataset = _CAL.CalibrationDataset(
            dataset_name="batch-test",
            queries=(_CAL.QueryRecord(query_id="q1", query="query", candidates=candidates),),
        )
        batch_sizes: list[int] = []

        def fake_scorer(query: str, texts: list[str]) -> list[tuple[float, float]]:
            self.assertEqual(query, "query")
            batch_sizes.append(len(texts))
            return [(1.0, _CAL.sigmoid(1.0)) for _ in texts]

        scored = _CAL.score_dataset_live(dataset, scorer=fake_scorer, max_candidates=80, batch_size=50)
        self.assertEqual(batch_sizes, [50, 30])
        self.assertAlmostEqual(_CAL.compute_pre_rerank_recall(scored, 50), 0.5, places=6)
        self.assertAlmostEqual(_CAL.compute_pre_rerank_recall(scored, 80), 1.0, places=6)

        serialized = _CAL.serialize_scored_dataset(scored)
        self.assertEqual(len(serialized["queries"][0]["candidates"]), 80)

    def test_rejects_invalid_and_empty_datasets(self) -> None:
        invalid_cases = [
            [],
            {"dataset_name": "empty", "queries": []},
            {"dataset_name": "no-cands", "queries": [{"query_id": "q1", "query": "x", "candidates": []}]},
            {
                "dataset_name": "no-relevant",
                "queries": [
                    {
                        "query_id": "q1",
                        "query": "x",
                        "candidates": [{"document_id": "d1", "text": "a", "relevant": False, "raw_score": 0.1}],
                    }
                ],
            },
            {
                "dataset_name": "bad-relevant-type",
                "queries": [
                    {
                        "query_id": "q1",
                        "query": "x",
                        "candidates": [{"document_id": "d1", "text": "a", "relevant": "true", "raw_score": 0.1}],
                    }
                ],
            },
            {
                "dataset_name": "missing-raw-score",
                "queries": [
                    {
                        "query_id": "q1",
                        "query": "x",
                        "candidates": [{"document_id": "d1", "text": "a", "relevant": True}],
                    }
                ],
            },
            {
                "dataset_name": "bad-prob-range",
                "queries": [
                    {
                        "query_id": "q1",
                        "query": "x",
                        "candidates": [{"document_id": "d1", "text": "a", "relevant": True, "raw_score": 1.0, "probability": 1.2}],
                    }
                ],
            },
        ]
        for bad in invalid_cases:
            with self.assertRaises(_CAL.CalibrationError):
                _CAL.parse_dataset(bad, require_scores=True)

        # CLI returns exit code 2 without traceback on empty dataset file
        with tempfile.TemporaryDirectory() as tmp:
            bad_path = Path(tmp) / "empty.json"
            bad_path.write_text(json.dumps({"dataset_name": "empty", "queries": []}), encoding="utf-8")
            stderr_buf = io.StringIO()
            with redirect_stderr(stderr_buf):
                code = _CAL.main(["--input-scores", str(bad_path)])
            self.assertEqual(code, 2)
            self.assertIn("Error:", stderr_buf.getvalue())
            self.assertNotIn("Traceback", stderr_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
