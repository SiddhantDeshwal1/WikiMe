"""Sole Knowledge-First chat orchestrator behind ``POST /internal/v1/rag/stream``.

Fail-loud: raises :class:`KnowledgeRuntimeUnavailableError` with code
``KNOWLEDGE_RUNTIME_UNAVAILABLE`` if required runtime dependencies are missing
(zero silent fallback). Enforces automatic labeled general-knowledge fallback
for healthy general misses, strict refusal for personal misses, note-only
partial answers with explicit gaps, and distinct ``search_degraded`` handling.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.rag.events import RagEvent
from app.rag.evidence_assembler import EvidenceAssembler, EvidencePacket
from app.rag.grounded_answerer import GroundedAnswerer
from app.rag.prompts import (
    OUTSIDE_NOTES_SYSTEM_PROMPT,
    SEARCH_LIMITED_MISS_MESSAGE,
    SEARCH_LIMITED_NOTICE,
)
from app.rag.question_planner import ConditionalQueryPlanner, RequestedPart
from app.rag.safety import wrap_untrusted_source_text
from app.rag.source_retriever import EmbeddingCompatibilityError, SourceRetriever
from app.rag.verification_gate import (
    KnowledgeChangedError,
    VerificationGate,
    build_safe_verbatim_extract,
)

GENERAL_FALLBACK_PREFIX = "I didn’t find this in your saved knowledge.\n\n"
PERSONAL_MISS_MESSAGE = "I didn’t find this in your saved knowledge."
_CITATION_TOKEN_RE = re.compile(r"\s*\[E\d+\]")


class KnowledgeRuntimeUnavailableError(RuntimeError):
    """Raised loudly when the knowledge assistant pipeline is missing required dependencies."""

    def __init__(
        self,
        message: str = "Knowledge assistant runtime is unavailable.",
        *,
        code: str = "KNOWLEDGE_RUNTIME_UNAVAILABLE",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class AssistantRequest:
    """Canonical inbound request payload for one assistant turn."""

    request_id: str
    workspace_id: str
    query: str
    history: tuple[Mapping[str, str], ...] = ()
    user_id: str | None = None
    conversation_id: str | None = None
    model_profile: Literal["everyday", "reasoning"] = "everyday"
    effort: Literal["low", "medium", "high"] = "low"
    think_mode: bool = False
    allow_general_knowledge: bool = False


async def _invoke(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    result = fn(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


def _strip_fake_citations(text: str) -> str:
    return _CITATION_TOKEN_RE.sub("", text or "").strip()


def _empty_route_counts() -> dict[str, int]:
    return {
        "exact": 0,
        "heading": 0,
        "fts": 0,
        "dense": 0,
        "fused": 0,
        "reranked": 0,
        "selected": 0,
    }


def _done_event(
    *,
    request_id: str,
    knowledge_status: str,
    outside_notes: bool,
    route_counts: dict[str, int],
    verification_status: str,
    extra: dict[str, Any] | None = None,
) -> RagEvent:
    payload: dict[str, Any] = {
        "request_id": request_id,
        "knowledge_status": knowledge_status,
        "outside_notes": outside_notes,
        "route_counts": dict(route_counts),
        "verification_status": verification_status,
    }
    if extra:
        payload.update(extra)
    return RagEvent(event="done", data=payload)


class KnowledgeAssistantPipeline:
    """Clean end-to-end Knowledge-First assistant orchestrator."""

    def __init__(
        self,
        *,
        planner: ConditionalQueryPlanner | None = None,
        retriever: SourceRetriever | None = None,
        assembler: EvidenceAssembler | None = None,
        answerer: GroundedAnswerer | None = None,
        verifier: VerificationGate | None = None,
        general_answer_model: Callable[[str, str], Any] | None = None,
        trace_context: Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        self._planner = planner
        self._retriever = retriever
        self._assembler = assembler
        self._answerer = answerer
        self._verifier = verifier
        self._general_answer_model = general_answer_model
        self._trace_context = trace_context

    def _trace_extra(self, request: AssistantRequest, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        merged: dict[str, Any] = {
            "model_profile": request.model_profile,
            "effort": request.effort,
        }
        if self._trace_context is not None:
            ctx = self._trace_context()
            if isinstance(ctx, Mapping):
                for key, val in ctx.items():
                    merged[str(key)] = val
        if extra:
            merged.update(extra)
        return merged

    def _assert_ready(self) -> tuple[
        ConditionalQueryPlanner,
        SourceRetriever,
        EvidenceAssembler,
        GroundedAnswerer,
        VerificationGate,
    ]:
        missing: list[str] = []
        if self._retriever is None:
            missing.append("retriever")
        if self._answerer is None:
            missing.append("answerer")
        if self._verifier is None:
            missing.append("verifier")
        if missing:
            raise KnowledgeRuntimeUnavailableError(
                f"KNOWLEDGE_RUNTIME_UNAVAILABLE: missing required components: {', '.join(missing)}",
                code="KNOWLEDGE_RUNTIME_UNAVAILABLE",
            )
        planner = self._planner if self._planner is not None else ConditionalQueryPlanner()
        assembler = self._assembler if self._assembler is not None else EvidenceAssembler()
        return planner, self._retriever, assembler, self._answerer, self._verifier

    async def _generate_general_fallback(
        self,
        query: str,
        history: Sequence[Mapping[str, str]],
        answerer: GroundedAnswerer,
    ) -> str:
        model = (
            self._general_answer_model
            if self._general_answer_model is not None
            else answerer._answer_model
        )
        history_block = ""
        if history:
            rows = [
                f"{str(t.get('role', 'user')).strip().lower()}: {str(t.get('content', '')).strip()}"
                for t in history[-6:]
                if str(t.get("content", "")).strip()
            ]
            if rows:
                history_block = (
                    f"<conversation_history>\n"
                    f"{wrap_untrusted_source_text(chr(10).join(rows))}\n"
                    f"</conversation_history>\n\n"
                )
        user_prompt = (
            f"{history_block}"
            f"<user_query>\n{wrap_untrusted_source_text(query)}\n</user_query>"
        )
        raw = await _invoke(model, OUTSIDE_NOTES_SYSTEM_PROMPT, user_prompt)
        return _strip_fake_citations(str(raw or ""))

    async def stream(self, request: AssistantRequest) -> AsyncIterator[RagEvent]:
        """Run the Knowledge-First pipeline and yield verified ``RagEvent`` frames."""
        planner, retriever, assembler, answerer, verifier = self._assert_ready()
        rid = request.request_id
        empty_counts = _empty_route_counts()

        yield RagEvent(event="stage", data={"request_id": rid, "stage": "planning"})
        plan = await planner.plan(request.query, history=request.history)

        # Deterministic non-search routes.
        if plan.route == "greeting":
            yield RagEvent(event="token", data={"request_id": rid, "text": plan.direct_response or "Hello!"})
            yield _done_event(
                request_id=rid,
                knowledge_status="none",
                outside_notes=False,
                route_counts=empty_counts,
                verification_status="skipped",
                extra=self._trace_extra(request),
            )
            return

        if plan.route in ("upload_command", "upload_prompt"):
            yield RagEvent(
                event="clarification",
                data={
                    "request_id": rid,
                    "message": plan.clarification_message or "Please attach a file to upload.",
                    "reason": plan.reason,
                    "action": "upload",
                },
            )
            yield _done_event(
                request_id=rid,
                knowledge_status="none",
                outside_notes=False,
                route_counts=empty_counts,
                verification_status="skipped",
                extra=self._trace_extra(request),
            )
            return

        if plan.route == "save_proposal":
            yield RagEvent(
                event="save_proposal",
                data={
                    "request_id": rid,
                    "proposed_text": plan.save_proposal_text or "",
                    "reason": plan.reason,
                },
            )
            yield _done_event(
                request_id=rid,
                knowledge_status="none",
                outside_notes=False,
                route_counts=empty_counts,
                verification_status="skipped",
                extra=self._trace_extra(request),
            )
            return

        if plan.route == "clarification":
            yield RagEvent(
                event="clarification",
                data={
                    "request_id": rid,
                    "message": plan.clarification_message or "Could you clarify your request?",
                    "reason": plan.reason,
                },
            )
            yield _done_event(
                request_id=rid,
                knowledge_status="none",
                outside_notes=False,
                route_counts=empty_counts,
                verification_status="skipped",
                extra=self._trace_extra(request),
            )
            return

        # Use rewritten standalone query when planner condensed a single-part follow-up
        # so cross-encoder reranking does not score sections against raw pronouns ("it").
        effective_query = (
            plan.requested_parts[0].query.strip()
            if (
                plan.planner_used_llm
                and len(plan.requested_parts) == 1
                and plan.requested_parts[0].query.strip()
            )
            else plan.original_query
        )

        # Knowledge query path.
        yield RagEvent(event="stage", data={"request_id": rid, "stage": "retrieving"})
        try:
            initial_result = await retriever.retrieve(
                workspace_id=request.workspace_id,
                original_query=effective_query,
                requested_parts=plan.requested_parts,
                extra_variants=plan.variants,
            )
        except EmbeddingCompatibilityError as exc:
            yield RagEvent(
                event="error",
                data={"request_id": rid, "code": exc.code, "message": exc.message},
            )
            yield _done_event(
                request_id=rid,
                knowledge_status="search_degraded",
                outside_notes=False,
                route_counts=empty_counts,
                verification_status="error",
                extra=self._trace_extra(request),
            )
            return

        yield RagEvent(event="stage", data={"request_id": rid, "stage": "assembling"})

        async def _corrective_retrieve(ws_id: str, gap_parts: list[RequestedPart]) -> Any:
            corr_query = (
                gap_parts[0].query.strip()
                if len(gap_parts) == 1 and gap_parts[0].query.strip()
                else effective_query
            )
            return await retriever.retrieve(
                workspace_id=ws_id,
                original_query=corr_query,
                requested_parts=gap_parts,
            )

        async def _corrective_parts_builder(gap_coverages: list[Any]) -> list[RequestedPart]:
            if planner._planner_mode == "conditional" and not plan.planner_used_llm:
                round2_plan = await planner.plan(
                    plan.original_query,
                    history=request.history,
                    round1_missed=True,
                )
                if round2_plan.planner_used_llm and round2_plan.requested_parts:
                    return list(round2_plan.requested_parts)
            part_map = {p.part_id: p for p in plan.requested_parts}
            return [part_map[c.part_id] for c in gap_coverages if c.part_id in part_map]

        packet: EvidencePacket = await assembler.assemble(
            workspace_id=request.workspace_id,
            original_query=effective_query,
            requested_parts=plan.requested_parts,
            initial_result=initial_result,
            corrective_retrieve=_corrective_retrieve,
            corrective_parts_builder=_corrective_parts_builder,
        )

        # Case 1: Degraded search — NEVER collapse into none or general_fallback.
        if packet.knowledge_status == "search_degraded":
            if packet.citations:
                safe_extract = build_safe_verbatim_extract(packet)
                cmap = packet.citation_map()
                for entry in packet.citations[:4]:
                    if entry.eid in cmap:
                        yield RagEvent(
                            event="citation",
                            data={"request_id": rid, **entry.to_event_dict()},
                        )
                text = f"{SEARCH_LIMITED_NOTICE}\n\n{safe_extract}"
                yield RagEvent(event="token", data={"request_id": rid, "text": text})
                yield _done_event(
                    request_id=rid,
                    knowledge_status="search_degraded",
                    outside_notes=False,
                    route_counts=packet.route_counts,
                    verification_status="safe_extract",
                    extra=self._trace_extra(
                        request,
                        {
                            "degraded_reason": packet.degraded_reason,
                            "structural_flags": list(packet.structural_flags),
                        },
                    ),
                )
            else:
                yield RagEvent(
                    event="no_answer",
                    data={
                        "request_id": rid,
                        "message": SEARCH_LIMITED_MISS_MESSAGE,
                        "knowledge_status": "search_degraded",
                        "degraded_reason": packet.degraded_reason,
                    },
                )
                yield RagEvent(
                    event="token",
                    data={"request_id": rid, "text": SEARCH_LIMITED_MISS_MESSAGE},
                )
                yield _done_event(
                    request_id=rid,
                    knowledge_status="search_degraded",
                    outside_notes=False,
                    route_counts=packet.route_counts,
                    verification_status="not_applicable",
                    extra=self._trace_extra(request, {"degraded_reason": packet.degraded_reason}),
                )
            return

        # Case 2: Healthy empty retrieval.
        if packet.knowledge_status == "none":
            if plan.is_personal_question:
                # Strict refusal — NEVER fall back to general knowledge for personal questions.
                yield RagEvent(
                    event="no_answer",
                    data={
                        "request_id": rid,
                        "message": PERSONAL_MISS_MESSAGE,
                        "knowledge_status": "none",
                        "outside_notes": False,
                    },
                )
                yield RagEvent(event="token", data={"request_id": rid, "text": PERSONAL_MISS_MESSAGE})
                yield _done_event(
                    request_id=rid,
                    knowledge_status="none",
                    outside_notes=False,
                    route_counts=packet.route_counts,
                    verification_status="not_applicable",
                    extra=self._trace_extra(request, {"citations": []}),
                )
                return

            # Healthy general miss — automatic labeled general-knowledge fallback with 0 citations.
            yield RagEvent(event="stage", data={"request_id": rid, "stage": "answering"})
            general_text = await self._generate_general_fallback(
                plan.original_query,
                request.history,
                answerer,
            )
            full_text = f"{GENERAL_FALLBACK_PREFIX}{general_text}"
            yield RagEvent(event="token", data={"request_id": rid, "text": full_text})
            yield _done_event(
                request_id=rid,
                knowledge_status="general_fallback",
                outside_notes=True,
                route_counts=packet.route_counts,
                verification_status="outside_notes",
                extra=self._trace_extra(request, {"citations": []}),
            )
            return

        # Case 3: Supported or partial — buffer draft, verify through 4-layer gate BEFORE emitting any token.
        yield RagEvent(event="stage", data={"request_id": rid, "stage": "answering"})
        draft = await answerer.generate(
            plan.original_query,
            packet,
            history=request.history,
            attempt=1,
        )

        yield RagEvent(event="stage", data={"request_id": rid, "stage": "verifying"})

        async def _repair_fn(feedback: str, attempt_num: int) -> Any:
            return await answerer.generate(
                plan.original_query,
                packet,
                history=request.history,
                repair_feedback=feedback,
                attempt=attempt_num,
            )

        try:
            ver_result = await verifier.verify_and_repair(
                workspace_id=request.workspace_id,
                query=plan.original_query,
                draft_text=draft.text,
                packet=packet,
                repair_fn=_repair_fn,
                requested_parts=plan.requested_parts,
            )
        except KnowledgeChangedError as exc:
            yield RagEvent(
                event="error",
                data={"request_id": rid, "code": exc.code, "message": exc.message},
            )
            yield _done_event(
                request_id=rid,
                knowledge_status=packet.knowledge_status,
                outside_notes=False,
                route_counts=packet.route_counts,
                verification_status="knowledge_changed",
                extra=self._trace_extra(request),
            )
            return

        cmap = packet.citation_map()
        emitted_citations: list[dict[str, Any]] = []
        for eid in ver_result.cited_eids:
            entry = cmap.get(eid)
            if entry is None:
                continue
            event_payload = entry.to_event_dict()
            emitted_citations.append(event_payload)
            yield RagEvent(event="citation", data={"request_id": rid, **event_payload})

        yield RagEvent(event="token", data={"request_id": rid, "text": ver_result.final_text})
        yield _done_event(
            request_id=rid,
            knowledge_status=packet.knowledge_status,
            outside_notes=False,
            route_counts=packet.route_counts,
            verification_status=ver_result.verification_status,
            extra=self._trace_extra(
                request,
                {
                    "citations": emitted_citations,
                    "structural_flags": list(packet.structural_flags),
                    "repairs_used": ver_result.repairs_used,
                    "used_safe_extract": ver_result.used_safe_extract,
                },
            ),
        )


__all__ = [
    "GENERAL_FALLBACK_PREFIX",
    "PERSONAL_MISS_MESSAGE",
    "AssistantRequest",
    "KnowledgeAssistantPipeline",
    "KnowledgeRuntimeUnavailableError",
]
