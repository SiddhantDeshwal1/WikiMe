"""FastAPI SSE chat proxy and conversation history endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import asyncpg
from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import StreamingResponse
from wikime_db.repositories import ConversationRepository

from app.ai_client import AiClientProtocol, AiServiceError, get_ai_client
from app.auth.deps import ApiError, KnowledgeAuthDep
from app.chat.schemas import (
    ChatMessageDTO,
    ChatRequest,
    ConversationDetailDTO,
    ConversationDTO,
    ConversationListResponse,
    DeleteConversationResponse,
)
from app.db import get_conn, get_db_pool

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["chat"])

DbConnDep = Annotated[asyncpg.Connection, Depends(get_conn)]
AiClientDep = Annotated[AiClientProtocol, Depends(get_ai_client)]


def _format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def _row_to_conversation_dto(row: dict[str, Any]) -> ConversationDTO:
    ts = row.get("last_message_at") or row["updated_at"] or row["created_at"]
    return ConversationDTO(
        id=row["id"],
        title=str(row.get("title") or "New Chat"),
        last_message_at=row.get("last_message_at"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        timestamp=ts,
    )


def _row_to_message_dto(row: dict[str, Any]) -> ChatMessageDTO:
    return ChatMessageDTO(
        id=row["id"],
        role=str(row["role"]),
        content=str(row.get("content") or ""),
        status=str(row.get("status") or "completed"),
        timestamp=row["created_at"],
        created_at=row["created_at"],
        citations=list(row.get("citations") or []),
        retrieval_metadata=dict(row.get("retrieval_metadata") or {}),
    )


async def _replay_existing_response_sse(
    *,
    conversation_id: uuid.UUID,
    assistant_msg: dict[str, Any],
) -> AsyncIterator[str]:
    msg_status = str(assistant_msg.get("status") or "completed")
    content = str(assistant_msg.get("content") or "")
    citations = list(assistant_msg.get("citations") or [])

    if msg_status == "no_answer":
        yield _format_sse(
            "no_answer",
            {"message": content or "Nothing found in your saved knowledge."},
        )
        finish_reason = "no_answer"
    elif msg_status == "failed":
        yield _format_sse(
            "error",
            {
                "code": "AI_SERVICE_ERROR",
                "message": content or "Chat generation failed.",
                "retryable": True,
            },
        )
        finish_reason = "error"
    else:
        if content:
            yield _format_sse("token", {"token": content})
        for cit in citations:
            yield _format_sse("citation", cit)
        finish_reason = "stop" if msg_status == "completed" else msg_status

    yield _format_sse(
        "done",
        {
            "conversation_id": str(conversation_id),
            "message_id": str(assistant_msg["id"]),
            "finish_reason": finish_reason,
            "replayed": True,
        },
    )


@router.post(
    "/chat",
    summary="Stream grounded RAG chat response over SSE",
)
async def stream_chat(
    payload: ChatRequest,
    request: Request,
    auth: KnowledgeAuthDep,
    ai_client: AiClientDep,
):
    query = (payload.query or "").strip()
    if not query:
        raise ApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="EMPTY_QUERY",
            detail="Query must not be empty.",
        )

    request_id = request.headers.get("x-request-id")
    conv_repo = ConversationRepository()
    pool = get_db_pool()

    conv_id: uuid.UUID | None = payload.conversation_id
    assistant_msg_id: uuid.UUID | None = None
    history: list[dict[str, str]] = []

    if not payload.temporary:
        async with pool.acquire() as conn:
            if conv_id is not None:
                existing_conv = await conv_repo.get_conversation(
                    conversation_id=conv_id,
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    conn=conn,
                )
                if existing_conv is None:
                    raise ApiError(
                        status_code=status.HTTP_404_NOT_FOUND,
                        code="CONVERSATION_NOT_FOUND",
                        detail="Conversation not found.",
                    )
                for msg in existing_conv.get("messages") or []:
                    if msg.get("role") in {"user", "assistant"} and msg.get("status") in {
                        "completed",
                        "no_answer",
                    }:
                        history.append(
                            {
                                "role": str(msg["role"]),
                                "content": str(msg.get("content") or ""),
                            }
                        )
                history = history[-10:]
            else:
                created_conv = await conv_repo.create_conversation(
                    workspace_id=auth.workspace_id,
                    user_id=auth.user_id,
                    title=query[:80],
                    conn=conn,
                )
                conv_id = created_conv["id"]

            assert conv_id is not None
            client_req_id = (payload.client_request_id or "").strip() or None
            assistant_req_id = f"{client_req_id}:assistant" if client_req_id else None

            if client_req_id is not None:
                prior_user = await conv_repo.get_message_by_client_request_id(
                    conversation_id=conv_id,
                    client_request_id=client_req_id,
                    conn=conn,
                )
                if prior_user is not None:
                    prior_assistant = (
                        await conv_repo.get_message_by_client_request_id(
                            conversation_id=conv_id,
                            client_request_id=assistant_req_id or "",
                            conn=conn,
                        )
                    )
                    if prior_assistant is None or prior_assistant["status"] in {
                        "pending",
                        "streaming",
                    }:
                        raise ApiError(
                            status_code=status.HTTP_409_CONFLICT,
                            code="CLIENT_REQUEST_IN_PROGRESS",
                            detail="A response for this client_request_id is already in progress.",
                        )
                    return StreamingResponse(
                        _replay_existing_response_sse(
                            conversation_id=conv_id,
                            assistant_msg=prior_assistant,
                        ),
                        media_type="text/event-stream",
                        headers={
                            "Cache-Control": "no-cache",
                            "Connection": "keep-alive",
                            "X-Accel-Buffering": "no",
                        },
                    )

            now = datetime.now(UTC)
            try:
                async with conn.transaction():
                    await conv_repo.append_message(
                        conversation_id=conv_id,
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        role="user",
                        content=query,
                        status="completed",
                        client_request_id=client_req_id,
                        now=now,
                        conn=conn,
                    )
                    assistant_row = await conv_repo.append_message(
                        conversation_id=conv_id,
                        workspace_id=auth.workspace_id,
                        user_id=auth.user_id,
                        role="assistant",
                        content="",
                        status="streaming",
                        client_request_id=assistant_req_id,
                        now=now + timedelta(microseconds=1),
                        conn=conn,
                    )
                    assistant_msg_id = assistant_row["id"]
            except asyncpg.UniqueViolationError as exc:
                raise ApiError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="CLIENT_REQUEST_IN_PROGRESS",
                    detail="Duplicate client_request_id is already being processed.",
                ) from exc

    async def _persist_completion(
        *,
        content: str,
        final_status: str,
        citations: list[dict[str, Any]],
        retrieval_metadata: dict[str, Any],
    ) -> None:
        if payload.temporary or assistant_msg_id is None:
            return
        try:
            async with pool.acquire() as persist_conn:
                await conv_repo.update_message_completion(
                    message_id=assistant_msg_id,
                    content=content,
                    status=final_status,
                    citations=citations,
                    retrieval_metadata=retrieval_metadata,
                    completed_at=datetime.now(UTC),
                    conn=persist_conn,
                )
        except Exception:
            logger.exception(
                "Failed to persist completion for assistant message %s",
                assistant_msg_id,
            )

    async def _event_stream() -> AsyncIterator[str]:
        tokens: list[str] = []
        citations: list[dict[str, Any]] = []
        retrieval_metadata: dict[str, Any] = {}
        final_status = "completed"
        finish_reason = "stop"
        no_answer_text = ""
        error_text = ""
        done_emitted = False

        ai_stream = ai_client.stream_rag_chat(
            workspace_id=str(auth.workspace_id),
            user_id=str(auth.user_id),
            conversation_id=str(conv_id) if conv_id else None,
            query=query,
            history=history,
            think_mode=payload.think_mode,
            request_id=request_id,
        )

        try:
            async for evt in ai_stream:
                if await request.is_disconnected():
                    final_status = "stopped"
                    finish_reason = "client_disconnected"
                    break

                evt_name = str(evt.get("event") or "message")
                evt_data = evt.get("data")
                if not isinstance(evt_data, dict):
                    evt_data = {"value": evt_data}

                if evt_name == "status":
                    yield _format_sse("status", evt_data)
                elif evt_name == "token":
                    token_piece = str(
                        evt_data["token"]
                        if "token" in evt_data
                        else evt_data.get("content", "")
                    )
                    if token_piece:
                        tokens.append(token_piece)
                    yield _format_sse("token", {"token": token_piece})
                elif evt_name == "citation":
                    citations.append(evt_data)
                    yield _format_sse("citation", evt_data)
                elif evt_name == "no_answer":
                    final_status = "no_answer"
                    finish_reason = "no_answer"
                    no_answer_text = str(
                        evt_data.get("message")
                        or "Nothing found in your saved knowledge."
                    )
                    yield _format_sse("no_answer", {"message": no_answer_text})
                elif evt_name == "error":
                    final_status = "failed"
                    finish_reason = "error"
                    error_text = str(
                        evt_data.get("message")
                        or evt_data.get("detail")
                        or "AI service failed while generating an answer."
                    )
                    yield _format_sse(
                        "error",
                        {
                            "code": str(evt_data.get("code") or "AI_SERVICE_ERROR"),
                            "message": error_text,
                            "retryable": bool(evt_data.get("retryable", True)),
                        },
                    )
                elif evt_name == "done":
                    if isinstance(evt_data.get("retrieval_metadata"), dict):
                        retrieval_metadata = dict(evt_data["retrieval_metadata"])
                    if evt_data.get("finish_reason"):
                        finish_reason = str(evt_data["finish_reason"])
                    yield _format_sse(
                        "done",
                        {
                            "conversation_id": str(conv_id) if conv_id else None,
                            "message_id": (
                                str(assistant_msg_id) if assistant_msg_id else None
                            ),
                            "finish_reason": finish_reason,
                        },
                    )
                    done_emitted = True
                    break

            if not done_emitted and final_status != "stopped":
                yield _format_sse(
                    "done",
                    {
                        "conversation_id": str(conv_id) if conv_id else None,
                        "message_id": (
                            str(assistant_msg_id) if assistant_msg_id else None
                        ),
                        "finish_reason": finish_reason,
                    },
                )
        except asyncio.CancelledError:
            final_status = "stopped"
            finish_reason = "client_disconnected"
            raise
        except AiServiceError as exc:
            final_status = "failed"
            finish_reason = "error"
            error_text = exc.detail
            yield _format_sse(
                "error",
                {
                    "code": exc.code,
                    "message": exc.detail,
                    "retryable": exc.retryable,
                },
            )
            yield _format_sse(
                "done",
                {
                    "conversation_id": str(conv_id) if conv_id else None,
                    "message_id": str(assistant_msg_id) if assistant_msg_id else None,
                    "finish_reason": "error",
                },
            )
        except Exception:
            logger.exception("Unexpected chat streaming error")
            final_status = "failed"
            finish_reason = "error"
            error_text = "Unexpected error while streaming chat response."
            yield _format_sse(
                "error",
                {
                    "code": "CHAT_STREAM_ERROR",
                    "message": error_text,
                    "retryable": True,
                },
            )
            yield _format_sse(
                "done",
                {
                    "conversation_id": str(conv_id) if conv_id else None,
                    "message_id": str(assistant_msg_id) if assistant_msg_id else None,
                    "finish_reason": "error",
                },
            )
        finally:
            if hasattr(ai_stream, "aclose"):
                try:
                    await asyncio.shield(ai_stream.aclose())
                except BaseException:
                    logger.debug("Ignoring stream close error", exc_info=True)

            final_content = "".join(tokens)
            if not final_content:
                if final_status == "no_answer":
                    final_content = no_answer_text or "Nothing found in your saved knowledge."
                elif final_status == "failed":
                    final_content = error_text

            if not payload.temporary and assistant_msg_id is not None:
                await asyncio.shield(
                    _persist_completion(
                        content=final_content,
                        final_status=final_status,
                        citations=citations,
                        retrieval_metadata=retrieval_metadata,
                    )
                )

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/conversations",
    response_model=ConversationListResponse,
    summary="List conversations",
)
async def list_conversations(
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    repo = ConversationRepository()
    rows = await repo.list_conversations(
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        limit=limit,
        offset=offset,
        conn=conn,
    )
    return ConversationListResponse(
        items=[_row_to_conversation_dto(r) for r in rows]
    )


@router.get(
    "/conversations/{conversation_id}",
    response_model=ConversationDetailDTO,
    summary="Get conversation detail with messages",
)
async def get_conversation(
    conversation_id: uuid.UUID,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
):
    repo = ConversationRepository()
    conv = await repo.get_conversation(
        conversation_id=conversation_id,
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        conn=conn,
    )
    if conv is None:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="CONVERSATION_NOT_FOUND",
            detail="Conversation not found.",
        )
    base = _row_to_conversation_dto(conv)
    return ConversationDetailDTO(
        **base.model_dump(),
        messages=[_row_to_message_dto(m) for m in (conv.get("messages") or [])],
    )


@router.delete(
    "/conversations/{conversation_id}",
    response_model=DeleteConversationResponse,
    summary="Soft-delete a conversation",
)
async def delete_conversation(
    conversation_id: uuid.UUID,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
):
    repo = ConversationRepository()
    deleted = await repo.soft_delete_conversation(
        conversation_id=conversation_id,
        workspace_id=auth.workspace_id,
        user_id=auth.user_id,
        conn=conn,
    )
    if not deleted:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code="CONVERSATION_NOT_FOUND",
            detail="Conversation not found.",
        )
    return DeleteConversationResponse(id=conversation_id, status="DELETED")
