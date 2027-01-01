"""Strict Pydantic request and response schemas for WikiMe inference APIs."""

from __future__ import annotations

from typing import Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TokenUsage(StrictModel):
    prompt_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)


class EmbeddingRequest(StrictModel):
    model: str = Field(min_length=1, max_length=256)
    input: Union[str, list[str]]
    input_type: Literal["query", "passage"] = "passage"
    instruction: Optional[str] = Field(default=None, max_length=2048)
    dimensions: Optional[int] = None
    encoding_format: Literal["float"] = "float"
    truncate: bool = True


class EmbeddingDataItem(StrictModel):
    index: int = Field(ge=0)
    object: Literal["embedding"] = "embedding"
    embedding: list[float]


class EmbeddingResponse(StrictModel):
    object: Literal["list"] = "list"
    model: str
    model_version: str
    data: list[EmbeddingDataItem]
    usage: TokenUsage
    request_id: str


class RerankDocument(StrictModel):
    id: Optional[str] = Field(default=None, max_length=256)
    text: str


class RerankRequest(StrictModel):
    model: str = Field(min_length=1, max_length=256)
    query: str
    documents: list[Union[str, RerankDocument]] = Field(min_length=1, max_length=50)
    instruction: Optional[str] = Field(default=None, max_length=2048)
    top_n: Optional[int] = Field(default=None, ge=1)
    truncate: bool = True


class RerankResultItem(StrictModel):
    index: int = Field(ge=0)
    document_id: Optional[str] = None
    raw_score: float
    probability: float = Field(ge=0.0, le=1.0)


class RerankResponse(StrictModel):
    model: str
    model_version: str
    scoring_method: str
    results: list[RerankResultItem]
    usage: TokenUsage
    request_id: str


class WarmResponse(StrictModel):
    status: Literal["warm"] = "warm"
    model: str
    model_version: str
    vram_allocated_mb: float = Field(ge=0.0)
    request_id: str


class HealthResponse(StrictModel):
    status: Literal["ok"] = "ok"
    service: Literal["embed", "rerank"]
    model: str
    model_loaded: bool
    model_version: str
