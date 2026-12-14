"""Pinned lossless cl100k_base tokenizer and conservative Unicode fallback splitter."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

PINNED_TOKENIZER_VERSION = "tiktoken-0.14.0:cl100k_base"
CL100K_CACHE_FILENAME = "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"
CL100K_CACHE_SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"

_CL100K_PAT_STR = (
    r"""'(?i:[sdmt]|ll|ve|re)|[^\r\n\p{L}\p{N}]?+\p{L}++|\p{N}{1,3}+| ?[^\s\p{L}\p{N}]++[\r\n]*+|\s++$|\s*[\r\n]|\s+(?!\S)|\s"""
)
_CL100K_SPECIAL_TOKENS: dict[str, int] = {
    "<|endoftext|>": 100257,
    "<|fim_prefix|>": 100258,
    "<|fim_middle|>": 100259,
    "<|fim_suffix|>": 100260,
    "<|endofprompt|>": 100276,
}

# Standard chat-completions framing overhead per message and per assistant reply prime.
_TOKENS_PER_MESSAGE = 4
_REPLY_PRIME_TOKENS = 2


@dataclass(frozen=True)
class TokenizerAssetStatus:
    """Verification outcome for the locally cached cl100k_base BPE asset."""

    verified: bool
    cache_path: str | None
    sha256: str | None
    expected_sha256: str = CL100K_CACHE_SHA256
    version: str = PINNED_TOKENIZER_VERSION
    error: str | None = None


def _candidate_cache_dirs(cache_dir: str | Path | None) -> list[Path]:
    if cache_dir is not None:
        raw = str(cache_dir).strip()
        return [Path(raw)] if raw else []

    candidates = [
        os.environ.get("TIKTOKEN_CACHE_DIR", "").strip(),
        os.environ.get("DATA_GYM_CACHE_DIR", "").strip(),
        "/opt/tiktoken-cache",
        os.path.join(tempfile.gettempdir(), "data-gym-cache"),
    ]
    seen: set[str] = set()
    dirs: list[Path] = []
    for entry in candidates:
        if entry and entry not in seen:
            seen.add(entry)
            dirs.append(Path(entry))
    return dirs


def verify_cl100k_cache_file(
    cache_file: str | Path,
    *,
    expected_sha256: str = CL100K_CACHE_SHA256,
) -> TokenizerAssetStatus:
    """Verify that a specific local cl100k_base cache file exists and matches SHA-256."""
    path = Path(cache_file)
    if not path.is_file():
        return TokenizerAssetStatus(
            verified=False,
            cache_path=str(path),
            sha256=None,
            expected_sha256=expected_sha256,
            error=f"Cache file does not exist: {path}",
        )

    data = path.read_bytes()
    actual_sha256 = hashlib.sha256(data).hexdigest()
    if actual_sha256 != expected_sha256:
        return TokenizerAssetStatus(
            verified=False,
            cache_path=str(path),
            sha256=actual_sha256,
            expected_sha256=expected_sha256,
            error=(
                f"SHA-256 mismatch for {path}: expected {expected_sha256}, "
                f"got {actual_sha256}"
            ),
        )

    return TokenizerAssetStatus(
        verified=True,
        cache_path=str(path),
        sha256=actual_sha256,
        expected_sha256=expected_sha256,
    )


def verify_cached_cl100k_asset(
    cache_dir: str | Path | None = None,
    *,
    expected_sha256: str = CL100K_CACHE_SHA256,
) -> TokenizerAssetStatus:
    """Locate and SHA-256-verify cl100k_base in local cache directories without network I/O."""
    first_mismatch: TokenizerAssetStatus | None = None
    searched: list[str] = []

    for directory in _candidate_cache_dirs(cache_dir):
        asset_path = directory / CL100K_CACHE_FILENAME
        searched.append(str(asset_path))
        if not asset_path.is_file():
            continue
        status = verify_cl100k_cache_file(asset_path, expected_sha256=expected_sha256)
        if status.verified:
            return status
        if first_mismatch is None:
            first_mismatch = status

    if first_mismatch is not None:
        return first_mismatch

    return TokenizerAssetStatus(
        verified=False,
        cache_path=None,
        sha256=None,
        expected_sha256=expected_sha256,
        error=f"cl100k_base cache asset not found in: {', '.join(searched) or '<none>'}",
    )


def _load_verified_cl100k_encoding(asset_path: Path) -> Any:
    """Construct a tiktoken cl100k_base Encoding strictly from verified local bytes."""
    import tiktoken

    raw_bytes = asset_path.read_bytes()
    mergeable_ranks: dict[bytes, int] = {}
    for line in raw_bytes.splitlines():
        if not line:
            continue
        token_b64, rank_bytes = line.split()
        mergeable_ranks[base64.b64decode(token_b64)] = int(rank_bytes)

    return tiktoken.Encoding(
        name="cl100k_base",
        pat_str=_CL100K_PAT_STR,
        mergeable_ranks=mergeable_ranks,
        special_tokens=dict(_CL100K_SPECIAL_TOKENS),
    )


def _codepoint_utf8_cost(ch: str) -> int:
    """Return conservative token upper bound (1..4 UTF-8 bytes) for a single code point."""
    return len(ch.encode("utf-8", errors="replace"))


class LosslessCodePointSplitter:
    """Conservative lossless Unicode-aware fallback counter and splitter.

    Weights each Unicode code point by its UTF-8 byte length (1..4), which never
    underestimates cl100k_base BPE tokens, and slices strictly on code-point
    boundaries so ``"".join(parts) == text`` always holds without dropping any
    character, combining mark, whitespace, or emoji.
    """

    def count_tokens(self, text: str) -> int:
        if not text:
            return 0
        return sum(_codepoint_utf8_cost(ch) for ch in text)

    def split_text_lossless(self, text: str, max_tokens: int) -> list[str]:
        if max_tokens < 1:
            raise ValueError("max_tokens must be >= 1")
        if not text:
            return []

        parts: list[str] = []
        slice_start = 0
        current_tokens = 0

        for idx, ch in enumerate(text):
            cost = _codepoint_utf8_cost(ch)
            if current_tokens > 0 and current_tokens + cost > max_tokens:
                parts.append(text[slice_start:idx])
                slice_start = idx
                current_tokens = 0
            current_tokens += cost

        parts.append(text[slice_start:])
        return parts

    def split_text_by_tokens(self, text: str, max_tokens: int) -> list[str]:
        return self.split_text_lossless(text, max_tokens)


class PinnedLosslessTokenizer:
    """Offline pinned cl100k_base tokenizer with SHA-256 verification and lossless fallback."""

    def __init__(
        self,
        *,
        cache_dir: str | Path | None = None,
        allow_cached_tiktoken: bool = True,
    ) -> None:
        self._fallback = LosslessCodePointSplitter()
        self._encoding: Any | None = None

        if allow_cached_tiktoken:
            status = verify_cached_cl100k_asset(cache_dir=cache_dir)
            if status.verified and status.cache_path is not None:
                try:
                    self._encoding = _load_verified_cl100k_encoding(Path(status.cache_path))
                except Exception as exc:
                    status = TokenizerAssetStatus(
                        verified=False,
                        cache_path=status.cache_path,
                        sha256=status.sha256,
                        expected_sha256=status.expected_sha256,
                        error=f"Failed to load cached cl100k_base: {type(exc).__name__}: {exc}",
                    )
                    self._encoding = None
        else:
            status = TokenizerAssetStatus(
                verified=False,
                cache_path=None,
                sha256=None,
                error="Cached tiktoken disabled by caller.",
            )

        self._asset_status = status

    @property
    def version(self) -> str:
        return PINNED_TOKENIZER_VERSION

    @property
    def using_fallback(self) -> bool:
        return self._encoding is None

    @property
    def backend(self) -> Literal["tiktoken_cl100k_base", "lossless_codepoint_fallback"]:
        return (
            "lossless_codepoint_fallback"
            if self._encoding is None
            else "tiktoken_cl100k_base"
        )

    @property
    def asset_status(self) -> TokenizerAssetStatus:
        return self._asset_status

    def count_tokens(self, text: str) -> int:
        if not text:
            return 0
        if self._encoding is not None:
            try:
                return len(self._encoding.encode(text, disallowed_special=()))
            except UnicodeEncodeError:
                return self._fallback.count_tokens(text)
        return self._fallback.count_tokens(text)

    def split_text_lossless(self, text: str, max_tokens: int) -> list[str]:
        """Split text into contiguous slices where ``"".join(parts) == text`` exactly."""
        if max_tokens < 1:
            raise ValueError("max_tokens must be >= 1")
        if not text:
            return []
        if self._encoding is None:
            return self._fallback.split_text_lossless(text, max_tokens)

        try:
            token_ids = self._encoding.encode(text, disallowed_special=())
        except UnicodeEncodeError:
            return self._fallback.split_text_lossless(text, max_tokens)

        if len(token_ids) <= max_tokens:
            return [text]

        decoded_text, offsets = self._encoding.decode_with_offsets(token_ids)
        if decoded_text != text or len(offsets) != len(token_ids):
            return self._fallback.split_text_lossless(text, max_tokens)

        parts: list[str] = []
        n_tokens = len(token_ids)
        start_tok = 0
        start_char = 0

        while start_tok < n_tokens:
            end_tok = min(n_tokens, start_tok + max_tokens)
            if end_tok == n_tokens:
                parts.append(text[start_char:])
                break

            # Step back to a token boundary that starts a fresh Unicode code point.
            split_tok = -1
            for candidate in range(end_tok, start_tok, -1):
                if offsets[candidate] > start_char and offsets[candidate] > offsets[candidate - 1]:
                    split_tok = candidate
                    break

            # If a single code point spans more than max_tokens BPE tokens, keep it intact.
            if split_tok == -1:
                probe = end_tok + 1
                while probe < n_tokens and offsets[probe] <= start_char:
                    probe += 1
                if probe >= n_tokens:
                    parts.append(text[start_char:])
                    break
                split_tok = probe

            end_char = offsets[split_tok]
            parts.append(text[start_char:end_char])
            start_tok = split_tok
            start_char = end_char

        return parts

    def split_text_by_tokens(self, text: str, max_tokens: int) -> list[str]:
        return self.split_text_lossless(text, max_tokens)

    def estimate_message_tokens(self, message: Mapping[str, Any]) -> int:
        """Conservatively estimate prompt tokens for a single chat message."""
        tokens = _TOKENS_PER_MESSAGE
        role = message.get("role")
        if isinstance(role, str) and role:
            tokens += self.count_tokens(role)

        name = message.get("name")
        if isinstance(name, str) and name:
            tokens += self.count_tokens(name)

        content = message.get("content")
        if isinstance(content, str):
            tokens += self.count_tokens(content)
        elif content is not None:
            serialized = json.dumps(content, ensure_ascii=False, separators=(",", ":"))
            tokens += self.count_tokens(serialized)

        return tokens

    def estimate_schema_tokens(
        self,
        response_model: type[BaseModel] | Mapping[str, Any],
    ) -> int:
        """Estimate token footprint of a JSON schema passed to structured generation."""
        schema_dict = (
            response_model.model_json_schema()
            if isinstance(response_model, type) and issubclass(response_model, BaseModel)
            else dict(response_model)
        )
        serialized = json.dumps(schema_dict, ensure_ascii=False, separators=(",", ":"))
        return self.count_tokens(serialized)

    def estimate_payload_tokens(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        schema_tokens: int = 0,
        output_reserve: int = 0,
        response_model: type[BaseModel] | Mapping[str, Any] | None = None,
    ) -> int:
        """Estimate total request budget: messages + JSON schema overhead + output reserve."""
        if schema_tokens < 0:
            raise ValueError("schema_tokens must be >= 0")
        if output_reserve < 0:
            raise ValueError("output_reserve must be >= 0")

        message_tokens = (
            sum(self.estimate_message_tokens(msg) for msg in messages) + _REPLY_PRIME_TOKENS
            if messages
            else 0
        )
        effective_schema_tokens = (
            self.estimate_schema_tokens(response_model)
            if response_model is not None and schema_tokens == 0
            else schema_tokens
        )
        return message_tokens + effective_schema_tokens + output_reserve

    def fits_budget(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        context_limit: int,
        schema_tokens: int = 0,
        output_reserve: int = 0,
        response_model: type[BaseModel] | Mapping[str, Any] | None = None,
    ) -> bool:
        """Return True iff estimated payload + schema + output reserve <= context_limit."""
        if context_limit < 1:
            raise ValueError("context_limit must be >= 1")
        total = self.estimate_payload_tokens(
            messages,
            schema_tokens=schema_tokens,
            output_reserve=output_reserve,
            response_model=response_model,
        )
        return total <= context_limit


__all__ = [
    "CL100K_CACHE_FILENAME",
    "CL100K_CACHE_SHA256",
    "LosslessCodePointSplitter",
    "PINNED_TOKENIZER_VERSION",
    "PinnedLosslessTokenizer",
    "TokenizerAssetStatus",
    "verify_cached_cl100k_asset",
    "verify_cl100k_cache_file",
]
