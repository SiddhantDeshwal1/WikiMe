"""Unit tests for Phase 1 Stage 1.1 (P01.S1.T4) v2 feature gating and budget validation."""

from __future__ import annotations

import inspect
import sys
import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.config import Settings  # noqa: E402
from app.main import (  # noqa: E402
    IngestRecheckRequest,
    MergeDraftRequest,
    RagStreamRequest,
    SemanticSearchRequest,
)


def test_v2_feature_flag_and_locked_budget_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default AI configuration keeps v2 disabled and matches AI_PLAN locked budget defaults."""
    for env_name in (
        "KNOWLEDGE_ACCURACY_V2_ENABLED",
        "KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES",
        "MAX_SOURCE_CHARS",
        "MAX_EXTRACTED_CHARS",
        "CHUNK_TARGET_TOKENS",
        "CHUNK_HARD_MAX_TOKENS",
        "CHUNK_OVERLAP_TOKENS",
        "MAX_SUBQUESTIONS",
        "MAX_RETRIEVAL_VARIANTS",
        "MAX_CORRECTIVE_ROUNDS",
        "MAX_CORRECTIVE_QUERIES",
        "DENSE_CANDIDATES_PER_VARIANT",
        "LEXICAL_CANDIDATES_PER_VARIANT",
        "IDENTIFIER_CANDIDATES_PER_VARIANT",
        "SUMMARY_CANDIDATES_PER_VARIANT",
        "CHILD_CANDIDATES_PER_SUMMARY",
        "RRF_K",
        "MAX_RERANK_CANDIDATES",
        "MAX_EVIDENCE_PASSAGES",
        "MAX_EVIDENCE_TOKENS",
        "MAX_JSON_FORMAT_REPAIRS",
        "MAX_ANSWER_SEMANTIC_REPAIRS",
    ):
        monkeypatch.delenv(env_name, raising=False)

    cfg = Settings(_env_file=None)
    assert cfg.KNOWLEDGE_ACCURACY_V2_ENABLED is False
    assert cfg.KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES == ""
    assert cfg.knowledge_accuracy_v2_allowed_workspace_set == frozenset()

    assert cfg.MAX_SOURCE_CHARS == 200_000
    assert cfg.MAX_EXTRACTED_CHARS == 200_000
    assert cfg.CHUNK_TARGET_TOKENS == 400
    assert cfg.CHUNK_HARD_MAX_TOKENS == 600
    assert cfg.CHUNK_OVERLAP_TOKENS == 50
    assert cfg.MAX_SUBQUESTIONS == 3
    assert cfg.MAX_RETRIEVAL_VARIANTS == 4
    assert cfg.MAX_CORRECTIVE_ROUNDS == 1
    assert cfg.MAX_CORRECTIVE_QUERIES == 2
    assert cfg.DENSE_CANDIDATES_PER_VARIANT == 40
    assert cfg.LEXICAL_CANDIDATES_PER_VARIANT == 40
    assert cfg.IDENTIFIER_CANDIDATES_PER_VARIANT == 20
    assert cfg.SUMMARY_CANDIDATES_PER_VARIANT == 5
    assert cfg.CHILD_CANDIDATES_PER_SUMMARY == 8
    assert cfg.RRF_K == 60
    assert cfg.MAX_RERANK_CANDIDATES == 80
    assert cfg.MAX_EVIDENCE_PASSAGES == 12
    assert cfg.MAX_EVIDENCE_TOKENS == 10_000
    assert cfg.MAX_JSON_FORMAT_REPAIRS == 1
    assert cfg.MAX_ANSWER_SEMANTIC_REPAIRS == 1


def test_max_source_chars_backwards_compat_with_max_extracted_chars() -> None:
    """MAX_EXTRACTED_CHARS and MAX_SOURCE_CHARS remain synchronized when one is configured."""
    from_extracted = Settings(_env_file=None, MAX_EXTRACTED_CHARS=120_000)
    assert from_extracted.MAX_EXTRACTED_CHARS == 120_000
    assert from_extracted.MAX_SOURCE_CHARS == 120_000

    from_source = Settings(_env_file=None, MAX_SOURCE_CHARS=150_000)
    assert from_source.MAX_SOURCE_CHARS == 150_000
    assert from_source.MAX_EXTRACTED_CHARS == 150_000

    with pytest.raises(ValidationError, match="MAX_SOURCE_CHARS"):
        Settings(_env_file=None, MAX_SOURCE_CHARS=150_000, MAX_EXTRACTED_CHARS=120_000)


def test_v2_workspace_allowlist_isolation() -> None:
    """Master flag and workspace UUID allowlist enforce deterministic isolation."""
    ws_allowed_1 = uuid.UUID("11111111-1111-4111-8111-111111111111")
    ws_allowed_2 = uuid.UUID("22222222-2222-4222-8222-222222222222")
    ws_other = uuid.UUID("33333333-3333-4333-8333-333333333333")

    disabled_cfg = Settings(
        _env_file=None,
        KNOWLEDGE_ACCURACY_V2_ENABLED=False,
        KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES=str(ws_allowed_1),
    )
    assert disabled_cfg.is_accuracy_v2_enabled_for_workspace(ws_allowed_1) is False
    assert disabled_cfg.is_accuracy_v2_enabled_for_workspace(ws_other) is False

    open_cfg = Settings(
        _env_file=None,
        KNOWLEDGE_ACCURACY_V2_ENABLED=True,
        KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES="",
    )
    assert open_cfg.is_accuracy_v2_enabled_for_workspace(ws_allowed_1) is True
    assert open_cfg.is_accuracy_v2_enabled_for_workspace(str(ws_other)) is True
    assert open_cfg.is_accuracy_v2_enabled_for_workspace(None) is False
    assert open_cfg.is_accuracy_v2_enabled_for_workspace("not-a-uuid") is False

    gated_cfg = Settings(
        _env_file=None,
        KNOWLEDGE_ACCURACY_V2_ENABLED=True,
        KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES=f" {ws_allowed_1} , {str(ws_allowed_2).upper()} ",
    )
    assert gated_cfg.knowledge_accuracy_v2_allowed_workspace_set == frozenset(
        {ws_allowed_1, ws_allowed_2}
    )
    assert gated_cfg.is_accuracy_v2_enabled_for_workspace(ws_allowed_1) is True
    assert gated_cfg.is_accuracy_v2_enabled_for_workspace(str(ws_allowed_1).upper()) is True
    assert gated_cfg.is_accuracy_v2_enabled_for_workspace(ws_allowed_2) is True
    assert gated_cfg.is_accuracy_v2_enabled_for_workspace(ws_other) is False
    assert gated_cfg.is_accuracy_v2_enabled_for_workspace(None) is False
    assert gated_cfg.is_accuracy_v2_enabled_for_workspace("") is False
    assert gated_cfg.is_accuracy_v2_enabled_for_workspace("invalid-uuid") is False


@pytest.mark.parametrize(
    "raw_allowlist",
    [
        "not-a-uuid",
        "11111111-1111-4111-8111-111111111111,bad-entry",
        "12345",
    ],
)
def test_invalid_workspace_allowlist_uuid_fails_startup(raw_allowlist: str) -> None:
    """Malformed UUIDs in KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES fail Settings startup."""
    with pytest.raises(ValidationError, match="KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES"):
        Settings(_env_file=None, KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES=raw_allowlist)


@pytest.mark.parametrize(
    ("overrides", "error_pattern"),
    [
        ({"CHUNK_TARGET_TOKENS": 700, "CHUNK_HARD_MAX_TOKENS": 600}, "CHUNK_TARGET_TOKENS"),
        ({"CHUNK_TARGET_TOKENS": 400, "CHUNK_OVERLAP_TOKENS": 400}, "CHUNK_OVERLAP_TOKENS"),
        ({"CHUNK_TARGET_TOKENS": 400, "CHUNK_OVERLAP_TOKENS": 450}, "CHUNK_OVERLAP_TOKENS"),
        ({"MAX_EVIDENCE_PASSAGES": 20, "MAX_RERANK_CANDIDATES": 10}, "MAX_EVIDENCE_PASSAGES"),
        ({"MAX_SOURCE_CHARS": 0}, "MAX_SOURCE_CHARS"),
        ({"MAX_EXTRACTED_CHARS": 0}, "MAX_EXTRACTED_CHARS"),
        ({"CHUNK_TARGET_TOKENS": 0}, "CHUNK_TARGET_TOKENS"),
        ({"CHUNK_HARD_MAX_TOKENS": 0}, "CHUNK_HARD_MAX_TOKENS"),
        ({"CHUNK_OVERLAP_TOKENS": -1}, "CHUNK_OVERLAP_TOKENS"),
        ({"MAX_SUBQUESTIONS": 0}, "MAX_SUBQUESTIONS"),
        ({"MAX_RETRIEVAL_VARIANTS": 0}, "MAX_RETRIEVAL_VARIANTS"),
        ({"MAX_CORRECTIVE_ROUNDS": -1}, "MAX_CORRECTIVE_ROUNDS"),
        ({"MAX_CORRECTIVE_QUERIES": 0}, "MAX_CORRECTIVE_QUERIES"),
        ({"DENSE_CANDIDATES_PER_VARIANT": 0}, "DENSE_CANDIDATES_PER_VARIANT"),
        ({"LEXICAL_CANDIDATES_PER_VARIANT": 0}, "LEXICAL_CANDIDATES_PER_VARIANT"),
        ({"IDENTIFIER_CANDIDATES_PER_VARIANT": 0}, "IDENTIFIER_CANDIDATES_PER_VARIANT"),
        ({"SUMMARY_CANDIDATES_PER_VARIANT": 0}, "SUMMARY_CANDIDATES_PER_VARIANT"),
        ({"CHILD_CANDIDATES_PER_SUMMARY": 0}, "CHILD_CANDIDATES_PER_SUMMARY"),
        ({"RRF_K": 0}, "RRF_K"),
        ({"MAX_RERANK_CANDIDATES": 0}, "MAX_RERANK_CANDIDATES"),
        ({"MAX_EVIDENCE_PASSAGES": 0}, "MAX_EVIDENCE_PASSAGES"),
        ({"MAX_EVIDENCE_TOKENS": 0}, "MAX_EVIDENCE_TOKENS"),
        ({"MAX_JSON_FORMAT_REPAIRS": -1}, "MAX_JSON_FORMAT_REPAIRS"),
        ({"MAX_JSON_FORMAT_REPAIRS": 99}, "MAX_JSON_FORMAT_REPAIRS"),
        ({"MAX_ANSWER_SEMANTIC_REPAIRS": -1}, "MAX_ANSWER_SEMANTIC_REPAIRS"),
        ({"MAX_ANSWER_SEMANTIC_REPAIRS": 99}, "MAX_ANSWER_SEMANTIC_REPAIRS"),
    ],
)
def test_invalid_v2_budgets_fail_startup(
    overrides: dict[str, int], error_pattern: str
) -> None:
    """Inconsistent or out-of-bounds v2 retrieval/chunking/repair budgets fail validation."""
    with pytest.raises(ValidationError, match=error_pattern):
        Settings(_env_file=None, **overrides)


def test_internal_request_schemas_have_no_v2_routing_override() -> None:
    """Internal AI request schemas expose no v2 routing override."""
    override_keys = {
        "knowledge_accuracy_v2_enabled",
        "accuracy_v2",
        "use_v2",
        "v2",
        "pipeline_version",
        "rag_version",
    }

    for model_cls in (
        RagStreamRequest,
        IngestRecheckRequest,
        MergeDraftRequest,
        SemanticSearchRequest,
    ):
        field_names = set(model_cls.model_fields.keys())
        assert field_names.isdisjoint(override_keys)
        for name in field_names:
            assert "v2" not in name.lower()

    rag_req = RagStreamRequest.model_validate(
        {
            "workspace_id": str(uuid.uuid4()),
            "user_id": str(uuid.uuid4()),
            "query": "test",
            "knowledge_accuracy_v2_enabled": True,
            "accuracy_v2": True,
            "use_v2": True,
        }
    )
    assert set(rag_req.model_dump().keys()).isdisjoint(override_keys)

    sig = inspect.signature(Settings.is_accuracy_v2_enabled_for_workspace)
    assert list(sig.parameters.keys()) == ["self", "workspace_id"]


def test_query_and_verify_models_inherit_answer_model_and_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """QUERY_MODEL and VERIFY_MODEL inherit ANSWER_MODEL when blank and support explicit overrides."""
    for key in (
        "STRUCTURE_MODEL",
        "CONFLICT_MODEL",
        "QUERY_MODEL",
        "ANSWER_MODEL",
        "VERIFY_MODEL",
        "RERANK_SCORE_FORMAT",
    ):
        monkeypatch.delenv(key, raising=False)

    inherited = Settings(_env_file=None, ANSWER_MODEL="custom/answer-v2")
    assert inherited.QUERY_MODEL == "custom/answer-v2"
    assert inherited.VERIFY_MODEL == "custom/answer-v2"
    assert inherited.RERANK_SCORE_FORMAT == "logit"
    roles = inherited.model_roles()
    assert roles.answer_model == "custom/answer-v2"
    assert roles.query_model == "custom/answer-v2"
    assert roles.verify_model == "custom/answer-v2"

    # Whitespace-only values also inherit ANSWER_MODEL cleanly
    blank = Settings(
        _env_file=None,
        ANSWER_MODEL="custom/answer-v2",
        QUERY_MODEL="   ",
        VERIFY_MODEL="",
    )
    assert blank.QUERY_MODEL == "custom/answer-v2"
    assert blank.VERIFY_MODEL == "custom/answer-v2"
    assert blank.model_roles().query_model == "custom/answer-v2"
    assert blank.model_roles().verify_model == "custom/answer-v2"

    overridden = Settings(
        _env_file=None,
        ANSWER_MODEL="custom/answer-v2",
        QUERY_MODEL="custom/query-fast",
        VERIFY_MODEL="custom/verify-strict",
        RERANK_SCORE_FORMAT="probability",
    )
    assert overridden.QUERY_MODEL == "custom/query-fast"
    assert overridden.VERIFY_MODEL == "custom/verify-strict"
    assert overridden.RERANK_SCORE_FORMAT == "probability"
    overridden_roles = overridden.model_roles()
    assert overridden_roles.query_model == "custom/query-fast"
    assert overridden_roles.verify_model == "custom/verify-strict"

    with pytest.raises(ValidationError, match="RERANK_SCORE_FORMAT"):
        Settings(_env_file=None, RERANK_SCORE_FORMAT="invalid-format")  # type: ignore[arg-type]
