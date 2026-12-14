"""Unit tests for Phase 1 Stage 1.1 (P01.S1.T4) v2 feature gating and budget validation."""

from __future__ import annotations

import inspect
import uuid

import pytest
from pydantic import ValidationError

from app.chat.schemas import ChatRequest
from app.config import Settings, validate_runtime_settings
from app.knowledge.schemas import (
    ConfirmIngestRequest,
    ConflictResolveRequest,
    DiscardIngestRequest,
    PatchIngestRequest,
)


def test_v2_feature_flag_and_locked_budget_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default configuration keeps v2 disabled and matches AI_PLAN locked budget defaults."""
    for env_name in (
        "KNOWLEDGE_ACCURACY_V2_ENABLED",
        "KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES",
        "MAX_SOURCE_CHARS",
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

    validate_runtime_settings(
        Settings(
            _env_file=None,
            ENVIRONMENT="development",
        )
    )


def test_v2_workspace_allowlist_isolation() -> None:
    """Master flag and workspace UUID allowlist enforce deterministic isolation."""
    ws_allowed_1 = uuid.UUID("11111111-1111-4111-8111-111111111111")
    ws_allowed_2 = uuid.UUID("22222222-2222-4222-8222-222222222222")
    ws_other = uuid.UUID("33333333-3333-4333-8333-333333333333")

    # Master flag False keeps v2 disabled even when workspace is allowlisted
    disabled_cfg = Settings(
        _env_file=None,
        KNOWLEDGE_ACCURACY_V2_ENABLED=False,
        KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES=str(ws_allowed_1),
    )
    assert disabled_cfg.is_accuracy_v2_enabled_for_workspace(ws_allowed_1) is False
    assert disabled_cfg.is_accuracy_v2_enabled_for_workspace(ws_other) is False

    # Master flag True with empty allowlist enables all valid workspaces (mirrors KNOWLEDGE_RAG_ALLOWED_EMAILS)
    open_cfg = Settings(
        _env_file=None,
        KNOWLEDGE_ACCURACY_V2_ENABLED=True,
        KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES="",
    )
    assert open_cfg.is_accuracy_v2_enabled_for_workspace(ws_allowed_1) is True
    assert open_cfg.is_accuracy_v2_enabled_for_workspace(str(ws_other)) is True
    assert open_cfg.is_accuracy_v2_enabled_for_workspace(None) is False
    assert open_cfg.is_accuracy_v2_enabled_for_workspace("not-a-uuid") is False

    # Master flag True with explicit allowlist permits only listed workspace UUIDs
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
    assert gated_cfg.is_accuracy_v2_enabled_for_workspace(str(ws_other)) is False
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

    mutated = Settings.model_construct(
        KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES=raw_allowlist,
        CHUNK_TARGET_TOKENS=400,
        CHUNK_HARD_MAX_TOKENS=600,
        CHUNK_OVERLAP_TOKENS=50,
        MAX_EVIDENCE_PASSAGES=12,
        MAX_RERANK_CANDIDATES=80,
        JWT_ALGORITHM="HS256",
        ENVIRONMENT="development",
    )
    with pytest.raises(ValueError, match="KNOWLEDGE_ACCURACY_V2_ALLOWED_WORKSPACES"):
        validate_runtime_settings(mutated)


@pytest.mark.parametrize(
    ("overrides", "error_pattern"),
    [
        ({"CHUNK_TARGET_TOKENS": 700, "CHUNK_HARD_MAX_TOKENS": 600}, "CHUNK_TARGET_TOKENS"),
        ({"CHUNK_TARGET_TOKENS": 400, "CHUNK_OVERLAP_TOKENS": 400}, "CHUNK_OVERLAP_TOKENS"),
        ({"CHUNK_TARGET_TOKENS": 400, "CHUNK_OVERLAP_TOKENS": 450}, "CHUNK_OVERLAP_TOKENS"),
        ({"MAX_EVIDENCE_PASSAGES": 20, "MAX_RERANK_CANDIDATES": 10}, "MAX_EVIDENCE_PASSAGES"),
        ({"MAX_SOURCE_CHARS": 0}, "MAX_SOURCE_CHARS"),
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


def test_request_schemas_have_no_v2_routing_override() -> None:
    """Public chat and knowledge request schemas expose no user-controlled v2 routing flag."""
    override_keys = {
        "knowledge_accuracy_v2_enabled",
        "accuracy_v2",
        "use_v2",
        "v2",
        "pipeline_version",
        "rag_version",
    }

    request_models = [
        ChatRequest,
        PatchIngestRequest,
        ConfirmIngestRequest,
        DiscardIngestRequest,
        ConflictResolveRequest,
    ]
    for model_cls in request_models:
        field_names = set(model_cls.model_fields.keys())
        assert field_names.isdisjoint(override_keys)
        for name in field_names:
            assert "v2" not in name.lower()

    # Unknown override keys submitted in a payload are never accepted into validated DTOs
    chat_req = ChatRequest.model_validate(
        {
            "query": "test",
            "knowledge_accuracy_v2_enabled": True,
            "accuracy_v2": True,
            "use_v2": True,
            "pipeline_version": "v2",
        }
    )
    assert set(chat_req.model_dump().keys()).isdisjoint(override_keys)

    sig = inspect.signature(Settings.is_accuracy_v2_enabled_for_workspace)
    assert list(sig.parameters.keys()) == ["self", "workspace_id"]
