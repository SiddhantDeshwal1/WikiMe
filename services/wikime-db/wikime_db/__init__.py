"""Shared WikiMe PostgreSQL and Qdrant data access package."""

from wikime_db.pool import (
    acquire_workspace_lock,
    close_pool,
    create_pool,
)
from wikime_db.vector_store import (
    DEFAULT_QDRANT_COLLECTION_NAME,
    EMBEDDING_DIMENSION,
    PAYLOAD_INDEX_FIELDS,
    WIKIME_POINT_NAMESPACE,
    QdrantVectorStore,
    VectorIndex,
    VectorPoint,
    VectorSearchHit,
    make_point_id,
)

__all__ = [
    "DEFAULT_QDRANT_COLLECTION_NAME",
    "EMBEDDING_DIMENSION",
    "PAYLOAD_INDEX_FIELDS",
    "WIKIME_POINT_NAMESPACE",
    "QdrantVectorStore",
    "VectorIndex",
    "VectorPoint",
    "VectorSearchHit",
    "acquire_workspace_lock",
    "close_pool",
    "create_pool",
    "make_point_id",
]
