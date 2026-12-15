"""Unit and resilience tests for NVIDIA model adapters and readiness probe."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.config import Settings  # noqa: E402
from app.nvidia import (  # noqa: E402
    ChatUsage,
    NvidiaAuthError,
    NvidiaChatAdapter,
    NvidiaEmbeddingAdapter,
    NvidiaHttpClient,
    NvidiaModelProvider,
    NvidiaRateLimitError,
    NvidiaRerankAdapter,
    NvidiaUpstreamError,
    StructuredOutputError,
    StructuredTruncationError,
    parse_bounded_json_response,
    parse_retry_after,
    sigmoid,
    strip_thinking_and_fences,
)
from scripts.check_nvidia_readiness import run_readiness_probe  # noqa: E402


class _DemoSchema(BaseModel):
    title: str
    score: int


def test_settings_defaults_and_independent_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STRUCTURE_MODEL", "custom/struct-model")
    monkeypatch.setenv("CONFLICT_MODEL", "custom/conflict-model")
    monkeypatch.setenv("ANSWER_MODEL", "custom/answer-model")
    monkeypatch.setenv("EMBEDDING_MODEL", "custom/embed-model")
    monkeypatch.setenv("RERANK_MODEL", "custom/rerank-model")

    cfg = Settings(_env_file=None)
    assert cfg.STRUCTURE_MODEL == "custom/struct-model"
    assert cfg.CONFLICT_MODEL == "custom/conflict-model"
    assert cfg.ANSWER_MODEL == "custom/answer-model"
    assert cfg.EMBEDDING_MODEL == "custom/embed-model"
    assert cfg.RERANK_MODEL == "custom/rerank-model"
    assert cfg.EMBEDDING_DIMENSION == 2048
    assert cfg.QDRANT_COLLECTION_NAME == "wikime_memories_v1_2048"
    assert cfg.AI_MAX_CONCURRENT_PROVIDER_REQUESTS == 2
    assert cfg.WORKER_CONCURRENCY == 1
    assert cfg.RERANK_RELEVANCE_THRESHOLD == 0.35
    assert cfg.MAX_EXTRACTED_CHARS == 200_000
    assert cfg.MAX_PDF_PAGES == 100


def test_parse_retry_after_numeric_and_http_date() -> None:
    now = datetime(2026, 12, 10, 8, 0, 0, tzinfo=timezone.utc)
    assert parse_retry_after("3.5", now=now) == 3.5
    assert parse_retry_after("-2", now=now) == 0.0
    assert parse_retry_after("999", now=now, max_delay_seconds=30.0) == 30.0

    target = now + timedelta(seconds=12)
    http_date = target.strftime("%a, %d %b %Y %H:%M:%S GMT")
    assert parse_retry_after(http_date, now=now) == pytest.approx(12.0, abs=1.0)
    assert parse_retry_after("invalid-date", now=now) is None


@pytest.mark.asyncio
async def test_client_concurrency_semaphore_caps_in_flight() -> None:
    in_flight = 0
    max_observed = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, max_observed
        in_flight += 1
        max_observed = max(max_observed, in_flight)
        await asyncio.sleep(0.03)
        in_flight -= 1
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(
            api_key="nvapi-test-secret-key",
            max_concurrent_requests=2,
            http_client=async_client,
        )
        results = await asyncio.gather(
            *(client.post_json("chat/completions", {"i": i}) for i in range(6))
        )

    assert len(results) == 6
    assert max_observed <= 2


@pytest.mark.asyncio
async def test_client_retries_429_with_retry_after_and_5xx_and_no_secret_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    attempts = 0
    sleep_delays: list[float] = []
    now = datetime(2026, 12, 10, 8, 0, 0, tzinfo=timezone.utc)

    async def fake_sleep(delay: float) -> None:
        sleep_delays.append(delay)

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert request.headers["Authorization"] == "Bearer nvapi-super-secret"
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "4"}, json={"err": "rate"})
        if attempts == 2:
            future_hdr = (now + timedelta(seconds=7)).strftime("%a, %d %b %Y %H:%M:%S GMT")
            return httpx.Response(429, headers={"Retry-After": future_hdr}, json={"err": "rate"})
        if attempts == 3:
            return httpx.Response(503, json={"err": "unavailable"})
        return httpx.Response(200, json={"status": "ok"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(
            api_key="nvapi-super-secret",
            max_retries=3,
            http_client=async_client,
            sleep_fn=fake_sleep,
            now_fn=lambda: now,
            jitter_fn=lambda _: 0.25,
        )
        data = await client.post_json("chat/completions", {"secret_doc": "PRIVATE_USER_BODY_TEXT"})

    assert data == {"status": "ok"}
    assert attempts == 4
    assert sleep_delays[0] == pytest.approx(4.25)
    assert sleep_delays[1] == pytest.approx(7.25)
    assert sleep_delays[2] == pytest.approx(2.25)  # 0.5 * 2^2 + 0.25

    combined_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "nvapi-super-secret" not in combined_logs
    assert "PRIVATE_USER_BODY_TEXT" not in combined_logs


@pytest.mark.asyncio
async def test_client_raises_rate_limit_and_auth_without_retrying_401() -> None:
    attempts_401 = 0

    async def handler_401(request: httpx.Request) -> httpx.Response:
        nonlocal attempts_401
        attempts_401 += 1
        return httpx.Response(401, json={"error": "unauthorized"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_401)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-bad", max_retries=3, http_client=async_client)
        with pytest.raises(NvidiaAuthError) as exc_info:
            await client.post_json("chat/completions", {})
    assert attempts_401 == 1
    assert exc_info.value.retryable is False

    attempts_429 = 0

    async def handler_429(request: httpx.Request) -> httpx.Response:
        nonlocal attempts_429
        attempts_429 += 1
        return httpx.Response(429, headers={"Retry-After": "1"})

    async def no_sleep(_: float) -> None:
        return None

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_429)) as async_client:
        client = NvidiaHttpClient(
            api_key="nvapi-key",
            max_retries=2,
            http_client=async_client,
            sleep_fn=no_sleep,
            jitter_fn=lambda _: 0.0,
        )
        with pytest.raises(NvidiaRateLimitError) as rl_exc:
            await client.post_json("chat/completions", {})
    assert attempts_429 == 3
    assert rl_exc.value.retryable is True
    assert rl_exc.value.retry_after_seconds == 1.0


@pytest.mark.asyncio
async def test_client_retries_timeout_and_raises_upstream_error() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timed out", request=request)

    async def no_sleep(_: float) -> None:
        return None

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(
            api_key="nvapi-key",
            max_retries=2,
            http_client=async_client,
            sleep_fn=no_sleep,
            jitter_fn=lambda _: 0.0,
        )
        with pytest.raises(NvidiaUpstreamError) as exc:
            await client.post_json("chat/completions", {})

    assert calls == 3
    assert exc.value.retryable is True


def test_strip_thinking_and_fences() -> None:
    raw = '<think>internal reasoning</think>\n```json\n{"title": "A", "score": 5}\n```'
    assert strip_thinking_and_fences(raw) == '{"title": "A", "score": 5}'


@pytest.mark.asyncio
async def test_chat_structured_sends_enable_thinking_false_and_repairs_once() -> None:
    payloads: list[dict] = []
    call_count = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        body = json.loads(request.content.decode("utf-8"))
        payloads.append(body)
        if call_count == 1:
            # First call returns invalid schema (score is string instead of int) inside fences
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": '<think>oops</think>\n```json\n{"title": "Doc", "score": "bad"}\n```'
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"title": "Doc", "score": 42}'}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        chat = NvidiaChatAdapter(client, default_model="nvidia/nemotron-3.5-super-vl-120b-a12b")
        result = await chat.generate_structured(
            messages=[{"role": "user", "content": "Extract"}],
            response_model=_DemoSchema,
        )

    assert call_count == 2
    assert result == _DemoSchema(title="Doc", score=42)
    assert payloads[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert payloads[0]["response_format"]["type"] == "json_schema"
    assert payloads[0]["response_format"]["json_schema"]["strict"] is True
    assert "Validation error" in payloads[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_chat_structured_fails_after_max_one_repair_and_supports_json_object_fallback() -> None:
    call_count = 0
    seen_formats: list[str] = []

    async def handler_fail_twice(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        body = json.loads(request.content.decode("utf-8"))
        seen_formats.append(body["response_format"]["type"])
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "not json at all"}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_fail_twice)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        chat = NvidiaChatAdapter(client)
        with pytest.raises(StructuredOutputError) as exc:
            await chat.generate_structured(
                messages=[{"role": "user", "content": "Extract"}],
                response_model=_DemoSchema,
            )

    assert call_count == 2  # initial + max 1 repair
    assert exc.value.retryable is True

    # Test json_object fallback when provider rejects json_schema with HTTP 400
    fallback_formats: list[str] = []

    async def handler_fallback(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        fmt = body["response_format"]["type"]
        fallback_formats.append(fmt)
        if fmt == "json_schema":
            return httpx.Response(400, json={"error": "json_schema unsupported"})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"title": "Fallback", "score": 7}'}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_fallback)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        chat = NvidiaChatAdapter(client, allow_json_object_fallback=True)
        res = await chat.generate_structured(
            messages=[{"role": "user", "content": "Extract"}],
            response_model=_DemoSchema,
        )

    assert fallback_formats == ["json_schema", "json_object"]
    assert res == _DemoSchema(title="Fallback", score=7)


@pytest.mark.asyncio
async def test_stream_chat_filters_reasoning_and_cancels_cleanly() -> None:
    sse_lines = [
        b'data: {"choices":[{"delta":{"reasoning_content":"secret thoughts"}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":"<thi"}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":"nk>hidden</think>Hello"}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":" world!"}}]}\n\n',
        b"data: [DONE]\n\n",
    ]

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=b"".join(sse_lines),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", max_concurrent_requests=1, http_client=async_client)
        chat = NvidiaChatAdapter(client)
        tokens: list[str] = []
        async for tok in chat.stream_chat(messages=[{"role": "user", "content": "Hi"}]):
            tokens.append(tok)

    assert "".join(tokens) == "Hello world!"
    # Semaphore must be released after stream completion
    assert not client._semaphore.locked()

    # Verify cancellation mid-stream releases semaphore cleanly
    class _SlowStream(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.closed = False

        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"first "}}]}\n\n'
            await asyncio.sleep(5.0)
            yield b'data: {"choices":[{"delta":{"content":"never"}}]}\n\n'

        async def aclose(self) -> None:
            self.closed = True

    slow_stream = _SlowStream()

    async def slow_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=slow_stream)

    async with httpx.AsyncClient(transport=httpx.MockTransport(slow_handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", max_concurrent_requests=1, http_client=async_client)
        chat = NvidiaChatAdapter(client)

        collected: list[str] = []

        async def consume() -> None:
            async for tok in chat.stream_chat(messages=[{"role": "user", "content": "Hi"}]):
                collected.append(tok)

        task = asyncio.create_task(consume())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert collected == ["first "]
    assert slow_stream.closed is True
    assert not client._semaphore.locked()


@pytest.mark.asyncio
async def test_embeddings_batching_and_dimension_validation() -> None:
    batch_sizes: list[int] = []
    seen_payloads: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        batch = body["input"]
        batch_sizes.append(len(batch))
        # Return reverse order to verify index sorting
        data = [
            {"index": i, "embedding": [float(i)] * 2048}
            for i in reversed(range(len(batch)))
        ]
        return httpx.Response(200, json={"data": data})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        embedder = NvidiaEmbeddingAdapter(client, expected_dimension=2048, batch_size=32)
        texts = [f"passage {i}" for i in range(70)]
        vectors = await embedder.embed_texts(texts, input_type="passage")

    assert batch_sizes == [32, 32, 6]
    assert len(vectors) == 70
    assert all(len(v) == 2048 for v in vectors)
    assert vectors[0][0] == 0.0
    assert vectors[31][0] == 31.0
    assert all(p["input_type"] == "passage" and p["truncate"] == "END" for p in seen_payloads)

    # Dimension mismatch should raise
    async def bad_dim_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1] * 1024}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_dim_handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        embedder = NvidiaEmbeddingAdapter(client, expected_dimension=2048)
        with pytest.raises(NvidiaUpstreamError):
            await embedder.embed_texts(["q"], input_type="query")


@pytest.mark.asyncio
async def test_reranker_preserves_raw_logit_and_computes_sigmoid() -> None:
    captured: dict = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured
        captured = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "rankings": [
                    {"index": 1, "logit": -2.0},
                    {"index": 0, "logit": 2.5},
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        reranker = NvidiaRerankAdapter(client)
        results = await reranker.rerank_passages(
            "What is Qdrant?",
            ["Qdrant is a vector database.", "Apples are red."],
        )

    assert captured == {
        "model": "nvidia/nemotron-3.5-rerank-1b",
        "query": {"text": "What is Qdrant?"},
        "passages": [{"text": "Qdrant is a vector database."}, {"text": "Apples are red."}],
        "truncate": "END",
    }
    assert len(results) == 2
    assert results[0].index == 0
    assert results[0].raw_score == 2.5
    assert results[0].score == pytest.approx(sigmoid(2.5), rel=1e-6)
    assert 0.0 <= results[0].score <= 1.0
    assert results[1].raw_score == -2.0
    assert 0.0 <= results[1].score <= 1.0
    assert sigmoid(-1000.0) == 0.0
    assert sigmoid(1000.0) == 1.0


@pytest.mark.asyncio
async def test_readiness_probe_skips_cleanly_without_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    cfg = Settings(_env_file=None, NVIDIA_API_KEY="")
    report = await run_readiness_probe(cfg)

    assert report["configured"] is False
    assert report["skipped"] is True
    assert len(report["roles"]) == 10
    assert {r["role"] for r in report["roles"]} == {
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


@pytest.mark.asyncio
async def test_stream_chat_captures_usage_and_falls_back_on_400_422() -> None:
    seen_payloads: list[dict] = []

    async def usage_handler(request: httpx.Request) -> httpx.Response:
        seen_payloads.append(json.loads(request.content.decode("utf-8")))
        sse = (
            b'data: {"choices":[{"delta":{"content":"Hello "}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"usage!"}}]}\n\n'
            b'data: {"choices":[],"usage":{"prompt_tokens":42,"completion_tokens":7,"total_tokens":49}}\n\n'
            b"data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse)

    captured_callbacks: list[dict[str, int]] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(usage_handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        chat = NvidiaChatAdapter(client)
        stream = chat.stream_chat(
            messages=[{"role": "user", "content": "Hi"}],
            usage_callback=captured_callbacks.append,
        )
        tokens = [tok async for tok in stream]

    assert "".join(tokens) == "Hello usage!"
    assert seen_payloads[0]["stream_options"] == {"include_usage": True}
    assert stream.usage == {"prompt_tokens": 42, "completion_tokens": 7, "total_tokens": 49}
    assert captured_callbacks == [{"prompt_tokens": 42, "completion_tokens": 7, "total_tokens": 49}]

    # Fallback when provider rejects stream_options with 400 or 422
    fallback_payloads: list[dict] = []

    async def reject_stream_options_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        fallback_payloads.append(body)
        if "stream_options" in body:
            return httpx.Response(422, json={"error": "stream_options unsupported"})
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=b'data: {"choices":[{"delta":{"content":"Fallback ok"}}]}\n\ndata: [DONE]\n\n',
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(reject_stream_options_handler)
    ) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        chat = NvidiaChatAdapter(client, allow_stream_usage_fallback=True)
        stream = chat.stream_chat(messages=[{"role": "user", "content": "Hi"}])
        fallback_tokens = [tok async for tok in stream]

    assert "".join(fallback_tokens) == "Fallback ok"
    assert len(fallback_payloads) == 2
    assert "stream_options" in fallback_payloads[0]
    assert "stream_options" not in fallback_payloads[1]
    assert stream.usage is None


@pytest.mark.asyncio
async def test_provider_from_settings_routes_query_verify_and_rerank_format_with_single_client() -> None:
    cfg = Settings(
        _env_file=None,
        NVIDIA_API_KEY="nvapi-test",
        STRUCTURE_MODEL="model/structure",
        CONFLICT_MODEL="model/conflict",
        ANSWER_MODEL="model/answer",
        QUERY_MODEL="model/query",
        VERIFY_MODEL="",
        RERANK_SCORE_FORMAT="auto",
    )
    provider = NvidiaModelProvider.from_settings(cfg)
    try:
        assert provider.query_model == "model/query"
        assert provider.verify_model == "model/answer"
        assert provider.roles is not None
        assert provider.roles.query_model == "model/query"
        assert provider.roles.verify_model == "model/answer"
        assert provider.rerank.score_format == "auto"
        assert provider.chat._client is provider.client
        assert provider.embeddings._client is provider.client
        assert provider.rerank._client is provider.client
    finally:
        await provider.aclose()


@pytest.mark.asyncio
async def test_structured_truncation_and_bounded_json_parsing() -> None:
    # 1. finish_reason == "length" raises StructuredTruncationError immediately without repair retry
    calls = 0

    async def truncated_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {"content": '{"title": "Partial"'},
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 64, "total_tokens": 76},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(truncated_handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        chat = NvidiaChatAdapter(client)
        with pytest.raises(StructuredTruncationError) as exc_info:
            await chat.generate_structured(
                messages=[{"role": "user", "content": "Extract"}],
                response_model=_DemoSchema,
                max_tokens=64,
            )

    assert calls == 1
    assert isinstance(exc_info.value, StructuredOutputError)
    assert exc_info.value.code == "STRUCTURED_OUTPUT_TRUNCATED"
    assert exc_info.value.retryable is False
    assert chat.last_structured_usage == {
        "prompt_tokens": 12,
        "completion_tokens": 64,
        "total_tokens": 76,
    }

    # 2. Oversized structured payload is rejected with bounded size guard
    oversized = '{"title": "' + ("x" * 200) + '", "score": 1}'
    with pytest.raises(StructuredOutputError) as size_exc:
        parse_bounded_json_response(oversized, _DemoSchema, max_chars=100)
    assert size_exc.value.code == "STRUCTURED_OUTPUT_TOO_LARGE"
    assert size_exc.value.retryable is False


@pytest.mark.asyncio
async def test_token_accounting_across_structured_and_streamed_roles() -> None:
    seen_models: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        model = body["model"]
        seen_models.append(model)
        if body.get("stream"):
            sse = (
                b'data: {"choices":[{"delta":{"content":"Verified answer."}}]}\n\n'
                b'data: {"choices":[],"usage":{"prompt_tokens":50,"completion_tokens":20,"total_tokens":70}}\n\n'
                b"data: [DONE]\n\n"
            )
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse)

        if model == "model/structure" and len(seen_models) == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [{"finish_reason": "stop", "message": {"content": "{bad json"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps({"title": model, "score": 9})},
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            },
        )

    cfg = Settings(
        _env_file=None,
        NVIDIA_API_KEY="nvapi-key",
        STRUCTURE_MODEL="model/structure",
        CONFLICT_MODEL="model/conflict",
        QUERY_MODEL="model/query",
        ANSWER_MODEL="model/answer",
        VERIFY_MODEL="model/verify",
    )
    roles = cfg.model_roles()

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        provider = NvidiaModelProvider(
            client=client,
            chat=NvidiaChatAdapter(client, default_model=roles.structure_model),
            embeddings=NvidiaEmbeddingAdapter(client),
            rerank=NvidiaRerankAdapter(client),
            roles=roles,
            query_model=roles.query_model,
            verify_model=roles.verify_model,
        )

        # STRUCTURE (with 1 repair -> 15 + 30 = 45 total_tokens)
        struct_cb: list[dict[str, int]] = []
        s_res = await provider.generate_structured(
            messages=[{"role": "user", "content": "s"}],
            response_model=_DemoSchema,
            model=roles.structure_model,
            usage_callback=struct_cb.append,
        )
        assert s_res == _DemoSchema(title="model/structure", score=9)
        assert struct_cb == [{"prompt_tokens": 30, "completion_tokens": 15, "total_tokens": 45}]
        assert provider.last_structured_usage == {
            "prompt_tokens": 30,
            "completion_tokens": 15,
            "total_tokens": 45,
        }

        # CONFLICT, QUERY, VERIFY structured roles
        for m in (roles.conflict_model, provider.query_model, provider.verify_model):
            res = await provider.generate_structured(
                messages=[{"role": "user", "content": "q"}],
                response_model=_DemoSchema,
                model=m,
            )
            assert res.title == m

        # ANSWER streamed role
        answer_tokens = [
            tok
            async for tok in provider.stream_chat(
                messages=[{"role": "user", "content": "a"}],
                model=roles.answer_model,
            )
        ]
        assert "".join(answer_tokens) == "Verified answer."

    assert provider.last_chat_usage == {
        "prompt_tokens": 50,
        "completion_tokens": 20,
        "total_tokens": 70,
    }
    assert provider.chat_usage_by_model == {
        "model/structure": ChatUsage(prompt_tokens=30, completion_tokens=15, total_tokens=45),
        "model/conflict": ChatUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        "model/query": ChatUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        "model/verify": ChatUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        "model/answer": ChatUsage(prompt_tokens=50, completion_tokens=20, total_tokens=70),
    }


@pytest.mark.asyncio
async def test_embeddings_reject_nan_and_inf_vectors() -> None:
    for bad_token in ("NaN", "Infinity", "-Infinity"):
        async def bad_float_handler(request: httpx.Request, token: str = bad_token) -> httpx.Response:
            raw = '{"data": [{"index": 0, "embedding": [0.5, ' + token + ", 0.25, 0.75]}]}"
            return httpx.Response(200, content=raw.encode("utf-8"), headers={"Content-Type": "application/json"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(bad_float_handler)) as async_client:
            client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
            embedder = NvidiaEmbeddingAdapter(client, expected_dimension=4)
            with pytest.raises(NvidiaUpstreamError) as exc_info:
                await embedder.embed_texts(["q"], input_type="query")
            assert exc_info.value.code == "EMBEDDING_INVALID_FLOAT"
            assert exc_info.value.retryable is False


@pytest.mark.asyncio
async def test_reranker_score_formats_and_invalid_score_guards() -> None:
    # 1. Probability mode preserves [0, 1] scores without double-sigmoiding
    async def prob_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"rankings": [{"index": 0, "score": 0.85}, {"index": 1, "score": 0.12}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(prob_handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        reranker = NvidiaRerankAdapter(client, score_format="probability")
        res = await reranker.rerank_passages("q", ["a", "b"])
    assert res[0].raw_score == pytest.approx(0.85)
    assert res[0].score == pytest.approx(0.85)
    assert res[0].raw_score_kind == "probability"
    assert res[1].score == pytest.approx(0.12)
    assert res[1].raw_score_kind == "probability"

    # 2. Probability mode rejects out-of-range scores (<0 or >1)
    async def oob_prob_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"rankings": [{"index": 0, "score": 1.25}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(oob_prob_handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        reranker = NvidiaRerankAdapter(client, score_format="probability")
        with pytest.raises(NvidiaUpstreamError) as oob_exc:
            await reranker.rerank_passages("q", ["a"])
    assert oob_exc.value.code == "RERANK_INVALID_SCORE"
    assert oob_exc.value.retryable is False

    # 3. Auto mode preserves probability when only "score" in [0, 1], but applies sigmoid for "logit" or out-of-[0,1]
    async with httpx.AsyncClient(transport=httpx.MockTransport(prob_handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        reranker = NvidiaRerankAdapter(client, score_format="auto")
        auto_prob = await reranker.rerank_passages("q", ["a", "b"])
    assert auto_prob[0].score == pytest.approx(0.85)
    assert auto_prob[0].raw_score_kind == "probability"

    async def mixed_logit_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"rankings": [{"index": 0, "score": 0.95}, {"index": 1, "score": 2.5}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(mixed_logit_handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        reranker = NvidiaRerankAdapter(client, score_format="auto")
        auto_logit = await reranker.rerank_passages("q", ["a", "b"])
    assert auto_logit[0].index == 1
    assert auto_logit[0].raw_score_kind == "logit"
    assert auto_logit[0].score == pytest.approx(sigmoid(2.5))
    assert auto_logit[1].score == pytest.approx(sigmoid(0.95))

    # 4. NaN / Inf rerank scores are rejected with typed NvidiaUpstreamError
    async def nan_rerank_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b'{"rankings": [{"index": 0, "logit": NaN}]}',
            headers={"Content-Type": "application/json"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(nan_rerank_handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        reranker = NvidiaRerankAdapter(client, score_format="logit")
        with pytest.raises(NvidiaUpstreamError) as nan_exc:
            await reranker.rerank_passages("q", ["a"])
    assert nan_exc.value.code == "RERANK_INVALID_SCORE"
    assert nan_exc.value.retryable is False
