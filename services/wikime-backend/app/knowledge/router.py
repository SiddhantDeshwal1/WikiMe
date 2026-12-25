"""FastAPI routes for knowledge ingestion, review, conflicts, memories, and search."""

from __future__ import annotations

import json
import uuid
from typing import Annotated

import asyncpg
from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException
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
    UnitDecisionRequest,
    UnitDecisionResponse,
    UnitListResponse,
    UpdateMemoryTagsRequest,
)
from app.knowledge.service import (
    IngestService,
    MemorySearchService,
    get_qdrant_store,
)
from app.knowledge.storage import (
    StagedUploadFile,
    UploadValidationError,
    stream_and_validate_uploads,
    stream_and_validate_uploads_partial,
    validate_pasted_text_limit,
)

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


def _guard_ingest_content_length(
    request: Request,
    *,
    is_multipart: bool,
    cfg: Settings,
) -> None:
    """Reject obviously oversized ingest payloads before parsing request body."""
    raw_cl = request.headers.get("content-length")
    if raw_cl is None or not raw_cl.strip():
        return
    try:
        content_length = int(raw_cl.strip())
    except ValueError as exc:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_CONTENT_LENGTH",
            detail="Content-Length header must be a non-negative integer.",
        ) from exc
    if content_length < 0:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_CONTENT_LENGTH",
            detail="Content-Length header must be a non-negative integer.",
        )
    if is_multipart:
        max_bytes = cfg.MAX_UPLOAD_TOTAL_BYTES + (cfg.MAX_SOURCE_CHARS * 4) + (2 * 1024 * 1024)
    else:
        max_bytes = max(1024 * 1024, cfg.MAX_SOURCE_CHARS * 6)
    if content_length > max_bytes:
        raise UploadValidationError(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            code="REQUEST_TOO_LARGE",
            detail=f"Request body exceeds maximum allowed size of {max_bytes} bytes.",
        )


def _translate_multipart_error(detail: str, *, cfg: Settings) -> ApiError:
    """Map Starlette multipart limit errors to typed ApiError responses."""
    lowered = detail.lower()
    if "too many files" in lowered:
        return UploadValidationError(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            code="TOO_MANY_FILES",
            detail=f"Maximum {cfg.MAX_UPLOAD_FILES} files allowed per upload.",
        )
    if "too many fields" in lowered:
        return UploadValidationError(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            code="TOO_MANY_FIELDS",
            detail="Multipart request contains too many form fields.",
        )
    if "part exceeded maximum size" in lowered:
        return UploadValidationError(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            code="TEXT_TOO_LARGE",
            detail=f"Form field exceeds maximum size for {cfg.MAX_SOURCE_CHARS} characters.",
        )
    return ApiError(
        status_code=status.HTTP_400_BAD_REQUEST,
        code="INVALID_MULTIPART",
        detail=detail or "Invalid multipart/form-data payload.",
    )


def _parse_bool_form_field(raw_val: str, *, code: str, field_name: str) -> bool:
    normalized = raw_val.strip().lower()
    if normalized in {"true", "1", "yes", "on"}:
        return True
    if normalized in {"", "false", "0", "no", "off"}:
        return False
    raise ApiError(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        code=code,
        detail=f"'{field_name}' must be a boolean.",
    )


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
    allow_partial = False
    multi_source_batch = False
    rejected_files: list[dict[str, str]] = []
    staged_files: list[StagedUploadFile] = []

    if "application/json" in content_type:
        _guard_ingest_content_length(request, is_multipart=False, cfg=cfg)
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
        raw_multi_source_batch = raw_body.get("multi_source_batch", False)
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
        if not isinstance(raw_multi_source_batch, bool):
            raise ApiError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="INVALID_MULTI_SOURCE_BATCH",
                detail="'multi_source_batch' must be a boolean.",
            )
        validate_pasted_text_limit(raw_text, max_chars=cfg.MAX_SOURCE_CHARS)
        text = raw_text
        title = raw_title
        chat_origin = raw_chat_origin
        multi_source_batch = raw_multi_source_batch
    elif "multipart/form-data" in content_type:
        _guard_ingest_content_length(request, is_multipart=True, cfg=cfg)
        # Allow excess files past the parser ceiling so partial/batch mode can report per-file TOO_MANY_FILES;
        # non-partial uploads still enforce cfg.MAX_UPLOAD_FILES in stream_and_validate_uploads().
        max_form_files = max(cfg.MAX_UPLOAD_FILES * 2, 20)
        max_form_fields = max(16, cfg.MAX_UPLOAD_FILES + 10)
        max_form_part_bytes = max(1024 * 1024, cfg.MAX_SOURCE_CHARS * 4)
        try:
            form = await request.form(
                max_files=max_form_files,
                max_fields=max_form_fields,
                max_part_size=max_form_part_bytes,
            )
        except MultiPartException as exc:
            raise _translate_multipart_error(exc.message, cfg=cfg) from exc
        except StarletteHTTPException as exc:
            raise _translate_multipart_error(str(exc.detail), cfg=cfg) from exc

        raw_text = form.get("text")
        raw_title = form.get("title")
        raw_conv_id = form.get("conversation_id")
        raw_chat_origin = form.get("chat_origin")
        raw_allow_partial = form.get("allow_partial")
        raw_multi_source_batch = form.get("multi_source_batch")
        text = raw_text if isinstance(raw_text, str) else None
        validate_pasted_text_limit(text, max_chars=cfg.MAX_SOURCE_CHARS)
        title = raw_title if isinstance(raw_title, str) else None
        if isinstance(raw_conv_id, str) and raw_conv_id.strip():
            conversation_id = parse_chat_ref(raw_conv_id)
        if isinstance(raw_chat_origin, str):
            chat_origin = _parse_bool_form_field(
                raw_chat_origin,
                code="INVALID_CHAT_ORIGIN",
                field_name="chat_origin",
            )
        if isinstance(raw_allow_partial, str):
            allow_partial = _parse_bool_form_field(
                raw_allow_partial,
                code="INVALID_ALLOW_PARTIAL",
                field_name="allow_partial",
            )
        if isinstance(raw_multi_source_batch, str):
            multi_source_batch = _parse_bool_form_field(
                raw_multi_source_batch,
                code="INVALID_MULTI_SOURCE_BATCH",
                field_name="multi_source_batch",
            )

        upload_items: list[UploadFile] = []
        for field_name in ("files", "files[]"):
            for item in form.getlist(field_name):
                if isinstance(item, UploadFile) and item.filename:
                    upload_items.append(item)

        if upload_items:
            if allow_partial or multi_source_batch:
                staged_files, rejected_files = await stream_and_validate_uploads_partial(
                    files=upload_items,
                    storage_root=cfg.UPLOAD_STORAGE_ROOT,
                    workspace_id=auth.workspace_id,
                    staging_batch_id=uuid.uuid4(),
                    max_files=cfg.MAX_UPLOAD_FILES,
                    max_file_bytes=cfg.MAX_UPLOAD_FILE_BYTES,
                    max_total_bytes=cfg.MAX_UPLOAD_TOTAL_BYTES,
                )
                if not staged_files and not (text or "").strip() and rejected_files:
                    return JSONResponse(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        content={
                            "code": "ALL_FILES_REJECTED",
                            "detail": "All uploaded files were rejected.",
                            "rejected_files": rejected_files,
                        },
                    )
            else:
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

    if multi_source_batch or allow_partial:
        status_code, response_body = await svc.submit_ingest_batch(
            conn,
            auth=auth,
            text=text,
            title=title,
            staged_files=staged_files,
            rejected_files=rejected_files,
            idempotency_key=idempotency_key,
            conversation_id=conversation_id,
            chat_origin=chat_origin,
        )
    else:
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
    if response_body.get("conversation_id") or any(
        item.get("conversation_id") for item in (response_body.get("items") or ())
    ):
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
    deprecated=True,
)
async def list_ingest_assertions(
    ingest_id: uuid.UUID,
    response: Response,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: IngestSvcDep,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    response.headers["Deprecation"] = "true"
    return await svc.list_draft_assertions(
        conn,
        auth=auth,
        ingest_id=ingest_id,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/ingest/{ingest_id}/units",
    response_model=UnitListResponse,
    summary="List source-linked knowledge units for an ingest draft",
)
async def list_ingest_units(
    ingest_id: uuid.UUID,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: IngestSvcDep,
    publication_state: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    return await svc.list_draft_units(
        conn,
        auth=auth,
        ingest_id=ingest_id,
        publication_state=publication_state,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/ingest/{ingest_id}/units/{unit_id}/decision",
    response_model=UnitDecisionResponse,
    summary="Apply a user review decision to a knowledge unit",
)
async def decide_ingest_unit(
    ingest_id: uuid.UUID,
    unit_id: uuid.UUID,
    payload: UnitDecisionRequest,
    auth: KnowledgeAuthDep,
    conn: DbConnDep,
    svc: IngestSvcDep,
):
    return await svc.decide_draft_unit(
        conn,
        auth=auth,
        ingest_id=ingest_id,
        unit_id=unit_id,
        body=payload,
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
