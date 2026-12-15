"""Model profile & effort routing helpers for functional NVIDIA NIM selection."""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any, Literal

from app.config import settings

ModelProfile = Literal["everyday", "reasoning"]
EffortLevel = Literal["low", "medium", "high"]

EVERYDAY_MODEL_NAME = "nvidia/nemotron-3.5-lightning-30b-a3b"
REASONING_MODEL_NAME = "nvidia/nemotron-3.5-super-vl-120b-a12b"

_EFFORT_SPECS: dict[tuple[ModelProfile, EffortLevel], dict[str, Any]] = {
    ("everyday", "low"): {
        "max_tokens": 2048,
        "enable_thinking": False,
        "reasoning_effort": None,
    },
    ("everyday", "medium"): {
        "max_tokens": 4096,
        "enable_thinking": True,
        "reasoning_effort": None,
    },
    ("everyday", "high"): {
        "max_tokens": 8192,
        "enable_thinking": True,
        "reasoning_effort": None,
    },
    ("reasoning", "low"): {
        "max_tokens": 2048,
        "enable_thinking": None,
        "reasoning_effort": "none",
    },
    ("reasoning", "medium"): {
        "max_tokens": 4096,
        "enable_thinking": None,
        "reasoning_effort": "low",
    },
    ("reasoning", "high"): {
        "max_tokens": 8192,
        "enable_thinking": None,
        "reasoning_effort": "high",
    },
}


def normalize_model_profile(model_profile: str | None) -> ModelProfile:
    """Validate and normalize model profile to 'everyday' or 'reasoning'."""
    if model_profile is None:
        return "everyday"
    normalized = str(model_profile).strip().lower()
    if normalized == "everyday":
        return "everyday"
    if normalized == "reasoning":
        return "reasoning"
    raise ValueError(f"Unsupported model_profile {model_profile!r}; expected 'everyday' or 'reasoning'.")


def normalize_effort(effort: str | None, think_mode: bool = False) -> EffortLevel:
    """Normalize explicit effort or derive it from legacy think_mode."""
    if effort is None:
        return "high" if think_mode else "low"
    normalized = str(effort).strip().lower()
    if normalized == "low":
        return "low"
    if normalized == "medium":
        return "medium"
    if normalized == "high":
        return "high"
    raise ValueError(f"Unsupported effort {effort!r}; expected 'low', 'medium', or 'high'.")


def resolve_answer_model_params(
    model_profile: str | None,
    effort: str | None,
    think_mode: bool = False,
    *,
    everyday_model: str | None = None,
    reasoning_model: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Resolve provider model name and chat completion kwargs from profile and effort."""
    profile = normalize_model_profile(model_profile)
    resolved_effort = normalize_effort(effort, think_mode)

    if profile == "reasoning":
        model_name = (reasoning_model or getattr(settings, "REASONING_MODEL", "") or REASONING_MODEL_NAME).strip()
    else:
        model_name = (everyday_model or getattr(settings, "EVERYDAY_MODEL", "") or EVERYDAY_MODEL_NAME).strip()

    spec = dict(_EFFORT_SPECS[(profile, resolved_effort)])
    return model_name, spec


def invoke_stream_chat_with_routing(
    chat_model: Any,
    *,
    messages: Sequence[dict[str, Any]],
    model: str | None,
    temperature: float = 0.2,
    chat_kwargs: Mapping[str, Any] | None = None,
) -> AsyncIterator[str]:
    """Call `chat_model.stream_chat` passing only parameters supported by the implementation."""
    kwargs_in = dict(chat_kwargs or {})
    call_kwargs: dict[str, Any] = {
        "messages": messages,
        "model": model,
        "temperature": temperature,
    }
    optional_candidates: dict[str, Any] = {}
    if "max_tokens" in kwargs_in:
        optional_candidates["max_tokens"] = kwargs_in["max_tokens"]
    if "enable_thinking" in kwargs_in:
        optional_candidates["enable_thinking"] = kwargs_in["enable_thinking"]
    if "reasoning_effort" in kwargs_in:
        optional_candidates["reasoning_effort"] = kwargs_in["reasoning_effort"]

    stream_fn = chat_model.stream_chat
    try:
        sig = inspect.signature(stream_fn)
        params = sig.parameters
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        for key, value in optional_candidates.items():
            if accepts_var_kw or key in params:
                call_kwargs[key] = value
    except (TypeError, ValueError):
        call_kwargs.update(optional_candidates)

    return stream_fn(**call_kwargs)


__all__ = [
    "EVERYDAY_MODEL_NAME",
    "REASONING_MODEL_NAME",
    "EffortLevel",
    "ModelProfile",
    "invoke_stream_chat_with_routing",
    "normalize_effort",
    "normalize_model_profile",
    "resolve_answer_model_params",
]
