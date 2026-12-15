"""FastAPI routes for knowledge ingestion, review, conflicts, memories, and search."""

from __future__ import annotations

import json
import uuid
from typing import Annotated

import asyncpg
from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse
from starlette.datastructures import UploadFile
from wikime_db import VectorIndex

from app.ai_client import AiClientProtocol, get_ai_client
from app.auth.deps import ApiError, KnowledgeAuthDep
from app.cache import CacheDep
from app.chat.schemas import parse_chat_ref
from app.config import Settings, get_settings
from app.db import get_conn
from app.knowledge.schemas import (
    ConfirmIngestRequest,
    ConflictListResponse,
    ConflictResolveRequest,
    ConflictResolveResponse,
    DeadReportListResponse,
    DeleteMemoryResponse,
    DiscardIngestRequest,
    DiscardIngestResponse,
    EvidenceInspectionResponse,
    IngestAssertionListResponse,
    IngestCorrectionRequest,
    IngestCorrectionResponse,
    IngestDraftDTO,
    IngestListResponse,
    MemoryCorrectionRequest,
    MemoryCorrectionResponse,
    MemoryDetailDTO,
    MemoryListResponse,
    MemoryTagsResponse,
    PatchIngestRequest,
    SearchResponse,
    SourceDeleteResponse,
    UpdateMemoryTagsRequest,
)
from app.knowledge.service import (
    IngestService,
    MemorySearchService,
    get_qdrant_store,
)
from app.knowledge.storage import StagedUploadFile, stream_and_validate_uploads

router = APIRouter(prefix="/api/v1", tags=["knowledge"])

DbConnDep = Annotated[asyncpg.Connection, Depends(get_conn)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
AiClientDep = Annotated[AiClientProtocol, Depends(get_ai_client)]
QdrantDep = Annotated[VectorIndex, Depends(get_qdrant_store)]


def _get_ingest_service(cfg: SettingsDep, ai_client: AiClientDep) -> IngestService:
    return IngestService(cfg=cfg, ai_client=ai_client)


def _get_memory_service(
    cfg: SettingsDep,
    ai_client: AiClientDep,
    qdrant_store: QdrantDep,
) -> MemorySearchService:
    return MemorySearchService(
        cfg=cfg,
        ai_client=ai_client,
        qdrant_store=qdrant_store,
    )


IngestSvcDep = Annotated[IngestService, Depends(_get_ingest_service)]
MemorySvcDep = Annotated[MemorySearchService, Depends(_get_memory_service)]


@router.post(
    "/ingest",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Submit text or files for knowledge ingestion",
)
async def submit_ingest(
    request: Request,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    cfg: SettingsDep,
    svc: IngestSvcDep,
    cache: CacheDep,
):
    """Accept multipart/form-data or application/json ingestion requests."""
    content_type = (request.headers.get("content-type") or "").lower()
    idempotency_key = (request.headers.get("idempotency-key") or "").strip() or None

    text: str | None = None
    title: str | None = None
    conversation_id: uuid.UUID | None = None
    chat_origin = False
    staged_files: list[StagedUploadFile] = []

    if "application/json" in content_type:
        try:
            raw_body = await request.json()
        except json.JSONDecodeError as exc:
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="INVALID_JSON",
                detail="Invalid JSON payload.",
            ) from exc
        if not isinstance(raw_body, dict):
            raise ApiError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="INVALID_JSON_OBJECT",
                detail="JSON payload must be an object.",
            )
        raw_text = raw_body.get("text")
        raw_title = raw_body.get("title")
        raw_conv_id = raw_body.get("conversation_id")
        raw_chat_origin = raw_body.get("chat_origin", False)
        if raw_text is not None and not isinstance(raw_text, str):
            raise ApiError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="INVALID_TEXT_FIELD",
                detail="'text' must be a string.",
            )
        if raw_title is not None and not isinstance(raw_title, str):
            raise ApiError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="INVALID_TITLE_FIELD",
                detail="'title' must be a string.",
            )
        if raw_conv_id is not None:
            if not isinstance(raw_conv_id, str):
                raise ApiError(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    code="INVALID_CHAT_ID",
                    detail="Invalid conversation identifier.",
                )
            if raw_conv_id.strip():
                conversation_id = parse_chat_ref(raw_conv_id)
        if not isinstance(raw_chat_origin, bool):
            raise ApiError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="INVALID_CHAT_ORIGIN",
                detail="'chat_origin' must be a boolean.",
            )
        text = raw_text
        title = raw_title
        chat_origin = raw_chat_origin
    elif "multipart/form-data" in content_type:
        form = await request.form()
        raw_text = form.get("text")
        raw_title = form.get("title")
        raw_conv_id = form.get("conversation_id")
        raw_chat_origin = form.get("chat_origin")
        text = raw_text if isinstance(raw_text, str) else None
        title = raw_title if isinstance(raw_title, str) else None
        if isinstance(raw_conv_id, str) and raw_conv_id.strip():
            conversation_id = parse_chat_ref(raw_conv_id)
        if isinstance(raw_chat_origin, str):
            normalized_origin = raw_chat_origin.strip().lower()
            if normalized_origin in {"true", "1", "yes", "on"}:
                chat_origin = True
            elif normalized_origin in {"", "false", "0", "no", "off"}:
                chat_origin = False
            else:
                raise ApiError(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    code="INVALID_CHAT_ORIGIN",
                    detail="'chat_origin' must be a boolean.",
                )

        upload_items: list[UploadFile] = []
        for field_name in ("files", "files[]"):
            for item in form.getlist(field_name):
                if isinstance(item, UploadFile) and item.filename:
                    upload_items.append(item)

        if upload_items:
            staged_files = await stream_and_validate_uploads(
                files=upload_items,
                storage_root=cfg.UPLOAD_STORAGE_ROOT,
                workspace_id=auth.workspace_id,
                staging_batch_id=uuid.uuid4(),
                max_files=cfg.MAX_UPLOAD_FILES,
                max_file_bytes=cfg.MAX_UPLOAD_FILE_BYTES,
                max_total_bytes=cfg.MAX_UPLOAD_TOTAL_BYTES,
            )
    else:
        raise ApiError(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            code="UNSUPPORTED_CONTENT_TYPE",
            detail="Content-Type must be application/json or multipart/form-data.",
        )

    status_code, response_body = await svc.submit_ingest(
        conn,
        auth=auth,
        text=text,
        title=title,
        staged_files=staged_files,
        idempotency_key=idempotency_key,
        conversation_id=conversation_id,
        chat_origin=chat_origin,
    )
    if response_body.get("conversation_id"):
        await cache.invalidate_conversations(auth.workspace_id, auth.user_id)
    return JSONResponse(status_code=status_code, content=response_body)


@router.get(
    "/ingest",
    response_model=IngestListResponse,
    summary="List ingest drafts",
)
async def list_ingests(
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: IngestSvcDep,
    status_filter: str = Query("active", alias="status"),
    conversation_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    parsed_conv_id = (
        parse_chat_ref(conversation_id)
        if conversation_id is not None and conversation_id.strip()
        else None
    )
    items = await svc.list_drafts(
        conn,
        auth=auth,
        status_filter=status_filter,
        conversation_id=parsed_conv_id,
        limit=limit,
        offset=offset,
    )
    return IngestListResponse(items=items)


@router.get(
    "/ingest/{ingest_id}",
    response_model=IngestDraftDTO,
    summary="Get ingest draft detail",
)
async def get_ingest(
    ingest_id: uuid.UUID,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: IngestSvcDep,
):
    return await svc.get_draft(conn, auth=auth, ingest_id=ingest_id)


@router.get(
    "/ingest/{ingest_id}/assertions",
    response_model=IngestAssertionListResponse,
    summary="List extracted assertions and evidence excerpts for an ingest draft",
)
async def list_ingest_assertions(
    ingest_id: uuid.UUID,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: IngestSvcDep,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    return await svc.list_draft_assertions(
        conn,
        auth=auth,
        ingest_id=ingest_id,
        limit=limit,
        offset=offset,
    )


@router.patch(
    "/ingest/{ingest_id}",
    response_model=IngestDraftDTO,
    summary="Update draft metadata prior to confirmation",
)
async def patch_ingest(
    ingest_id: uuid.UUID,
    payload: PatchIngestRequest,
    request: Request,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: IngestSvcDep,
):
    request_id = request.headers.get("x-request-id")
    return await svc.patch_draft(
        conn,
        auth=auth,
        ingest_id=ingest_id,
        body=payload,
        request_id=request_id,
    )


@router.post(
    "/ingest/{ingest_id}/corrections",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=IngestCorrectionResponse,
    summary="Submit an explicit user correction against an ingest draft",
)
async def submit_ingest_correction(
    ingest_id: uuid.UUID,
    payload: IngestCorrectionRequest,
    request: Request,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: IngestSvcDep,
):
    idempotency_key = (request.headers.get("idempotency-key") or "").strip() or None
    request_id = request.headers.get("x-request-id")
    http_status, body = await svc.submit_draft_correction(
        conn,
        auth=auth,
        ingest_id=ingest_id,
        body=payload,
        idempotency_key=idempotency_key,
        request_id=request_id,
    )
    return JSONResponse(status_code=http_status, content=body)


@router.post(
    "/ingest/{ingest_id}/confirm",
    summary="Confirm reviewed draft and queue memory publication",
)
async def confirm_ingest(
    ingest_id: uuid.UUID,
    payload: ConfirmIngestRequest,
    request: Request,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: IngestSvcDep,
):
    idempotency_key = (request.headers.get("idempotency-key") or "").strip() or None
    request_id = request.headers.get("x-request-id")
    http_status, body = await svc.confirm_draft(
        conn,
        auth=auth,
        ingest_id=ingest_id,
        body=payload,
        idempotency_key=idempotency_key,
        request_id=request_id,
    )
    return JSONResponse(status_code=http_status, content=body)


@router.post(
    "/ingest/{ingest_id}/discard",
    response_model=DiscardIngestResponse,
    summary="Discard an unindexed ingest draft",
)
async def discard_ingest(
    ingest_id: uuid.UUID,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: IngestSvcDep,
    payload: DiscardIngestRequest | None = None,
):
    result = await svc.discard_draft(
        conn,
        auth=auth,
        ingest_id=ingest_id,
        expected_revision=payload.review_revision if payload else None,
    )
    return DiscardIngestResponse.model_validate(result)


@router.post(
    "/ingest/{ingest_id}/retry",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=IngestDraftDTO,
    summary="Retry a failed ingest draft",
)
async def retry_ingest(
    ingest_id: uuid.UUID,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: IngestSvcDep,
):
    return await svc.retry_draft(conn, auth=auth, ingest_id=ingest_id)


@router.get(
    "/conflicts",
    response_model=ConflictListResponse,
    summary="List conflicts for current user and workspace",
)
async def list_conflicts(
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: IngestSvcDep,
    ingest_id: uuid.UUID | None = None,
    status_filter: str | None = Query("PENDING", alias="status"),
):
    conflicts = await svc.list_conflicts(
        conn,
        auth=auth,
        ingest_id=ingest_id,
        resolution_status=status_filter,
    )
    return ConflictListResponse(conflicts=conflicts)


@router.post(
    "/conflicts/{conflict_id}/resolve",
    response_model=ConflictResolveResponse,
    summary="Resolve a pending conflict",
)
async def resolve_conflict(
    conflict_id: uuid.UUID,
    payload: ConflictResolveRequest,
    request: Request,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: IngestSvcDep,
):
    idempotency_key = (request.headers.get("idempotency-key") or "").strip() or None
    request_id = request.headers.get("x-request-id")
    return await svc.resolve_conflict(
        conn,
        auth=auth,
        conflict_id=conflict_id,
        body=payload,
        idempotency_key=idempotency_key,
        request_id=request_id,
    )


@router.get(
    "/memories",
    response_model=MemoryListResponse,
    summary="List indexed memories",
)
async def list_memories(
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: MemorySvcDep,
    q: str | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    items, total = await svc.list_memories(
        conn,
        auth=auth,
        query=q,
        limit=limit,
        offset=offset,
    )
    return MemoryListResponse(items=items, total=total)


@router.get(
    "/memories/{item_id}",
    response_model=MemoryDetailDTO,
    summary="Get memory item detail",
)
async def get_memory(
    item_id: uuid.UUID,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: MemorySvcDep,
):
    return await svc.get_memory(conn, auth=auth, item_id=item_id)


@router.delete(
    "/memories/{item_id}",
    response_model=DeleteMemoryResponse,
    summary="Soft-delete memory and purge vectors and files",
)
async def delete_memory(
    item_id: uuid.UUID,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: MemorySvcDep,
):
    result = await svc.delete_memory(conn, auth=auth, item_id=item_id)
    return DeleteMemoryResponse.model_validate(result)


@router.put(
    "/memories/{item_id}/tags",
    response_model=MemoryTagsResponse,
    summary="Replace canonical tags for a memory item",
)
async def update_memory_tags(
    item_id: uuid.UUID,
    payload: UpdateMemoryTagsRequest,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: MemorySvcDep,
):
    return await svc.update_memory_tags(
        conn,
        auth=auth,
        item_id=item_id,
        tags=payload.tags,
    )


@router.post(
    "/memories/{item_id}/corrections",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=MemoryCorrectionResponse,
    summary="Open a correction draft against an existing indexed memory",
)
async def submit_memory_correction(
    item_id: uuid.UUID,
    payload: MemoryCorrectionRequest,
    request: Request,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: IngestSvcDep,
):
    idempotency_key = (request.headers.get("idempotency-key") or "").strip() or None
    request_id = request.headers.get("x-request-id")
    http_status, body = await svc.submit_memory_correction(
        conn,
        auth=auth,
        item_id=item_id,
        body=payload,
        idempotency_key=idempotency_key,
        request_id=request_id,
    )
    return JSONResponse(status_code=http_status, content=body)


@router.get(
    "/memories/{item_id}/sources/{source_id}",
    summary="Download authenticated memory source file",
)
async def download_memory_source(
    item_id: uuid.UUID,
    source_id: uuid.UUID,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: MemorySvcDep,
):
    file_path, filename, media_type = await svc.get_download_source(
        conn,
        auth=auth,
        item_id=item_id,
        source_id=source_id,
    )
    return FileResponse(
        path=file_path,
        media_type=media_type,
        filename=filename,
        content_disposition_type="attachment",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.get(
    "/memories/{item_id}/evidence/{evidence_id:path}",
    response_model=EvidenceInspectionResponse,
    summary="Inspect grounded evidence excerpt and claim mappings for a memory",
)
async def inspect_memory_evidence(
    item_id: uuid.UUID,
    evidence_id: str,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: MemorySvcDep,
    version_id: Annotated[uuid.UUID | None, Query()] = None,
    source_revision_id: Annotated[uuid.UUID | None, Query()] = None,
):
    return await svc.get_evidence_inspection(
        conn,
        auth=auth,
        item_id=item_id,
        evidence_id=evidence_id,
        version_id=version_id,
        source_revision_id=source_revision_id,
    )


@router.delete(
    "/sources/{source_revision_id}",
    response_model=SourceDeleteResponse,
    summary="Delete a source revision everywhere across referencing memories",
)
async def delete_source_revision(
    source_revision_id: uuid.UUID,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: MemorySvcDep,
    confirm: bool = Query(False),
):
    return await svc.delete_source_revision(
        conn,
        auth=auth,
        source_revision_id=source_revision_id,
        confirm=confirm,
    )


@router.get(
    "/search",
    response_model=SearchResponse,
    summary="Search across saved memories and conversations",
)
async def search_knowledge(
    request: Request,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: MemorySvcDep,
    q: str = "",
    category: str = "all",
    limit: int = Query(20, ge=1, le=50),
):
    request_id = request.headers.get("x-request-id")
    results = await svc.search(
        conn,
        auth=auth,
        query=q,
        category=category,
        limit=limit,
        request_id=request_id,
    )
    return SearchResponse(results=results, total=len(results))


@router.get(
    "/dead-reports",
    response_model=DeadReportListResponse,
    summary="List failed ingest extractions for triage",
)
async def list_dead_reports(
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: MemorySvcDep,
):
    items = await svc.list_dead_reports(conn, auth=auth)
    return DeadReportListResponse(items=items)
