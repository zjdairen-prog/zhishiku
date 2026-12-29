"""Read-only verification of the active PostgreSQL and Qdrant index sets.

Run from backend using .venv/Scripts/python.exe ../deploy/scripts/check_index_alignment.py.
Stop indexing first. Exit status 1 means the active sets do not agree.
"""

from __future__ import annotations

from qdrant_client import QdrantClient
from qdrant_client.http import models
from sqlalchemy import select

from occupational_health.core.config import get_settings
from occupational_health.db.models.content import Chunk
from occupational_health.db.models.documents import Document, DocumentVersion
from occupational_health.db.session import SessionLocal
from occupational_health.domain.enums import ChunkRole, DocumentStatus, VersionStatus
from occupational_health.services.indexing.schema import COLLECTION


def expected_ids(db):
    # Match workers.pipeline and retrieval.visibility. A visible parent supplies
    # context at read time; it has no vector of its own.
    stmt = (
        select(Chunk.id)
        .join(Document, Document.id == Chunk.document_id)
        .join(DocumentVersion, DocumentVersion.id == Chunk.version_id)
        .where(
            Chunk.index_visible.is_(True),
            Chunk.chunk_role != ChunkRole.PARENT.value,
            Document.status == DocumentStatus.SEARCHABLE,
            Document.deleted_at.is_(None),
            Document.current_version_id == Chunk.version_id,
            DocumentVersion.document_id == Document.id,
            Document.active_pipeline_revision == Chunk.pipeline_revision,
            DocumentVersion.status == VersionStatus.CURRENT,
        )
    )
    return {str(value) for value in db.scalars(stmt)}


def compare(client, expected: set[str]):
    visible = set()
    total = 0
    if client.collection_exists(COLLECTION):
        total = client.count(COLLECTION, exact=True).count
        scope = models.Filter(
            must=[models.FieldCondition(key="index_visible", match=models.MatchValue(value=True))]
        )
        offset = None
        while True:
            points, offset = client.scroll(
                COLLECTION,
                scroll_filter=scope,
                offset=offset,
                limit=2000,
                with_vectors=False,
                with_payload=False,
            )
            visible.update(str(p.id) for p in points)
            if offset is None:
                break
    return dict(
        expected=len(expected),
        visible=len(visible),
        total=total,
        inactive=total - len(visible),
        missing=len(expected - visible),
        unexpected=len(visible - expected),
    )


def main() -> int:
    settings = get_settings()
    with SessionLocal() as db:
        expected = expected_ids(db)
    client = QdrantClient(
        url=settings.qdrant_url,
        api_key=settings.qdrant_api_key.get_secret_value(),
        timeout=30,
    )
    try:
        result = compare(client, expected)
    finally:
        client.close()
    print(
        f"PostgreSQL 应入索引 {result['expected']}，Qdrant 可见 {result['visible']}，"
        f"集合总数 {result['total']}，未标为可见 {result['inactive']}"
    )
    print(f"缺失 {result['missing']}，多余可见点 {result['unexpected']}")
    if result["missing"] or result["unexpected"] or result["inactive"] < 0:
        print("存在差异。暂停写入并复核索引与数据库的备份批次。未改动任何数据。")
        return 1
    print("当前有效片段与可见索引点 ID 一致。" if expected else "当前没有应入索引的片段。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
