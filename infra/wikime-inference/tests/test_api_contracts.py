"""Contract and unit tests for infra/wikime-inference.

Pure helper tests (embedding math, rerank scoring/sorting, metadata/lazy init)
run with Python stdlib alone. HTTP route, auth, and Pydantic schema tests run
automatically whenever fastapi, pydantic, pydantic_settings, and httpx are
available in the active environment.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import math
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from inference.embedding import (  # noqa: E402
    EmbeddingOutput,
    format_embedding_input,
    last_token_pool,
    sort_indices_by_length,
    truncate_and_l2_normalize,
    validate_vectors,
)
from inference.model_loader import (  # noqa: E402
    EmbeddingModelBundle,
    LazyBundleHolder,
    RerankModelBundle,
    is_oom_error,
    read_model_version,
)
from inference.rerank import (  # noqa: E402
    RerankOutput,
    RerankScoredItem,
    compute_rerank_scores,
    format_rerank_prompt,
    sigmoid_clamped,
    sort_rerank_results,
)

HAS_WEB_DEPS = all(
    importlib.util.find_spec(pkg) is not None
    for pkg in ("fastapi", "pydantic", "pydantic_settings", "httpx")
)

if HAS_WEB_DEPS:
    from fastapi.testclient import TestClient

    from api.auth import resolve_request_id, validate_configured_api_key, verify_bearer_token
    from api.embed_routes import create_embed_app
    from api.rerank_routes import create_rerank_app
    from config import InferenceSettings

TEST_EMBED_KEY = "e" * 40
TEST_RERANK_KEY = "r" * 40


class _FakeCol:
    def __init__(self, values: list[int]) -> None:
        self._values = values

    def sum(self) -> _FakeScalar:
        return _FakeScalar(sum(self._values))


class _FakeScalar:
    def __init__(self, val: int) -> None:
        self._val = val

    def __eq__(self, other: object) -> _FakeScalar:
        return _FakeScalar(int(self._val == other))

    def item(self) -> int:
        return self._val


class _FakeMask:
    def __init__(self, rows: list[list[int]]) -> None:
        self._rows = rows
        self.shape = (len(rows), len(rows[0]))

    def __getitem__(self, key):
        if isinstance(key, tuple) and key[0] == slice(None) and key[1] == -1:
            return _FakeCol([row[-1] for row in self._rows])
        raise NotImplementedError(key)

    def sum(self, dim: int = 1) -> list[int]:
        if dim != 1:
            raise NotImplementedError(dim)
        return [sum(row) for row in self._rows]


class _FakeSeqLengths:
    def __init__(self, values: list[int]) -> None:
        self._values = values

    def __sub__(self, other: int) -> list[int]:
        return [v - other for v in self._values]


class _FakeMaskWithSub(_FakeMask):
    def sum(self, dim: int = 1) -> _FakeSeqLengths:
        return _FakeSeqLengths([sum(row) for row in self._rows])


class _FakeHidden:
    def __init__(self, rows: list[list[list[float]]]) -> None:
        self._rows = rows
        self.shape = (len(rows), len(rows[0]), len(rows[0][0]))

    def __getitem__(self, key):
        if isinstance(key, tuple) and key[0] == slice(None) and key[1] == -1:
            return [row[-1] for row in self._rows]
        row_idxs, col_idxs = key
        return [self._rows[r][c] for r, c in zip(row_idxs, col_idxs)]


class _CaptureLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(self.format(record))


class TestEmbeddingHelpers(unittest.TestCase):
    def test_format_query_and_passage(self) -> None:
        default_inst = "Retrieve relevant passages"
        self.assertEqual(
            format_embedding_input("what is wikime", "query", None, default_inst),
            "Instruct: Retrieve relevant passages\nQuery:what is wikime",
        )
        self.assertEqual(
            format_embedding_input("what is wikime", "query", "  Custom task  ", default_inst),
            "Instruct: Custom task\nQuery:what is wikime",
        )
        self.assertEqual(
            format_embedding_input("raw doc", "passage", "ignored", default_inst),
            "raw doc",
        )
        with self.assertRaises(ValueError):
            format_embedding_input("x", "invalid", None, default_inst)

    def test_sort_indices_by_length_descending_stable(self) -> None:
        self.assertEqual(sort_indices_by_length([5, 10, 5, 20]), [3, 1, 0, 2])

    def test_last_token_pool_left_and_mixed_padding(self) -> None:
        hidden = _FakeHidden(
            [
                [[1.0, 0.0], [2.0, 0.0], [3.0, 0.0]],
                [[4.0, 0.0], [5.0, 0.0], [6.0, 0.0]],
            ]
        )
        left_mask = _FakeMaskWithSub([[0, 1, 1], [1, 1, 1]])
        self.assertEqual(last_token_pool(hidden, left_mask), [[3.0, 0.0], [6.0, 0.0]])

        right_mask = _FakeMaskWithSub([[1, 1, 0], [1, 1, 1]])
        self.assertEqual(last_token_pool(hidden, right_mask), [[2.0, 0.0], [6.0, 0.0]])

    def test_truncate_and_l2_normalize(self) -> None:
        out = truncate_and_l2_normalize([[3.0, 4.0, 99.0]], dimensions=2)
        self.assertEqual(len(out[0]), 2)
        self.assertAlmostEqual(out[0][0], 0.6, places=6)
        self.assertAlmostEqual(out[0][1], 0.8, places=6)
        norm = math.sqrt(sum(v * v for v in out[0]))
        self.assertAlmostEqual(norm, 1.0, places=6)

    def test_truncate_and_validate_reject_bad_vectors(self) -> None:
        with self.assertRaises(ValueError):
            truncate_and_l2_normalize([[1.0, 2.0]], dimensions=4)
        with self.assertRaises(ValueError):
            truncate_and_l2_normalize([[0.0, 0.0]], dimensions=2)
        with self.assertRaises(ValueError):
            truncate_and_l2_normalize([[float("nan"), 1.0]], dimensions=2)
        with self.assertRaises(ValueError):
            truncate_and_l2_normalize([[float("inf"), 1.0]], dimensions=2)
        with self.assertRaises(ValueError):
            validate_vectors([], expected_dim=2)
        with self.assertRaises(ValueError):
            validate_vectors([[1.0]], expected_dim=2)
        with self.assertRaises(ValueError):
            validate_vectors([[0.0, 0.0]], expected_dim=2)


class TestRerankHelpers(unittest.TestCase):
    def test_sigmoid_clamped_stability(self) -> None:
        self.assertAlmostEqual(sigmoid_clamped(0.0), 0.5, places=12)
        self.assertLessEqual(sigmoid_clamped(1000.0), 1.0)
        self.assertGreater(sigmoid_clamped(-1000.0), 0.0)
        with self.assertRaises(ValueError):
            sigmoid_clamped(float("nan"))

    def test_format_rerank_prompt(self) -> None:
        prompt = format_rerank_prompt("q", "d", None, "default task")
        self.assertEqual(prompt, "<Instruct>: default task\n<Query>: q\n<Document>: d")

    def test_compute_rerank_scores(self) -> None:
        scores = compute_rerank_scores([2.0, -3.0, 0.5], [0.0, 1.0, 0.5])
        self.assertAlmostEqual(scores[0][0], 2.0, places=6)
        self.assertAlmostEqual(scores[0][1], sigmoid_clamped(2.0), places=9)
        self.assertAlmostEqual(scores[1][0], -4.0, places=6)
        self.assertAlmostEqual(scores[1][1], sigmoid_clamped(-4.0), places=9)
        self.assertAlmostEqual(scores[2][0], 0.0, places=6)
        self.assertAlmostEqual(scores[2][1], 0.5, places=9)

        with self.assertRaises(ValueError):
            compute_rerank_scores([1.0], [1.0, 2.0])
        with self.assertRaises(ValueError):
            compute_rerank_scores([float("inf")], [0.0])

    def test_sort_rerank_results_and_top_n(self) -> None:
        items = [
            RerankScoredItem(index=2, document_id="d2", raw_score=1.5, probability=0.8),
            RerankScoredItem(index=0, document_id="d0", raw_score=1.5, probability=0.8),
            RerankScoredItem(index=1, document_id="d1", raw_score=3.0, probability=0.95),
        ]
        ordered = sort_rerank_results(items)
        self.assertEqual([r.index for r in ordered], [1, 0, 2])
        top_two = sort_rerank_results(items, top_n=2)
        self.assertEqual([r.index for r in top_two], [1, 0])


class TestModelLoaderHelpers(unittest.TestCase):
    def test_read_model_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model_dir = root / "Qwen3-Embedding-8B"
            model_dir.mkdir()
            self.assertEqual(read_model_version(model_dir, model_key="embed"), "unknown")

            (root / "download_meta.json").write_text(
                json.dumps({"embed": {"revision": "abc123"}}),
                encoding="utf-8",
            )
            self.assertEqual(read_model_version(model_dir, model_key="embed"), "abc123")

            (model_dir / "download_meta.json").write_text(
                json.dumps({"revision": "def456"}),
                encoding="utf-8",
            )
            self.assertEqual(read_model_version(model_dir, model_key="embed"), "def456")

            (model_dir / "download_meta.json").write_text("{corrupt", encoding="utf-8")
            self.assertEqual(read_model_version(model_dir, model_key="embed"), "abc123")

    def test_lazy_bundle_holder_thread_safe_single_load(self) -> None:
        calls = 0
        lock = threading.Lock()

        def loader() -> str:
            nonlocal calls
            with lock:
                calls += 1
            return "loaded-bundle"

        holder = LazyBundleHolder(loader=loader)
        self.assertFalse(holder.is_loaded)
        self.assertIsNone(holder.peek())

        results: list[str] = []
        threads = [threading.Thread(target=lambda: results.append(holder.get_or_load())) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertTrue(holder.is_loaded)
        self.assertEqual(calls, 1)
        self.assertEqual(results, ["loaded-bundle"] * 8)

    def test_is_oom_error(self) -> None:
        self.assertTrue(is_oom_error(RuntimeError("CUDA out of memory. Tried to allocate 2 GiB")))
        self.assertFalse(is_oom_error(RuntimeError("shape mismatch")))
        self.assertFalse(is_oom_error(ValueError("out of memory")))


def _make_embed_bundle(version: str = "embed-sha-1") -> EmbeddingModelBundle:
    return EmbeddingModelBundle(
        tokenizer=SimpleNamespace(),
        model=SimpleNamespace(),
        model_id="Qwen/Qwen3-Embedding-8B",
        model_version=version,
        device="cuda",
        dtype="bfloat16",
    )


def _make_rerank_bundle(version: str = "rerank-sha-1") -> RerankModelBundle:
    return RerankModelBundle(
        tokenizer=SimpleNamespace(),
        model=SimpleNamespace(),
        model_id="Qwen/Qwen3-Reranker-4B",
        model_version=version,
        device="cuda",
        dtype="bfloat16",
        token_yes_id=10,
        token_no_id=20,
        prefix_tokens=[1, 2],
        suffix_tokens=[3, 4],
    )


@unittest.skipUnless(HAS_WEB_DEPS, "fastapi/pydantic/pydantic_settings/httpx not installed")
class TestAuthAndRequestId(unittest.TestCase):
    def test_validate_configured_api_key_fail_closed(self) -> None:
        with self.assertRaises(RuntimeError):
            validate_configured_api_key("", env_name="EMBEDDING_API_KEY")
        with self.assertRaises(RuntimeError):
            validate_configured_api_key("   ", env_name="EMBEDDING_API_KEY")
        with self.assertRaises(RuntimeError):
            validate_configured_api_key("short-key", min_length=32, env_name="EMBEDDING_API_KEY")
        self.assertEqual(validate_configured_api_key(TEST_EMBED_KEY), TEST_EMBED_KEY)

    def test_verify_bearer_token(self) -> None:
        self.assertTrue(verify_bearer_token(f"Bearer {TEST_EMBED_KEY}", TEST_EMBED_KEY))
        self.assertTrue(verify_bearer_token(f"bearer {TEST_EMBED_KEY}", TEST_EMBED_KEY))
        self.assertFalse(verify_bearer_token(None, TEST_EMBED_KEY))
        self.assertFalse(verify_bearer_token(TEST_EMBED_KEY, TEST_EMBED_KEY))
        self.assertFalse(verify_bearer_token(f"Basic {TEST_EMBED_KEY}", TEST_EMBED_KEY))
        self.assertFalse(verify_bearer_token(f"Bearer {TEST_EMBED_KEY} extra", TEST_EMBED_KEY))
        self.assertFalse(verify_bearer_token("Bearer " + "x" * 40, TEST_EMBED_KEY))

    def test_resolve_request_id(self) -> None:
        self.assertEqual(resolve_request_id("req-123_abc.1"), "req-123_abc.1")
        generated = resolve_request_id("bad\r\ninjected")
        self.assertNotIn("\r", generated)
        self.assertNotIn("\n", generated)
        self.assertEqual(len(generated), 36)


@unittest.skipUnless(HAS_WEB_DEPS, "fastapi/pydantic/pydantic_settings/httpx not installed")
class TestEmbedRoutes(unittest.TestCase):
    def _cfg(self, **overrides) -> InferenceSettings:
        data = {"EMBEDDING_API_KEY": TEST_EMBED_KEY}
        data.update(overrides)
        return InferenceSettings(**data)

    def test_startup_fails_closed_without_valid_key(self) -> None:
        with self.assertRaises(RuntimeError):
            create_embed_app(self._cfg(EMBEDDING_API_KEY=""), _make_embed_bundle())
        with self.assertRaises(RuntimeError):
            create_embed_app(self._cfg(EMBEDDING_API_KEY="too-short"), _make_embed_bundle())

    def test_healthz_unauthenticated(self) -> None:
        app = create_embed_app(self._cfg(), _make_embed_bundle("v-embed-99"))
        client = TestClient(app)
        resp = client.get("/healthz")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["service"], "embed")
        self.assertTrue(body["model_loaded"])
        self.assertEqual(body["model_version"], "v-embed-99")
        self.assertIn("X-Request-ID", resp.headers)

    def test_auth_rejection_does_not_echo_token(self) -> None:
        app = create_embed_app(self._cfg(), _make_embed_bundle())
        client = TestClient(app)
        bad_token = "super-secret-wrong-token-value-123456"
        for headers in ({}, {"Authorization": f"Bearer {bad_token}"}, {"Authorization": "Basic abc"}):
            resp = client.post(
                "/v1/embeddings",
                headers=headers,
                json={"model": "Qwen/Qwen3-Embedding-8B", "input": "hello"},
            )
            self.assertEqual(resp.status_code, 401)
            self.assertEqual(resp.json()["detail"], "Unauthorized")
            self.assertNotIn(bad_token, resp.text)

    def test_embeddings_contract_ordering_and_log_safety(self) -> None:
        captured: dict = {}

        def fake_embed(bundle, texts, *, input_type, instruction, dimensions, truncate, cfg):
            captured.update(
                texts=texts,
                input_type=input_type,
                instruction=instruction,
                dimensions=dimensions,
                truncate=truncate,
            )
            # Return deterministic normalized vectors indexed by caller position.
            vecs = [[1.0] + [0.0] * (dimensions - 1) for _ in texts]
            return EmbeddingOutput(embeddings=vecs, prompt_tokens=len(texts) * 5, peak_vram_mb=15200.5)

        logger = logging.getLogger("wikime_inference.embed")
        handler = _CaptureLogHandler()
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            app = create_embed_app(self._cfg(), _make_embed_bundle("sha-embed"), embed_fn=fake_embed)
            client = TestClient(app)
            secret_note = "PRIVATE_MEMORY_TEXT_MUST_NOT_LOG"
            resp = client.post(
                "/v1/embeddings",
                headers={
                    "Authorization": f"Bearer {TEST_EMBED_KEY}",
                    "X-Request-ID": "trace-embed-1",
                },
                json={
                    "model": "Qwen/Qwen3-Embedding-8B",
                    "input": [secret_note, "short"],
                    "input_type": "query",
                    "instruction": "Find notes",
                    "dimensions": 1024,
                },
            )
        finally:
            logger.removeHandler(handler)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers["X-Request-ID"], "trace-embed-1")
        body = resp.json()
        self.assertEqual(body["object"], "list")
        self.assertEqual(body["model_version"], "sha-embed")
        self.assertEqual(body["request_id"], "trace-embed-1")
        self.assertEqual([item["index"] for item in body["data"]], [0, 1])
        self.assertEqual(len(body["data"][0]["embedding"]), 1024)
        self.assertEqual(body["usage"], {"prompt_tokens": 10, "total_tokens": 10})
        self.assertEqual(captured["input_type"], "query")
        self.assertEqual(captured["instruction"], "Find notes")

        joined_logs = "\n".join(handler.records)
        self.assertIn("trace-embed-1", joined_logs)
        self.assertNotIn(secret_note, joined_logs)
        self.assertNotIn(TEST_EMBED_KEY, joined_logs)

    def test_embeddings_validation_and_oom(self) -> None:
        def fake_embed_error(bundle, texts, **kwargs):
            if texts == ["too-long-no-trunc"]:
                raise ValueError("Input at index 0 exceeds max token length of 4096.")
            if texts == ["trigger-oom"]:
                raise RuntimeError("CUDA out of memory")
            return EmbeddingOutput(embeddings=[[1.0] * 32], prompt_tokens=1, peak_vram_mb=0.0)

        app = create_embed_app(self._cfg(), _make_embed_bundle(), embed_fn=fake_embed_error)
        client = TestClient(app)
        auth = {"Authorization": f"Bearer {TEST_EMBED_KEY}"}

        # Extra field rejected
        self.assertEqual(
            client.post(
                "/v1/embeddings",
                headers=auth,
                json={"model": "Qwen/Qwen3-Embedding-8B", "input": "hi", "extra_field": 1},
            ).status_code,
            422,
        )
        # Wrong model
        self.assertEqual(
            client.post(
                "/v1/embeddings",
                headers=auth,
                json={"model": "wrong/model", "input": "hi"},
            ).status_code,
            400,
        )
        # Empty list / blank text
        self.assertEqual(
            client.post(
                "/v1/embeddings",
                headers=auth,
                json={"model": "Qwen/Qwen3-Embedding-8B", "input": []},
            ).status_code,
            400,
        )
        self.assertEqual(
            client.post(
                "/v1/embeddings",
                headers=auth,
                json={"model": "Qwen/Qwen3-Embedding-8B", "input": ["ok", "   "]},
            ).status_code,
            400,
        )
        # Dimension bounds
        self.assertEqual(
            client.post(
                "/v1/embeddings",
                headers=auth,
                json={"model": "Qwen/Qwen3-Embedding-8B", "input": "hi", "dimensions": 16},
            ).status_code,
            400,
        )
        self.assertEqual(
            client.post(
                "/v1/embeddings",
                headers=auth,
                json={"model": "Qwen/Qwen3-Embedding-8B", "input": "hi", "dimensions": 8192},
            ).status_code,
            400,
        )
        # Oversized batch & chars
        self.assertEqual(
            client.post(
                "/v1/embeddings",
                headers=auth,
                json={"model": "Qwen/Qwen3-Embedding-8B", "input": ["a"] * 101},
            ).status_code,
            413,
        )
        self.assertEqual(
            client.post(
                "/v1/embeddings",
                headers=auth,
                json={"model": "Qwen/Qwen3-Embedding-8B", "input": "a" * 400_001},
            ).status_code,
            413,
        )
        # truncate=False violation
        self.assertEqual(
            client.post(
                "/v1/embeddings",
                headers=auth,
                json={
                    "model": "Qwen/Qwen3-Embedding-8B",
                    "input": "too-long-no-trunc",
                    "truncate": False,
                },
            ).status_code,
            400,
        )
        # OOM -> 503 retryable
        oom_resp = client.post(
            "/v1/embeddings",
            headers=auth,
            json={"model": "Qwen/Qwen3-Embedding-8B", "input": "trigger-oom"},
        )
        self.assertEqual(oom_resp.status_code, 503)
        self.assertEqual(oom_resp.headers.get("Retry-After"), "5")


@unittest.skipUnless(HAS_WEB_DEPS, "fastapi/pydantic/pydantic_settings/httpx not installed")
class TestRerankAndWarmRoutes(unittest.TestCase):
    def _cfg(self, **overrides) -> InferenceSettings:
        data = {"RERANK_API_KEY": TEST_RERANK_KEY}
        data.update(overrides)
        return InferenceSettings(**data)

    def test_warm_invokes_real_loader_without_dummy_rerank(self) -> None:
        load_calls = 0
        rerank_calls = 0

        def loader() -> RerankModelBundle:
            nonlocal load_calls
            load_calls += 1
            return _make_rerank_bundle("warm-sha")

        def fake_rerank(*args, **kwargs) -> RerankOutput:
            nonlocal rerank_calls
            rerank_calls += 1
            return RerankOutput(results=[], prompt_tokens=0, peak_vram_mb=0.0)

        app = create_rerank_app(
            self._cfg(),
            loader_fn=loader,
            rerank_fn=fake_rerank,
            vram_fn=lambda: 8123.5,
        )
        client = TestClient(app)

        # Unauthenticated /warm fails closed.
        self.assertEqual(client.post("/warm").status_code, 401)
        self.assertFalse(client.get("/healthz").json()["model_loaded"])

        auth = {"Authorization": f"Bearer {TEST_RERANK_KEY}"}
        first = client.post("/warm", headers=auth)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(
            first.json(),
            {
                "status": "warm",
                "model": "Qwen/Qwen3-Reranker-4B",
                "model_version": "warm-sha",
                "vram_allocated_mb": 8123.5,
                "request_id": first.headers["X-Request-ID"],
            },
        )
        self.assertEqual(load_calls, 1)
        self.assertEqual(rerank_calls, 0)
        self.assertTrue(client.get("/healthz").json()["model_loaded"])

        # Second /warm reuses loaded bundle.
        second = client.post("/warm", headers=auth)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(load_calls, 1)
        self.assertEqual(rerank_calls, 0)

    def test_rerank_contract_sorting_top_n_and_log_safety(self) -> None:
        def fake_rerank(bundle, query, docs, *, instruction, top_n, truncate, cfg):
            raw = []
            for idx, (doc_id, text) in enumerate(docs):
                score = 3.0 if "best" in text else (-1.0 if "worst" in text else 0.5)
                raw.append(
                    RerankScoredItem(
                        index=idx,
                        document_id=doc_id,
                        raw_score=score,
                        probability=sigmoid_clamped(score),
                    )
                )
            return RerankOutput(
                results=sort_rerank_results(raw, top_n=top_n),
                prompt_tokens=42,
                peak_vram_mb=9500.0,
            )

        logger = logging.getLogger("wikime_inference.rerank")
        handler = _CaptureLogHandler()
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            app = create_rerank_app(self._cfg(), _make_rerank_bundle("rerank-sha"), rerank_fn=fake_rerank)
            client = TestClient(app)
            secret_query = "SECRET_QUERY_MUST_NOT_LOG"
            resp = client.post(
                "/v1/rerank",
                headers={
                    "Authorization": f"Bearer {TEST_RERANK_KEY}",
                    "X-Request-ID": "trace-rerank-1",
                },
                json={
                    "model": "Qwen/Qwen3-Reranker-4B",
                    "query": secret_query,
                    "documents": [
                        {"id": "doc-a", "text": "worst candidate"},
                        {"id": "doc-b", "text": "best candidate"},
                        "neutral candidate",
                    ],
                    "top_n": 2,
                },
            )
        finally:
            logger.removeHandler(handler)

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["model_version"], "rerank-sha")
        self.assertEqual(body["scoring_method"], "yes_no_logit_diff_v1")
        self.assertEqual(body["request_id"], "trace-rerank-1")
        self.assertEqual(len(body["results"]), 2)
        self.assertEqual(body["results"][0]["document_id"], "doc-b")
        self.assertEqual(body["results"][0]["index"], 1)
        self.assertAlmostEqual(body["results"][0]["raw_score"], 3.0, places=6)
        self.assertAlmostEqual(body["results"][0]["probability"], sigmoid_clamped(3.0), places=9)
        self.assertEqual(body["results"][1]["document_id"], None)
        self.assertEqual(body["results"][1]["index"], 2)

        joined_logs = "\n".join(handler.records)
        self.assertIn("trace-rerank-1", joined_logs)
        self.assertNotIn(secret_query, joined_logs)
        self.assertNotIn("worst candidate", joined_logs)
        self.assertNotIn(TEST_RERANK_KEY, joined_logs)

    def test_rerank_limits_and_oom(self) -> None:
        def fake_rerank(bundle, query, docs, **kwargs):
            if query == "trigger-oom":
                raise RuntimeError("CUDA out of memory")
            if kwargs.get("truncate") is False:
                raise ValueError("Query+document exceeds max token length.")
            return RerankOutput(
                results=[
                    RerankScoredItem(index=i, document_id=d[0], raw_score=0.0, probability=0.5)
                    for i, d in enumerate(docs)
                ],
                prompt_tokens=len(docs) * 10,
                peak_vram_mb=0.0,
            )

        app = create_rerank_app(self._cfg(), _make_rerank_bundle(), rerank_fn=fake_rerank)
        client = TestClient(app)
        auth = {"Authorization": f"Bearer {TEST_RERANK_KEY}"}

        # 50 candidates allowed
        self.assertEqual(
            client.post(
                "/v1/rerank",
                headers=auth,
                json={"model": "Qwen/Qwen3-Reranker-4B", "query": "q", "documents": ["doc"] * 50},
            ).status_code,
            200,
        )
        # 51 candidates rejected
        self.assertEqual(
            client.post(
                "/v1/rerank",
                headers=auth,
                json={"model": "Qwen/Qwen3-Reranker-4B", "query": "q", "documents": ["doc"] * 51},
            ).status_code,
            422,
        )
        # Oversized total chars
        self.assertEqual(
            client.post(
                "/v1/rerank",
                headers=auth,
                json={"model": "Qwen/Qwen3-Reranker-4B", "query": "q", "documents": ["a" * 400_000]},
            ).status_code,
            413,
        )
        # Blank query / doc / wrong model
        self.assertEqual(
            client.post(
                "/v1/rerank",
                headers=auth,
                json={"model": "Qwen/Qwen3-Reranker-4B", "query": "  ", "documents": ["doc"]},
            ).status_code,
            400,
        )
        self.assertEqual(
            client.post(
                "/v1/rerank",
                headers=auth,
                json={"model": "Qwen/Qwen3-Reranker-4B", "query": "q", "documents": ["  "]},
            ).status_code,
            400,
        )
        self.assertEqual(
            client.post(
                "/v1/rerank",
                headers=auth,
                json={"model": "other/model", "query": "q", "documents": ["doc"]},
            ).status_code,
            400,
        )
        # truncate=False violation
        self.assertEqual(
            client.post(
                "/v1/rerank",
                headers=auth,
                json={
                    "model": "Qwen/Qwen3-Reranker-4B",
                    "query": "q",
                    "documents": ["doc"],
                    "truncate": False,
                },
            ).status_code,
            400,
        )
        # OOM -> 503 retryable
        oom_resp = client.post(
            "/v1/rerank",
            headers=auth,
            json={"model": "Qwen/Qwen3-Reranker-4B", "query": "trigger-oom", "documents": ["doc"]},
        )
        self.assertEqual(oom_resp.status_code, 503)
        self.assertEqual(oom_resp.headers.get("Retry-After"), "5")


if __name__ == "__main__":
    unittest.main()
