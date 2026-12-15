"""Unit tests for P01.S2.T3 (pinned lossless tokenizer) and P01.S2.T2 (multi-role readiness)."""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any, Literal

import pytest
from pydantic import BaseModel

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.chunking.tokenizer import (  # noqa: E402
    CL100K_CACHE_FILENAME,
    CL100K_CACHE_SHA256,
    PINNED_TOKENIZER_VERSION,
    LosslessCodePointSplitter,
    PinnedLosslessTokenizer,
    verify_cached_cl100k_asset,
    verify_cl100k_cache_file,
)
from app.config import Settings  # noqa: E402
from app.nvidia.schemas import RerankResult, sigmoid  # noqa: E402
from scripts.check_nvidia_readiness import (  # noqa: E402
    main as readiness_main,
    resolve_configured_roles,
    run_readiness_probe,
)

MULTISCRIPT_SAMPLES: dict[str, str] = {
    "english": "  WikiMe stores personal notes, tasks, and meeting summaries cleanly.\n",
    "devanagari_hindi": "नमस्ते दुनिया! कल सुबह १० बजे प्रोजेक्ट समीक्षा बैठक है। कृपया अपने नोट्स साझा करें।\n",
    "hinglish": "Yaar kal 10am pe client call hai, please roadmap & action-items share kar dena!",
    "accented_latin": "Café naïve résumé jalapeño — Crème brûlée costs €12.50 in Zürich.",
    "code": "def chunk_notes(text: str, limit: int = 400) -> list[str]:\n    return [text[i:i+limit] for i in range(0, len(text), limit)]\n",
    "emoji": "🚀🔥👨‍👩‍👧‍👦🇮🇳✨✅ — zero dropped code points! 🎉",
    "whitespace_and_specials": " \t\n  <|endoftext|>  \r\n  ",
}


class _SampleResponseSchema(BaseModel):
    title: str
    summary: str
    verified: bool


class _MockMultiRoleProvider:
    """Configurable mock ModelProvider for testing multi-role readiness probes."""

    def __init__(
        self,
        *,
        fail_role_model: str | None = None,
        wrong_embed_dim: int | None = None,
        rerank_as_probability: bool = False,
        leak_think_in_stream: bool = False,
    ) -> None:
        self.fail_role_model = fail_role_model
        self.wrong_embed_dim = wrong_embed_dim
        self.rerank_as_probability = rerank_as_probability
        self.leak_think_in_stream = leak_think_in_stream
        self.structured_calls: list[dict[str, Any]] = []
        self.stream_calls: list[dict[str, Any]] = []
        self.embed_calls: list[dict[str, Any]] = []
        self.rerank_calls: list[dict[str, Any]] = []

    async def generate_structured(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        response_model: type[BaseModel],
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        json_schema_name: str | None = None,
    ) -> BaseModel:
        self.structured_calls.append(
            {
                "model": model,
                "messages": list(messages),
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        )
        if self.fail_role_model and model == self.fail_role_model:
            raise RuntimeError(f"Simulated structured failure for {model}")
        content = str(messages[-1].get("content", ""))
        lang = "hi-en" if "Hinglish" in content else "en"
        return response_model.model_validate({"ok": True, "language": lang})

    async def stream_chat(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        enable_thinking: bool = False,
    ) -> AsyncIterator[str]:
        self.stream_calls.append(
            {
                "model": model,
                "messages": list(messages),
                "temperature": temperature,
                "max_tokens": max_tokens,
                "enable_thinking": enable_thinking,
            }
        )
        if self.fail_role_model and model == self.fail_role_model:
            raise RuntimeError(f"Simulated stream failure for {model}")
        if self.leak_think_in_stream:
            yield "<think>internal reasoning</think> ready"
            return
        content = str(messages[-1].get("content", ""))
        if "Hinglish" in content:
            yield "Haan, "
            yield "ready hai!"
        else:
            yield "ready"

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_type: Literal["passage", "query"],
        model: str | None = None,
    ) -> list[list[float]]:
        self.embed_calls.append(
            {
                "model": model,
                "input_type": input_type,
                "texts": list(texts),
            }
        )
        if self.fail_role_model and model == self.fail_role_model:
            raise RuntimeError(f"Simulated embedding failure for {model}")
        dim = self.wrong_embed_dim if self.wrong_embed_dim is not None else 2048
        return [[0.01] * dim for _ in texts]

    async def rerank_passages(
        self,
        query: str,
        passages: Sequence[str],
        *,
        model: str | None = None,
        top_n: int | None = None,
    ) -> list[RerankResult]:
        self.rerank_calls.append(
            {
                "model": model,
                "query": query,
                "passages": list(passages),
            }
        )
        if self.fail_role_model and model == self.fail_role_model:
            raise RuntimeError(f"Simulated rerank failure for {model}")
        if self.rerank_as_probability:
            results = [
                RerankResult(index=0, text=passages[0], raw_score=0.92, score=0.92),
                RerankResult(index=1, text=passages[1], raw_score=0.14, score=0.14),
            ]
        else:
            results = [
                RerankResult(index=0, text=passages[0], raw_score=3.4, score=sigmoid(3.4)),
                RerankResult(index=1, text=passages[1], raw_score=-1.8, score=sigmoid(-1.8)),
            ]
        return results[:top_n] if top_n is not None else results


@pytest.mark.parametrize("name,sample", list(MULTISCRIPT_SAMPLES.items()))
@pytest.mark.parametrize("max_tokens", [1, 2, 3, 4, 8, 16])
def test_lossless_codepoint_splitter_exact_roundtrip(
    name: str, sample: str, max_tokens: int
) -> None:
    splitter = LosslessCodePointSplitter()
    parts = splitter.split_text_lossless(sample, max_tokens)
    assert "".join(parts) == sample, f"Round-trip failed for {name} with max_tokens={max_tokens}"
    assert splitter.count_tokens(sample) >= len(sample)
    if max_tokens >= 4:
        assert all(splitter.count_tokens(p) <= max_tokens for p in parts)


@pytest.mark.parametrize("name,sample", list(MULTISCRIPT_SAMPLES.items()))
@pytest.mark.parametrize("max_tokens", [1, 2, 3, 5, 12])
def test_pinned_tokenizer_exact_roundtrip_cached_and_fallback(
    name: str, sample: str, max_tokens: int, tmp_path: Path
) -> None:
    # Fallback mode (empty local cache dir -> never makes network calls)
    fallback_tok = PinnedLosslessTokenizer(cache_dir=tmp_path)
    assert fallback_tok.using_fallback is True
    assert fallback_tok.backend == "lossless_codepoint_fallback"
    assert fallback_tok.version == PINNED_TOKENIZER_VERSION
    fallback_parts = fallback_tok.split_text_lossless(sample, max_tokens)
    assert "".join(fallback_parts) == sample, f"Fallback round-trip failed for {name}"

    # Default local environment (uses cached cl100k_base if available, else fallback)
    tok = PinnedLosslessTokenizer()
    assert tok.version == PINNED_TOKENIZER_VERSION
    parts = tok.split_text_lossless(sample, max_tokens)
    assert "".join(parts) == sample, f"Tokenizer round-trip failed for {name}"
    assert tok.count_tokens(sample) >= 1

    # Conservative property: fallback never underestimates cl100k_base tokens
    if not tok.using_fallback:
        assert fallback_tok.count_tokens(sample) >= tok.count_tokens(sample)


def test_pinned_tokenizer_empty_and_invalid_inputs() -> None:
    splitter = LosslessCodePointSplitter()
    tok = PinnedLosslessTokenizer(allow_cached_tiktoken=False)

    assert splitter.count_tokens("") == 0
    assert splitter.split_text_lossless("", 10) == []
    assert tok.count_tokens("") == 0
    assert tok.split_text_lossless("", 10) == []

    with pytest.raises(ValueError, match="max_tokens must be >= 1"):
        splitter.split_text_lossless("abc", 0)
    with pytest.raises(ValueError, match="max_tokens must be >= 1"):
        tok.split_text_lossless("abc", 0)


def test_payload_budget_estimation_and_fitting(tmp_path: Path) -> None:
    tok = PinnedLosslessTokenizer(cache_dir=tmp_path)
    messages = [
        {"role": "system", "content": "Answer strictly from evidence."},
        {"role": "user", "content": "Kal meeting 10am pe hai — notes share karo."},
    ]

    msg_only = tok.estimate_payload_tokens(messages)
    schema_overhead = tok.estimate_schema_tokens(_SampleResponseSchema)
    with_schema_and_reserve = tok.estimate_payload_tokens(
        messages,
        response_model=_SampleResponseSchema,
        output_reserve=256,
    )
    explicit_schema = tok.estimate_payload_tokens(
        messages,
        schema_tokens=schema_overhead,
        output_reserve=256,
    )

    assert schema_overhead > 0
    assert with_schema_and_reserve == msg_only + schema_overhead + 256
    assert explicit_schema == with_schema_and_reserve

    assert tok.fits_budget(
        messages,
        context_limit=with_schema_and_reserve,
        schema_tokens=schema_overhead,
        output_reserve=256,
    )
    assert not tok.fits_budget(
        messages,
        context_limit=with_schema_and_reserve - 1,
        schema_tokens=schema_overhead,
        output_reserve=256,
    )

    with pytest.raises(ValueError, match="context_limit must be >= 1"):
        tok.fits_budget(messages, context_limit=0)


def test_cl100k_sha256_verification_helper(tmp_path: Path) -> None:
    missing = verify_cached_cl100k_asset(cache_dir=tmp_path)
    assert missing.verified is False
    assert missing.sha256 is None

    asset_path = tmp_path / CL100K_CACHE_FILENAME
    asset_path.write_bytes(b"corrupted-tiktoken-cache-bytes")
    corrupt = verify_cl100k_cache_file(asset_path)
    assert corrupt.verified is False
    assert corrupt.sha256 == hashlib.sha256(b"corrupted-tiktoken-cache-bytes").hexdigest()
    assert "SHA-256 mismatch" in (corrupt.error or "")

    # Corrupted cache must force fallback instead of trusting corrupt bytes or hitting network
    tok_corrupt = PinnedLosslessTokenizer(cache_dir=tmp_path)
    assert tok_corrupt.using_fallback is True
    assert tok_corrupt.asset_status.verified is False

    # If a valid cached cl100k_base asset exists locally, verify positive SHA-256 match
    local_status = verify_cached_cl100k_asset()
    if local_status.cache_path is not None and local_status.verified:
        assert local_status.sha256 == CL100K_CACHE_SHA256
        tok_cached = PinnedLosslessTokenizer(cache_dir=Path(local_status.cache_path).parent)
        assert tok_cached.using_fallback is False
        assert tok_cached.backend == "tiktoken_cl100k_base"


def test_requirements_and_dockerfile_pin_tokenizer_assets() -> None:
    reqs = (_SERVICE_ROOT / "requirements.txt").read_text(encoding="utf-8")
    dockerfile = (_SERVICE_ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "tiktoken==0.14.0" in reqs
    assert CL100K_CACHE_FILENAME in dockerfile
    assert CL100K_CACHE_SHA256 in dockerfile
    assert "/opt/tiktoken-cache" in dockerfile
    assert f'WIKIME_TOKENIZER_VERSION="{PINNED_TOKENIZER_VERSION}"' in dockerfile


def test_resolve_configured_roles_supports_optional_query_and_verify_models() -> None:
    cfg = Settings(_env_file=None)
    roles = dict(resolve_configured_roles(cfg))
    assert set(roles) == {
        "STRUCTURE_MODEL",
        "CONFLICT_MODEL",
        "QUERY_MODEL",
        "VERIFY_MODEL",
        "ANSWER_MODEL",
        "INTENT_CLASSIFIER_MODEL",
        "EVERYDAY_MODEL",
        "REASONING_MODEL",
        "EMBEDDING_MODEL",
        "RERANK_MODEL",
    }
    assert roles["QUERY_MODEL"] == (getattr(cfg, "QUERY_MODEL", "") or cfg.ANSWER_MODEL)
    assert roles["VERIFY_MODEL"] == (getattr(cfg, "VERIFY_MODEL", "") or cfg.ANSWER_MODEL)

    class _V2Settings(Settings):
        QUERY_MODEL: str = "nvidia/custom-query-model"
        VERIFY_MODEL: str = "nvidia/custom-verify-model"

    v2_cfg = _V2Settings(_env_file=None)
    v2_roles = dict(resolve_configured_roles(v2_cfg))
    assert v2_roles["QUERY_MODEL"] == "nvidia/custom-query-model"
    assert v2_roles["VERIFY_MODEL"] == "nvidia/custom-verify-model"


@pytest.mark.asyncio
async def test_readiness_probe_all_10_roles_english_and_hinglish_success() -> None:
    class _V2Settings(Settings):
        QUERY_MODEL: str = "nvidia/query-model-v2"
        VERIFY_MODEL: str = "nvidia/verify-model-v2"

    cfg = _V2Settings(_env_file=None, NVIDIA_API_KEY="nvapi-test-secret-do-not-leak")
    provider = _MockMultiRoleProvider()
    report = await run_readiness_probe(cfg, provider=provider)

    assert report["configured"] is True
    assert report["skipped"] is False
    assert report["all_ok"] is True
    assert report["embedding_dimension"] == cfg.EMBEDDING_DIMENSION
    assert report["tokenizer"]["version"] == PINNED_TOKENIZER_VERSION
    assert report["tokenizer"]["lossless_roundtrip_ok"] is True
    assert report["limits"]["measured_max_probe_payload_tokens"] > 0

    roles_by_name = {item["role"]: item for item in report["roles"]}
    assert set(roles_by_name) == {
        "STRUCTURE_MODEL",
        "CONFLICT_MODEL",
        "QUERY_MODEL",
        "VERIFY_MODEL",
        "ANSWER_MODEL",
        "INTENT_CLASSIFIER_MODEL",
        "EVERYDAY_MODEL",
        "REASONING_MODEL",
        "EMBEDDING_MODEL",
        "RERANK_MODEL",
    }
    assert all(item["ok"] is True for item in report["roles"])

    # Structured roles verified English + Hinglish with json_schema & enable_thinking=False
    for struct_role in ("STRUCTURE_MODEL", "CONFLICT_MODEL", "QUERY_MODEL", "VERIFY_MODEL"):
        caps = roles_by_name[struct_role]["capabilities"]
        assert caps["json_schema_supported"] is True
        assert caps["enable_thinking"] is False
        assert caps["scripts_tested"] == ["en", "hi-en"]
        assert caps["english_ok"] is True
        assert caps["hinglish_ok"] is True

    # Answer role streamed both scripts with enable_thinking=False
    ans_caps = roles_by_name["ANSWER_MODEL"]["capabilities"]
    assert ans_caps["streaming"] is True
    assert ans_caps["enable_thinking"] is False
    assert ans_caps["thinking_tag_leak"] is False
    assert ans_caps["english_ok"] is True
    assert ans_caps["hinglish_ok"] is True

    # Embedding role tested both passage & query
    emb_caps = roles_by_name["EMBEDDING_MODEL"]["capabilities"]
    assert emb_caps["tested_input_types"] == ["passage", "query"]
    assert emb_caps["observed_dimension"] == 2048
    assert emb_caps["passage_ok"] is True
    assert emb_caps["query_ok"] is True

    # Rerank role recorded logit format and both script checks
    rerank_caps = roles_by_name["RERANK_MODEL"]["capabilities"]
    assert rerank_caps["score_format"] == "logit"
    assert rerank_caps["english_ok"] is True
    assert rerank_caps["hinglish_ok"] is True

    # Secret must never appear anywhere in report JSON
    assert "nvapi-test-secret-do-not-leak" not in json.dumps(report)


@pytest.mark.asyncio
async def test_readiness_probe_records_probability_rerank_format() -> None:
    cfg = Settings(_env_file=None, NVIDIA_API_KEY="nvapi-test-key")
    provider = _MockMultiRoleProvider(rerank_as_probability=True)
    report = await run_readiness_probe(cfg, provider=provider)

    assert report["all_ok"] is True
    rerank = next(r for r in report["roles"] if r["role"] == "RERANK_MODEL")
    assert rerank["capabilities"]["score_format"] == "score"


@pytest.mark.asyncio
async def test_readiness_probe_blocks_on_role_failure_without_fallback() -> None:
    class _V2Settings(Settings):
        QUERY_MODEL: str = "nvidia/query-model-v2"
        VERIFY_MODEL: str = "nvidia/verify-model-v2"

    cfg = _V2Settings(_env_file=None, NVIDIA_API_KEY="nvapi-test-key")
    provider = _MockMultiRoleProvider(
        fail_role_model="nvidia/verify-model-v2",
        wrong_embed_dim=1024,
    )
    report = await run_readiness_probe(cfg, provider=provider)

    assert report["all_ok"] is False
    roles_by_name = {item["role"]: item for item in report["roles"]}
    assert roles_by_name["VERIFY_MODEL"]["ok"] is False
    assert roles_by_name["VERIFY_MODEL"]["capabilities"]["fallback_attempted"] is False
    assert roles_by_name["EMBEDDING_MODEL"]["ok"] is False
    assert roles_by_name["EMBEDDING_MODEL"]["capabilities"]["fallback_attempted"] is False

    # Verify VERIFY_MODEL was attempted once and never retried with ANSWER_MODEL
    verify_calls = [c for c in provider.structured_calls if c["model"] == "nvidia/verify-model-v2"]
    assert len(verify_calls) == 1


def test_readiness_cli_require_key_exits_nonzero_on_skip_and_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.setattr(
        "scripts.check_nvidia_readiness.Settings",
        lambda: Settings(_env_file=None, NVIDIA_API_KEY=""),
    )
    assert readiness_main([]) == 0
    assert readiness_main(["--require-key"]) == 1
    captured = capsys.readouterr().out
    assert "QUERY_MODEL" in captured
    assert "VERIFY_MODEL" in captured

    async def _failing_probe() -> dict[str, Any]:
        return {"skipped": False, "all_ok": False, "roles": []}

    monkeypatch.setattr("scripts.check_nvidia_readiness.run_readiness_probe", _failing_probe)
    assert readiness_main(["--require-key"]) == 1

    async def _passing_probe() -> dict[str, Any]:
        return {"skipped": False, "all_ok": True, "roles": []}

    monkeypatch.setattr("scripts.check_nvidia_readiness.run_readiness_probe", _passing_probe)
    assert readiness_main(["--require-key"]) == 0
