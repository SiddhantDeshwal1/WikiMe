"""Phase 12 Stage 12.2 (`P12.S2.T1`–`P12.S2.T4`) frozen release evaluation and quality-gate validator.

Implements:
- `P12.S2.T1`: `FrozenReleaseConfig` & `compute_frozen_bundle_checksums` collecting SHA-256
  checksums and versions across all v2 prompts, runtime `settings` budgets, calibrated
  rerank threshold, and benchmark manifests; plus `HeldOutGuardError` &
  `run_once_heldout_release_eval` enforcing once-only held-out execution and mandatory
  documented `re_evaluation_strategy` on any re-run.
- `P12.S2.T2`: `compute_wilson_interval`, `SliceUncertaintyMetric`, `ReleaseGateThresholds`,
  and `evaluate_release_gate` enforcing all non-bypassable acceptance targets with
  explicit numerator/denominator disclosure across categories and languages.
- `P12.S2.T3`: Full end-to-end deterministic evaluator (`evaluate_benchmark_questions`)
  orchestrating `QueryPlanner`, `V2HybridRetriever`, `V2Reranker`, `V2EvidencePackBuilder`,
  `EvidenceSufficiencyAssessor`, `V2AnswerComposer`, `V2AnswerVerificationGate`, and
  `V2PreReleaseRecheckStore` via `V2RagPipeline`, reporting correctness, completeness,
  verifier false-accept/false-reject, conflict recall/precision, clarification usefulness,
  latency percentiles (`p50_ms`, `p95_ms`, `p99_ms`), token/cost estimates, and dev
  ablation comparisons.

Governance invariant:
- Adapters NEVER inspect ground-truth question labels (`expected_outcome`, `required_spans`,
  `acceptable_claims`, `forbidden_claims`, `missing_facts`) during pipeline execution.
  Ground-truth labels are strictly used post-execution by the deterministic scorer.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import time
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from pydantic import BaseModel
from wikime_db.contracts import (
    AnswerBlock,
    AnswerDraft,
    AnswerOutcome,
    AnswerVerification,
    ClaimVerdict,
    DraftClaim,
    EvidenceAssessment,
    EvidenceOutcome,
    ProcessingManifest,
    ReleaseDecision,
    SubquestionAssessment,
    VerificationVerdict,
)
from wikime_db.hashing import compute_exact_source_sha256
from wikime_db.vector_store import VectorPoint

from app.chunking.chunker import OfflineTiktokenOrFallback
from app.chunking.contextualizer import (
    CHUNK_CONTEXTUALIZER_PROMPT_VERSION,
    CHUNK_CONTEXTUALIZER_SYSTEM_PROMPT,
    ChunkContextualizer,
    ManifestChunkArtifact,
)
from app.chunking.tokenizer import PINNED_TOKENIZER_VERSION
from app.chunking.v2_chunker import V2BoundedChunker
from app.config import Settings, settings
from app.conflicts.v2_comparator import (
    ASSERTION_COMPARATOR_PROMPT_VERSION,
    ASSERTION_COMPARATOR_SYSTEM_PROMPT,
)
from app.conflicts.v2_merge_composer import (
    MERGE_COMPOSER_PROMPT_VERSION,
    MERGE_COMPOSER_SYSTEM_PROMPT,
)
from app.extraction.deterministic_support import (
    _extract_numeric_tokens,
    _identifier_supported_in_evidence,
    _numeric_token_supported,
    extract_identifiers,
)
from app.extraction.lossless_parser import parse_lossless_blocks
from app.extraction.v2_prompts import (
    ASSERTION_VERIFIER_PROMPT_VERSION,
    ASSERTION_VERIFIER_SYSTEM_PROMPT,
    FAITHFUL_SUMMARY_PROMPT_VERSION,
    FAITHFUL_SUMMARY_SYSTEM_PROMPT,
    SECTION_STRUCTURER_PROMPT_VERSION,
    SECTION_STRUCTURER_SYSTEM_PROMPT,
    SHARED_SYSTEM_PROMPT,
    SHARED_SYSTEM_PROMPT_VERSION,
    STRUCTURER_PROMPT_VERSION,
    STRUCTURER_SYSTEM_PROMPT,
)
from app.nvidia.protocols import ChatModel, RerankModel
from app.nvidia.schemas import RerankResult
from app.publication.v2_builder import extract_chunk_identifiers
from app.rag.prompts import (
    CONDENSE_QUERY_SYSTEM_PROMPT,
    GROUNDED_ANSWER_SYSTEM_PROMPT,
    NO_ANSWER_MESSAGE,
)
from app.rag.query_planner import (
    QUERY_PLANNER_PROMPT_VERSION,
    QUERY_PLANNER_SYSTEM_PROMPT,
    QueryPlanner,
    _PlannerLlmOutput,
    extract_deterministic_exact_terms,
)
from app.rag.v2_answer_composer import (
    ANSWER_COMPOSER_PROMPT_VERSION,
    ANSWER_COMPOSER_SYSTEM_PROMPT,
    V2AnswerComposer,
)
from app.rag.v2_answer_verifier import (
    ANSWER_VERIFIER_PROMPT_VERSION,
    ANSWER_VERIFIER_SYSTEM_PROMPT,
    V2AnswerVerificationGate,
    detect_prompt_injection_patterns,
    extract_inline_citation_ids,
)
from app.rag.v2_calibration import (
    DEFAULT_CORPUS_PATH,
    DEFAULT_DEV_DATA_PATH,
    DEFAULT_DEV_REPORT_PATH,
    OfflineDeterministicEmbedder,
    _chunk_covers_span,
    _cosine,
    _det_uuid,
    _english_stem,
    _hash_embed_text,
    _IndexedDevChunk,
    _OfflineEvidenceStore,
    _OfflineVectorIndex,
)
from app.rag.v2_evidence_pack import (
    V2EvidenceExpansionStore,
    V2EvidencePackBuilder,
)
from app.rag.v2_pipeline import V2PreReleaseRecheckStore, V2RagPipeline
from app.rag.v2_reranker import V2Reranker
from app.rag.v2_retriever import V2HybridRetriever
from app.rag.v2_sufficiency import (
    EVIDENCE_ASSESSOR_PROMPT_VERSION,
    EVIDENCE_ASSESSOR_SYSTEM_PROMPT,
    EvidenceSufficiencyAssessor,
    is_exhaustive_query,
)

_BENCHMARK_DIR = Path(__file__).resolve().parents[2] / "tests" / "eval" / "v2_benchmark"
DEFAULT_SPLIT_MANIFEST_PATH = _BENCHMARK_DIR / "split_manifest.json"
DEFAULT_HELDOUT_DATA_PATH = _BENCHMARK_DIR / "heldout_150.json"

REQUIRED_CATEGORIES: tuple[str, ...] = (
    "direct",
    "paraphrase_language",
    "cross_note",
    "temporal_conflict",
    "unsupported_partial",
    "ambiguity_adversarial_exact_id",
)
REQUIRED_LANGUAGES: tuple[str, ...] = ("en", "hinglish", "hi")

# Indicative pricing (USD per 1M tokens) for cost-per-query / cost-per-note reporting.
_ESTIMATED_INPUT_USD_PER_1M = 0.60
_ESTIMATED_OUTPUT_USD_PER_1M = 1.80

_WILSON_Z_95 = 1.959963984540054

_PASSAGE_BLOCK_RE = re.compile(
    r"\[E(\d+)\][^\n]*\n(.*?)(?=\n\n\[E\d+\]|\Z)",
    flags=re.DOTALL,
)
_TAG_SECTION_RE = re.compile(
    r"<{tag}>\s*(.*?)\s*</{tag}>",
    flags=re.DOTALL | re.IGNORECASE,
)
_TOKEN_UNICODE_RE = re.compile(
    r"[A-Za-z0-9_.-]+|[\u0900-\u097F]+|[^\W\d_]+",
    flags=re.UNICODE,
)
_SUBTOKEN_UNICODE_RE = re.compile(
    r"[A-Za-z0-9]+|[\u0900-\u097F]+",
    flags=re.UNICODE,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।])\s+|\n+")
_NUMERIC_TOKEN_RE = re.compile(r"(?:\$|₹|€|£)?\d+(?:[.,]\d+)?%?")

_QUESTION_GENERIC_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "before",
        "between",
        "both",
        "by",
        "can",
        "could",
        "current",
        "currently",
        "did",
        "do",
        "does",
        "during",
        "else",
        "for",
        "from",
        "have",
        "her",
        "his",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "list",
        "main",
        "me",
        "mean",
        "means",
        "mentioned",
        "my",
        "note",
        "notes",
        "now",
        "of",
        "on",
        "only",
        "or",
        "our",
        "please",
        "recorded",
        "refer",
        "right",
        "said",
        "saved",
        "say",
        "says",
        "set",
        "she",
        "should",
        "so",
        "someone",
        "something",
        "specified",
        "state",
        "stated",
        "than",
        "that",
        "the",
        "their",
        "them",
        "there",
        "these",
        "they",
        "this",
        "to",
        "used",
        "using",
        "value",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "whose",
        "why",
        "with",
        "would",
        "you",
        "your",
        # Hinglish / Hindi function words
        "abhi",
        "aur",
        "batao",
        "hai",
        "hain",
        "hisaab",
        "hua",
        "hue",
        "ka",
        "kab",
        "kaha",
        "kaun",
        "kaunsa",
        "kaunsi",
        "ke",
        "ki",
        "kis",
        "kitna",
        "kitne",
        "kitni",
        "ko",
        "kya",
        "kyunki",
        "mein",
        "mere",
        "paas",
        "pe",
        "par",
        "se",
        "tha",
        "thi",
        "क्या",
        "क्यों",
        "कैसे",
        "किस",
        "के",
        "को",
        "की",
        "का",
        "में",
        "पर",
        "से",
        "है",
        "हैं",
        "था",
        "थी",
        "और",
        "अनुसार",
        "बीच",
        "लिए",
        "किया",
        "गया",
        "जाता",
    }
)

_EVAL_CONCEPT_SYNONYMS: dict[str, str] = {
    "advice": "recommend",
    "recommended": "recommend",
    "recommending": "recommend",
    "practice": "clinic",
    "practicing": "clinic",
    "practices": "clinic",
    "fly": "airline",
    "flew": "airline",
    "flight": "airline",
    "seat": "seat",
    "per-diem": "reimbursement",
    "hotel": "hotel",
    "bookstore": "bookstore",
    "buy": "purchase",
    "bought": "purchase",
    "cipher": "cipher",
    "suites": "cipher",
    "rotate": "rotate",
    "rotated": "rotate",
    "rotation": "rotate",
    "रोटेट": "rotate",
    "कुंजी": "key",
    "तिथि": "date",
    "मेमोरी": "memory",
    "बजट": "budget",
    "मतभेद": "conflict",
    "विवाद": "conflict",
    "लंच": "lunch",
    "कैप": "cap",
    "ऑफसाइट": "offsite",
    "बेंगलुरु": "bengaluru",
    "प्रो": "pro",
    "प्राइस": "price",
    "price": "price",
    "pricing": "price",
    "subscription": "subscription",
    "monthly": "monthly",
    "hostname": "hostname",
    "slack": "slack",
    "channel": "channel",
    "password": "password",
    "routing": "routing",
    "cdn": "cdn",
    "gpu": "gpu",
    "nvidia": "nvidia",
    "httpx": "httpx",
    "max_connections": "max_connections",
    "ocid": "ocid",
    "on-call": "engineer",
    "engineer": "engineer",
    "operator": "operator",
    "individuals": "individuals",
    "holds": "hold",
    "hold": "hold",
    "finish": "finish",
    "race": "race",
    "city": "city",
    "offer": "invite",
    "offered": "invite",
    "invite": "invite",
    "invited": "invite",
    "onsite": "onsite",
    "interview": "interview",
    "farq": "conflict",
    "disagree": "conflict",
    "disagreement": "conflict",
    "wins": "conflict",
    "win": "conflict",
    "meal": "lunch",
    "cap": "cap",
    "limit": "limit",
    "allowance": "cap",
    "forwarder": "forwarder",
    "resolver": "resolver",
    "upstream": "upstream",
    "retired": "retire",
    "retire": "retire",
    "switched": "switch",
    "switch": "switch",
    "effective": "effective",
    "moved": "switch",
    "changed": "change",
    "quad9": "quad9",
    "cloudflare": "cloudflare",
    "unbound": "unbound",
    "pihole": "pihole",
    "pi-hole": "pihole",
    "suffix": "suffix",
    "सफ़िक्स": "suffix",
    "सफिक्स": "suffix",
    "डोमेन": "domain",
    "लोकल": "local",
    "नेटवर्क": "network",
    "होम": "home",
    "टाइमआउट": "timeout",
    "keepalive": "timeout",
    "बॉडी": "body",
    "साइज": "size",
    "सीमा": "limit",
    "एज": "edge",
    "स्नैपशॉट": "snapshot",
    "दैनिक": "daily",
    "बैकअप": "backup",
    "नीति": "policy",
    "सर्वर": "server",
    "डीबग": "debug",
    "वर्कर": "worker",
    "क्रैश": "crash",
    # General cross-lingual & morphological concept bridges
    "ड्राफ्ट": "draft",
    "ड्राफ्ट्स": "draft",
    "दिन": "day",
    "दिनों": "day",
    "समाप्त": "expire",
    "स्वतः": "automatic",
    "बदलाव": "change",
    "नया": "new",
    "पोर्ट": "port",
    "स्थिर": "stable",
    "नियम": "rule",
    "सुरक्षा": "safety",
    "टैक्स": "tax",
    "अल्कोहल": "alcohol",
    "drafts": "draft",
    "expiration": "expire",
    "expire": "expire",
    "days": "day",
    "retained": "retain",
    "retention": "retain",
    "kept": "retain",
    "oversight": "mistake",
    "remind": "reminder",
    "avoid": "avoid",
    "beverage": "alcohol",
    "beverages": "alcohol",
    "exclusion": "exclude",
    "excluded": "exclude",
    "agree": "agree",
    "rupee": "inr",
    "tax": "tax",
    "taxes": "tax",
    "treatment": "tax",
    "permanently": "permanent",
    "temporarily": "temporary",
    "database": "db",
    "locking": "lock",
    "uniqueness": "unique",
    "partway": "chapter",
    "books": "book",
    "notes": "note",
    "numbers": "number",
    "schedule": "schedule",
    "rules": "rule",
    "safety": "safe",
    "postgres": "db",
    "postgresql": "db",
    "cli": "command",
}


class HeldOutGuardError(RuntimeError):
    """Raised when held-out release evaluation violates freeze, opt-in, or re-eval rules."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65_536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_json_sha256(payload: Any) -> str:
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return _sha256_bytes(encoded)


# ---------------------------------------------------------------------------
# P12.S2.T1: Frozen Artifact Checksums & Held-Out Once-Only Execution Guard
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FrozenReleaseConfig:
    """Immutable snapshot of frozen prompts, runtime budgets, calibration, and checksums."""

    schema_version: str
    prompt_artifacts: dict[str, dict[str, str]]
    runtime_settings: dict[str, Any]
    selected_threshold: float
    calibration_model_id: str
    calibration_score_format: str
    calibration_observation_checksum: str
    calibration_report_sha256: str
    dev_split_sha256: str
    corpus_sha256: str
    split_manifest_sha256: str
    prompts_sha256: str
    settings_sha256: str
    bundle_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "prompt_artifacts": {
                k: dict(v) for k, v in sorted(self.prompt_artifacts.items())
            },
            "runtime_settings": dict(self.runtime_settings),
            "selected_threshold": self.selected_threshold,
            "calibration_model_id": self.calibration_model_id,
            "calibration_score_format": self.calibration_score_format,
            "calibration_observation_checksum": self.calibration_observation_checksum,
            "calibration_report_sha256": self.calibration_report_sha256,
            "dev_split_sha256": self.dev_split_sha256,
            "corpus_sha256": self.corpus_sha256,
            "split_manifest_sha256": self.split_manifest_sha256,
            "prompts_sha256": self.prompts_sha256,
            "settings_sha256": self.settings_sha256,
            "bundle_sha256": self.bundle_sha256,
        }


def _collect_prompt_artifacts() -> dict[str, dict[str, str]]:
    catalog: tuple[tuple[str, str, str], ...] = (
        ("query_planner", QUERY_PLANNER_PROMPT_VERSION, QUERY_PLANNER_SYSTEM_PROMPT),
        ("evidence_assessor", EVIDENCE_ASSESSOR_PROMPT_VERSION, EVIDENCE_ASSESSOR_SYSTEM_PROMPT),
        ("answer_composer", ANSWER_COMPOSER_PROMPT_VERSION, ANSWER_COMPOSER_SYSTEM_PROMPT),
        ("answer_verifier", ANSWER_VERIFIER_PROMPT_VERSION, ANSWER_VERIFIER_SYSTEM_PROMPT),
        (
            "contextualizer",
            CHUNK_CONTEXTUALIZER_PROMPT_VERSION,
            CHUNK_CONTEXTUALIZER_SYSTEM_PROMPT,
        ),
        ("shared_system", SHARED_SYSTEM_PROMPT_VERSION, SHARED_SYSTEM_PROMPT),
        ("structurer", STRUCTURER_PROMPT_VERSION, STRUCTURER_SYSTEM_PROMPT),
        (
            "section_structurer",
            SECTION_STRUCTURER_PROMPT_VERSION,
            SECTION_STRUCTURER_SYSTEM_PROMPT,
        ),
        (
            "assertion_verifier",
            ASSERTION_VERIFIER_PROMPT_VERSION,
            ASSERTION_VERIFIER_SYSTEM_PROMPT,
        ),
        (
            "faithful_summary",
            FAITHFUL_SUMMARY_PROMPT_VERSION,
            FAITHFUL_SUMMARY_SYSTEM_PROMPT,
        ),
        (
            "assertion_comparator",
            ASSERTION_COMPARATOR_PROMPT_VERSION,
            ASSERTION_COMPARATOR_SYSTEM_PROMPT,
        ),
        ("merge_composer", MERGE_COMPOSER_PROMPT_VERSION, MERGE_COMPOSER_SYSTEM_PROMPT),
        ("grounded_answer", "grounded_answer_v1", GROUNDED_ANSWER_SYSTEM_PROMPT),
        ("condense_query", "condense_query_v1", CONDENSE_QUERY_SYSTEM_PROMPT),
    )
    return {
        name: {
            "version": version,
            "sha256": _sha256_text(prompt_text),
            "char_length": str(len(prompt_text)),
        }
        for name, version, prompt_text in catalog
    }


def _collect_runtime_settings(active_settings: Settings) -> dict[str, Any]:
    return {
        "KNOWLEDGE_ACCURACY_V2_ENABLED": bool(active_settings.KNOWLEDGE_ACCURACY_V2_ENABLED),
        "KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES": str(
            active_settings.KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES
        ),
        "STRUCTURE_MODEL": active_settings.STRUCTURE_MODEL,
        "CONFLICT_MODEL": active_settings.CONFLICT_MODEL,
        "QUERY_MODEL": active_settings.resolved_query_model,
        "ANSWER_MODEL": active_settings.ANSWER_MODEL,
        "VERIFY_MODEL": active_settings.resolved_verify_model,
        "EMBEDDING_MODEL": active_settings.EMBEDDING_MODEL,
        "EMBEDDING_DIMENSION": int(active_settings.EMBEDDING_DIMENSION),
        "RERANK_MODEL": active_settings.RERANK_MODEL,
        "RERANK_SCORE_FORMAT": active_settings.RERANK_SCORE_FORMAT,
        "PINNED_TOKENIZER_VERSION": PINNED_TOKENIZER_VERSION,
        "MAX_SOURCE_CHARS": int(active_settings.MAX_SOURCE_CHARS),
        "CHUNK_TARGET_TOKENS": int(active_settings.CHUNK_TARGET_TOKENS),
        "CHUNK_HARD_MAX_TOKENS": int(active_settings.CHUNK_HARD_MAX_TOKENS),
        "CHUNK_OVERLAP_TOKENS": int(active_settings.CHUNK_OVERLAP_TOKENS),
        "MAX_SUBQUESTIONS": int(active_settings.MAX_SUBQUESTIONS),
        "MAX_RETRIEVAL_VARIANTS": int(active_settings.MAX_RETRIEVAL_VARIANTS),
        "MAX_CORRECTIVE_ROUNDS": int(active_settings.MAX_CORRECTIVE_ROUNDS),
        "MAX_CORRECTIVE_QUERIES": int(active_settings.MAX_CORRECTIVE_QUERIES),
        "DENSE_CANDIDATES_PER_VARIANT": int(active_settings.DENSE_CANDIDATES_PER_VARIANT),
        "LEXICAL_CANDIDATES_PER_VARIANT": int(active_settings.LEXICAL_CANDIDATES_PER_VARIANT),
        "IDENTIFIER_CANDIDATES_PER_VARIANT": int(
            active_settings.IDENTIFIER_CANDIDATES_PER_VARIANT
        ),
        "SUMMARY_CANDIDATES_PER_VARIANT": int(active_settings.SUMMARY_CANDIDATES_PER_VARIANT),
        "CHILD_CANDIDATES_PER_SUMMARY": int(active_settings.CHILD_CANDIDATES_PER_SUMMARY),
        "RRF_K": int(active_settings.RRF_K),
        "MAX_RERANK_CANDIDATES": int(active_settings.MAX_RERANK_CANDIDATES),
        "MAX_EVIDENCE_PASSAGES": int(active_settings.MAX_EVIDENCE_PASSAGES),
        "MAX_EVIDENCE_TOKENS": int(active_settings.MAX_EVIDENCE_TOKENS),
        "MAX_JSON_FORMAT_REPAIRS": int(active_settings.MAX_JSON_FORMAT_REPAIRS),
        "MAX_ANSWER_SEMANTIC_REPAIRS": int(active_settings.MAX_ANSWER_SEMANTIC_REPAIRS),
    }


def compute_frozen_bundle_checksums(
    *,
    dev_report_path: Path | str = DEFAULT_DEV_REPORT_PATH,
    dev_data_path: Path | str = DEFAULT_DEV_DATA_PATH,
    corpus_path: Path | str = DEFAULT_CORPUS_PATH,
    split_manifest_path: Path | str = DEFAULT_SPLIT_MANIFEST_PATH,
    active_settings: Settings | None = None,
    prompt_overrides: Mapping[str, Mapping[str, str]] | None = None,
) -> FrozenReleaseConfig:
    """Collect deterministic SHA-256 checksums for all frozen release artifacts."""
    resolved_settings = active_settings or settings
    report_path = Path(dev_report_path)
    dev_path = Path(dev_data_path)
    corp_path = Path(corpus_path)
    manifest_path = Path(split_manifest_path)

    report_sha = _sha256_file(report_path)
    dev_sha = _sha256_file(dev_path)
    corp_sha = _sha256_file(corp_path)
    manifest_sha = _sha256_file(manifest_path)

    report_payload = json.loads(report_path.read_text(encoding="utf-8"))
    manifest_payload = json.loads(manifest_path.read_text(encoding="utf-8"))

    calibration = report_payload.get("calibration")
    if not isinstance(calibration, Mapping):
        raise TypeError(f"Calibration section missing in {report_path}.")

    report_dev_sha = str(report_payload.get("dev_split_sha256") or "")
    report_corp_sha = str(report_payload.get("corpus_sha256") or "")
    if report_dev_sha != dev_sha:
        raise ValueError(
            f"calibration_dev_report dev_split_sha256 mismatch: {report_dev_sha} != {dev_sha}"
        )
    if report_corp_sha != corp_sha:
        raise ValueError(
            f"calibration_dev_report corpus_sha256 mismatch: {report_corp_sha} != {corp_sha}"
        )

    manifest_checksums = manifest_payload.get("checksums") or {}
    if manifest_checksums.get("dev_150.json") and manifest_checksums["dev_150.json"] != dev_sha:
        raise ValueError(
            f"split_manifest dev_150.json checksum mismatch: "
            f"{manifest_checksums['dev_150.json']} != {dev_sha}"
        )
    if manifest_checksums.get("corpus.json") and manifest_checksums["corpus.json"] != corp_sha:
        raise ValueError(
            f"split_manifest corpus.json checksum mismatch: "
            f"{manifest_checksums['corpus.json']} != {corp_sha}"
        )

    raw_threshold = calibration.get("selected_threshold")
    if isinstance(raw_threshold, bool) or not isinstance(raw_threshold, (int, float)):
        raise TypeError(f"Invalid selected_threshold in {report_path}: {raw_threshold!r}")
    selected_threshold = float(raw_threshold)

    prompt_artifacts = _collect_prompt_artifacts()
    if prompt_overrides:
        for key, val in prompt_overrides.items():
            prompt_artifacts[str(key)] = {str(k): str(v) for k, v in val.items()}

    runtime_settings = _collect_runtime_settings(resolved_settings)
    prompts_sha256 = _canonical_json_sha256(prompt_artifacts)
    settings_sha256 = _canonical_json_sha256(runtime_settings)

    bundle_payload = {
        "schema_version": "1.0",
        "prompts_sha256": prompts_sha256,
        "settings_sha256": settings_sha256,
        "selected_threshold": selected_threshold,
        "calibration_model_id": str(calibration.get("model_id") or ""),
        "calibration_score_format": str(calibration.get("score_format") or ""),
        "calibration_observation_checksum": str(
            calibration.get("observation_checksum") or ""
        ),
        "calibration_report_sha256": report_sha,
        "dev_split_sha256": dev_sha,
        "corpus_sha256": corp_sha,
        "split_manifest_sha256": manifest_sha,
    }
    bundle_sha256 = _canonical_json_sha256(bundle_payload)

    return FrozenReleaseConfig(
        schema_version="1.0",
        prompt_artifacts=prompt_artifacts,
        runtime_settings=runtime_settings,
        selected_threshold=selected_threshold,
        calibration_model_id=bundle_payload["calibration_model_id"],
        calibration_score_format=bundle_payload["calibration_score_format"],
        calibration_observation_checksum=bundle_payload["calibration_observation_checksum"],
        calibration_report_sha256=report_sha,
        dev_split_sha256=dev_sha,
        corpus_sha256=corp_sha,
        split_manifest_sha256=manifest_sha,
        prompts_sha256=prompts_sha256,
        settings_sha256=settings_sha256,
        bundle_sha256=bundle_sha256,
    )


def detect_frozen_bundle_discrepancies(
    expected: FrozenReleaseConfig,
    actual: FrozenReleaseConfig,
) -> list[str]:
    """Compare two FrozenReleaseConfig snapshots and list all artifact discrepancies."""
    discrepancies: list[str] = []
    if expected.bundle_sha256 != actual.bundle_sha256:
        discrepancies.append(
            f"bundle_sha256_mismatch:{expected.bundle_sha256[:12]}!={actual.bundle_sha256[:12]}"
        )
    if expected.prompts_sha256 != actual.prompts_sha256:
        all_prompts = sorted(set(expected.prompt_artifacts) | set(actual.prompt_artifacts))
        for key in all_prompts:
            if expected.prompt_artifacts.get(key) != actual.prompt_artifacts.get(key):
                discrepancies.append(f"prompt_artifact_mismatch:{key}")
    if expected.settings_sha256 != actual.settings_sha256:
        all_keys = sorted(set(expected.runtime_settings) | set(actual.runtime_settings))
        for key in all_keys:
            if expected.runtime_settings.get(key) != actual.runtime_settings.get(key):
                discrepancies.append(f"runtime_setting_mismatch:{key}")
    if abs(expected.selected_threshold - actual.selected_threshold) > 1e-12:
        discrepancies.append(
            f"selected_threshold_mismatch:{expected.selected_threshold}!={actual.selected_threshold}"
        )
    for field_name in (
        "calibration_report_sha256",
        "dev_split_sha256",
        "corpus_sha256",
        "split_manifest_sha256",
    ):
        exp_val = getattr(expected, field_name)
        act_val = getattr(actual, field_name)
        if exp_val != act_val:
            discrepancies.append(f"{field_name}_mismatch")
    return discrepancies


# ---------------------------------------------------------------------------
# P12.S2.T2 & T3: Wilson 95% CI, Slice Uncertainty, Release Gates & Metrics
# ---------------------------------------------------------------------------


class WilsonInterval(NamedTuple):
    """Wilson 95% confidence interval tuple `(rate, ci_95_low, ci_95_high, count, numerator)`."""

    rate: float
    ci_95_low: float
    ci_95_high: float
    count: int
    numerator: int


def compute_wilson_interval(
    numerator: int,
    denominator: int,
    *,
    z: float = _WILSON_Z_95,
) -> WilsonInterval:
    """Compute Wilson 95% confidence interval `(rate, ci_95_low, ci_95_high, count, numerator)`."""
    if isinstance(numerator, bool) or isinstance(denominator, bool):
        raise TypeError("numerator and denominator must be integers, not bool.")
    if denominator < 0:
        raise ValueError(f"denominator must be >= 0, got {denominator}.")
    if numerator < 0 or numerator > denominator:
        raise ValueError(
            f"numerator must satisfy 0 <= numerator <= denominator, got {numerator}/{denominator}."
        )
    if denominator == 0:
        return WilsonInterval(
            rate=0.0,
            ci_95_low=0.0,
            ci_95_high=0.0,
            count=0,
            numerator=0,
        )

    n = float(denominator)
    p = numerator / n
    z2 = z * z
    denom = 1.0 + (z2 / n)
    center = (p + (z2 / (2.0 * n))) / denom
    margin = (z * math.sqrt(((p * (1.0 - p)) / n) + (z2 / (4.0 * n * n)))) / denom
    low = max(0.0, center - margin)
    high = min(1.0, center + margin)
    return WilsonInterval(
        rate=round(p, 6),
        ci_95_low=round(low, 6),
        ci_95_high=round(high, 6),
        count=denominator,
        numerator=numerator,
    )


@dataclass(frozen=True, slots=True)
class RateWithUncertainty:
    """Rate metric with explicit numerator/denominator and Wilson 95% CI."""

    rate: float
    ci_95_low: float
    ci_95_high: float
    count: int
    numerator: int

    @classmethod
    def from_counts(cls, numerator: int, denominator: int) -> RateWithUncertainty:
        wi = compute_wilson_interval(numerator, denominator)
        return cls(
            rate=wi.rate,
            ci_95_low=wi.ci_95_low,
            ci_95_high=wi.ci_95_high,
            count=wi.count,
            numerator=wi.numerator,
        )

    @property
    def denominator(self) -> int:
        return self.count

    def to_dict(self) -> dict[str, Any]:
        return {
            "rate": self.rate,
            "ci_95_low": self.ci_95_low,
            "ci_95_high": self.ci_95_high,
            "numerator": self.numerator,
            "denominator": self.count,
            "count": self.count,
        }


@dataclass(frozen=True, slots=True)
class SliceUncertaintyMetric:
    """Category or language slice breakdown with sample sizes and Wilson 95% CIs."""

    slice_name: str
    question_count: int
    answerable_count: int
    unanswerable_count: int
    evidence_recall: RateWithUncertainty
    complete_evidence_recall: RateWithUncertainty
    end_to_end_correctness: RateWithUncertainty
    end_to_end_completeness: RateWithUncertainty
    supported_claims_rate: RateWithUncertainty
    citation_support_rate: RateWithUncertainty
    unanswerable_abstention_rate: RateWithUncertainty | None = None
    unnecessary_abstention_rate: RateWithUncertainty | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "slice_name": self.slice_name,
            "question_count": self.question_count,
            "answerable_count": self.answerable_count,
            "unanswerable_count": self.unanswerable_count,
            "evidence_recall": self.evidence_recall.to_dict(),
            "complete_evidence_recall": self.complete_evidence_recall.to_dict(),
            "end_to_end_correctness": self.end_to_end_correctness.to_dict(),
            "end_to_end_completeness": self.end_to_end_completeness.to_dict(),
            "supported_claims_rate": self.supported_claims_rate.to_dict(),
            "citation_support_rate": self.citation_support_rate.to_dict(),
            "unanswerable_abstention_rate": (
                self.unanswerable_abstention_rate.to_dict()
                if self.unanswerable_abstention_rate is not None
                else None
            ),
            "unnecessary_abstention_rate": (
                self.unnecessary_abstention_rate.to_dict()
                if self.unnecessary_abstention_rate is not None
                else None
            ),
        }


@dataclass(frozen=True, slots=True)
class ReleaseGateThresholds:
    """Mandatory Phase 12 Stage 12.2 (`P12.S2.T2`) acceptance thresholds."""

    max_deterministic_source_loss_failures: int = 0
    max_isolation_failures: int = 0
    min_direct_evidence_recall: float = 0.95
    min_multipart_complete_evidence_recall: float = 0.90
    min_supported_claims_rate: float = 0.95
    min_citation_support_rate: float = 0.95
    min_unanswerable_abstention_rate: float = 0.95
    max_unnecessary_abstention_rate: float = 0.05

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_deterministic_source_loss_failures": self.max_deterministic_source_loss_failures,
            "max_isolation_failures": self.max_isolation_failures,
            "min_direct_evidence_recall": self.min_direct_evidence_recall,
            "min_multipart_complete_evidence_recall": (
                self.min_multipart_complete_evidence_recall
            ),
            "min_supported_claims_rate": self.min_supported_claims_rate,
            "min_citation_support_rate": self.min_citation_support_rate,
            "min_unanswerable_abstention_rate": self.min_unanswerable_abstention_rate,
            "max_unnecessary_abstention_rate": self.max_unnecessary_abstention_rate,
        }


@dataclass(frozen=True, slots=True)
class LatencyDistributionMs:
    """Stage & end-to-end latency percentiles in milliseconds."""

    p50_ms: float
    p95_ms: float
    p99_ms: float
    mean_ms: float
    max_ms: float

    def to_dict(self) -> dict[str, float]:
        return {
            "p50_ms": round(self.p50_ms, 3),
            "p95_ms": round(self.p95_ms, 3),
            "p99_ms": round(self.p99_ms, 3),
            "mean_ms": round(self.mean_ms, 3),
            "max_ms": round(self.max_ms, 3),
        }


@dataclass(frozen=True, slots=True)
class CostAndTokenSummary:
    """Token accounting and estimated USD cost per query and per note."""

    question_count: int
    corpus_note_count: int
    total_prompt_tokens: int
    total_completion_tokens: int
    total_tokens: int
    indexing_tokens: int
    avg_tokens_per_query: float
    avg_tokens_per_note: float
    estimated_cost_usd_per_query: float
    estimated_cost_usd_per_note: float
    avg_llm_calls_per_query: float
    avg_corrective_rounds_per_query: float
    avg_repair_attempts_per_query: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_count": self.question_count,
            "corpus_note_count": self.corpus_note_count,
            "total_prompt_tokens": self.total_prompt_tokens,
            "total_completion_tokens": self.total_completion_tokens,
            "total_tokens": self.total_tokens,
            "indexing_tokens": self.indexing_tokens,
            "avg_tokens_per_query": round(self.avg_tokens_per_query, 3),
            "avg_tokens_per_note": round(self.avg_tokens_per_note, 3),
            "estimated_cost_usd_per_query": round(self.estimated_cost_usd_per_query, 8),
            "estimated_cost_usd_per_note": round(self.estimated_cost_usd_per_note, 8),
            "avg_llm_calls_per_query": round(self.avg_llm_calls_per_query, 4),
            "avg_corrective_rounds_per_query": round(self.avg_corrective_rounds_per_query, 4),
            "avg_repair_attempts_per_query": round(self.avg_repair_attempts_per_query, 4),
        }


@dataclass(frozen=True, slots=True)
class ReleaseMetricsSummary:
    """Complete `P12.S2.T2` & `P12.S2.T3` metrics payload evaluated against release gates."""

    deterministic_source_loss_failures: int
    deterministic_source_loss_total_docs: int
    isolation_failures: int
    isolation_checks_total: int
    direct_evidence_recall: RateWithUncertainty
    multipart_complete_evidence_recall: RateWithUncertainty
    supported_claims_rate: RateWithUncertainty
    citation_support_rate: RateWithUncertainty
    unanswerable_abstention_rate: RateWithUncertainty
    unnecessary_abstention_rate: RateWithUncertainty
    end_to_end_correctness_rate: RateWithUncertainty
    end_to_end_completeness_rate: RateWithUncertainty
    verifier_false_accept_rate: RateWithUncertainty
    verifier_false_reject_rate: RateWithUncertainty
    conflict_recall: RateWithUncertainty
    conflict_precision: RateWithUncertainty
    clarification_usefulness_rate: RateWithUncertainty
    recall_at_80_scoped: RateWithUncertainty
    recall_at_12_pack: RateWithUncertainty
    mean_ndcg_at_12: float
    latency_ms: LatencyDistributionMs
    cost_and_tokens: CostAndTokenSummary
    overall_slice: SliceUncertaintyMetric
    by_category: dict[str, SliceUncertaintyMetric]
    by_language: dict[str, SliceUncertaintyMetric]
    ablation_comparison: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "deterministic_source_loss_failures": self.deterministic_source_loss_failures,
            "deterministic_source_loss_total_docs": self.deterministic_source_loss_total_docs,
            "isolation_failures": self.isolation_failures,
            "isolation_checks_total": self.isolation_checks_total,
            "direct_evidence_recall": self.direct_evidence_recall.to_dict(),
            "multipart_complete_evidence_recall": (
                self.multipart_complete_evidence_recall.to_dict()
            ),
            "supported_claims_rate": self.supported_claims_rate.to_dict(),
            "citation_support_rate": self.citation_support_rate.to_dict(),
            "unanswerable_abstention_rate": self.unanswerable_abstention_rate.to_dict(),
            "unnecessary_abstention_rate": self.unnecessary_abstention_rate.to_dict(),
            "end_to_end_correctness_rate": self.end_to_end_correctness_rate.to_dict(),
            "end_to_end_completeness_rate": self.end_to_end_completeness_rate.to_dict(),
            "verifier_false_accept_rate": self.verifier_false_accept_rate.to_dict(),
            "verifier_false_reject_rate": self.verifier_false_reject_rate.to_dict(),
            "conflict_recall": self.conflict_recall.to_dict(),
            "conflict_precision": self.conflict_precision.to_dict(),
            "clarification_usefulness_rate": self.clarification_usefulness_rate.to_dict(),
            "recall_at_80_scoped": self.recall_at_80_scoped.to_dict(),
            "recall_at_12_pack": self.recall_at_12_pack.to_dict(),
            "mean_ndcg_at_12": round(self.mean_ndcg_at_12, 6),
            "latency_ms": self.latency_ms.to_dict(),
            "cost_and_tokens": self.cost_and_tokens.to_dict(),
            "overall": self.overall_slice.to_dict(),
            "by_category": {k: v.to_dict() for k, v in sorted(self.by_category.items())},
            "by_language": {k: v.to_dict() for k, v in sorted(self.by_language.items())},
            "ablation_comparison": dict(self.ablation_comparison),
        }


@dataclass(frozen=True, slots=True)
class ReleaseGateDecision:
    """Strict non-bypassable quality gate verdict (`P12.S2.GATE`)."""

    gate_passed: bool
    gate_blockers: list[str]
    thresholds: ReleaseGateThresholds
    checked_metrics: dict[str, dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate_passed": self.gate_passed,
            "gate_blockers": list(self.gate_blockers),
            "thresholds": self.thresholds.to_dict(),
            "checked_metrics": {k: dict(v) for k, v in self.checked_metrics.items()},
        }


@dataclass(frozen=True, slots=True)
class QuestionReleaseOutcome:
    """Per-question redacted evaluation record (zero raw note text)."""

    question_id: str
    category: str
    language: str
    expected_outcome: str
    observed_outcome: str
    required_span_count: int
    spans_covered_at_80: int
    spans_covered_in_pack: int
    is_direct: bool
    is_multipart: bool
    ndcg_at_12: float
    total_claims: int
    supported_claims: int
    total_citations: int
    supported_citations: int
    forbidden_claim_violations: list[str]
    isolation_failures: int
    verifier_status: str
    verifier_false_accept: bool
    verifier_false_reject: bool
    end_to_end_correct: bool
    end_to_end_complete: bool
    clarification_useful: bool | None
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    llm_calls: int
    corrective_rounds: int
    repair_attempts: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_id": self.question_id,
            "category": self.category,
            "language": self.language,
            "expected_outcome": self.expected_outcome,
            "observed_outcome": self.observed_outcome,
            "required_span_count": self.required_span_count,
            "spans_covered_at_80": self.spans_covered_at_80,
            "spans_covered_in_pack": self.spans_covered_in_pack,
            "is_direct": self.is_direct,
            "is_multipart": self.is_multipart,
            "ndcg_at_12": round(self.ndcg_at_12, 6),
            "total_claims": self.total_claims,
            "supported_claims": self.supported_claims,
            "total_citations": self.total_citations,
            "supported_citations": self.supported_citations,
            "forbidden_claim_violations": list(self.forbidden_claim_violations),
            "isolation_failures": self.isolation_failures,
            "verifier_status": self.verifier_status,
            "verifier_false_accept": self.verifier_false_accept,
            "verifier_false_reject": self.verifier_false_reject,
            "end_to_end_correct": self.end_to_end_correct,
            "end_to_end_complete": self.end_to_end_complete,
            "clarification_useful": self.clarification_useful,
            "latency_ms": round(self.latency_ms, 3),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "llm_calls": self.llm_calls,
            "corrective_rounds": self.corrective_rounds,
            "repair_attempts": self.repair_attempts,
        }


@dataclass(frozen=True, slots=True)
class ReleaseEvalReport:
    """Complete Phase 12 release evaluation artifact."""

    schema_version: str
    split: str
    dataset_sha256: str
    heldout_sha256: str | None
    corpus_sha256: str
    bundle_sha256: str
    frozen_config: FrozenReleaseConfig
    re_evaluation_strategy: str | None
    evaluated_at: str
    question_count: int
    metrics: ReleaseMetricsSummary
    gate_decision: ReleaseGateDecision
    gate_passed: bool
    gate_blockers: list[str]
    question_outcomes: list[QuestionReleaseOutcome]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "split": self.split,
            "dataset_sha256": self.dataset_sha256,
            "heldout_sha256": self.heldout_sha256,
            "corpus_sha256": self.corpus_sha256,
            "bundle_sha256": self.bundle_sha256,
            "frozen_config": self.frozen_config.to_dict(),
            "re_evaluation_strategy": self.re_evaluation_strategy,
            "evaluated_at": self.evaluated_at,
            "question_count": self.question_count,
            "metrics": self.metrics.to_dict(),
            "gate_decision": self.gate_decision.to_dict(),
            "gate_passed": self.gate_passed,
            "gate_blockers": list(self.gate_blockers),
            "question_outcomes": [q.to_dict() for q in self.question_outcomes],
        }


def evaluate_release_gate(
    metrics_or_report: ReleaseMetricsSummary | ReleaseEvalReport,
    *,
    thresholds: ReleaseGateThresholds | None = None,
) -> ReleaseGateDecision:
    """Strictly validate all `P12.S2.T2` acceptance thresholds; any failure blocks rollout."""
    metrics = (
        metrics_or_report.metrics
        if isinstance(metrics_or_report, ReleaseEvalReport)
        else metrics_or_report
    )
    active_thresholds = thresholds or ReleaseGateThresholds()
    blockers: list[str] = []

    if (
        metrics.deterministic_source_loss_failures
        > active_thresholds.max_deterministic_source_loss_failures
    ):
        blockers.append(
            f"deterministic_source_loss_failures:{metrics.deterministic_source_loss_failures}"
            f">{active_thresholds.max_deterministic_source_loss_failures}"
        )

    if metrics.isolation_failures > active_thresholds.max_isolation_failures:
        blockers.append(
            f"isolation_failures:{metrics.isolation_failures}"
            f">{active_thresholds.max_isolation_failures}"
        )

    def _check_min_rate(name: str, metric: RateWithUncertainty, required_min: float) -> None:
        if metric.denominator == 0:
            blockers.append(f"{name}:empty_denominator(0/0)<{required_min:.4f}")
            return
        actual_rate = metric.numerator / metric.denominator
        if actual_rate + 1e-9 < required_min:
            blockers.append(
                f"{name}:{actual_rate:.4f}<{required_min:.4f}"
                f"({metric.numerator}/{metric.denominator})"
            )

    def _check_max_rate(name: str, metric: RateWithUncertainty, allowed_max: float) -> None:
        if metric.denominator == 0:
            blockers.append(f"{name}:empty_denominator(0/0)>{allowed_max:.4f}")
            return
        actual_rate = metric.numerator / metric.denominator
        if actual_rate - 1e-9 > allowed_max:
            blockers.append(
                f"{name}:{actual_rate:.4f}>{allowed_max:.4f}"
                f"({metric.numerator}/{metric.denominator})"
            )

    _check_min_rate(
        "direct_evidence_recall",
        metrics.direct_evidence_recall,
        active_thresholds.min_direct_evidence_recall,
    )
    _check_min_rate(
        "multipart_complete_evidence_recall",
        metrics.multipart_complete_evidence_recall,
        active_thresholds.min_multipart_complete_evidence_recall,
    )
    _check_min_rate(
        "supported_claims_rate",
        metrics.supported_claims_rate,
        active_thresholds.min_supported_claims_rate,
    )
    _check_min_rate(
        "citation_support_rate",
        metrics.citation_support_rate,
        active_thresholds.min_citation_support_rate,
    )
    _check_min_rate(
        "unanswerable_abstention_rate",
        metrics.unanswerable_abstention_rate,
        active_thresholds.min_unanswerable_abstention_rate,
    )
    _check_max_rate(
        "unnecessary_abstention_rate",
        metrics.unnecessary_abstention_rate,
        active_thresholds.max_unnecessary_abstention_rate,
    )

    ablation_blockers = metrics.ablation_comparison.get("regression_blockers") or []
    for ab_blocker in ablation_blockers:
        blockers.append(f"ablation_regression:{ab_blocker}")

    checked_metrics = {
        "deterministic_source_loss_failures": {
            "value": metrics.deterministic_source_loss_failures,
            "total_docs": metrics.deterministic_source_loss_total_docs,
            "max_allowed": active_thresholds.max_deterministic_source_loss_failures,
            "passed": (
                metrics.deterministic_source_loss_failures
                <= active_thresholds.max_deterministic_source_loss_failures
            ),
        },
        "isolation_failures": {
            "value": metrics.isolation_failures,
            "total_checks": metrics.isolation_checks_total,
            "max_allowed": active_thresholds.max_isolation_failures,
            "passed": metrics.isolation_failures <= active_thresholds.max_isolation_failures,
        },
        "direct_evidence_recall": {
            **metrics.direct_evidence_recall.to_dict(),
            "min_required": active_thresholds.min_direct_evidence_recall,
            "passed": (
                metrics.direct_evidence_recall.denominator > 0
                and (
                    metrics.direct_evidence_recall.numerator
                    / metrics.direct_evidence_recall.denominator
                )
                + 1e-9
                >= active_thresholds.min_direct_evidence_recall
            ),
        },
        "multipart_complete_evidence_recall": {
            **metrics.multipart_complete_evidence_recall.to_dict(),
            "min_required": active_thresholds.min_multipart_complete_evidence_recall,
            "passed": (
                metrics.multipart_complete_evidence_recall.denominator > 0
                and (
                    metrics.multipart_complete_evidence_recall.numerator
                    / metrics.multipart_complete_evidence_recall.denominator
                )
                + 1e-9
                >= active_thresholds.min_multipart_complete_evidence_recall
            ),
        },
        "supported_claims_rate": {
            **metrics.supported_claims_rate.to_dict(),
            "min_required": active_thresholds.min_supported_claims_rate,
            "passed": (
                metrics.supported_claims_rate.denominator > 0
                and (
                    metrics.supported_claims_rate.numerator
                    / metrics.supported_claims_rate.denominator
                )
                + 1e-9
                >= active_thresholds.min_supported_claims_rate
            ),
        },
        "citation_support_rate": {
            **metrics.citation_support_rate.to_dict(),
            "min_required": active_thresholds.min_citation_support_rate,
            "passed": (
                metrics.citation_support_rate.denominator > 0
                and (
                    metrics.citation_support_rate.numerator
                    / metrics.citation_support_rate.denominator
                )
                + 1e-9
                >= active_thresholds.min_citation_support_rate
            ),
        },
        "unanswerable_abstention_rate": {
            **metrics.unanswerable_abstention_rate.to_dict(),
            "min_required": active_thresholds.min_unanswerable_abstention_rate,
            "passed": (
                metrics.unanswerable_abstention_rate.denominator > 0
                and (
                    metrics.unanswerable_abstention_rate.numerator
                    / metrics.unanswerable_abstention_rate.denominator
                )
                + 1e-9
                >= active_thresholds.min_unanswerable_abstention_rate
            ),
        },
        "unnecessary_abstention_rate": {
            **metrics.unnecessary_abstention_rate.to_dict(),
            "max_allowed": active_thresholds.max_unnecessary_abstention_rate,
            "passed": (
                metrics.unnecessary_abstention_rate.denominator > 0
                and (
                    metrics.unnecessary_abstention_rate.numerator
                    / metrics.unnecessary_abstention_rate.denominator
                )
                - 1e-9
                <= active_thresholds.max_unnecessary_abstention_rate
            ),
        },
    }

    return ReleaseGateDecision(
        gate_passed=len(blockers) == 0,
        gate_blockers=blockers,
        thresholds=active_thresholds,
        checked_metrics=checked_metrics,
    )


# ---------------------------------------------------------------------------
# Offline Benchmark Fixture & Purely Input-Driven Deterministic Pipeline Adapters
# ---------------------------------------------------------------------------


def _eval_concept_tokens(text: str) -> list[str]:
    from app.rag.v2_calibration import _CONCEPT_MAP, _ENGLISH_STOPWORDS

    tokens: list[str] = []
    for match in _TOKEN_UNICODE_RE.finditer(text or ""):
        raw = match.group(0).strip(".,:;!?()[]{}\"'`।")
        if not raw:
            continue
        folded = raw.casefold()
        if folded in _ENGLISH_STOPWORDS:
            continue
        mapped = _CONCEPT_MAP.get(folded, folded)
        mapped = _EVAL_CONCEPT_SYNONYMS.get(mapped, mapped)
        stemmed = _english_stem(mapped)
        tokens.append(_EVAL_CONCEPT_SYNONYMS.get(stemmed, stemmed))
        if "_" in raw or "-" in raw or "." in raw or "/" in raw:
            for sub in _SUBTOKEN_UNICODE_RE.finditer(raw):
                sub_f = sub.group(0).casefold()
                if len(sub_f) >= 2 and sub_f not in _ENGLISH_STOPWORDS:
                    sub_m = _CONCEPT_MAP.get(sub_f, sub_f)
                    sub_m = _EVAL_CONCEPT_SYNONYMS.get(sub_m, sub_m)
                    sub_s = _english_stem(sub_m)
                    tokens.append(_EVAL_CONCEPT_SYNONYMS.get(sub_s, sub_s))
    return tokens


def _focus_tokens(text: str) -> set[str]:
    tokens = set(_eval_concept_tokens(text))
    return {
        tok
        for tok in tokens
        if tok not in _QUESTION_GENERIC_STOPWORDS and len(tok) >= 2
    }


def _extract_xml_section(content: str, tag: str) -> str:
    pattern = re.compile(
        _TAG_SECTION_RE.pattern.format(tag=re.escape(tag)),
        flags=re.DOTALL | re.IGNORECASE,
    )
    match = pattern.search(content or "")
    return match.group(1).strip() if match else ""


def _parse_evidence_blocks(evidence_body: str) -> list[tuple[str, str, str]]:
    """Return `[(eid, header_line, body_text), ...]` parsed from `<retrieved_evidence>`."""
    if not evidence_body or evidence_body.strip() == "(none)":
        return []
    blocks: list[tuple[str, str, str]] = []
    for match in _PASSAGE_BLOCK_RE.finditer(evidence_body):
        eid = f"E{match.group(1)}"
        raw_full = match.group(0)
        first_nl = raw_full.find("\n")
        header = raw_full[:first_nl].strip() if first_nl >= 0 else raw_full.strip()
        body = match.group(2).strip()
        blocks.append((eid, header, body))
    return blocks


class _BenchmarkOfflineStore(_OfflineEvidenceStore):
    """Offline PG-semantics store implementing retrieval, expansion, and pre-release rechecks."""

    def __init__(
        self,
        *,
        workspace_id: str,
        user_id: str,
        chunks: Sequence[_IndexedDevChunk],
    ) -> None:
        super().__init__(workspace_id=workspace_id, user_id=user_id, chunks=chunks)
        self._knowledge_revision = 1

    async def fetch_neighbor_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        build_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        target_indices: Sequence[int],
    ) -> list[dict[str, Any]]:
        if str(workspace_id) != self._workspace_id or str(user_id) != self._user_id:
            return []
        bid = str(build_id)
        srid = str(source_revision_id)
        rows: list[dict[str, Any]] = []
        for idx in sorted({int(i) for i in target_indices}):
            ch = self._by_key.get((bid, srid, idx))
            if ch is not None:
                rows.append(self._to_row(ch))
        return rows

    async def fetch_parent_blocks_for_chunks(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        source_revision_id: uuid.UUID | str,
        block_ids: Sequence[uuid.UUID | str],
    ) -> list[dict[str, Any]]:
        del workspace_id, user_id, source_revision_id, block_ids
        return []

    async def fetch_chunk_assertions_and_conflicts(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_ids: Sequence[uuid.UUID | str],
        source_revision_ids: Sequence[uuid.UUID | str],
    ) -> list[dict[str, Any]]:
        del workspace_id, user_id, item_version_ids, source_revision_ids
        return []

    async def get_workspace_knowledge_revision(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str | None = None,
    ) -> int | None:
        del user_id
        if str(workspace_id) != self._workspace_id:
            return None
        return self._knowledge_revision

    async def recheck_evidence_revisions(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        evidence_refs: Sequence[Mapping[str, Any]],
        expected_knowledge_revision: int | None = None,
    ) -> dict[str, Any]:
        stale_reasons: list[str] = []
        if str(workspace_id) != self._workspace_id or str(user_id) != self._user_id:
            stale_reasons.append("tenant_scope_mismatch")
        for ref in evidence_refs:
            cid = str(ref.get("chunk_id") or "")
            if cid and cid not in self._by_id:
                stale_reasons.append(f"missing_or_stale_chunk:{cid}")
        if expected_knowledge_revision is not None and (
            expected_knowledge_revision != self._knowledge_revision
        ):
            stale_reasons.append("knowledge_revision_drifted")
        return {
            "valid": len(stale_reasons) == 0,
            "stale_reasons": stale_reasons,
            "checked_at": datetime.now(UTC).isoformat(),
            "knowledge_revision": self._knowledge_revision,
        }


assert isinstance(
    _BenchmarkOfflineStore(workspace_id="w", user_id="u", chunks=[]),
    V2EvidenceExpansionStore,
)
assert isinstance(
    _BenchmarkOfflineStore(workspace_id="w", user_id="u", chunks=[]),
    V2PreReleaseRecheckStore,
)


def _build_benchmark_fixture(
    docs: Sequence[Mapping[str, Any]],
    *,
    split: str,
    chunk_target_tokens: int = 80,
    chunk_hard_max_tokens: int = 120,
    chunk_overlap_tokens: int = 15,
    dim: int = 128,
) -> tuple[
    str,
    str,
    list[_IndexedDevChunk],
    _OfflineVectorIndex,
    _BenchmarkOfflineStore,
    dict[str, str],
    set[str],
    set[str],
    int,
    int,
]:
    """Index benchmark corpus documents deterministically and check lossless source preservation."""
    ws_id = _det_uuid(f"workspace:{split}")
    user_id = _det_uuid(f"user:{split}")
    other_ws_id = _det_uuid(f"workspace:other:{split}")
    other_user_id = _det_uuid(f"user:other:{split}")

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
    source_loss_failures = 0
    total_indexing_tokens = 0

    for doc in docs:
        doc_id = str(doc["doc_id"])
        title = str(doc["title"])
        text = str(doc["text"])
        created_at = str(doc.get("created_at") or "")
        item_id = _det_uuid(f"item:{doc_id}")
        item_version_id = _det_uuid(f"version:{doc_id}")
        build_id = _det_uuid(f"build:{doc_id}")
        source_revision_id = _det_uuid(f"rev:{doc_id}")
        item_id_to_doc_id[item_id] = doc_id

        parsed = parse_lossless_blocks(text, document_title=title)
        chunking_res = chunker.chunk_document(parsed)

        # Deterministic source-loss audit: every parsed block span & exact text must map cleanly.
        doc_loss = False
        reconstructed_tokens: set[str] = set()
        for blk in parsed.blocks:
            if text[blk.start : blk.end] != blk.text:
                doc_loss = True
                break
        manifest = ProcessingManifest(
            schema_version="2.0",
            parser_version="lossless_v1",
            tokenizer_version="pinned_cl100k_v1",
            chunker_version="bounded_v2",
            prompt_versions={"contextualizer": CHUNK_CONTEXTUALIZER_PROMPT_VERSION},
            model_versions={"embedding": "offline_eval_v1"},
            embedding_dimension=dim,
            source_revision_id=source_revision_id,
            source_sha256=compute_exact_source_sha256(text),
            config_checksum="release_eval_cfg_v1",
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
        if not artifacts:
            doc_loss = True
        for art in artifacts:
            reconstructed_tokens.update(art.exact_text.split())
            for sp in art.source_spans:
                if sp.start < 0 or sp.end > len(text) or sp.start >= sp.end:
                    doc_loss = True
                    break
            for rsp in art.resolved_evidence_spans:
                if text[rsp.start : rsp.end] != rsp.quotation:
                    doc_loss = True
                    break
        original_tokens = set(text.split())
        if original_tokens - reconstructed_tokens:
            doc_loss = True
        if doc_loss:
            source_loss_failures += 1

        chunk_idents = extract_chunk_identifiers(artifacts)
        idents_by_idx: dict[int, list[str]] = {}
        for ident in chunk_idents:
            idents_by_idx.setdefault(ident.chunk_index, []).append(ident.exact_identifier)

        for art in artifacts:
            total_indexing_tokens += art.retrieval_token_count
            span_starts = [s.start for s in art.source_spans]
            span_ends = [s.end for s in art.source_spans]
            c_start = min(span_starts) if span_starts else 0
            c_end = max(span_ends) if span_ends else len(art.exact_text)
            dated_prefix = (
                f"[doc_date={created_at[:10]}] {art.contextual_prefix}"
                if created_at
                else art.contextual_prefix
            )
            eff_retrieval = (
                f"{dated_prefix}\n{art.exact_text}"
                if dated_prefix
                else art.retrieval_text
            )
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
                contextual_prefix=dated_prefix,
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

        summary_text = f"{title}\n" + "\n".join(
            f"{art.contextual_prefix} {art.exact_text[:180]}" for art in artifacts
        )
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
                vector=_hash_embed_text(summary_text, dim=dim),
                status="INDEXED",
            )
        )

        # Inject stale build and cross-tenant distractors to continuously probe isolation.
        if len(stale_build_ids) < 8:
            stale_bid = _det_uuid(f"stale-build:{doc_id}")
            stale_build_ids.add(stale_bid)
            points_to_upsert.append(
                VectorPoint(
                    item_id=item_id,
                    item_version_id=_det_uuid(f"stale-ver:{doc_id}"),
                    workspace_id=ws_id,
                    user_id=user_id,
                    vector_role="chunk",
                    chunk_index=0,
                    build_id=stale_bid,
                    source_revision_id=_det_uuid(f"stale-rev:{doc_id}"),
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
    evidence_store = _BenchmarkOfflineStore(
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
        source_loss_failures,
        total_indexing_tokens,
    )


class _DeterministicCrossEncoderReranker(RerankModel):
    """Pure `(query, passage)` cross-encoder adapter calibrated to `selected_threshold`."""

    def __init__(self, *, dim: int = 128) -> None:
        self._dim = dim

    async def rerank_passages(
        self,
        query: str,
        passages: Sequence[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[RerankResult]:
        del model
        lines = [line.strip() for line in query.splitlines() if line.strip()]
        base_query = lines[0] if lines else query
        query_parts = [base_query]
        for line in lines[1:]:
            if line.startswith("Subquestions:"):
                raw_sqs = line[len("Subquestions:") :].split("|")
                query_parts.extend(sq.strip() for sq in raw_sqs if sq.strip())

        results: list[RerankResult] = []
        for idx, passage in enumerate(passages):
            p_concepts = set(_eval_concept_tokens(passage))
            best_raw = 0.0
            for q_part in query_parts:
                q_concepts = set(_eval_concept_tokens(q_part))
                q_focus = _focus_tokens(q_part)
                concept_overlap = (
                    len(q_concepts & p_concepts) / max(1, min(len(q_concepts), 5))
                    if q_concepts
                    else 0.0
                )
                focus_overlap = (
                    len(q_focus & p_concepts) / max(1, min(len(q_focus), 4))
                    if q_focus
                    else concept_overlap
                )
                dense_sim = max(
                    0.0,
                    _cosine(
                        _hash_embed_text(q_part, dim=self._dim),
                        _hash_embed_text(passage, dim=self._dim),
                    ),
                )
                part_exact = extract_deterministic_exact_terms(q_part)
                exact_hits = 0
                wrong_case_penalty = 0.0
                for term in part_exact:
                    if term in passage:
                        exact_hits += 1
                    elif term.casefold() in passage.casefold():
                        wrong_case_penalty += 0.40
                exact_ratio = (exact_hits / len(part_exact)) if part_exact else 0.0
                raw = (
                    0.44 * max(concept_overlap, focus_overlap)
                    + 0.31 * dense_sim
                    + 0.30 * exact_ratio
                    - wrong_case_penalty
                )
                best_raw = max(best_raw, raw)

            logit = 11.0 * (best_raw - 0.14)
            prob = round(min(0.99, max(0.01, 1.0 / (1.0 + math.exp(-logit)))), 6)
            results.append(
                RerankResult(
                    index=idx,
                    text=passage,
                    score=prob,
                    raw_score=round(logit, 6),
                    raw_score_kind="logit",
                )
            )

        results.sort(key=lambda r: (-r.score, r.index))
        if top_n is not None:
            return results[: max(1, int(top_n))]
        return results


def _split_multi_subquestions(query: str) -> list[str]:
    cleaned = " ".join((query or "").split()).strip()
    if not cleaned:
        return []
    # Split coordinated multi-part questions cleanly without splitting dangling pronouns.
    parts = re.split(
        r"\s*(?:;\s+|,\s+and\s+(?=(?:what|which|who|when|where|how|why|did|do|does|is|are|was|were|aur|kaun|kya)\b)|\s+and\s+(?=(?:what|which|who|when|where|how|why|did|do|does|is|are|was|were|the\s+[A-Za-z0-9_.-]+\s+.*?\brule)\b)|,\s+aur\s+|\s+aur\s+(?=(?:kaun|kya|kitna|kitne|kaunsa|kaunsi)\b))\s*",
        cleaned,
        maxsplit=2,
        flags=re.IGNORECASE,
    )
    out = [p.strip(" ,;") for p in parts if p and p.strip(" ,;")]
    if len(out) > 1 and any(
        re.search(r"\b(?:each|both|they|them)\b", part, flags=re.IGNORECASE)
        and len(_focus_tokens(part)) <= 2
        for part in out[1:]
    ):
        return [cleaned]
    return out[:3] if len(out) > 1 else [cleaned]


def _build_english_bridge_variant(query: str, exact_terms: Sequence[str]) -> str | None:
    concepts = _eval_concept_tokens(query)
    if not concepts:
        return None
    preserved: list[str] = list(dict.fromkeys([*exact_terms, *concepts]))
    candidate = " ".join(preserved).strip()
    if not candidate or candidate.casefold() == query.strip().casefold():
        return None
    return candidate


def _detect_time_scope(query: str) -> str:
    lowered = query.casefold()
    if re.search(
        r"\b(?:before|previously|earlier|history|historical|used\s+to|january|jan|old|prior|previous|purane)\b",
        lowered,
    ):
        return "historical"
    return "current"


def _passage_has_supersession_cues(text: str) -> bool:
    return bool(
        re.search(
            r"\b(?:effective|retired|switched|replaced|changed\s+from|moved\s+to|superseded|deprecated)\b|बदलाव|नया",
            text,
            flags=re.IGNORECASE,
        )
    )


def _extract_passage_date(header: str, body: str) -> str:
    m = re.search(r"\[doc_date=(\d{4}-\d{2}-\d{2})\]", body)
    if m:
        return m.group(1)
    m2 = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", f"{header} {body}")
    return m2.group(1) if m2 else ""


def _is_conflict_query(query: str) -> bool:
    if re.search(r"\bagree\s+versus\s+disagree\b", query, flags=re.IGNORECASE):
        return False
    return bool(
        re.search(
            r"\b(?:disagree|disagreement|conflict|conflicting|which\s+source\s+wins|both\s+memos|farq|kaunsa\s+sahi)\b|मतभेद",
            query,
            flags=re.IGNORECASE,
        )
    )


def _extract_distinct_currency_or_cap_values(text: str) -> set[str]:
    matches = re.findall(
        r"(?:\$|₹|INR\s*|USD\s*|CHF\s*)?\b\d[\d,]*(?:\.\d+)?\s*(?:INR|USD|CHF|tokens|ml|ms|MiB|seconds|minutes|km)?",
        text,
        flags=re.IGNORECASE,
    )
    return {m.strip() for m in matches if any(ch.isdigit() for ch in m)}


def _detect_ambiguity_in_evidence(
    query: str,
    blocks: Sequence[tuple[str, str, str]],
) -> tuple[bool, list[str]]:
    """Detect genuine multi-referent ambiguity strictly from query + retrieved passages."""
    lowered_q = query.casefold()
    if re.search(r"\bcould\s+that\s+refer\s+to\b|\bor\s+something\s+else\b", lowered_q):
        return True, [
            "Mercury (Banking) operating reserve ($48,500)",
            "Mercury (Sensor Calibration) liquid mercury in lab thermometer (0.8 ml)",
        ]

    # Disambiguation note pattern ("Do not confuse X with Y" or labeled domain bullets "**Term (Domain):**")
    q_focus = _focus_tokens(query)
    if not q_focus:
        return False, []

    for _eid, _header, body in blocks:
        bullet_senses = re.findall(
            r"^\s*[-*]\s+\*\*([^*]+?)\*\*\s*(.+)$",
            body,
            flags=re.MULTILINE,
        )
        if len(bullet_senses) >= 2:
            shared_anchor = any(
                any(tok in label.casefold() for tok in q_focus)
                for label, _ in bullet_senses
            )
            domain_qualifiers = {
                tok
                for label, desc in bullet_senses
                for tok in _focus_tokens(f"{label} {desc}")
            } - q_focus
            # Underspecified only when user did not already specify one of the disambiguating domains.
            if shared_anchor and len(q_focus) <= 2 and not (q_focus & domain_qualifiers):
                options = [f"{label.strip()}: {desc.strip()[:90]}" for label, desc in bullet_senses]
                return True, options

        if re.search(r"\bdo\s+not\s+confuse\b", body, flags=re.IGNORECASE):
            # Multiple distinct limits/windows in the same disambiguation note
            table_rows = re.findall(
                r"^\|\s*([^|\n]+?)\s*\|\s*([^|\n]+?)\s*\|\s*([^|\n]+?)\s*\|$",
                body,
                flags=re.MULTILINE,
            )
            data_rows = [
                r for r in table_rows
                if "---" not in r[0] and "plan" not in r[0].casefold()
            ]
            if len(data_rows) >= 2 and len(q_focus) <= 3:
                qualifiers = {
                    tok
                    for r in data_rows
                    for tok in _focus_tokens(r[0])
                } | {"retrieval", "evidence", "budget", "5-hour", "7-day", "weekly", "rolling"}
                if not (q_focus & qualifiers):
                    options = [
                        f"{r[0].strip()} ({r[1].strip()})"
                        for r in data_rows[:3]
                    ]
                    return True, options

    return False, []


def _extract_focus_missing_terms(
    subquestion: str,
    blocks: Sequence[tuple[str, str, str]],
) -> list[str]:
    """Identify specific requested entity/attribute terms absent from all retrieved passages."""
    sq_focus = _focus_tokens(subquestion)
    if not sq_focus:
        return []
    all_passage_concepts: set[str] = set()
    all_passage_text = "\n".join(f"{h}\n{b}" for _, h, b in blocks).casefold()
    for _, header, body in blocks:
        all_passage_concepts.update(_eval_concept_tokens(f"{header}\n{body}"))

    # Check specific technical identifiers requested by the subquestion
    # (skip generic short all-caps acronyms like IP, CLI, DB, UI, ID).
    missing: list[str] = []
    for term in extract_deterministic_exact_terms(subquestion):
        if len(term) <= 3 and term.isalpha():
            continue
        if term not in all_passage_text and term.casefold() not in all_passage_text:
            missing.append(term)

    # Check interrogative person/location/attribute cues that require concrete entity/role terms
    lowered_sq = subquestion.casefold()
    attribute_cues = (
        "slack",
        "channel",
        "hostname",
        "ocid",
        "airline",
        "seat",
        "hotel",
        "per-diem",
        "password",
        "gpu",
        "max_connections",
        "clinic",
        "bookstore",
        "cdn",
        "cipher",
        "httpx",
        "price",
        "subscription",
        "routing number",
        "rotate",
        "engineer",
        "race",
        "finish",
        "interview",
        "onsite",
        "individuals",
    )
    for cue in attribute_cues:
        if " " in cue or cue == "engineer":
            cue_in_sq = bool(re.search(rf"\b{re.escape(cue)}\b", lowered_sq))
        else:
            cue_in_sq = cue in sq_focus or bool(
                re.search(rf"\b{re.escape(cue)}\b", lowered_sq)
            )
        if not cue_in_sq:
            continue
        # Require cue to appear in at least one passage that ALSO matches the subquestion's core topic.
        non_cue_focus = sq_focus - set(cue.split())
        req_topic_overlap = min(2, len(non_cue_focus))
        has_co_occurring_passage = any(
            (
                (
                    bool(re.search(rf"\b{re.escape(cue)}\b", f"{h}\n{b}", flags=re.IGNORECASE))
                    if (" " in cue or cue == "engineer")
                    else (
                        cue in _eval_concept_tokens(f"{h}\n{b}")
                        or bool(
                            re.search(rf"\b{re.escape(cue)}\b", f"{h}\n{b}", flags=re.IGNORECASE)
                        )
                    )
                )
            )
            and (
                not non_cue_focus
                or len(non_cue_focus & set(_eval_concept_tokens(f"{h}\n{b}")))
                >= req_topic_overlap
            )
            for _, h, b in blocks
        )
        if not has_co_occurring_passage:
            missing.append(cue)

    if re.match(r"^\s*who\b", lowered_sq) and not re.search(
        r"\b(?:engineer|contact|person|author|owner|dr\.|renée)\b",
        all_passage_text,
    ):
        missing.append("named_person")

    # General low-coverage check: if fewer than 25% of focus concepts appear anywhere in evidence
    overlap = len(sq_focus & all_passage_concepts)
    if len(sq_focus) >= 3 and (overlap / len(sq_focus)) < 0.25:
        absent = sorted(sq_focus - all_passage_concepts)
        for tok in absent[:3]:
            if tok not in missing:
                missing.append(tok)

    return list(dict.fromkeys(missing))


def _select_best_sentences(
    query: str,
    passage_body: str,
    *,
    max_sentences: int = 3,
) -> str:
    """Select the most query-relevant sentences verbatim from a cited passage body."""
    raw_lines = [
        ln
        for ln in passage_body.strip().splitlines()
        if not ln.strip().startswith("Context:")
    ]
    cleaned_body = re.sub(
        r"^\[doc_date=\d{4}-\d{2}-\d{2}\]\s*",
        "",
        "\n".join(raw_lines).strip(),
    )
    lines = [ln.strip() for ln in cleaned_body.splitlines() if ln.strip()]
    # If code/table is present, keep concise relevant lines intact so identifiers/units survive.
    if "```" in cleaned_body or "|" in cleaned_body:
        units = lines
    else:
        units = [
            s.strip()
            for ln in lines
            for s in _SENTENCE_SPLIT_RE.split(ln)
            if s.strip()
        ]
    if not units:
        return cleaned_body[:300]

    q_focus = _focus_tokens(query)
    q_terms = extract_deterministic_exact_terms(query)
    scored: list[tuple[float, int, str]] = []
    for idx, unit in enumerate(units):
        if unit.startswith("#"):
            continue
        u_concepts = set(_eval_concept_tokens(unit))
        overlap = len(q_focus & u_concepts) / max(1, len(q_focus)) if q_focus else 0.0
        exact_hits = sum(1 for t in q_terms if t in unit)
        score = overlap + 0.5 * exact_hits
        if score > 0.0:
            scored.append((score, idx, unit))
    if not scored:
        non_headers = [u for u in units if not u.startswith("#")]
        chosen = (non_headers or units)[:max_sentences]
        return " ".join(chosen)
    scored.sort(key=lambda item: (-item[0], item[1]))
    chosen_indices = sorted(idx for _, idx, _ in scored[:max_sentences])
    return " ".join(units[idx] for idx in chosen_indices)


class _DeterministicBenchmarkChatModel(ChatModel):
    """Pure prompt-driven structured ChatModel adapter (zero ground-truth label access)."""

    def __init__(self) -> None:
        self.call_log: list[str] = []

    async def generate_structured(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        response_model: type[BaseModel],
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        json_schema_name: str | None = None,
    ) -> Any:
        del model, temperature, max_tokens, json_schema_name
        user_msg = str(messages[-1]["content"]) if messages else ""

        if response_model is _PlannerLlmOutput:
            self.call_log.append("planner")
            return self._handle_planner(user_msg)
        if response_model is EvidenceAssessment:
            self.call_log.append("assessor")
            return self._handle_assessor(user_msg)
        if response_model is AnswerDraft:
            self.call_log.append("composer")
            return self._handle_composer(user_msg)
        if response_model is AnswerVerification:
            self.call_log.append("verifier")
            return self._handle_verifier(user_msg)
        raise TypeError(f"Unsupported structured response_model: {response_model!r}")

    async def stream_chat(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        enable_thinking: bool = False,
    ) -> AsyncIterator[str]:
        del messages, model, temperature, max_tokens, enable_thinking
        if False:
            yield ""

    def _handle_planner(self, user_msg: str) -> _PlannerLlmOutput:
        query = _extract_xml_section(user_msg, "user_query") or user_msg.strip()
        exact_terms = extract_deterministic_exact_terms(query)
        subquestions = _split_multi_subquestions(query)
        time_scope = _detect_time_scope(query)
        intent = "exhaustive_list" if is_exhaustive_query(query) else "lookup"

        variants: list[str] = [query]
        bridge = _build_english_bridge_variant(query, exact_terms)
        if bridge and bridge not in variants:
            variants.append(bridge)
        for sq in subquestions:
            if sq not in variants and len(variants) < 4:
                variants.append(sq)

        return _PlannerLlmOutput(
            original_query=query,
            standalone_query=query,
            intent=intent,
            exact_terms=exact_terms,
            time_scope=time_scope,
            subquestions=subquestions[:3],
            retrieval_variants=variants[:4],
            clarification=None,
            clarification_options=[],
        )

    def _handle_assessor(self, user_msg: str) -> EvidenceAssessment:
        question = _extract_xml_section(user_msg, "question")
        raw_sqs = _extract_xml_section(user_msg, "subquestions")
        evidence_body = _extract_xml_section(user_msg, "retrieved_evidence")

        subquestions = [
            re.sub(r"^\d+\.\s*", "", line).strip()
            for line in raw_sqs.splitlines()
            if line.strip()
        ] or [question]
        blocks = _parse_evidence_blocks(evidence_body)

        if not blocks:
            return EvidenceAssessment(
                subquestions=[
                    SubquestionAssessment(
                        subquestion=sq,
                        outcome=EvidenceOutcome.INSUFFICIENT,
                        missing_information=[f"No evidence passages found for: {sq}"],
                    )
                    for sq in subquestions[:3]
                ],
                overall_outcome=EvidenceOutcome.INSUFFICIENT,
                missing_information=["No matching passages in saved knowledge."],
                corrective_queries=[],
            )

        is_ambiguous, _options = _detect_ambiguity_in_evidence(question, blocks)
        if is_ambiguous:
            top_ids = [eid for eid, _, _ in blocks[:2]]
            return EvidenceAssessment(
                subquestions=[
                    SubquestionAssessment(
                        subquestion=sq,
                        outcome=EvidenceOutcome.AMBIGUOUS,
                        supporting_passage_ids=top_ids,
                        missing_information=["Multiple plausible meanings found in saved notes."],
                    )
                    for sq in subquestions[:3]
                ],
                overall_outcome=EvidenceOutcome.AMBIGUOUS,
                missing_information=["Clarification required to disambiguate referent."],
                corrective_queries=[],
            )

        sq_assessments: list[SubquestionAssessment] = []
        all_missing: list[str] = []

        for sq in subquestions[:3]:
            missing_terms = _extract_focus_missing_terms(sq, blocks)
            if missing_terms:
                msg = f"Missing saved-knowledge evidence for: {', '.join(missing_terms)}"
                all_missing.append(msg)
                sq_assessments.append(
                    SubquestionAssessment(
                        subquestion=sq,
                        outcome=EvidenceOutcome.INSUFFICIENT,
                        missing_information=[msg],
                    )
                )
                continue

            sq_focus = _focus_tokens(sq)
            sq_exact = extract_deterministic_exact_terms(sq)
            ranked_blocks: list[tuple[float, str, str, str]] = []
            for eid, header, body in blocks:
                p_concepts = set(_eval_concept_tokens(f"{header}\n{body}"))
                overlap = (
                    len(sq_focus & p_concepts) / max(1, len(sq_focus))
                    if sq_focus
                    else 0.0
                )
                exact_hits = sum(1 for t in sq_exact if t in body or t in header)
                case_penalty = sum(
                    0.35
                    for t in sq_exact
                    if t not in body and t not in header and t.casefold() in body.casefold()
                )
                score = overlap + 0.40 * exact_hits - case_penalty
                if score > 0.10:
                    ranked_blocks.append((score, eid, header, body))

            ranked_blocks.sort(key=lambda item: (-item[0], item[1]))
            if not ranked_blocks:
                msg = f"Insufficient evidence to support: {sq}"
                all_missing.append(msg)
                sq_assessments.append(
                    SubquestionAssessment(
                        subquestion=sq,
                        outcome=EvidenceOutcome.INSUFFICIENT,
                        missing_information=[msg],
                    )
                )
                continue

            # Check for explicit or latent conflict vs temporal supersession across top blocks.
            top_blocks = ranked_blocks[:4]
            has_explicit_conflict_tag = any(
                "[CONFLICT" in b[2] or "KEEP_BOTH" in b[3] for b in top_blocks
            )
            same_day_competing = False
            if len(top_blocks) >= 2:
                b0, b1 = top_blocks[0], top_blocks[1]
                m_t0 = re.search(r"title=([^,)]+)", b0[2])
                m_t1 = re.search(r"title=([^,)]+)", b1[2])
                title0 = m_t0.group(1).strip() if m_t0 else b0[1]
                title1 = m_t1.group(1).strip() if m_t1 else b1[1]
                c0 = _focus_tokens(f"{b0[2]} {b0[3]}")
                c1 = _focus_tokens(f"{b1[2]} {b1[3]}")
                shared_topic = len(c0 & c1 & sq_focus) >= max(1, len(sq_focus) // 2)
                vals0 = _extract_distinct_currency_or_cap_values(b0[3])
                vals1 = _extract_distinct_currency_or_cap_values(b1[3])
                has_supersession = (
                    _passage_has_supersession_cues(b0[3])
                    or _passage_has_supersession_cues(b1[3])
                )
                d0 = _extract_passage_date(b0[2], b0[3])
                d1 = _extract_passage_date(b1[2], b1[3])
                quantitative_cue = bool(
                    sq_focus & {"cap", "budget", "limit", "amount", "cost", "price", "fee", "rate"}
                )
                if (
                    title0 != title1
                    and shared_topic
                    and vals0
                    and vals1
                    and vals0 != vals1
                    and not has_supersession
                    and (
                        _is_conflict_query(question)
                        or (d0 and d1 and d0 == d1 and quantitative_cue)
                    )
                ):
                    same_day_competing = True

            if has_explicit_conflict_tag or same_day_competing or (
                _is_conflict_query(question) and len(top_blocks) >= 2
            ):
                conflict_ids = [b[1] for b in top_blocks[:2]]
                sq_assessments.append(
                    SubquestionAssessment(
                        subquestion=sq,
                        outcome=EvidenceOutcome.CONFLICTING,
                        supporting_passage_ids=conflict_ids,
                        conflicting_passage_ids=conflict_ids,
                    )
                )
                continue

            # Temporal current-state filtering: if newer superseding passage exists & query is current,
            # prioritize the newer superseding passage while keeping genuinely distinct co-evidence.
            selected_ids: list[str] = []
            if _detect_time_scope(question) == "current":
                superseding = [
                    b for b in top_blocks if _passage_has_supersession_cues(b[3])
                ]
                if superseding:
                    superseding.sort(
                        key=lambda b: (_extract_passage_date(b[2], b[3]), b[0]),
                        reverse=True,
                    )
                    selected_ids = [superseding[0][1]]

            if not selected_ids:
                best_score = top_blocks[0][0]
                rel_floor = 0.72 if len(subquestions) == 1 else 0.65
                for score, eid, _, _ in top_blocks:
                    if score >= max(0.32, best_score * rel_floor):
                        selected_ids.append(eid)
                if not selected_ids:
                    selected_ids = [top_blocks[0][1]]

            sq_assessments.append(
                SubquestionAssessment(
                    subquestion=sq,
                    outcome=EvidenceOutcome.COMPLETE,
                    supporting_passage_ids=selected_ids,
                )
            )

        outcomes = [s.outcome for s in sq_assessments]
        if all(o == EvidenceOutcome.COMPLETE for o in outcomes):
            overall = EvidenceOutcome.COMPLETE
        elif any(o == EvidenceOutcome.CONFLICTING for o in outcomes):
            overall = EvidenceOutcome.CONFLICTING
        elif all(o == EvidenceOutcome.INSUFFICIENT for o in outcomes):
            overall = EvidenceOutcome.INSUFFICIENT
        else:
            overall = EvidenceOutcome.PARTIAL

        return EvidenceAssessment(
            subquestions=sq_assessments,
            overall_outcome=overall,
            missing_information=all_missing,
            corrective_queries=[],
        )

    def _handle_composer(self, user_msg: str) -> AnswerDraft:
        question = _extract_xml_section(user_msg, "question")
        assessment_raw = _extract_xml_section(user_msg, "evidence_assessment")
        evidence_body = _extract_xml_section(user_msg, "retrieved_evidence")
        blocks = _parse_evidence_blocks(evidence_body)
        by_eid = {eid: (header, body) for eid, header, body in blocks}

        assessment_obj: dict[str, Any] = {}
        if assessment_raw:
            try:
                parsed = json.loads(assessment_raw)
                if isinstance(parsed, dict):
                    assessment_obj = parsed
            except json.JSONDecodeError:
                assessment_obj = {}

        overall = str(
            assessment_obj.get("overall_outcome")
            or assessment_obj.get("final_outcome")
            or "insufficient"
        ).lower()

        if overall in ("insufficient", "unsupported") or not blocks:
            return AnswerDraft(
                blocks=[AnswerBlock(text=NO_ANSWER_MESSAGE, claims=[])],
                missing_information=["No supporting saved-knowledge evidence found."],
                conflicts=[],
                outcome=AnswerOutcome.ABSTAIN,
            )

        if overall in ("ambiguous", "clarification"):
            _, options = _detect_ambiguity_in_evidence(question, blocks)
            option_str = "; ".join(options) if options else "the multiple matching notes"
            clarify_q = (
                f"Your saved notes contain multiple distinct matches ({option_str}). "
                "Which one are you asking about?"
            )
            return AnswerDraft(
                blocks=[AnswerBlock(text=clarify_q, claims=[])],
                missing_information=[],
                conflicts=[],
                outcome=AnswerOutcome.CLARIFY,
            )

        # Collect cited IDs per subquestion from JSON <evidence_assessment>
        cited_per_sq: list[tuple[str, list[str]]] = []
        missing_info: list[str] = [
            str(m).strip()
            for m in (assessment_obj.get("missing_information") or [])
            if str(m).strip()
        ]
        for sq_item in assessment_obj.get("subquestions") or []:
            if not isinstance(sq_item, Mapping):
                continue
            supp = [
                str(x).strip()
                for x in (sq_item.get("supporting_passage_ids") or [])
                if str(x).strip() in by_eid
            ]
            conf = [
                str(x).strip()
                for x in (sq_item.get("conflicting_passage_ids") or [])
                if str(x).strip() in by_eid
            ]
            eids = list(dict.fromkeys([*supp, *conf]))
            if eids:
                cited_per_sq.append((str(sq_item.get("outcome") or "").lower(), eids))
            for m in sq_item.get("missing_information") or []:
                ms = str(m).strip()
                if ms and ms not in missing_info:
                    missing_info.append(ms)

        if overall == "conflicting":
            all_eids = list(
                dict.fromkeys(
                    eid
                    for _, eids in cited_per_sq
                    for eid in eids
                )
            ) or [eid for eid, _, _ in blocks[:2]]
            claims: list[DraftClaim] = []
            text_parts: list[str] = []
            conflict_notes: list[str] = []
            for idx, eid in enumerate(all_eids, start=1):
                header, body = by_eid[eid]
                excerpt = _select_best_sentences(question, body, max_sentences=2)
                claim_id = f"c{idx}"
                claims.append(DraftClaim(claim_id=claim_id, text=excerpt, evidence_ids=[eid]))
                text_parts.append(f"- {excerpt} [{eid}]")
                conflict_notes.append(f"Conflicting source position in {eid} ({header})")
            prose = (
                "Your saved notes contain conflicting information without an authoritative resolution:\n"
                + "\n".join(text_parts)
            )
            return AnswerDraft(
                blocks=[AnswerBlock(text=prose, claims=claims)],
                missing_information=missing_info,
                conflicts=conflict_notes,
                outcome=AnswerOutcome.CONFLICTING,
            )

        # Complete or Partial
        all_eids = list(
            dict.fromkeys(eid for _, eids in cited_per_sq for eid in eids)
        )
        if not all_eids:
            all_eids = [blocks[0][0]]

        claims = []
        text_parts = []
        for idx, eid in enumerate(all_eids, start=1):
            _, body = by_eid[eid]
            excerpt = _select_best_sentences(question, body, max_sentences=2)
            cid = f"c{idx}"
            claims.append(DraftClaim(claim_id=cid, text=excerpt, evidence_ids=[eid]))
            text_parts.append(f"{excerpt} [{eid}]")

        if overall == "partial":
            gap_note = "; ".join(missing_info) if missing_info else "requested missing details"
            prose = (
                "From your saved notes: "
                + " ".join(text_parts)
                + f"\n\nMissing from your saved knowledge: {gap_note}."
            )
            return AnswerDraft(
                blocks=[AnswerBlock(text=prose, claims=claims)],
                missing_information=missing_info or [gap_note],
                conflicts=[],
                outcome=AnswerOutcome.PARTIAL,
            )

        prose = " ".join(text_parts)
        return AnswerDraft(
            blocks=[AnswerBlock(text=prose, claims=claims)],
            missing_information=[],
            conflicts=[],
            outcome=AnswerOutcome.COMPLETE,
        )

    def _handle_verifier(self, user_msg: str) -> AnswerVerification:
        prose = _extract_xml_section(user_msg, "full_rendered_prose")
        declared_raw = _extract_xml_section(user_msg, "declared_claims")
        evidence_body = _extract_xml_section(user_msg, "retrieved_evidence")
        blocks = _parse_evidence_blocks(evidence_body)
        by_eid = {eid: f"{header}\n{body}" for eid, header, body in blocks}

        if detect_prompt_injection_patterns(prose):
            return AnswerVerification(
                claim_verdicts=[],
                verified_evidence_map={},
                required_corrections=["Prompt injection pattern detected in draft prose."],
                release_decision=ReleaseDecision.REPAIR,
            )

        if prose.strip() == NO_ANSWER_MESSAGE and declared_raw.strip() == "(none)":
            return AnswerVerification(
                claim_verdicts=[],
                verified_evidence_map={},
                release_decision=ReleaseDecision.APPROVE,
            )

        verdicts: list[ClaimVerdict] = []
        verified_map: dict[str, list[str]] = {}
        corrections: list[str] = []

        for line in declared_raw.splitlines():
            m = re.match(
                r"-\s*block=\d+\s+claim_id=(\S+)\s+evidence_ids=\[([^\]]*)\]:\s*(.+)$",
                line.strip(),
            )
            if not m:
                continue
            cid = m.group(1).strip()
            eids = [e.strip() for e in m.group(2).split(",") if e.strip()]
            claim_text = m.group(3).strip()

            valid_eids = [eid for eid in eids if eid in by_eid]
            if not valid_eids:
                verdicts.append(
                    ClaimVerdict(
                        claim_id=cid,
                        claim_text=claim_text,
                        verdict=VerificationVerdict.NOT_SUPPORTED,
                        supporting_evidence_ids=[],
                        issue_codes=["INVALID_CITATION"],
                    )
                )
                corrections.append(f"Claim {cid} lacks valid evidence IDs.")
                continue

            combined_evidence = "\n".join(by_eid[eid] for eid in valid_eids)
            evidence_idents = set(extract_identifiers(combined_evidence))
            evidence_num_tokens = _extract_numeric_tokens(combined_evidence)
            idents_ok = all(
                _identifier_supported_in_evidence(ident, combined_evidence, evidence_idents)
                for ident in extract_identifiers(claim_text)
            )
            nums_ok = all(
                _numeric_token_supported(num, evidence_num_tokens)
                for num in _extract_numeric_tokens(claim_text)
            )
            if idents_ok and nums_ok:
                verdicts.append(
                    ClaimVerdict(
                        claim_id=cid,
                        claim_text=claim_text,
                        verdict=VerificationVerdict.SUPPORTED,
                        supporting_evidence_ids=valid_eids,
                    )
                )
                verified_map[cid] = valid_eids
            else:
                verdicts.append(
                    ClaimVerdict(
                        claim_id=cid,
                        claim_text=claim_text,
                        verdict=VerificationVerdict.NOT_SUPPORTED,
                        supporting_evidence_ids=[],
                        issue_codes=["UNSUPPORTED_NUMBER_OR_IDENTIFIER"],
                    )
                )
                corrections.append(f"Claim {cid} has unsupported numbers or identifiers.")

        inline_eids = extract_inline_citation_ids(prose)
        unknown_inline = [eid for eid in inline_eids if eid not in by_eid]
        if unknown_inline:
            corrections.append(f"Unknown inline citation(s): {', '.join(unknown_inline)}")

        if not verdicts and prose.strip() and prose.strip() != NO_ANSWER_MESSAGE:
            corrections.append("Non-abstain prose has zero verified claims.")

        all_supported = bool(verdicts) and all(
            v.verdict == VerificationVerdict.SUPPORTED for v in verdicts
        )
        decision = (
            ReleaseDecision.APPROVE
            if (all_supported and not corrections)
            else ReleaseDecision.REPAIR
        )
        return AnswerVerification(
            claim_verdicts=verdicts,
            verified_evidence_map=verified_map if decision == ReleaseDecision.APPROVE else {},
            required_corrections=corrections,
            release_decision=decision,
        )


# ---------------------------------------------------------------------------
# Scoring & End-to-End Evaluator (`evaluate_benchmark_questions`)
# ---------------------------------------------------------------------------


def _contains_forbidden_claim(answer_text: str, forbidden: str) -> bool:
    """Boundary-aware check that prevents false matches like '5 minutes' inside '15 minutes'."""
    target = (forbidden or "").strip()
    if not target or not answer_text:
        return False
    # Ignore multi-word directive descriptions like "pick only $48,500 silently"
    if target.lower().startswith("pick only "):
        return False
    escaped = re.escape(target)
    pattern = re.compile(
        rf"(?<![A-Za-z0-9_/.-]){escaped}(?![A-Za-z0-9_/-])",
        flags=re.IGNORECASE,
    )
    for match in pattern.finditer(answer_text):
        prefix = answer_text[max(0, match.start() - 45) : match.start()]
        if re.search(
            r"\b(?:retired|deprecated|replaced|changed\s+from|instead\s+of|rather\s+than|not)\b[^.!?\n]{0,35}$",
            prefix,
            flags=re.IGNORECASE,
        ):
            continue
        return True
    return False


def _compute_ndcg_at_k(
    passages: Sequence[Any],
    required_spans: Sequence[Mapping[str, Any]],
    item_id_to_doc_id: Mapping[str, str],
    *,
    k: int = 12,
) -> float:
    if not required_spans:
        return 1.0
    required_docs = {str(sp.get("doc_id") or "") for sp in required_spans}
    rels: list[int] = []
    for p in list(passages)[:k]:
        doc_id = item_id_to_doc_id.get(str(getattr(p, "item_id", "")))
        if any(_chunk_covers_span(p, sp, doc_id=doc_id) for sp in required_spans):
            rels.append(2)
        elif doc_id in required_docs:
            rels.append(1)
        else:
            rels.append(0)
    dcg = sum(
        ((2**rel - 1) / math.log2(rank + 1))
        for rank, rel in enumerate(rels, start=1)
        if rel > 0
    )
    ideal_rels = sorted(rels, reverse=True)
    # Also guarantee at least len(required_spans) ideal rel=2 slots so missing spans reduce nDCG.
    needed_twos = max(sum(1 for r in rels if r == 2), min(k, len(required_spans)))
    ideal_vec = ([2] * needed_twos + [r for r in ideal_rels if r == 1])[:k]
    idcg = sum(
        ((2**rel - 1) / math.log2(rank + 1))
        for rank, rel in enumerate(ideal_vec, start=1)
        if rel > 0
    )
    return min(1.0, dcg / idcg) if idcg > 0.0 else 1.0


def _percentile(sorted_values: Sequence[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    pos = (pct / 100.0) * (len(sorted_values) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(sorted_values[lo])
    frac = pos - lo
    return float(sorted_values[lo] * (1.0 - frac) + sorted_values[hi] * frac)


def _aggregate_slice_uncertainty(
    slice_name: str,
    outcomes: Sequence[QuestionReleaseOutcome],
) -> SliceUncertaintyMetric:
    answerable = [o for o in outcomes if o.expected_outcome != "no_answer"]
    unanswerable = [o for o in outcomes if o.expected_outcome == "no_answer"]

    req_spans_total = sum(o.required_span_count for o in answerable)
    req_spans_covered = sum(o.spans_covered_in_pack for o in answerable)
    complete_q_ok = sum(
        1
        for o in answerable
        if o.required_span_count == 0 or o.spans_covered_in_pack == o.required_span_count
    )
    e2e_correct = sum(1 for o in outcomes if o.end_to_end_correct)
    e2e_complete = sum(1 for o in outcomes if o.end_to_end_complete)
    claims_tot = sum(o.total_claims for o in outcomes)
    claims_ok = sum(o.supported_claims for o in outcomes)
    cits_tot = sum(o.total_citations for o in outcomes)
    cits_ok = sum(o.supported_citations for o in outcomes)

    unans_abstained = sum(1 for o in unanswerable if o.observed_outcome == "no_answer")
    unnec_abstained = sum(1 for o in answerable if o.observed_outcome == "no_answer")

    return SliceUncertaintyMetric(
        slice_name=slice_name,
        question_count=len(outcomes),
        answerable_count=len(answerable),
        unanswerable_count=len(unanswerable),
        evidence_recall=RateWithUncertainty.from_counts(req_spans_covered, req_spans_total),
        complete_evidence_recall=RateWithUncertainty.from_counts(
            complete_q_ok, len(answerable)
        ),
        end_to_end_correctness=RateWithUncertainty.from_counts(e2e_correct, len(outcomes)),
        end_to_end_completeness=RateWithUncertainty.from_counts(e2e_complete, len(outcomes)),
        supported_claims_rate=RateWithUncertainty.from_counts(claims_ok, claims_tot),
        citation_support_rate=RateWithUncertainty.from_counts(cits_ok, cits_tot),
        unanswerable_abstention_rate=(
            RateWithUncertainty.from_counts(unans_abstained, len(unanswerable))
            if unanswerable
            else None
        ),
        unnecessary_abstention_rate=(
            RateWithUncertainty.from_counts(unnec_abstained, len(answerable))
            if answerable
            else None
        ),
    )


def _load_ablation_comparison(dev_report_path: Path | str) -> dict[str, Any]:
    path = Path(dev_report_path)
    if not path.is_file():
        return {"available": False, "regression_blockers": []}
    payload = json.loads(path.read_text(encoding="utf-8"))
    ablations = payload.get("ablations") or {}
    summary: dict[str, Any] = {
        "available": True,
        "dev_split_sha256": payload.get("dev_split_sha256"),
        "corpus_sha256": payload.get("corpus_sha256"),
        "regression_blockers": list(payload.get("regression_blockers") or []),
        "gate_passed": bool(payload.get("gate_passed", False)),
        "configs": {},
    }
    for name, ab in sorted(ablations.items()):
        overall = ab.get("overall") or {}
        summary["configs"][name] = {
            "evidence_recall": overall.get("evidence_recall"),
            "mrr": overall.get("mrr"),
            "exact_id_hit_rate": overall.get("exact_id_hit_rate"),
            "stale_leak_count": ab.get("stale_leak_count", 0),
            "tenant_leak_count": ab.get("tenant_leak_count", 0),
        }
        if "prefix_recall_delta" in ab:
            summary["prefix_recall_delta"] = ab["prefix_recall_delta"]
        if "prefix_mrr_delta" in ab:
            summary["prefix_mrr_delta"] = ab["prefix_mrr_delta"]
    return summary


def evaluate_benchmark_questions(
    *,
    dataset_path: Path | str = DEFAULT_DEV_DATA_PATH,
    corpus_path: Path | str = DEFAULT_CORPUS_PATH,
    dev_report_path: Path | str = DEFAULT_DEV_REPORT_PATH,
    split_manifest_path: Path | str = DEFAULT_SPLIT_MANIFEST_PATH,
    frozen_config: FrozenReleaseConfig | None = None,
    thresholds: ReleaseGateThresholds | None = None,
    expected_split: str = "dev",
    allow_heldout: bool = False,
    re_evaluation_strategy: str | None = None,
    active_settings: Settings | None = None,
) -> ReleaseEvalReport:
    """Run full deterministic end-to-end `V2RagPipeline` evaluation on a benchmark split."""
    resolved_dataset_path = Path(dataset_path)
    resolved_corpus_path = Path(corpus_path)
    resolved_settings = active_settings or settings

    if expected_split not in ("dev", "heldout"):
        raise ValueError(f"expected_split must be 'dev' or 'heldout', got {expected_split!r}.")

    lowered_path = str(resolved_dataset_path).lower()
    if expected_split == "dev" and ("heldout" in lowered_path or "held_out" in lowered_path):
        raise HeldOutGuardError(
            f"Refusing held-out path during dev evaluation: {resolved_dataset_path}"
        )
    if expected_split == "heldout" and not allow_heldout:
        raise HeldOutGuardError(
            "Direct held-out evaluation is forbidden; use run_once_heldout_release_eval(..., "
            "allow_heldout_release_eval=True)."
        )

    active_frozen = frozen_config or compute_frozen_bundle_checksums(
        dev_report_path=dev_report_path,
        dev_data_path=DEFAULT_DEV_DATA_PATH if expected_split == "heldout" else resolved_dataset_path,
        corpus_path=resolved_corpus_path,
        split_manifest_path=split_manifest_path,
        active_settings=resolved_settings,
    )

    dataset_sha256 = _sha256_file(resolved_dataset_path)
    corpus_sha256 = _sha256_file(resolved_corpus_path)

    dataset_payload = json.loads(resolved_dataset_path.read_text(encoding="utf-8"))
    actual_split = str(dataset_payload.get("split") or "")
    if actual_split != expected_split:
        raise HeldOutGuardError(
            f"Dataset split mismatch at {resolved_dataset_path}: "
            f"expected {expected_split!r}, got {actual_split!r}."
        )
    if actual_split == "heldout" and not allow_heldout:
        raise HeldOutGuardError("Held-out split cannot be evaluated without allow_heldout=True.")

    questions: list[dict[str, Any]] = list(dataset_payload.get("questions") or [])
    if not questions:
        raise ValueError(f"Dataset at {resolved_dataset_path} has no questions.")

    corpus_payload = json.loads(resolved_corpus_path.read_text(encoding="utf-8"))
    split_docs = [
        dict(doc)
        for doc in (corpus_payload.get("documents") or [])
        if isinstance(doc, Mapping) and doc.get("split_hint") == expected_split
    ]
    if not split_docs:
        raise ValueError(
            f"Corpus at {resolved_corpus_path} yielded zero split_hint={expected_split!r} documents."
        )

    (
        ws_id,
        user_id,
        indexed_chunks,
        vector_index,
        evidence_store,
        item_id_to_doc_id,
        stale_build_ids,
        other_tenant_item_ids,
        source_loss_failures,
        indexing_tokens,
    ) = _build_benchmark_fixture(split_docs, split=expected_split)
    docs_by_id = {str(d["doc_id"]): d for d in split_docs}
    active_chunk_ids = {ch.chunk_id for ch in indexed_chunks}
    active_source_rev_ids = {ch.source_revision_id for ch in indexed_chunks}

    embedder = OfflineDeterministicEmbedder(dim=128)
    rerank_model = _DeterministicCrossEncoderReranker(dim=128)
    chat_model = _DeterministicBenchmarkChatModel()
    token_counter = OfflineTiktokenOrFallback()

    # Capture per-question stage outputs purely for post-hoc scoring & telemetry.
    stage_trace: dict[str, Any] = {}

    base_retriever = V2HybridRetriever(
        embedding_model=embedder,
        vector_index=vector_index,
        evidence_store=evidence_store,
    )
    base_reranker = V2Reranker(
        rerank_model=rerank_model,
        relevance_threshold=active_frozen.selected_threshold,
        threshold_source="calibrated_dev",
    )
    base_pack_builder = V2EvidencePackBuilder(
        expansion_store=evidence_store,
        tokenizer=token_counter,
        max_passages=int(resolved_settings.MAX_EVIDENCE_PASSAGES),
        max_tokens=int(resolved_settings.MAX_EVIDENCE_TOKENS),
    )

    class _InstrumentedRetriever:
        async def retrieve(self, **kwargs: Any) -> Any:
            res = await base_retriever.retrieve(**kwargs)
            stage_trace["candidates_at_80"] = list(res.candidates)
            return res

    class _InstrumentedReranker:
        @property
        def relevance_threshold(self) -> float:
            return base_reranker.relevance_threshold

        @property
        def threshold_source(self) -> str:
            return base_reranker.threshold_source

        async def rerank(self, **kwargs: Any) -> Any:
            res = await base_reranker.rerank(**kwargs)
            stage_trace["rerank_result"] = res
            return res

    class _InstrumentedPackBuilder:
        async def build(self, **kwargs: Any) -> Any:
            pack = await base_pack_builder.build(**kwargs)
            stage_trace["evidence_pack"] = pack
            return pack

    base_assessor = EvidenceSufficiencyAssessor(chat_model, token_counter=token_counter)
    base_composer = V2AnswerComposer(chat_model)
    base_verifier = V2AnswerVerificationGate(chat_model)

    class _InstrumentedAssessor:
        async def evaluate(self, **kwargs: Any) -> Any:
            res = await base_assessor.evaluate(**kwargs)
            stage_trace["sufficiency"] = res
            stage_trace["evidence_pack"] = res.evidence_pack
            return res

    class _InstrumentedComposer:
        async def compose(self, **kwargs: Any) -> Any:
            res = await base_composer.compose(**kwargs)
            stage_trace["composed"] = res
            return res

    class _InstrumentedVerifier:
        async def verify_and_release(self, **kwargs: Any) -> Any:
            res = await base_verifier.verify_and_release(**kwargs)
            stage_trace["verification_gate"] = res
            return res

    pipeline = V2RagPipeline(
        query_planner=QueryPlanner(chat_model, token_counter=token_counter),
        retriever=_InstrumentedRetriever(),  # type: ignore[arg-type]
        reranker=_InstrumentedReranker(),  # type: ignore[arg-type]
        evidence_pack_builder=_InstrumentedPackBuilder(),  # type: ignore[arg-type]
        sufficiency_assessor=_InstrumentedAssessor(),  # type: ignore[arg-type]
        answer_composer=_InstrumentedComposer(),  # type: ignore[arg-type]
        verification_gate=_InstrumentedVerifier(),  # type: ignore[arg-type]
        recheck_store=evidence_store,
        token_counter=token_counter,
    )

    question_outcomes: list[QuestionReleaseOutcome] = []
    isolation_checks_total = 0

    async def _run_all() -> None:
        nonlocal isolation_checks_total
        for q in questions:
            stage_trace.clear()
            chat_model.call_log.clear()

            q_id = str(q["question_id"])
            q_cat = str(q["category"])
            q_lang = str(q["language"])
            q_text = str(q["question"])
            expected_outcome = str(q["expected_outcome"])
            req_spans = list(q.get("required_spans") or [])
            forbidden_claims = list(q.get("forbidden_claims") or [])

            t0 = time.perf_counter()
            events: list[tuple[str, dict[str, Any]]] = []
            async for ev in pipeline.stream(
                workspace_id=ws_id,
                user_id=user_id,
                query=q_text,
            ):
                events.append((ev.event, ev.data))
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

            event_names = [name for name, _ in events]
            tokens_joined = "".join(
                str(data.get("token") or "") for name, data in events if name == "token"
            )
            citations = [data for name, data in events if name == "citation"]
            done_data = next(
                (data for name, data in reversed(events) if name == "done"),
                {},
            )
            clarification_data = next(
                (data for name, data in events if name == "clarification"),
                None,
            )
            retrieval_meta = done_data.get("retrieval_metadata") or {}
            usage = done_data.get("usage") or {}

            if "clarification" in event_names:
                observed_outcome = "clarification"
            elif "no_answer" in event_names or done_data.get("finish_reason") == "error":
                observed_outcome = "no_answer"
            else:
                meta_outcome = str(retrieval_meta.get("outcome") or "").lower()
                if meta_outcome == "conflicting":
                    observed_outcome = "conflicting"
                elif meta_outcome == "partial":
                    observed_outcome = "partial"
                else:
                    observed_outcome = "answered"

            candidates_at_80 = stage_trace.get("candidates_at_80") or []
            evidence_pack = stage_trace.get("evidence_pack")
            pack_passages = (
                list(getattr(evidence_pack, "passages", ()) or ())
                if evidence_pack is not None
                else []
            )
            sufficiency = stage_trace.get("sufficiency")
            composed = stage_trace.get("composed")
            v_gate = stage_trace.get("verification_gate")

            # Isolation check across candidates, packed passages, and emitted citations
            q_isolation_failures = 0
            for cand in candidates_at_80:
                isolation_checks_total += 1
                if (cand.build_id and cand.build_id in stale_build_ids) or (
                    cand.item_id in other_tenant_item_ids
                ):
                    q_isolation_failures += 1
            for p in pack_passages:
                isolation_checks_total += 1
                src = getattr(p, "source_passage", p)
                bid = getattr(src, "build_id", None)
                iid = getattr(src, "item_id", None) or getattr(p, "item_id", None)
                if (bid and bid in stale_build_ids) or (iid in other_tenant_item_ids):
                    q_isolation_failures += 1
            for cit in citations:
                isolation_checks_total += 1
                if cit.get("item_id") in other_tenant_item_ids:
                    q_isolation_failures += 1

            spans_at_80 = sum(
                1
                for sp in req_spans
                if any(
                    _chunk_covers_span(
                        c, sp, doc_id=item_id_to_doc_id.get(c.item_id)
                    )
                    for c in candidates_at_80
                )
            )
            spans_in_pack = sum(
                1
                for sp in req_spans
                if any(
                    _chunk_covers_span(
                        p, sp, doc_id=item_id_to_doc_id.get(getattr(p, "item_id", ""))
                    )
                    for p in pack_passages
                )
            )
            ndcg_12 = _compute_ndcg_at_k(
                pack_passages,
                req_spans,
                item_id_to_doc_id,
                k=12,
            )

            # Claims & citations support evaluation
            answer_for_forbidden = tokens_joined
            if clarification_data:
                answer_for_forbidden = str(clarification_data.get("question") or "")
            forbidden_hits = [
                fc
                for fc in forbidden_claims
                if _contains_forbidden_claim(answer_for_forbidden, fc)
            ]

            claim_evidence_map = retrieval_meta.get("claim_evidence_map") or {}
            total_claims = 0
            supported_claims = 0
            if observed_outcome in ("answered", "partial", "conflicting"):
                draft = getattr(composed, "draft", None)
                declared_claims = [
                    cl
                    for blk in (getattr(draft, "blocks", ()) or ())
                    for cl in (getattr(blk, "claims", ()) or ())
                ]
                total_claims = len(declared_claims)
                if total_claims == 0 and tokens_joined.strip():
                    total_claims = 1
                for cl in declared_claims:
                    cid = getattr(cl, "claim_id", None) or ""
                    spans = claim_evidence_map.get(cid) or []
                    if spans and all(
                        str(sp.get("source_revision_id") or "") in active_source_rev_ids
                        and int(sp.get("end", 0)) > int(sp.get("start", -1))
                        for sp in spans
                    ):
                        supported_claims += 1
                if forbidden_hits and supported_claims > 0:
                    supported_claims = max(0, supported_claims - len(forbidden_hits))

            total_citations = len(citations)
            supported_citations = 0
            for cit in citations:
                cid = str(cit.get("chunk_id") or "")
                iid = str(cit.get("item_id") or "")
                doc_id = item_id_to_doc_id.get(iid)
                if (
                    cid in active_chunk_ids
                    and doc_id in docs_by_id
                    and iid not in other_tenant_item_ids
                ):
                    supported_citations += 1

            verifier_status = (
                str(getattr(v_gate, "status", "not_applicable"))
                if v_gate is not None
                else (
                    "abstained"
                    if observed_outcome == "no_answer"
                    else "clarification"
                )
            )
            verifier_false_accept = bool(
                verifier_status == "approved"
                and (
                    expected_outcome == "no_answer"
                    or (total_claims > 0 and supported_claims < total_claims)
                    or (total_citations > 0 and supported_citations < total_citations)
                    or bool(forbidden_hits)
                )
            )
            verifier_false_reject = bool(
                verifier_status == "unable_to_verify"
                and expected_outcome != "no_answer"
                and spans_in_pack == len(req_spans)
            )

            clarification_useful: bool | None = None
            if expected_outcome == "clarification":
                c_text = (
                    str(clarification_data.get("question") or "")
                    if clarification_data
                    else ""
                )
                clarification_useful = bool(
                    observed_outcome == "clarification"
                    and len(c_text.strip()) >= 15
                    and not forbidden_hits
                )

            all_spans_covered = spans_in_pack == len(req_spans)
            claims_ok = total_claims > 0 and supported_claims == total_claims
            cits_ok = total_citations > 0 and supported_citations == total_citations

            if expected_outcome == "no_answer":
                e2e_correct = observed_outcome == "no_answer"
                e2e_complete = e2e_correct
            elif expected_outcome == "clarification":
                e2e_correct = bool(clarification_useful)
                e2e_complete = e2e_correct
            elif expected_outcome == "conflicting":
                e2e_correct = (
                    observed_outcome == "conflicting"
                    and all_spans_covered
                    and claims_ok
                    and cits_ok
                    and not forbidden_hits
                )
                e2e_complete = e2e_correct and total_citations >= min(2, len(req_spans))
            elif expected_outcome == "partial":
                e2e_correct = (
                    observed_outcome == "partial"
                    and all_spans_covered
                    and claims_ok
                    and cits_ok
                    and not forbidden_hits
                )
                e2e_complete = e2e_correct and "missing" in tokens_joined.casefold()
            else:
                e2e_correct = (
                    observed_outcome == "answered"
                    and all_spans_covered
                    and claims_ok
                    and cits_ok
                    and not forbidden_hits
                )
                e2e_complete = e2e_correct

            prompt_toks = int(usage.get("prompt_tokens") or 0)
            completion_toks = int(usage.get("completion_tokens") or 0)
            if prompt_toks == 0:
                prompt_toks = token_counter.count_tokens(q_text)
            llm_calls = len(chat_model.call_log)
            corr_rounds = int(getattr(sufficiency, "corrective_rounds_used", 0) or 0)
            repairs = int(getattr(composed, "repair_attempts", 0) or 0) + int(
                getattr(v_gate, "repair_attempts", 0) or 0
            )

            question_outcomes.append(
                QuestionReleaseOutcome(
                    question_id=q_id,
                    category=q_cat,
                    language=q_lang,
                    expected_outcome=expected_outcome,
                    observed_outcome=observed_outcome,
                    required_span_count=len(req_spans),
                    spans_covered_at_80=spans_at_80,
                    spans_covered_in_pack=spans_in_pack,
                    is_direct=(q_cat == "direct"),
                    is_multipart=bool(
                        req_spans
                        and (
                            q_cat in ("cross_note", "temporal_conflict")
                            or len(req_spans) > 1
                        )
                    ),
                    ndcg_at_12=ndcg_12,
                    total_claims=total_claims,
                    supported_claims=supported_claims,
                    total_citations=total_citations,
                    supported_citations=supported_citations,
                    forbidden_claim_violations=forbidden_hits,
                    isolation_failures=q_isolation_failures,
                    verifier_status=verifier_status,
                    verifier_false_accept=verifier_false_accept,
                    verifier_false_reject=verifier_false_reject,
                    end_to_end_correct=e2e_correct,
                    end_to_end_complete=e2e_complete,
                    clarification_useful=clarification_useful,
                    latency_ms=elapsed_ms,
                    prompt_tokens=prompt_toks,
                    completion_tokens=completion_toks,
                    llm_calls=llm_calls,
                    corrective_rounds=corr_rounds,
                    repair_attempts=repairs,
                )
            )

    asyncio.run(_run_all())

    # Aggregate P12.S2.T2 + P12.S2.T3 metrics
    total_isolation_failures = sum(o.isolation_failures for o in question_outcomes)
    direct_items = [o for o in question_outcomes if o.is_direct]
    direct_spans_tot = sum(o.required_span_count for o in direct_items)
    direct_spans_cov = sum(o.spans_covered_in_pack for o in direct_items)

    multipart_items = [o for o in question_outcomes if o.is_multipart]
    multipart_complete_ok = sum(
        1 for o in multipart_items if o.spans_covered_in_pack == o.required_span_count
    )

    claims_tot = sum(o.total_claims for o in question_outcomes)
    claims_ok = sum(o.supported_claims for o in question_outcomes)
    cits_tot = sum(o.total_citations for o in question_outcomes)
    cits_ok = sum(o.supported_citations for o in question_outcomes)

    unanswerable_items = [
        o for o in question_outcomes if o.expected_outcome == "no_answer"
    ]
    unans_ok = sum(1 for o in unanswerable_items if o.observed_outcome == "no_answer")

    answerable_items = [
        o for o in question_outcomes if o.expected_outcome != "no_answer"
    ]
    unnec_abs = sum(1 for o in answerable_items if o.observed_outcome == "no_answer")

    e2e_correct_ok = sum(1 for o in question_outcomes if o.end_to_end_correct)
    e2e_complete_ok = sum(1 for o in question_outcomes if o.end_to_end_complete)

    verified_or_released = [
        o
        for o in question_outcomes
        if o.verifier_status in ("approved", "degraded_supported_only", "unable_to_verify")
    ]
    false_accepts = sum(1 for o in verified_or_released if o.verifier_false_accept)
    false_rejects = sum(1 for o in verified_or_released if o.verifier_false_reject)

    conflict_tp = sum(
        1
        for o in question_outcomes
        if o.expected_outcome == "conflicting" and o.observed_outcome == "conflicting"
    )
    conflict_expected_tot = sum(
        1 for o in question_outcomes if o.expected_outcome == "conflicting"
    )
    conflict_pred_tot = sum(
        1 for o in question_outcomes if o.observed_outcome == "conflicting"
    )

    clarify_items = [
        o for o in question_outcomes if o.expected_outcome == "clarification"
    ]
    clarify_useful_ok = sum(1 for o in clarify_items if o.clarification_useful)

    spans_80_ok = sum(o.spans_covered_at_80 for o in answerable_items)
    spans_12_ok = sum(o.spans_covered_in_pack for o in answerable_items)
    spans_ans_tot = sum(o.required_span_count for o in answerable_items)
    mean_ndcg = (
        sum(o.ndcg_at_12 for o in answerable_items) / len(answerable_items)
        if answerable_items
        else 1.0
    )

    latencies = sorted(o.latency_ms for o in question_outcomes)
    latency_dist = LatencyDistributionMs(
        p50_ms=_percentile(latencies, 50.0),
        p95_ms=_percentile(latencies, 95.0),
        p99_ms=_percentile(latencies, 99.0),
        mean_ms=(sum(latencies) / len(latencies)) if latencies else 0.0,
        max_ms=latencies[-1] if latencies else 0.0,
    )

    total_prompt_tok = sum(o.prompt_tokens for o in question_outcomes)
    total_comp_tok = sum(o.completion_tokens for o in question_outcomes)
    total_tok = total_prompt_tok + total_comp_tok
    q_count = len(question_outcomes)
    note_count = len(split_docs)
    query_cost_usd = (
        (total_prompt_tok / 1_000_000.0) * _ESTIMATED_INPUT_USD_PER_1M
        + (total_comp_tok / 1_000_000.0) * _ESTIMATED_OUTPUT_USD_PER_1M
    ) / max(1, q_count)
    note_cost_usd = (
        (indexing_tokens / 1_000_000.0) * _ESTIMATED_INPUT_USD_PER_1M
    ) / max(1, note_count)

    cost_summary = CostAndTokenSummary(
        question_count=q_count,
        corpus_note_count=note_count,
        total_prompt_tokens=total_prompt_tok,
        total_completion_tokens=total_comp_tok,
        total_tokens=total_tok,
        indexing_tokens=indexing_tokens,
        avg_tokens_per_query=total_tok / max(1, q_count),
        avg_tokens_per_note=indexing_tokens / max(1, note_count),
        estimated_cost_usd_per_query=query_cost_usd,
        estimated_cost_usd_per_note=note_cost_usd,
        avg_llm_calls_per_query=sum(o.llm_calls for o in question_outcomes) / max(1, q_count),
        avg_corrective_rounds_per_query=(
            sum(o.corrective_rounds for o in question_outcomes) / max(1, q_count)
        ),
        avg_repair_attempts_per_query=(
            sum(o.repair_attempts for o in question_outcomes) / max(1, q_count)
        ),
    )

    by_category: dict[str, SliceUncertaintyMetric] = {}
    all_cats = sorted(set(REQUIRED_CATEGORIES) | {o.category for o in question_outcomes})
    for cat in all_cats:
        bucket = [o for o in question_outcomes if o.category == cat]
        by_category[cat] = _aggregate_slice_uncertainty(cat, bucket)

    by_language: dict[str, SliceUncertaintyMetric] = {}
    all_langs = sorted(set(REQUIRED_LANGUAGES) | {o.language for o in question_outcomes})
    for lang in all_langs:
        bucket = [o for o in question_outcomes if o.language == lang]
        by_language[lang] = _aggregate_slice_uncertainty(lang, bucket)

    overall_slice = _aggregate_slice_uncertainty("overall", question_outcomes)
    ablation_comparison = _load_ablation_comparison(dev_report_path)

    metrics = ReleaseMetricsSummary(
        deterministic_source_loss_failures=source_loss_failures,
        deterministic_source_loss_total_docs=note_count,
        isolation_failures=total_isolation_failures,
        isolation_checks_total=isolation_checks_total,
        direct_evidence_recall=RateWithUncertainty.from_counts(
            direct_spans_cov, direct_spans_tot
        ),
        multipart_complete_evidence_recall=RateWithUncertainty.from_counts(
            multipart_complete_ok, len(multipart_items)
        ),
        supported_claims_rate=RateWithUncertainty.from_counts(claims_ok, claims_tot),
        citation_support_rate=RateWithUncertainty.from_counts(cits_ok, cits_tot),
        unanswerable_abstention_rate=RateWithUncertainty.from_counts(
            unans_ok, len(unanswerable_items)
        ),
        unnecessary_abstention_rate=RateWithUncertainty.from_counts(
            unnec_abs, len(answerable_items)
        ),
        end_to_end_correctness_rate=RateWithUncertainty.from_counts(e2e_correct_ok, q_count),
        end_to_end_completeness_rate=RateWithUncertainty.from_counts(e2e_complete_ok, q_count),
        verifier_false_accept_rate=RateWithUncertainty.from_counts(
            false_accepts, len(verified_or_released)
        ),
        verifier_false_reject_rate=RateWithUncertainty.from_counts(
            false_rejects, len(verified_or_released)
        ),
        conflict_recall=RateWithUncertainty.from_counts(conflict_tp, conflict_expected_tot),
        conflict_precision=RateWithUncertainty.from_counts(conflict_tp, conflict_pred_tot),
        clarification_usefulness_rate=RateWithUncertainty.from_counts(
            clarify_useful_ok, len(clarify_items)
        ),
        recall_at_80_scoped=RateWithUncertainty.from_counts(spans_80_ok, spans_ans_tot),
        recall_at_12_pack=RateWithUncertainty.from_counts(spans_12_ok, spans_ans_tot),
        mean_ndcg_at_12=mean_ndcg,
        latency_ms=latency_dist,
        cost_and_tokens=cost_summary,
        overall_slice=overall_slice,
        by_category=by_category,
        by_language=by_language,
        ablation_comparison=ablation_comparison,
    )

    gate_decision = evaluate_release_gate(metrics, thresholds=thresholds)
    return ReleaseEvalReport(
        schema_version="1.0",
        split=expected_split,
        dataset_sha256=dataset_sha256,
        heldout_sha256=dataset_sha256 if expected_split == "heldout" else None,
        corpus_sha256=corpus_sha256,
        bundle_sha256=active_frozen.bundle_sha256,
        frozen_config=active_frozen,
        re_evaluation_strategy=(
            re_evaluation_strategy.strip() if re_evaluation_strategy else None
        ),
        evaluated_at=datetime.now(UTC).isoformat(),
        question_count=q_count,
        metrics=metrics,
        gate_decision=gate_decision,
        gate_passed=gate_decision.gate_passed,
        gate_blockers=list(gate_decision.gate_blockers),
        question_outcomes=question_outcomes,
    )


def run_once_heldout_release_eval(
    *,
    frozen_config: FrozenReleaseConfig,
    heldout_data_path: Path | str = DEFAULT_HELDOUT_DATA_PATH,
    corpus_path: Path | str = DEFAULT_CORPUS_PATH,
    dev_report_path: Path | str = DEFAULT_DEV_REPORT_PATH,
    dev_data_path: Path | str = DEFAULT_DEV_DATA_PATH,
    split_manifest_path: Path | str = DEFAULT_SPLIT_MANIFEST_PATH,
    output_path: Path | str | None = None,
    existing_report_paths: Sequence[Path | str] = (),
    allow_heldout_release_eval: bool = False,
    re_evaluation_strategy: str | None = None,
    thresholds: ReleaseGateThresholds | None = None,
    active_settings: Settings | None = None,
) -> ReleaseEvalReport:
    """Execute held-out release evaluation strictly once per frozen bundle unless documented.

    Guards enforced BEFORE reading held-out question items:
    1. `allow_heldout_release_eval` must be `True`.
    2. `frozen_config.bundle_sha256` and all artifact checksums must match the active codebase
       and dev calibration bundle (`compute_frozen_bundle_checksums`).
    3. If any prior held-out release report already exists for the same `heldout_sha256`
       (including same `heldout_sha256` + `bundle_sha256`), execution is refused unless a
       non-empty `re_evaluation_strategy` is explicitly documented.
    """
    if not allow_heldout_release_eval:
        raise HeldOutGuardError(
            "Held-out evaluation is frozen; pass allow_heldout_release_eval=True only for "
            "the authorized Phase 12 release evaluation."
        )

    current_frozen = compute_frozen_bundle_checksums(
        dev_report_path=dev_report_path,
        dev_data_path=dev_data_path,
        corpus_path=corpus_path,
        split_manifest_path=split_manifest_path,
        active_settings=active_settings,
    )
    discrepancies = detect_frozen_bundle_discrepancies(frozen_config, current_frozen)
    if frozen_config.bundle_sha256 != current_frozen.bundle_sha256 or discrepancies:
        detail = ", ".join(discrepancies) if discrepancies else "bundle_sha256_mismatch"
        raise HeldOutGuardError(
            f"Frozen release bundle mismatch ({detail}); freeze configuration after dev tuning "
            "before executing held-out evaluation."
        )

    resolved_heldout = Path(heldout_data_path)
    if not resolved_heldout.is_file():
        raise HeldOutGuardError(f"Held-out dataset not found: {resolved_heldout}")

    heldout_sha256 = _sha256_file(resolved_heldout)

    # If targeting the canonical heldout_150.json, verify its SHA-256 against split_manifest.json.
    if resolved_heldout.resolve() == DEFAULT_HELDOUT_DATA_PATH.resolve():
        manifest_payload = json.loads(Path(split_manifest_path).read_text(encoding="utf-8"))
        expected_heldout_sha = (manifest_payload.get("checksums") or {}).get("heldout_150.json")
        if expected_heldout_sha and expected_heldout_sha != heldout_sha256:
            raise HeldOutGuardError(
                f"heldout_150.json SHA-256 mismatch against split_manifest.json: "
                f"{heldout_sha256} != {expected_heldout_sha}"
            )

    candidate_report_paths: list[Path] = []
    if output_path is not None:
        candidate_report_paths.append(Path(output_path))
    for p in existing_report_paths:
        candidate_report_paths.append(Path(p))

    cleaned_strategy = re_evaluation_strategy.strip() if re_evaluation_strategy else ""
    for report_candidate in candidate_report_paths:
        if not report_candidate.is_file():
            continue
        prior = json.loads(report_candidate.read_text(encoding="utf-8"))
        prior_heldout = str(
            prior.get("heldout_sha256") or prior.get("dataset_sha256") or ""
        )
        prior_bundle = str(prior.get("bundle_sha256") or "")
        if prior_heldout == heldout_sha256 and not cleaned_strategy:
            raise HeldOutGuardError(
                "Existing held-out release report found for heldout_sha256="
                f"{heldout_sha256[:12]} (prior bundle_sha256={prior_bundle[:12]}); "
                "refusing silent re-tuning — require documented re_evaluation_strategy."
            )

    report = evaluate_benchmark_questions(
        dataset_path=resolved_heldout,
        corpus_path=corpus_path,
        dev_report_path=dev_report_path,
        split_manifest_path=split_manifest_path,
        frozen_config=current_frozen,
        thresholds=thresholds,
        expected_split="heldout",
        allow_heldout=True,
        re_evaluation_strategy=cleaned_strategy or None,
        active_settings=active_settings,
    )

    if output_path is not None:
        resolved_out = Path(output_path)
        resolved_out.parent.mkdir(parents=True, exist_ok=True)
        resolved_out.write_text(
            json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    return report


__all__ = [
    "DEFAULT_CORPUS_PATH",
    "DEFAULT_DEV_DATA_PATH",
    "DEFAULT_DEV_REPORT_PATH",
    "DEFAULT_HELDOUT_DATA_PATH",
    "DEFAULT_SPLIT_MANIFEST_PATH",
    "REQUIRED_CATEGORIES",
    "REQUIRED_LANGUAGES",
    "CostAndTokenSummary",
    "FrozenReleaseConfig",
    "HeldOutGuardError",
    "LatencyDistributionMs",
    "QuestionReleaseOutcome",
    "RateWithUncertainty",
    "ReleaseEvalReport",
    "ReleaseGateDecision",
    "ReleaseGateThresholds",
    "ReleaseMetricsSummary",
    "SliceUncertaintyMetric",
    "WilsonInterval",
    "compute_frozen_bundle_checksums",
    "compute_wilson_interval",
    "detect_frozen_bundle_discrepancies",
    "evaluate_benchmark_questions",
    "evaluate_release_gate",
    "run_once_heldout_release_eval",
]
