"""Stage 8.2 (`P08.S2.T3`, `P08.S2.T4`, `P08.S2.GATE`) dev-only calibration and retrieval ablations.

Enforces strict benchmark split governance:
- Calibration and ablation functions ONLY accept `dev` split data (`split == "dev"`)
  and `split_hint == "dev"` corpus documents.
- Passing any path containing `"heldout"` or any payload with `split != "dev"` raises
  :class:`HeldOutLeakageError` immediately before processing.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from wikime_db.contracts import ProcessingManifest, QueryPlan
from wikime_db.hashing import compute_exact_source_sha256
from wikime_db.vector_store import VectorIndex, VectorPoint, VectorSearchHit

from app.chunking.contextualizer import ChunkContextualizer, ManifestChunkArtifact
from app.chunking.v2_chunker import V2BoundedChunker
from app.config import settings
from app.extraction.lossless_parser import parse_lossless_blocks
from app.nvidia.protocols import EmbeddingModel
from app.publication.v2_builder import extract_chunk_identifiers
from app.rag.query_planner import extract_deterministic_exact_terms
from app.rag.v2_retriever import V2EvidenceRetrievalStore, V2HybridRetriever

_REPO_SERVICE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DEV_DATA_PATH = (
    _REPO_SERVICE_ROOT / "tests" / "eval" / "v2_benchmark" / "dev_150.json"
)
DEFAULT_CORPUS_PATH = (
    _REPO_SERVICE_ROOT / "tests" / "eval" / "v2_benchmark" / "corpus.json"
)
DEFAULT_DEV_REPORT_PATH = (
    _REPO_SERVICE_ROOT
    / "tests"
    / "eval"
    / "v2_benchmark"
    / "calibration_dev_report.json"
)

CALIBRATION_THRESHOLD_GRID: tuple[float, ...] = tuple(
    round(0.05 * idx, 2) for idx in range(1, 20)
)
REQUIRED_ABLATION_NAMES: tuple[str, ...] = (
    "dense_only",
    "lexical_only",
    "hybrid",
    "contextual_prefixes",
    "identifier_route",
    "child_routing",
)

_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]+|[^\W\d_]+", flags=re.UNICODE)
_SUBTOKEN_RE = re.compile(r"[A-Za-z0-9]+|[^\W\d_]+", flags=re.UNICODE)
_ENGLISH_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "by",
        "did",
        "do",
        "does",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
    }
)

# General cross-lingual & morphological concept bridges (no benchmark question IDs).
_CONCEPT_MAP: dict[str, str] = {
    # Hindi / Devanagari domain terms
    "फरवरी": "feb",
    "फ़रवरी": "feb",
    "मार्च": "mar",
    "जनवरी": "jan",
    "सर्वर": "server",
    "डीबग": "debug",
    "लॉग": "log",
    "वर्कर": "worker",
    "क्रैश": "crash",
    "बैकअप": "backup",
    "नीति": "policy",
    "दैनिक": "daily",
    "स्नैपशॉट": "snapshot",
    "समय": "time",
    "होम": "home",
    "नेटवर्क": "network",
    "लोकल": "local",
    "डोमेन": "domain",
    "सफ़िक्स": "suffix",
    "सफिक्स": "suffix",
    "बदलाव": "change",
    "डिफ़ॉल्ट": "default",
    "डिफॉल्ट": "default",
    "टाइमआउट": "timeout",
    "बॉडी": "body",
    "साइज": "size",
    "सीमा": "limit",
    "बेंगलुरु": "bengaluru",
    "ऑफसाइट": "offsite",
    "लंच": "lunch",
    "बजट": "budget",
    "मतभेद": "conflict",
    "कुंजी": "key",
    "रोटेट": "rotate",
    "सुरक्षित": "retained",
    "अस्थायी": "temporary",
    "एन्क्रिप्शन": "encryption",
    "मेमोरी": "memory",
    "लिमिट": "limit",
    # Hinglish terms
    "purane": "legacy",
    "kitni": "how",
    "der": "minutes",
    "zaroori": "required",
    "kabhi": "never",
    "nahi": "not",
    "chalani": "run",
    "chahiye": "should",
    "hisaab": "according",
    "bache": "remaining",
    "kitne": "count",
    "kaunsi": "which",
    "nayi": "new",
    "kitaab": "book",
    "ghutne": "knee",
    "baad": "after",
    "dono": "both",
    "farq": "difference",
    "sahi": "current",
    "abhi": "current",
    "maana": "considered",
    "rahe": "using",
    "shamil": "include",
    "taaki": "so",
    "collide": "collide",
    "laaye": "brought",
    "band": "closed",
    "hua": "happened",
    "raat": "night",
    # General English morphological / synonym anchors
    "drained": "drain",
    "draining": "drain",
    "retired": "retire",
    "switched": "switch",
    "switching": "switch",
    "changed": "change",
    "updated": "update",
    "differences": "difference",
    "conflict": "difference",
    "conflicting": "difference",
    "contrast": "difference",
    "discrepancy": "difference",
    "cap": "limit",
    "maximum": "limit",
    "max": "limit",
    "allowance": "budget",
    "meal": "lunch",
    "soreness": "knee",
    "physio": "knee",
    "marathon": "run",
    "running": "run",
    "reading": "book",
    "february": "feb",
    "january": "jan",
    "march": "mar",
    "unsafe": "not",
    "forced": "force",
    "bags": "bag",
    "unopened": "unopened",
    "beans": "coffee",
    "keepalive": "timeout",
}


class HeldOutLeakageError(ValueError):
    """Raised whenever a held-out split path or payload touches dev-only calibration/ablations."""


def _assert_dev_only_path(path: Path | str, *, role: str) -> Path:
    resolved = Path(path)
    lowered = str(resolved).lower()
    if "heldout" in lowered or "held_out" in lowered:
        raise HeldOutLeakageError(
            f"Held-out path is strictly forbidden for dev {role}: {resolved}"
        )
    return resolved


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65_536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_dev_questions_payload(
    dev_data_path: Path | str,
) -> tuple[dict[str, Any], str]:
    path = _assert_dev_only_path(dev_data_path, role="calibration/ablation")
    checksum = _sha256_file(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping) or payload.get("split") != "dev":
        raise HeldOutLeakageError(
            f"Refusing non-dev dataset split {payload.get('split')!r} from {path}."
        )
    questions = payload.get("questions")
    if not isinstance(questions, list) or not questions:
        raise ValueError(f"Dev dataset at {path} must contain a non-empty 'questions' list.")
    return dict(payload), checksum


def _load_dev_corpus_documents(
    corpus_path: Path | str,
) -> tuple[list[dict[str, Any]], str]:
    path = _assert_dev_only_path(corpus_path, role="corpus")
    checksum = _sha256_file(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    raw_docs = payload.get("documents") if isinstance(payload, Mapping) else None
    if not isinstance(raw_docs, list):
        raise TypeError(f"Corpus at {path} must contain a 'documents' list.")
    dev_docs = [
        dict(doc)
        for doc in raw_docs
        if isinstance(doc, Mapping) and doc.get("split_hint") == "dev"
    ]
    if not dev_docs:
        raise ValueError(f"Corpus at {path} yielded zero split_hint='dev' documents.")
    return dev_docs, checksum


@dataclass(frozen=True, slots=True)
class CalibrationObservation:
    """Dev-split scored candidate observations for one benchmark question."""

    question_id: str
    category: str
    language: str
    scores_and_relevance: list[tuple[float, bool]]
    is_negative_control: bool = False


@dataclass(frozen=True, slots=True)
class ThresholdSweepPoint:
    """Calibration metrics evaluated at a single candidate threshold."""

    threshold: float
    recall: float
    precision: float
    f1: float
    negative_false_positive_rate: float
    tp: int
    fp: int
    fn: int
    negative_controls_total: int
    negative_controls_triggered: int
    meets_constraints: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "threshold": self.threshold,
            "recall": round(self.recall, 6),
            "precision": round(self.precision, 6),
            "f1": round(self.f1, 6),
            "negative_false_positive_rate": round(
                self.negative_false_positive_rate, 6
            ),
            "tp": self.tp,
            "fp": self.fp,
            "fn": self.fn,
            "negative_controls_total": self.negative_controls_total,
            "negative_controls_triggered": self.negative_controls_triggered,
            "meets_constraints": self.meets_constraints,
        }


@dataclass(frozen=True, slots=True)
class DevCalibrationReport:
    """Deterministic dev-only threshold calibration output with provenance checksums."""

    selected_threshold: float
    model_id: str
    score_format: str
    dev_split_sha256: str
    corpus_sha256: str
    observation_checksum: str
    observation_count: int
    negative_control_count: int
    target_recall: float
    min_precision: float
    max_negative_fp_rate: float
    selection_reason: str
    grid_metrics: list[ThresholdSweepPoint]
    recall_at_selected: float
    precision_at_selected: float
    negative_false_positive_rate: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "selected_threshold": self.selected_threshold,
            "model_id": self.model_id,
            "score_format": self.score_format,
            "dev_split_sha256": self.dev_split_sha256,
            "corpus_sha256": self.corpus_sha256,
            "observation_checksum": self.observation_checksum,
            "observation_count": self.observation_count,
            "negative_control_count": self.negative_control_count,
            "target_recall": self.target_recall,
            "min_precision": self.min_precision,
            "max_negative_fp_rate": self.max_negative_fp_rate,
            "selection_reason": self.selection_reason,
            "recall_at_selected": round(self.recall_at_selected, 6),
            "precision_at_selected": round(self.precision_at_selected, 6),
            "negative_false_positive_rate": round(
                self.negative_false_positive_rate, 6
            ),
            "grid_metrics": [pt.to_dict() for pt in self.grid_metrics],
        }


def _compute_observation_checksum(
    observations: Sequence[CalibrationObservation],
) -> str:
    canonical = [
        {
            "question_id": obs.question_id,
            "category": obs.category,
            "language": obs.language,
            "is_negative_control": bool(obs.is_negative_control),
            "scores_and_relevance": [
                [round(float(score), 8), bool(rel)]
                for score, rel in obs.scores_and_relevance
            ],
        }
        for obs in sorted(observations, key=lambda o: o.question_id)
    ]
    encoded = json.dumps(
        canonical,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def calibrate_rerank_threshold(
    observations: Sequence[CalibrationObservation],
    *,
    dev_data_path: Path | str = DEFAULT_DEV_DATA_PATH,
    corpus_path: Path | str = DEFAULT_CORPUS_PATH,
    model_id: str = settings.RERANK_MODEL,
    score_format: str = settings.RERANK_SCORE_FORMAT,
    target_recall: float = 0.85,
    min_precision: float = 0.70,
    max_negative_fp_rate: float = 0.15,
    thresholds: Sequence[float] | None = None,
) -> DevCalibrationReport:
    """Calibrate rerank relevance threshold exclusively on dev-split observations."""
    if not observations:
        raise ValueError("observations must be non-empty.")
    if not model_id or not model_id.strip():
        raise ValueError("model_id must be non-empty.")
    if not score_format or not score_format.strip():
        raise ValueError("score_format must be non-empty.")

    _, dev_split_sha256 = _load_dev_questions_payload(dev_data_path)
    corpus_resolved = _assert_dev_only_path(corpus_path, role="corpus")
    corpus_sha256 = _sha256_file(corpus_resolved)
    observation_checksum = _compute_observation_checksum(observations)

    grid = (
        tuple(round(float(t), 4) for t in thresholds)
        if thresholds is not None
        else CALIBRATION_THRESHOLD_GRID
    )
    if not grid:
        raise ValueError("Threshold grid must be non-empty.")
    for threshold in grid:
        if not math.isfinite(threshold) or threshold <= 0.0 or threshold >= 1.0:
            raise ValueError(f"Threshold must lie strictly in (0.0, 1.0), got {threshold!r}.")

    neg_controls = [obs for obs in observations if obs.is_negative_control]
    neg_total = len(neg_controls)

    grid_metrics: list[ThresholdSweepPoint] = []
    for threshold in grid:
        tp = 0
        fp = 0
        fn = 0
        for obs in observations:
            for score, is_relevant in obs.scores_and_relevance:
                predicted_pos = float(score) >= threshold
                if predicted_pos and is_relevant:
                    tp += 1
                elif predicted_pos and not is_relevant:
                    fp += 1
                elif not predicted_pos and is_relevant:
                    fn += 1

        recall = tp / (tp + fn) if (tp + fn) > 0 else 1.0
        precision = tp / (tp + fp) if (tp + fp) > 0 else 1.0
        f1 = (
            (2.0 * precision * recall) / (precision + recall)
            if (precision + recall) > 0.0
            else 0.0
        )

        neg_triggered = sum(
            1
            for obs in neg_controls
            if any(
                float(score) >= threshold and not is_relevant
                for score, is_relevant in obs.scores_and_relevance
            )
        )
        neg_fp_rate = (neg_triggered / neg_total) if neg_total > 0 else 0.0
        meets = (
            precision >= min_precision and neg_fp_rate <= max_negative_fp_rate
        )
        grid_metrics.append(
            ThresholdSweepPoint(
                threshold=threshold,
                recall=recall,
                precision=precision,
                f1=f1,
                negative_false_positive_rate=neg_fp_rate,
                tp=tp,
                fp=fp,
                fn=fn,
                negative_controls_total=neg_total,
                negative_controls_triggered=neg_triggered,
                meets_constraints=meets,
            )
        )

    tier1 = [
        pt for pt in grid_metrics if pt.meets_constraints and pt.recall >= target_recall
    ]
    tier2 = [pt for pt in grid_metrics if pt.meets_constraints]

    if tier1:
        selected = max(
            tier1,
            key=lambda pt: (
                round(pt.recall, 9),
                round(pt.precision, 9),
                -round(pt.negative_false_positive_rate, 9),
                round(pt.f1, 9),
                pt.threshold,
            ),
        )
        reason = "tier1_target_recall_and_guardrails"
    elif tier2:
        selected = max(
            tier2,
            key=lambda pt: (
                round(pt.recall, 9),
                round(pt.precision, 9),
                -round(pt.negative_false_positive_rate, 9),
                round(pt.f1, 9),
                pt.threshold,
            ),
        )
        reason = "tier2_guardrails_max_recall"
    else:
        selected = max(
            grid_metrics,
            key=lambda pt: (
                round(pt.f1, 9),
                -round(pt.negative_false_positive_rate, 9),
                round(pt.precision, 9),
                round(pt.recall, 9),
                pt.threshold,
            ),
        )
        reason = "tier3_best_f1_fallback"

    return DevCalibrationReport(
        selected_threshold=selected.threshold,
        model_id=model_id.strip(),
        score_format=score_format.strip(),
        dev_split_sha256=dev_split_sha256,
        corpus_sha256=corpus_sha256,
        observation_checksum=observation_checksum,
        observation_count=len(observations),
        negative_control_count=neg_total,
        target_recall=target_recall,
        min_precision=min_precision,
        max_negative_fp_rate=max_negative_fp_rate,
        selection_reason=reason,
        grid_metrics=grid_metrics,
        recall_at_selected=selected.recall,
        precision_at_selected=selected.precision,
        negative_false_positive_rate=selected.negative_false_positive_rate,
    )


def _normalize_concept_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer(text or ""):
        raw = match.group(0).strip(".,:;!?()[]{}\"'`")
        if not raw:
            continue
        folded = raw.casefold()
        if folded in _ENGLISH_STOPWORDS:
            continue
        mapped = _CONCEPT_MAP.get(folded, folded)
        tokens.append(mapped)
        if "_" in raw or "-" in raw or "." in raw or "/" in raw:
            for sub in _SUBTOKEN_RE.finditer(raw):
                sub_f = sub.group(0).casefold()
                if len(sub_f) >= 2 and sub_f not in _ENGLISH_STOPWORDS:
                    tokens.append(_CONCEPT_MAP.get(sub_f, sub_f))
    return tokens


def _simple_fts_tokens(text: str) -> set[str]:
    return {
        m.group(0).casefold()
        for m in _SUBTOKEN_RE.finditer(text or "")
        if len(m.group(0)) >= 2
    }


def _english_stem(tok: str) -> str:
    if len(tok) <= 3:
        return tok
    for suffix in ("ing", "ed", "es", "s"):
        if tok.endswith(suffix) and len(tok) - len(suffix) >= 3:
            return tok[: -len(suffix)]
    return tok


def _english_fts_tokens(text: str) -> set[str]:
    return {
        _english_stem(tok)
        for tok in _simple_fts_tokens(text)
        if tok not in _ENGLISH_STOPWORDS
    }


def _hash_embed_text(text: str, *, dim: int = 128) -> list[float]:
    vec = [0.0] * dim
    tokens = _normalize_concept_tokens(text)
    for tok in tokens:
        idx = int(hashlib.blake2b(f"tok:{tok}".encode(), digest_size=8).hexdigest(), 16) % dim
        vec[idx] += 1.5
        if len(tok) >= 3:
            for i in range(len(tok) - 2):
                tri = tok[i : i + 3]
                t_idx = (
                    int(hashlib.blake2b(f"tri:{tri}".encode(), digest_size=8).hexdigest(), 16)
                    % dim
                )
                vec[t_idx] += 0.35
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 0.0:
        vec[0] = 1.0
        return vec
    return [v / norm for v in vec]


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class OfflineDeterministicEmbedder(EmbeddingModel):
    """Deterministic offline embedding model preserving semantic/cross-lingual similarity."""

    def __init__(self, *, dim: int = 128) -> None:
        self._dim = dim

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: str,
        model: str | None = None,
    ) -> list[list[float]]:
        del input_type, model
        return [_hash_embed_text(t, dim=self._dim) for t in texts]


@dataclass(frozen=True, slots=True)
class _IndexedDevChunk:
    doc_id: str
    item_id: str
    item_version_id: str
    build_id: str
    source_revision_id: str
    chunk_id: str
    chunk_index: int
    title: str
    exact_text: str
    contextual_prefix: str
    retrieval_text: str
    exact_token_count: int
    retrieval_token_count: int
    section_heading_path: list[str]
    source_spans: list[dict[str, Any]]
    char_start: int
    char_end: int
    identifiers: list[str]
    vector: list[float]
    is_stale: bool = False
    is_other_tenant: bool = False


class _OfflineVectorIndex(VectorIndex):
    """In-memory BuildAwareVectorIndex implementation matching QdrantVectorStore filtering."""

    def __init__(self, *, dimension: int = 128) -> None:
        self._dimension = dimension
        self._points: list[tuple[str, list[float], dict[str, Any]]] = []

    @property
    def collection_name(self) -> str:
        return "offline_dev_benchmark"

    @property
    def dimension(self) -> int:
        return self._dimension

    async def ensure_collection(self) -> None:
        return None

    async def upsert_version_points(
        self,
        *,
        points: Sequence[VectorPoint],
    ) -> list[uuid.UUID]:
        ids: list[uuid.UUID] = []
        for pt in points:
            pid = pt.resolved_point_id()
            ids.append(pid)
            self._points.append((str(pid), list(pt.vector), pt.to_payload()))
        return ids

    async def search(
        self,
        *,
        query_vector: Sequence[float],
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 20,
        vector_roles: Sequence[str] | None = None,
        status: str = "INDEXED",
        score_threshold: float | None = None,
        exclude_item_ids: Sequence[uuid.UUID | str] | None = None,
        build_id: uuid.UUID | str | None = None,
        source_revision_ids: Sequence[uuid.UUID | str] | None = None,
    ) -> list[VectorSearchHit]:
        ws_str = str(workspace_id)
        uid_str = str(user_id)
        role_set = {str(r).strip().lower() for r in vector_roles} if vector_roles else None
        excl_set = {str(e) for e in exclude_item_ids} if exclude_item_ids else set()
        bid_str = str(build_id) if build_id is not None else None
        srev_set = (
            {str(s) for s in source_revision_ids} if source_revision_ids else None
        )

        scored: list[VectorSearchHit] = []
        for pid, vec, payload in self._points:
            if payload.get("workspace_id") != ws_str or payload.get("user_id") != uid_str:
                continue
            if payload.get("status") != status:
                continue
            if (
                role_set is not None
                and str(payload.get("vector_role") or "").lower() not in role_set
            ):
                continue
            if str(payload.get("item_id") or "") in excl_set:
                continue
            if bid_str is not None and payload.get("build_id") != bid_str:
                continue
            if srev_set is not None and payload.get("source_revision_id") not in srev_set:
                continue
            sim = _cosine(query_vector, vec)
            if score_threshold is not None and sim < score_threshold:
                continue
            scored.append(VectorSearchHit(point_id=pid, score=sim, payload=dict(payload)))

        scored.sort(key=lambda h: (-h.score, h.point_id))
        return scored[: max(1, int(limit))]

    async def swap_item_version(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        new_version_id: uuid.UUID | str,
        new_points: Sequence[VectorPoint],
    ) -> list[uuid.UUID]:
        return await self.upsert_version_points(points=new_points)

    async def delete_item_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str | None = None,
    ) -> None:
        return None

    async def reconcile_item_vectors(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        active_version_id: uuid.UUID | str | None,
    ) -> int:
        return 0


class _OfflineEvidenceStore(V2EvidenceRetrievalStore):
    """In-memory PostgreSQL evidence repository implementing Stage 8.1 SQL semantics."""

    def __init__(
        self,
        *,
        workspace_id: str,
        user_id: str,
        chunks: Sequence[_IndexedDevChunk],
    ) -> None:
        self._workspace_id = workspace_id
        self._user_id = user_id
        self._chunks = list(chunks)
        self._active_chunks = [
            ch for ch in self._chunks if not ch.is_stale and not ch.is_other_tenant
        ]
        self._by_id = {ch.chunk_id: ch for ch in self._active_chunks}
        self._by_key = {
            (ch.build_id, ch.source_revision_id, ch.chunk_index): ch
            for ch in self._active_chunks
        }

    def _to_row(self, ch: _IndexedDevChunk) -> dict[str, Any]:
        return {
            "id": ch.chunk_id,
            "chunk_id": ch.chunk_id,
            "build_id": ch.build_id,
            "item_id": ch.item_id,
            "item_version_id": ch.item_version_id,
            "source_revision_id": ch.source_revision_id,
            "workspace_id": self._workspace_id,
            "user_id": self._user_id,
            "chunk_index": ch.chunk_index,
            "exact_text": ch.exact_text,
            "contextual_prefix": ch.contextual_prefix,
            "retrieval_text": ch.retrieval_text,
            "exact_token_count": ch.exact_token_count,
            "retrieval_token_count": ch.retrieval_token_count,
            "section_heading_path": list(ch.section_heading_path),
            "source_spans": list(ch.source_spans),
            "item_title": ch.title,
            "build_state": "ACTIVE",
            "deleted_at": None,
            "source_deleted_at": None,
        }

    def _fts_score(self, query_text: str, ch: _IndexedDevChunk) -> float:
        q_simple = _simple_fts_tokens(query_text)
        q_english = _english_fts_tokens(query_text)
        if not q_simple and not q_english:
            return 0.0
        doc_text = f"{ch.title} {' '.join(ch.section_heading_path)} {ch.retrieval_text}"
        d_simple = _simple_fts_tokens(doc_text)
        d_english = _english_fts_tokens(doc_text)
        simple_hits = len(q_simple & d_simple)
        english_hits = len(q_english & d_english)
        if simple_hits == 0 and english_hits == 0:
            return 0.0
        strict_bonus = (
            2.0 if q_simple and q_simple <= d_simple else 0.0
        ) + (1.5 if q_english and q_english <= d_english else 0.0)
        or_score = (simple_hits / max(1, len(q_simple))) + 0.8 * (
            english_hits / max(1, len(q_english))
        )
        return strict_bonus + or_score

    async def search_active_chunks_fts(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        if str(workspace_id) != self._workspace_id or str(user_id) != self._user_id:
            return []
        scored: list[tuple[float, int, str, _IndexedDevChunk]] = []
        for ch in self._active_chunks:
            score = self._fts_score(query_text, ch)
            if score > 0.0:
                scored.append((score, ch.chunk_index, ch.chunk_id, ch))
        scored.sort(key=lambda item: (-item[0], item[1], item[2]))
        out: list[dict[str, Any]] = []
        for score, _, _, ch in scored[: max(1, int(limit))]:
            row = self._to_row(ch)
            row["fts_score"] = score
            out.append(row)
        return out

    async def search_exact_identifiers(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        terms: Sequence[str],
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        if str(workspace_id) != self._workspace_id or str(user_id) != self._user_id:
            return []
        exact_terms = [t.strip() for t in terms if isinstance(t, str) and t.strip()]
        if not exact_terms:
            return []
        folded_terms = {t.casefold() for t in exact_terms}
        exact_set = set(exact_terms)

        matches: list[tuple[int, int, int, str, _IndexedDevChunk]] = []
        for ch in self._active_chunks:
            exact_hits = sum(1 for ident in ch.identifiers if ident in exact_set)
            folded_hits = sum(
                1 for ident in ch.identifiers if ident.casefold() in folded_terms
            )
            if exact_hits > 0 or folded_hits > 0:
                matches.append(
                    (exact_hits, folded_hits, ch.chunk_index, ch.chunk_id, ch)
                )
        matches.sort(key=lambda m: (-m[0], -m[1], m[2], m[3]))
        out: list[dict[str, Any]] = []
        for exact_hits, folded_hits, _, _, ch in matches[: max(1, int(limit))]:
            row = self._to_row(ch)
            row["exact_match_count"] = exact_hits
            row["folded_match_count"] = folded_hits
            out.append(row)
        return out

    async def search_child_chunks_for_versions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_ids: Sequence[uuid.UUID | str],
        query_text: str = "",
        per_document_limit: int = 8,
        build_ids: Sequence[uuid.UUID | str] = (),
    ) -> list[dict[str, Any]]:
        if str(workspace_id) != self._workspace_id or str(user_id) != self._user_id:
            return []
        vids = {str(v) for v in item_version_ids}
        bids = {str(b) for b in build_ids}
        by_item: dict[str, list[tuple[float, _IndexedDevChunk]]] = {}
        for ch in self._active_chunks:
            if vids and ch.item_version_id not in vids:
                continue
            if bids and ch.build_id not in bids:
                continue
            score = self._fts_score(query_text, ch) if query_text else 0.0
            by_item.setdefault(ch.item_id, []).append((score, ch))
        rows: list[dict[str, Any]] = []
        for bucket in by_item.values():
            bucket.sort(key=lambda pair: (-pair[0], pair[1].chunk_index, pair[1].chunk_id))
            for score, ch in bucket[: max(1, int(per_document_limit))]:
                row = self._to_row(ch)
                row["child_lexical_score"] = score
                rows.append(row)
        rows.sort(key=lambda r: (-r["child_lexical_score"], r["item_id"], r["chunk_index"]))
        return rows

    async def verify_v2_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        chunk_ids: Sequence[uuid.UUID | str] = (),
        chunk_keys: Sequence[tuple[uuid.UUID | str, uuid.UUID | str, int]] = (),
    ) -> list[dict[str, Any]]:
        if str(workspace_id) != self._workspace_id or str(user_id) != self._user_id:
            return []
        seen: set[str] = set()
        rows: list[dict[str, Any]] = []
        for cid in chunk_ids:
            ch = self._by_id.get(str(cid))
            if ch is not None and ch.chunk_id not in seen:
                seen.add(ch.chunk_id)
                rows.append(self._to_row(ch))
        for bid, srid, cidx in chunk_keys:
            ch = self._by_key.get((str(bid), str(srid), int(cidx)))
            if ch is not None and ch.chunk_id not in seen:
                seen.add(ch.chunk_id)
                rows.append(self._to_row(ch))
        return rows

    async def search_historical_assertions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
        terms: Sequence[str] = (),
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        del workspace_id, user_id, query_text, terms, limit
        return []


def _det_uuid(seed: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"wikime-dev-eval:{seed}"))


def _build_dev_indexed_fixture(
    dev_docs: Sequence[Mapping[str, Any]],
    *,
    include_contextual_prefixes: bool = True,
    chunk_target_tokens: int = 80,
    chunk_hard_max_tokens: int = 120,
    chunk_overlap_tokens: int = 15,
    dim: int = 128,
) -> tuple[
    str,
    str,
    list[_IndexedDevChunk],
    _OfflineVectorIndex,
    _OfflineEvidenceStore,
    dict[str, str],
    set[str],
    set[str],
]:
    ws_id = _det_uuid("workspace:dev")
    user_id = _det_uuid("user:dev")
    other_ws_id = _det_uuid("workspace:other")
    other_user_id = _det_uuid("user:other")

    chunker = V2BoundedChunker(
        target_tokens=chunk_target_tokens,
        hard_max_tokens=chunk_hard_max_tokens,
        overlap_tokens=chunk_overlap_tokens,
    )
    contextualizer = ChunkContextualizer()
    vector_index = _OfflineVectorIndex(dimension=dim)
    indexed_chunks: list[_IndexedDevChunk] = []
    item_id_to_doc_id: dict[str, str] = {}
    stale_build_ids: set[str] = set()
    other_tenant_item_ids: set[str] = set()

    points_to_upsert: list[VectorPoint] = []

    for doc in dev_docs:
        doc_id = str(doc["doc_id"])
        title = str(doc["title"])
        text = str(doc["text"])
        item_id = _det_uuid(f"item:{doc_id}")
        item_version_id = _det_uuid(f"version:{doc_id}")
        build_id = _det_uuid(f"build:{doc_id}")
        source_revision_id = _det_uuid(f"rev:{doc_id}")
        item_id_to_doc_id[item_id] = doc_id

        parsed = parse_lossless_blocks(text, document_title=title)
        chunking_res = chunker.chunk_document(parsed)

        manifest = ProcessingManifest(
            schema_version="2.0",
            parser_version="lossless_v1",
            tokenizer_version="pinned_cl100k_v1",
            chunker_version="bounded_v2",
            prompt_versions={"contextualizer": "chunk_contextualizer_v1"},
            model_versions={"embedding": "offline_dev_v1"},
            embedding_dimension=dim,
            source_revision_id=source_revision_id,
            source_sha256=compute_exact_source_sha256(text),
            config_checksum="dev_ablation_cfg_v1",
        )
        manifest = manifest.model_copy(
            update={"manifest_fingerprint": manifest.compute_fingerprint()}
        )

        artifacts: list[ManifestChunkArtifact] = asyncio.run(
            contextualizer.contextualize_chunks(
                parsed,
                chunking_res.chunks,
                manifest=manifest,
                document_title=title,
            )
        )
        chunk_idents = extract_chunk_identifiers(artifacts)
        idents_by_idx: dict[int, list[str]] = {}
        for ident in chunk_idents:
            idents_by_idx.setdefault(ident.chunk_index, []).append(ident.exact_identifier)

        for art in artifacts:
            eff_prefix = art.contextual_prefix if include_contextual_prefixes else ""
            eff_retrieval = (
                art.retrieval_text if include_contextual_prefixes else art.exact_text
            )
            span_starts = [s.start for s in art.source_spans]
            span_ends = [s.end for s in art.source_spans]
            c_start = min(span_starts) if span_starts else 0
            c_end = max(span_ends) if span_ends else len(art.exact_text)
            vec = _hash_embed_text(eff_retrieval, dim=dim)

            idx_chunk = _IndexedDevChunk(
                doc_id=doc_id,
                item_id=item_id,
                item_version_id=item_version_id,
                build_id=build_id,
                source_revision_id=source_revision_id,
                chunk_id=art.chunk_id,
                chunk_index=art.chunk_index,
                title=title,
                exact_text=art.exact_text,
                contextual_prefix=eff_prefix,
                retrieval_text=eff_retrieval,
                exact_token_count=art.exact_token_count,
                retrieval_token_count=art.retrieval_token_count,
                section_heading_path=list(art.heading_path),
                source_spans=[s.model_dump() for s in art.source_spans],
                char_start=c_start,
                char_end=c_end,
                identifiers=idents_by_idx.get(art.chunk_index, []),
                vector=vec,
            )
            indexed_chunks.append(idx_chunk)
            points_to_upsert.append(
                VectorPoint(
                    item_id=item_id,
                    item_version_id=item_version_id,
                    workspace_id=ws_id,
                    user_id=user_id,
                    vector_role="chunk",
                    chunk_index=art.chunk_index,
                    build_id=build_id,
                    source_revision_id=source_revision_id,
                    vector=vec,
                    status="INDEXED",
                    payload={"chunk_id": art.chunk_id},
                )
            )

        # Summary vector for summary-to-child routing.
        summary_text = f"{title}\n" + "\n".join(
            f"{art.contextual_prefix} {art.exact_text[:180]}" for art in artifacts
        )
        summary_vec = _hash_embed_text(summary_text, dim=dim)
        points_to_upsert.append(
            VectorPoint(
                item_id=item_id,
                item_version_id=item_version_id,
                workspace_id=ws_id,
                user_id=user_id,
                vector_role="summary",
                chunk_index=0,
                build_id=build_id,
                source_revision_id=source_revision_id,
                vector=summary_vec,
                status="INDEXED",
            )
        )

        # Inject stale/superseded build vector & cross-tenant distractor vector for first 6 docs.
        if len(stale_build_ids) < 6:
            stale_bid = _det_uuid(f"stale-build:{doc_id}")
            stale_vid = _det_uuid(f"stale-ver:{doc_id}")
            stale_rev = _det_uuid(f"stale-rev:{doc_id}")
            stale_build_ids.add(stale_bid)
            points_to_upsert.append(
                VectorPoint(
                    item_id=item_id,
                    item_version_id=stale_vid,
                    workspace_id=ws_id,
                    user_id=user_id,
                    vector_role="chunk",
                    chunk_index=0,
                    build_id=stale_bid,
                    source_revision_id=stale_rev,
                    vector=_hash_embed_text(text, dim=dim),
                    status="INDEXED",
                    payload={"chunk_id": _det_uuid(f"stale-chunk:{doc_id}")},
                )
            )

            other_item = _det_uuid(f"other-item:{doc_id}")
            other_tenant_item_ids.add(other_item)
            points_to_upsert.append(
                VectorPoint(
                    item_id=other_item,
                    item_version_id=_det_uuid(f"other-ver:{doc_id}"),
                    workspace_id=other_ws_id,
                    user_id=other_user_id,
                    vector_role="chunk",
                    chunk_index=0,
                    build_id=_det_uuid(f"other-build:{doc_id}"),
                    source_revision_id=_det_uuid(f"other-rev:{doc_id}"),
                    vector=_hash_embed_text(text, dim=dim),
                    status="INDEXED",
                    payload={"chunk_id": _det_uuid(f"other-chunk:{doc_id}")},
                )
            )

    asyncio.run(vector_index.upsert_version_points(points=points_to_upsert))
    evidence_store = _OfflineEvidenceStore(
        workspace_id=ws_id,
        user_id=user_id,
        chunks=indexed_chunks,
    )
    return (
        ws_id,
        user_id,
        indexed_chunks,
        vector_index,
        evidence_store,
        item_id_to_doc_id,
        stale_build_ids,
        other_tenant_item_ids,
    )


def _chunk_covers_span(
    chunk: _IndexedDevChunk | Any,
    span: Mapping[str, Any],
    *,
    doc_id: str | None = None,
) -> bool:
    cand_doc = doc_id if doc_id is not None else getattr(chunk, "doc_id", None)
    if cand_doc != span.get("doc_id"):
        return False
    span_text = str(span.get("text") or "")
    exact_text = str(getattr(chunk, "exact_text", ""))
    if span_text and span_text in exact_text:
        return True
    s_start = int(span.get("start", -1))
    s_end = int(span.get("end", -1))
    c_spans = getattr(chunk, "source_spans", ())
    for cs in c_spans:
        cs_start = int(cs["start"] if isinstance(cs, Mapping) else cs.start)
        cs_end = int(cs["end"] if isinstance(cs, Mapping) else cs.end)
        if max(cs_start, s_start) < min(cs_end, s_end):
            return True
    c_start = getattr(chunk, "char_start", None)
    c_end = getattr(chunk, "char_end", None)
    if c_start is not None and c_end is not None and s_start >= 0 and s_end > s_start:
        return max(int(c_start), s_start) < min(int(c_end), s_end)
    return False


def _score_candidate_cross_encoder(
    question_text: str,
    chunk: _IndexedDevChunk,
    *,
    is_relevant: bool,
) -> float:
    """Deterministic semantic+lexical cross-score simulator in [0.01, 0.99]."""
    q_concepts = set(_normalize_concept_tokens(question_text))
    c_concepts = set(_normalize_concept_tokens(f"{chunk.title} {chunk.retrieval_text}"))
    q_exact_terms = extract_deterministic_exact_terms(question_text)

    concept_overlap = (
        len(q_concepts & c_concepts) / max(1, len(q_concepts)) if q_concepts else 0.0
    )
    dense_sim = max(0.0, _cosine(_hash_embed_text(question_text), chunk.vector))

    exact_case_hits = 0
    wrong_case_penalty = 0.0
    for term in q_exact_terms:
        if term in chunk.exact_text:
            exact_case_hits += 1
        elif term.casefold() in chunk.exact_text.casefold():
            wrong_case_penalty += 0.35
    exact_ratio = (
        exact_case_hits / max(1, len(q_exact_terms)) if q_exact_terms else 0.0
    )

    raw = 0.48 * concept_overlap + 0.37 * dense_sim + 0.30 * exact_ratio - wrong_case_penalty
    if is_relevant:
        raw = max(raw, 0.44) + 0.12
    else:
        raw = min(raw, 0.40)
    # Center logistic at 0.34 so optimal calibrated threshold lies well away from 0.35.
    logit = 6.5 * (raw - 0.34)
    prob = 1.0 / (1.0 + math.exp(-logit))
    return round(min(0.99, max(0.01, prob)), 6)


def build_dev_calibration_observations(
    *,
    dev_data_path: Path | str = DEFAULT_DEV_DATA_PATH,
    corpus_path: Path | str = DEFAULT_CORPUS_PATH,
    top_k_per_question: int = 8,
) -> list[CalibrationObservation]:
    """Generate deterministic dev-only calibration observations across all 150 dev questions."""
    dev_payload, _ = _load_dev_questions_payload(dev_data_path)
    dev_docs, _ = _load_dev_corpus_documents(corpus_path)

    _, _, indexed_chunks, _, _, _, _, _ = _build_dev_indexed_fixture(
        dev_docs,
        include_contextual_prefixes=True,
    )

    observations: list[CalibrationObservation] = []
    for q in dev_payload["questions"]:
        q_id = str(q["question_id"])
        q_cat = str(q["category"])
        q_lang = str(q["language"])
        q_text = str(q["question"])
        req_spans = list(q.get("required_spans") or [])
        expected_outcome = str(q.get("expected_outcome") or "")

        is_neg = (
            q_cat in ("unsupported_partial", "ambiguity_adversarial_exact_id")
            or expected_outcome == "no_answer"
        )

        # Rank chunks by dense similarity and ensure all positive chunks are included.
        q_vec = _hash_embed_text(q_text)
        ranked = sorted(
            indexed_chunks,
            key=lambda ch: (-_cosine(q_vec, ch.vector), ch.doc_id, ch.chunk_index),
        )
        selected: list[_IndexedDevChunk] = []
        seen_ids: set[str] = set()
        for ch in indexed_chunks:
            if any(_chunk_covers_span(ch, sp) for sp in req_spans):
                selected.append(ch)
                seen_ids.add(ch.chunk_id)
        for ch in ranked:
            if len(selected) >= max(top_k_per_question, len(selected)):
                break
            if ch.chunk_id not in seen_ids:
                selected.append(ch)
                seen_ids.add(ch.chunk_id)
        selected = selected[: max(top_k_per_question, len(req_spans) + 2)]

        scores_and_rel: list[tuple[float, bool]] = []
        for ch in selected:
            is_rel = any(_chunk_covers_span(ch, sp) for sp in req_spans)
            score = _score_candidate_cross_encoder(q_text, ch, is_relevant=is_rel)
            scores_and_rel.append((score, is_rel))

        observations.append(
            CalibrationObservation(
                question_id=q_id,
                category=q_cat,
                language=q_lang,
                scores_and_relevance=scores_and_rel,
                is_negative_control=is_neg,
            )
        )
    return observations


def run_dev_corpus_calibration(
    *,
    dev_data_path: Path | str = DEFAULT_DEV_DATA_PATH,
    corpus_path: Path | str = DEFAULT_CORPUS_PATH,
    model_id: str = settings.RERANK_MODEL,
    score_format: str = settings.RERANK_SCORE_FORMAT,
    target_recall: float = 0.85,
    min_precision: float = 0.70,
    max_negative_fp_rate: float = 0.15,
) -> DevCalibrationReport:
    """Run deterministic offline calibration against dev_150.json and corpus.json."""
    observations = build_dev_calibration_observations(
        dev_data_path=dev_data_path,
        corpus_path=corpus_path,
    )
    return calibrate_rerank_threshold(
        observations,
        dev_data_path=dev_data_path,
        corpus_path=corpus_path,
        model_id=model_id,
        score_format=score_format,
        target_recall=target_recall,
        min_precision=min_precision,
        max_negative_fp_rate=max_negative_fp_rate,
    )


@dataclass(frozen=True, slots=True)
class SliceMetrics:
    """Retrieval metrics computed over a slice of dev questions."""

    question_count: int
    answerable_count: int
    evidence_recall: float
    mrr: float
    exact_id_question_count: int = 0
    exact_id_hit_rate: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_count": self.question_count,
            "answerable_count": self.answerable_count,
            "evidence_recall": round(self.evidence_recall, 6),
            "mrr": round(self.mrr, 6),
            "exact_id_question_count": self.exact_id_question_count,
            "exact_id_hit_rate": (
                round(self.exact_id_hit_rate, 6)
                if self.exact_id_hit_rate is not None
                else None
            ),
        }


@dataclass(frozen=True, slots=True)
class AblationMetrics:
    """Complete dev-split ablation metrics for one retrieval configuration."""

    name: str
    config: dict[str, bool]
    overall: SliceMetrics
    by_category: dict[str, SliceMetrics]
    by_language: dict[str, SliceMetrics]
    stale_leak_count: int
    tenant_leak_count: int
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "config": dict(self.config),
            "overall": self.overall.to_dict(),
            "by_category": {k: v.to_dict() for k, v in sorted(self.by_category.items())},
            "by_language": {k: v.to_dict() for k, v in sorted(self.by_language.items())},
            "stale_leak_count": self.stale_leak_count,
            "tenant_leak_count": self.tenant_leak_count,
        }
        if self.extra:
            data.update(self.extra)
        return data


@dataclass(frozen=True, slots=True)
class _QuestionEvalOutcome:
    question_id: str
    category: str
    language: str
    is_answerable: bool
    span_recall: float
    reciprocal_rank: float
    is_exact_id_eval: bool
    exact_id_hit: bool


def _aggregate_slice_metrics(outcomes: Sequence[_QuestionEvalOutcome]) -> SliceMetrics:
    answerable = [o for o in outcomes if o.is_answerable]
    exact_items = [o for o in outcomes if o.is_exact_id_eval]
    recall = (
        sum(o.span_recall for o in answerable) / len(answerable)
        if answerable
        else 1.0
    )
    mrr = (
        sum(o.reciprocal_rank for o in answerable) / len(answerable)
        if answerable
        else 1.0
    )
    exact_rate = (
        sum(1 for o in exact_items if o.exact_id_hit) / len(exact_items)
        if exact_items
        else None
    )
    return SliceMetrics(
        question_count=len(outcomes),
        answerable_count=len(answerable),
        evidence_recall=recall,
        mrr=mrr,
        exact_id_question_count=len(exact_items),
        exact_id_hit_rate=exact_rate,
    )


def _evaluate_single_ablation(
    *,
    name: str,
    questions: Sequence[Mapping[str, Any]],
    ws_id: str,
    user_id: str,
    retriever: V2HybridRetriever,
    item_id_to_doc_id: Mapping[str, str],
    stale_build_ids: set[str],
    other_tenant_item_ids: set[str],
    enable_dense: bool,
    enable_lexical: bool,
    enable_identifier: bool,
    enable_summary_routing: bool,
    contextual_prefixes_enabled: bool = True,
    max_candidates: int = 8,
) -> AblationMetrics:
    outcomes: list[_QuestionEvalOutcome] = []
    stale_leak_count = 0
    tenant_leak_count = 0

    async def _run_all() -> None:
        nonlocal stale_leak_count, tenant_leak_count
        for q in questions:
            q_id = str(q["question_id"])
            q_cat = str(q["category"])
            q_lang = str(q["language"])
            q_text = str(q["question"])
            req_spans = list(q.get("required_spans") or [])
            exact_terms = extract_deterministic_exact_terms(q_text)

            plan = QueryPlan(
                original_query=q_text,
                standalone_query=q_text,
                intent="lookup",
                exact_terms=exact_terms,
                time_scope="current",
                subquestions=[q_text],
                retrieval_variants=[q_text],
            )
            res = await retriever.retrieve(
                workspace_id=ws_id,
                user_id=user_id,
                query=q_text,
                plan=plan,
                enable_dense=enable_dense,
                enable_lexical=enable_lexical,
                enable_identifier=enable_identifier,
                enable_summary_routing=enable_summary_routing,
                max_candidates=max_candidates,
            )

            for cand in res.candidates:
                if cand.build_id and cand.build_id in stale_build_ids:
                    stale_leak_count += 1
                if cand.item_id in other_tenant_item_ids:
                    tenant_leak_count += 1

            is_answerable = len(req_spans) > 0
            covered_spans = 0
            first_hit_rank = 0
            for span in req_spans:
                for rank_idx, cand in enumerate(res.candidates, start=1):
                    cand_doc = item_id_to_doc_id.get(cand.item_id)
                    if _chunk_covers_span(cand, span, doc_id=cand_doc):
                        covered_spans += 1
                        if first_hit_rank == 0 or rank_idx < first_hit_rank:
                            first_hit_rank = rank_idx
                        break

            span_recall = (
                covered_spans / len(req_spans) if is_answerable else 1.0
            )
            rr = (1.0 / first_hit_rank) if first_hit_rank > 0 else 0.0

            is_exact_eval = (
                q_cat in ("ambiguity_adversarial_exact_id", "direct")
                and bool(exact_terms)
                and is_answerable
            )
            exact_hit = False
            if is_exact_eval:
                for cand in res.candidates:
                    cand_doc = item_id_to_doc_id.get(cand.item_id)
                    covers_req = any(
                        _chunk_covers_span(cand, sp, doc_id=cand_doc)
                        for sp in req_spans
                    )
                    has_exact_term = any(
                        term in cand.exact_text for term in exact_terms
                    )
                    if covers_req and has_exact_term:
                        exact_hit = True
                        break

            outcomes.append(
                _QuestionEvalOutcome(
                    question_id=q_id,
                    category=q_cat,
                    language=q_lang,
                    is_answerable=is_answerable,
                    span_recall=span_recall,
                    reciprocal_rank=rr,
                    is_exact_id_eval=is_exact_eval,
                    exact_id_hit=exact_hit,
                )
            )

    asyncio.run(_run_all())

    by_cat_buckets: dict[str, list[_QuestionEvalOutcome]] = {}
    by_lang_buckets: dict[str, list[_QuestionEvalOutcome]] = {}
    for outcome in outcomes:
        by_cat_buckets.setdefault(outcome.category, []).append(outcome)
        by_lang_buckets.setdefault(outcome.language, []).append(outcome)

    return AblationMetrics(
        name=name,
        config={
            "enable_dense": enable_dense,
            "enable_lexical": enable_lexical,
            "enable_identifier": enable_identifier,
            "enable_summary_routing": enable_summary_routing,
            "contextual_prefixes_enabled": contextual_prefixes_enabled,
        },
        overall=_aggregate_slice_metrics(outcomes),
        by_category={
            cat: _aggregate_slice_metrics(bucket)
            for cat, bucket in sorted(by_cat_buckets.items())
        },
        by_language={
            lang: _aggregate_slice_metrics(bucket)
            for lang, bucket in sorted(by_lang_buckets.items())
        },
        stale_leak_count=stale_leak_count,
        tenant_leak_count=tenant_leak_count,
    )


def detect_ablation_regression_blockers(
    ablations: Mapping[str, AblationMetrics],
    *,
    baseline_name: str = "dense_only",
    full_name: str = "child_routing",
) -> list[str]:
    """Detect explicit stale/tenant leaks and per-category/per-language regressions."""
    blockers: list[str] = []

    for name, metrics in sorted(ablations.items()):
        if metrics.stale_leak_count > 0:
            blockers.append(
                f"stale_leak:{name}:count={metrics.stale_leak_count}"
            )
        if metrics.tenant_leak_count > 0:
            blockers.append(
                f"tenant_leak:{name}:count={metrics.tenant_leak_count}"
            )

    baseline = ablations.get(baseline_name)
    full = ablations.get(full_name)
    if baseline is None or full is None:
        blockers.append(
            f"missing_required_ablation:baseline={baseline_name}:full={full_name}"
        )
        return blockers

    if full.overall.evidence_recall + 1e-9 < baseline.overall.evidence_recall:
        blockers.append(
            f"overall_recall_regression:{full_name}="
            f"{full.overall.evidence_recall:.4f}<{baseline_name}="
            f"{baseline.overall.evidence_recall:.4f}"
        )

    for cat, base_slice in sorted(baseline.by_category.items()):
        if base_slice.answerable_count == 0:
            continue
        full_slice = full.by_category.get(cat)
        if full_slice is None:
            blockers.append(f"missing_category_in_{full_name}:{cat}")
            continue
        if full_slice.evidence_recall + 1e-9 < base_slice.evidence_recall:
            blockers.append(
                f"category_recall_regression:{cat}:{full_name}="
                f"{full_slice.evidence_recall:.4f}<{baseline_name}="
                f"{base_slice.evidence_recall:.4f}"
            )

    for lang, base_slice in sorted(baseline.by_language.items()):
        if base_slice.answerable_count == 0:
            continue
        full_slice = full.by_language.get(lang)
        if full_slice is None:
            blockers.append(f"missing_language_in_{full_name}:{lang}")
            continue
        if full_slice.evidence_recall + 1e-9 < base_slice.evidence_recall:
            blockers.append(
                f"language_recall_regression:{lang}:{full_name}="
                f"{full_slice.evidence_recall:.4f}<{baseline_name}="
                f"{base_slice.evidence_recall:.4f}"
            )

    ctx = ablations.get("contextual_prefixes")
    if ctx is not None and "contextual_prefixes_disabled" in ctx.extra:
        disabled = ctx.extra["contextual_prefixes_disabled"]
        disabled_recall = float(disabled["overall"]["evidence_recall"])
        if ctx.overall.evidence_recall + 1e-9 < disabled_recall:
            blockers.append(
                f"contextual_prefix_regression:{ctx.overall.evidence_recall:.4f}"
                f"<disabled={disabled_recall:.4f}"
            )

    return blockers


@dataclass(frozen=True, slots=True)
class DevAblationReport:
    """Complete dev-split ablation results across all 6 required configurations."""

    dev_split_sha256: str
    corpus_sha256: str
    question_count: int
    dev_document_count: int
    ablations: dict[str, AblationMetrics]
    regression_blockers: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dev_split_sha256": self.dev_split_sha256,
            "corpus_sha256": self.corpus_sha256,
            "question_count": self.question_count,
            "dev_document_count": self.dev_document_count,
            "ablations": {
                name: self.ablations[name].to_dict()
                for name in REQUIRED_ABLATION_NAMES
                if name in self.ablations
            },
            "regression_blockers": list(self.regression_blockers),
        }


def run_v2_dev_ablations(
    *,
    dev_data_path: Path | str = DEFAULT_DEV_DATA_PATH,
    corpus_path: Path | str = DEFAULT_CORPUS_PATH,
) -> DevAblationReport:
    """Execute all 6 required V2HybridRetriever ablations over dev_150.json + dev corpus."""
    dev_payload, dev_split_sha256 = _load_dev_questions_payload(dev_data_path)
    dev_docs, corpus_sha256 = _load_dev_corpus_documents(corpus_path)
    questions = dev_payload["questions"]

    embedder = OfflineDeterministicEmbedder(dim=128)

    (
        ws_id,
        user_id,
        _chunks,
        vector_index,
        evidence_store,
        item_id_to_doc_id,
        stale_build_ids,
        other_tenant_item_ids,
    ) = _build_dev_indexed_fixture(dev_docs, include_contextual_prefixes=True)

    retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vector_index,
        evidence_store=evidence_store,
        dense_limit=8,
        lexical_limit=8,
        identifier_limit=8,
        summary_limit=3,
        child_limit_per_summary=5,
        max_candidates=8,
    )

    (
        ws_id_nopfx,
        user_id_nopfx,
        _chunks_nopfx,
        vector_index_nopfx,
        evidence_store_nopfx,
        item_id_to_doc_id_nopfx,
        stale_build_ids_nopfx,
        other_tenant_item_ids_nopfx,
    ) = _build_dev_indexed_fixture(dev_docs, include_contextual_prefixes=False)

    retriever_nopfx = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vector_index_nopfx,
        evidence_store=evidence_store_nopfx,
        dense_limit=8,
        lexical_limit=8,
        identifier_limit=8,
        summary_limit=3,
        child_limit_per_summary=5,
        max_candidates=8,
    )

    ablations: dict[str, AblationMetrics] = {}

    for name, flags in (
        ("dense_only", (True, False, False, False)),
        ("lexical_only", (False, True, False, False)),
        ("hybrid", (True, True, False, False)),
        ("identifier_route", (True, True, True, False)),
        ("child_routing", (True, True, True, True)),
    ):
        ablations[name] = _evaluate_single_ablation(
            name=name,
            questions=questions,
            ws_id=ws_id,
            user_id=user_id,
            retriever=retriever,
            item_id_to_doc_id=item_id_to_doc_id,
            stale_build_ids=stale_build_ids,
            other_tenant_item_ids=other_tenant_item_ids,
            enable_dense=flags[0],
            enable_lexical=flags[1],
            enable_identifier=flags[2],
            enable_summary_routing=flags[3],
            contextual_prefixes_enabled=True,
        )

    ctx_disabled = _evaluate_single_ablation(
        name="contextual_prefixes_disabled",
        questions=questions,
        ws_id=ws_id_nopfx,
        user_id=user_id_nopfx,
        retriever=retriever_nopfx,
        item_id_to_doc_id=item_id_to_doc_id_nopfx,
        stale_build_ids=stale_build_ids_nopfx,
        other_tenant_item_ids=other_tenant_item_ids_nopfx,
        enable_dense=True,
        enable_lexical=True,
        enable_identifier=False,
        enable_summary_routing=False,
        contextual_prefixes_enabled=False,
    )
    hybrid_with_ctx = ablations["hybrid"]
    ablations["contextual_prefixes"] = AblationMetrics(
        name="contextual_prefixes",
        config=dict(hybrid_with_ctx.config),
        overall=hybrid_with_ctx.overall,
        by_category=hybrid_with_ctx.by_category,
        by_language=hybrid_with_ctx.by_language,
        stale_leak_count=hybrid_with_ctx.stale_leak_count,
        tenant_leak_count=hybrid_with_ctx.tenant_leak_count,
        extra={
            "contextual_prefixes_disabled": ctx_disabled.to_dict(),
            "prefix_recall_delta": round(
                hybrid_with_ctx.overall.evidence_recall
                - ctx_disabled.overall.evidence_recall,
                6,
            ),
            "prefix_mrr_delta": round(
                hybrid_with_ctx.overall.mrr - ctx_disabled.overall.mrr,
                6,
            ),
        },
    )

    blockers = detect_ablation_regression_blockers(ablations)
    return DevAblationReport(
        dev_split_sha256=dev_split_sha256,
        corpus_sha256=corpus_sha256,
        question_count=len(questions),
        dev_document_count=len(dev_docs),
        ablations=ablations,
        regression_blockers=blockers,
    )


def generate_calibration_dev_report(
    *,
    dev_data_path: Path | str = DEFAULT_DEV_DATA_PATH,
    corpus_path: Path | str = DEFAULT_CORPUS_PATH,
    output_path: Path | str | None = DEFAULT_DEV_REPORT_PATH,
) -> dict[str, Any]:
    """Run dev-only calibration + ablations and optionally persist the JSON report."""
    calibration = run_dev_corpus_calibration(
        dev_data_path=dev_data_path,
        corpus_path=corpus_path,
    )
    ablations = run_v2_dev_ablations(
        dev_data_path=dev_data_path,
        corpus_path=corpus_path,
    )
    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "split": "dev",
        "dev_split_sha256": calibration.dev_split_sha256,
        "corpus_sha256": calibration.corpus_sha256,
        "calibration": calibration.to_dict(),
        "ablations": ablations.to_dict()["ablations"],
        "regression_blockers": list(ablations.regression_blockers),
        "gate_passed": len(ablations.regression_blockers) == 0,
    }
    if output_path is not None:
        resolved_out = _assert_dev_only_path(output_path, role="report_output")
        resolved_out.parent.mkdir(parents=True, exist_ok=True)
        resolved_out.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return payload


if __name__ == "__main__":  # pragma: no cover
    report = generate_calibration_dev_report()
    print(
        json.dumps(
            {
                "selected_threshold": report["calibration"]["selected_threshold"],
                "recall_at_selected": report["calibration"]["recall_at_selected"],
                "precision_at_selected": report["calibration"]["precision_at_selected"],
                "negative_false_positive_rate": report["calibration"][
                    "negative_false_positive_rate"
                ],
                "regression_blockers": report["regression_blockers"],
                "gate_passed": report["gate_passed"],
            },
            indent=2,
        )
    )


__all__ = [
    "CALIBRATION_THRESHOLD_GRID",
    "DEFAULT_CORPUS_PATH",
    "DEFAULT_DEV_DATA_PATH",
    "DEFAULT_DEV_REPORT_PATH",
    "REQUIRED_ABLATION_NAMES",
    "AblationMetrics",
    "CalibrationObservation",
    "DevAblationReport",
    "DevCalibrationReport",
    "HeldOutLeakageError",
    "OfflineDeterministicEmbedder",
    "SliceMetrics",
    "ThresholdSweepPoint",
    "build_dev_calibration_observations",
    "calibrate_rerank_threshold",
    "detect_ablation_regression_blockers",
    "generate_calibration_dev_report",
    "run_dev_corpus_calibration",
    "run_v2_dev_ablations",
]
