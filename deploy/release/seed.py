"""Portable initial library. Only approved, current, published records are eligible.

No database dump, raw Qdrant payload, users, uploads directory, history or executable SQL.
The publisher must review originals, content and rights before approving each digest.
"""

import hashlib
import json
import os
import re
import struct
import sys
from datetime import datetime
from pathlib import Path
from uuid import UUID
from zipfile import ZipFile

from ops import audit, check_idle, qdrant, ready
from sqlalchemy import select, text

from occupational_health.core.config import get_settings
from occupational_health.db.models.content import Chunk, ChunkAnchor, Page
from occupational_health.db.models.documents import (
    Document,
    DocumentFingerprint,
    DocumentVersion,
    StoredFile,
)
from occupational_health.db.models.identity import User
from occupational_health.db.models.taxonomy import (
    Category,
    DocumentRelation,
    DocumentTag,
    Tag,
)
from occupational_health.db.session import SessionLocal
from occupational_health.domain.enums import (
    DocumentRole,
    DocumentStatus,
    LifecycleStatus,
    VersionStatus,
)
from occupational_health.services.indexing.qdrant import QdrantIndexer
from occupational_health.services.indexing.schema import COLLECTION
from occupational_health.services.masking.service import mask_text
from occupational_health.services.retrieval.table_updates import (
    checked_record,
    expected,
    manifest,
)
from occupational_health.storage.files import PrivateFileStorage
from occupational_health.workers.pipeline import point_payload

FIELDS = {
    Document: (
        "id standard_no standard_key document_role edition_year issue_date "
        "effective_date lifecycle_status active_pipeline_revision"
    ),
    DocumentVersion: "id version_number standard_no edition_year effective_date",
    Page: (
        "page_number source_type masked_text effective_char_count noise_char_count "
        "ocr_confidence status"
    ),
    Chunk: (
        "id chunker_version ordinal page_start page_end source_types masked_text "
        "block_type table_header table_id source_table_id row_index section_title "
        "chunk_role parent_chunk_id table_html token_count content_hash "
        "embedding_model embedding_revision embedding_dimensions"
    ),
    ChunkAnchor: (
        "chunk_id page_number start_offset end_offset quote quote_hash anchor_type "
        "match_method confidence status"
    ),
    DocumentRelation: "source_document_id target_document_id relation_type volume_no",
}
TYPES = {
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
FORMAT = "ohkb-approved-v1"
SECRET = re.compile(
    r"(?i)(?:-----BEGIN [A-Z ]*PRIVATE KEY|gh[pousr]_[\w-]{20,}|sk-[\w-]{18,}|Bearer\s+[\w.=/-]{12,}|(?:password|api[_-]?key|session_secret)\s*[:=]\s*\S{5,}|[a-z]:\\users\\|(?:postgresql|redis)://)"
)
DENSE = struct.Struct("<1024f")


def require(value, message):
    if not value:
        raise ValueError(message)


def sha(path):
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


def safe(text):
    require(
        isinstance(text, str)
        and not SECRET.search(text)
        and mask_text(text)[0] == text,
        "含可能的敏感信息，请人工核查并另行制作安全副本",
    )
    return text


def serialize(item):
    obj = {key: getattr(item, key) for key in FIELDS[type(item)].split()}
    for k, v in obj.items():
        if isinstance(v, datetime):
            obj[k] = v.isoformat()
        elif isinstance(v, UUID):
            obj[k] = str(v)
        elif k in ("ocr_confidence", "confidence") and v is not None:
            obj[k] = float(v)
        elif k in ("content_hash", "quote_hash"):
            # A run of digits inside a verified SHA-256 is not personal information.
            content = item.masked_text if k == "content_hash" else item.quote
            require(
                v == hashlib.sha256(content.encode()).hexdigest(), "片段或引文摘要不符"
            )
        elif isinstance(v, str):
            safe(v)
    return obj


def fields(model, record):
    require(set(record) == set(FIELDS[model].split()), "初始化数据字段不匹配")
    out = dict(record)
    for k, v in record.items():
        if v is None:
            continue
        if k in {"issue_date", "effective_date"}:
            out[k] = datetime.fromisoformat(v)
        if k == "lifecycle_status":
            out[k] = LifecycleStatus(v)
        if k == "document_role":
            out[k] = DocumentRole(v)
        if k in {
            "id",
            "active_pipeline_revision",
            "source_document_id",
            "target_document_id",
            "chunk_id",
        }:
            out[k] = UUID(v)
    return out


def sources(db):
    return db.execute(
        select(Document, DocumentVersion, StoredFile, Category.code)
        .join(DocumentVersion, Document.current_version_id == DocumentVersion.id)
        .join(StoredFile, DocumentVersion.file_id == StoredFile.id)
        .join(Category, Document.category_id == Category.id)
        .where(
            Document.status == DocumentStatus.SEARCHABLE,
            Document.deleted_at.is_(None),
            DocumentVersion.status == VersionStatus.CURRENT,
            DocumentVersion.document_id == Document.id,
            DocumentVersion.content_sha256 == StoredFile.sha256,
        )
        .order_by(Document.id)
    ).all()


def inventory(db):
    return dict(
        format=FORMAT,
        documents=[
            dict(
                sha256=f.sha256,
                source_title=d.title,
                public_title="",
                approved=False,
                rights="",
                reviewed=False,
            )
            for d, v, f, c in sources(db)
        ],
    )


def approvals(request):
    require(request["format"] == FORMAT, "清单格式不正确")
    result = {}
    for row in request["documents"]:
        if row.get("approved") is not True:
            continue
        from occupational_health.services.standard_access import restricted

        digest = row["sha256"]
        require(
            not restricted(digest, row.get("source_title"), row.get("public_title")),
            "专业使用材料不能作为公开资料包导出",
        )
        require(
            re.fullmatch("[0-9a-f]{64}", digest) and digest not in result,
            "无效或重复的原件摘要",
        )
        require(
            row.get("reviewed") is True
            and row.get("rights", "").strip()
            and row.get("public_title", "").strip(),
            "须逐份审核发行权、原件及衍生内容，并填写公开标题",
        )
        result[digest] = safe(row["public_title"].strip())
    require(result, "没有已获准发行的原件")
    return result


def vector_bytes(client, chunks):
    ids = [str(c.id) for c in chunks if c.chunk_role != "parent"]
    for pos in range(0, len(ids), 96):
        group = ids[pos : pos + 96]
        points = client.retrieve(
            COLLECTION, ids=group, with_payload=["index_visible"], with_vectors=True
        )
        found = {
            str(p.id): p.vector["masked_dense"]
            for p in points
            if p.payload["index_visible"]
        }
        require(set(group) == set(found), "索引不完整，不能导出")
        for key in group:
            yield DENSE.pack(*found[key])


def active(db, model, d):
    stmt = select(model).where(
        model.version_id == d.current_version_id,
        model.pipeline_revision == d.active_pipeline_revision,
    )
    if model == Chunk:
        stmt = stmt.where(Chunk.index_visible.is_(True)).order_by(Chunk.ordinal)
    return list(db.scalars(stmt))


def write_one(db, client, folder, root, doc, title, annotations):
    d, v, f, category = doc
    digest = f.sha256
    file = (root / f.storage_key).resolve()
    suffix = file.suffix.lower()
    require(
        root in file.parents and suffix in TYPES and sha(file) == digest, "原件校验失败"
    )
    pages = active(db, Page, d)
    chunks = active(db, Chunk, d)
    require(
        pages
        and chunks
        and all(p.status.value in {"completed", "empty"} for p in pages),
        "存在未完成的页面或文档",
    )
    require(
        not any(c.is_edited or c.merged_snapshot for c in chunks),
        "含人工编辑记录，请先审核源文件并重新入库",
    )
    # Never use de-identification as a licence to distribute an unreviewed original.
    for p in pages:
        require(p.cleaned_text == p.masked_text, "存在遮盖内容，原件不得随包导出")
    for c in chunks:
        require(c.raw_text == c.masked_text, "存在遮盖片段，原件不得随包导出")
    tag_names = db.scalars(
        select(Tag.name)
        .join(DocumentTag, Tag.id == DocumentTag.tag_id)
        .where(DocumentTag.document_id == d.id, Tag.created_by.is_(None))
    ).all()
    # Some legacy quote hashes describe a previous parse, not the displayed quote.
    # Transfer only anchors reproducible from the published page, otherwise use page_start/end.
    texts = {p.page_number: p.masked_text for p in pages}
    anchors = [
        serialize(a)
        for a in active(db, ChunkAnchor, d)
        if a.quote
        and a.page_number in texts
        and a.start_offset is not None
        and a.end_offset is not None
        and 0 <= a.start_offset < a.end_offset
        and texts[a.page_number][a.start_offset : a.end_offset] == a.quote
        and hashlib.sha256(a.quote.encode()).hexdigest() == a.quote_hash
    ]
    content = dict(
        document=serialize(d),
        version=serialize(v),
        title=title,
        category=category,
        suffix=suffix,
        tags=[safe(t) for t in tag_names],
        pages=[serialize(p) for p in pages],
        chunks=[serialize(c) for c in chunks],
        offsets=[
            {
                k: n
                for k, n in (c.page_offsets or {}).items()
                if k in {"row_start", "row_end", "header_rows"} and type(n) is int
            }
            for c in chunks
        ],
        anchors=anchors,
        annotations={
            k: r for k, r in annotations.items() if k.startswith(digest + ":")
        },
    )
    dst = folder / (digest + ".zip")
    with ZipFile(dst, "x", compression=8, compresslevel=3) as z:
        z.write(file, "original")
        z.writestr(
            "indexed.json", json.dumps(content, ensure_ascii=False, allow_nan=False)
        )
        with z.open("vectors.f32", "w") as stream:
            for data in vector_bytes(client, chunks):
                stream.write(data)
    require(dst.stat().st_size < 2**31, "单份资料超过 Release 附件上限，需单独处理")
    return {
        "sha256": digest,
        "zip_sha256": sha(dst),
        "points": sum(c.chunk_role != "parent" for c in chunks),
    }


def export(db, client, folder, request):
    approved = approvals(request)
    check_idle(db)
    rows = [r for r in sources(db) if r[2].sha256 in approved]
    require(
        len(rows) == len(approved) and {r[2].sha256 for r in rows} == set(approved),
        "授权清单与当前可检索版本不一致",
    )
    from occupational_health.services.standard_access import restricted

    require(
        not any(restricted(f.sha256, d.standard_no, d.title) for d, v, f, c in rows),
        "受限标准不进入公开包",
    )
    ids = {d.id for d, _, _, _ in rows}
    relations = [
        serialize(x)
        for x in db.scalars(
            select(DocumentRelation).where(
                DocumentRelation.source_document_id.in_(ids),
                DocumentRelation.target_document_id.in_(ids),
            )
        )
    ]
    root = get_settings().storage_root.resolve()
    index = root / "reviewed_tables.json"
    annotations = {}
    cleared = {
        row["sha256"]
        for row in request["documents"]
        if row.get("include_verified_reviews") is True and row.get("approved") is True
    }
    if cleared and index.is_file():
        registered = set(expected().values())
        for k, r in manifest(index.read_bytes())["tables"].items():
            if k.split(":")[0] in cleared:
                current = checked_record(k, r)
                if current["checksum"] in registered:
                    annotations[k] = current
    entries = [
        write_one(db, client, folder, root, row, approved[row[2].sha256], annotations)
        for row in rows
    ]
    summary = dict(
        format=FORMAT,
        documents=entries,
        relations=relations,
        weights=os.environ["KB_WEIGHTS"],
        embedding=get_settings().qwen_model_id,
        dimensions=1024,
    )
    (folder / "manifest.json").write_text(json.dumps(summary, indent=2), "utf8")
    print("已导出", len(entries), "份经审核的原件。请复核全部内容后另行分发。")


def load_one(db, folder, record, admin_id, storage, indexer):
    digest = record["sha256"]
    require(re.fullmatch("[a-f0-9]{64}", digest), "原件摘要无效")
    path = folder / (digest + ".zip")
    from occupational_health.services.standard_access import restricted

    require(not restricted(digest), "受限标准不得使用公开包导入")
    require(sha(path) == record["zip_sha256"], "发行资源包摘要不符")
    with ZipFile(path) as z:
        require(
            sorted(z.namelist()) == ["indexed.json", "original", "vectors.f32"],
            "包含意外成员",
        )
        require(
            all(0 < item.file_size < 512 * 1024 * 1024 for item in z.infolist()),
            "原件或索引大小异常",
        )
        data = json.loads(z.read("indexed.json"))
        require(
            not restricted(digest, data["document"].get("standard_no"), data["title"]),
            "公开资料不能包含未核准的受限标准",
        )
        suffix = data["suffix"]
        require(suffix in TYPES, "未知文件类型")
        with z.open("original") as fp:
            key = storage.save(fp, digest, suffix)
        title = safe(data["title"])
        f = StoredFile(
            sha256=digest,
            storage_key=key,
            original_filename=digest + suffix,
            size_bytes=z.getinfo("original").file_size,
            page_count=len(data["pages"]),
            media_type=TYPES[suffix],
        )
        category = db.scalar(
            select(Category.id).where(Category.code == data["category"])
        )
        require(category, "缺少目标分类")
        d = Document(
            **fields(Document, data["document"]),
            title=title,
            category_id=category,
            uploader_id=admin_id,
            status=DocumentStatus.SEARCHABLE,
        )
        db.add_all([f, d])
        db.flush()
        ver = DocumentVersion(
            **fields(DocumentVersion, data["version"]),
            document_id=d.id,
            file_id=f.id,
            content_sha256=digest,
            created_by=admin_id,
            status=VersionStatus.CURRENT,
        )
        db.add(ver)
        db.flush()
        d.current_version_id = ver.id
        db.add(
            DocumentFingerprint(
                sha256=digest, document_id=d.id, initial_version_id=ver.id
            )
        )
        tags = []
        for name in data["tags"]:
            tag = db.scalar(select(Tag).where(Tag.name == name))
            if not tag:
                tag = Tag(name=name, normalized_name=name.strip().casefold())
                db.add(tag)
                db.flush()
            db.add(DocumentTag(document_id=d.id, tag_id=tag.id))
            tags.append(str(tag.id))
        parent = dict(version_id=ver.id, pipeline_revision=d.active_pipeline_revision)
        for page in data["pages"]:
            db.add(
                Page(
                    **parent,
                    **fields(Page, page),
                    raw_text=page["masked_text"],
                    cleaned_text=page["masked_text"],
                )
            )
        db.flush()
        points = []
        n = 0
        linked = set()
        with z.open("vectors.f32") as vectors:
            for row, offsets in zip(data["chunks"], data["offsets"], strict=True):
                chunk = Chunk(
                    **parent,
                    **fields(Chunk, row),
                    document_id=d.id,
                    index_visible=True,
                    page_offsets=offsets,
                    raw_text=row["masked_text"],
                )
                linked.add(chunk.id)
                db.add(chunk)
                if chunk.chunk_role == "parent":
                    continue
                payload = point_payload(chunk, d, tags)
                payload["index_visible"] = True
                points.append(
                    dict(
                        id=str(chunk.id),
                        vector={
                            "masked_dense": list(DENSE.unpack(vectors.read(DENSE.size)))
                        },
                        payload=payload,
                    )
                )
                n += 1
                if len(points) == 64:
                    db.flush()
                    indexer.upsert(points)
                    points = []
            require(not vectors.read(1) and n == record["points"], "向量计数异常")
        db.flush()
        if points:
            indexer.upsert(points)
        for anchor in data["anchors"]:
            values = fields(ChunkAnchor, anchor)
            require(values["chunk_id"] in linked, "引用位置错误")
            db.add(ChunkAnchor(**parent, **values))
        annotations = data["annotations"]
        for k, v in annotations.items():
            require(
                k.startswith(digest + ":")
                and checked_record(k, v)["checksum"] in expected().values(),
                "未经审核的校订内容",
            )
        return annotations


def initialize(db, client, folder):
    root = get_settings().storage_root.resolve()
    meta = json.loads((folder / "manifest.json").read_bytes())
    require(
        meta["format"] == FORMAT
        and meta["embedding"] == get_settings().qwen_model_id
        and meta["weights"] == os.environ["KB_WEIGHTS"]
        and meta["dimensions"] == 1024
        and meta["documents"],
        "发行资料或向量模型不兼容",
    )
    require(
        not db.scalar(select(Document.id).limit(1))
        and not (root / "reviewed_tables.json").exists()
        and not (root / "objects").exists()
        and client.count(COLLECTION, exact=True).count == 0,
        "拒绝覆盖已有数据",
    )
    admin_id = db.execute(
        select(User.id).where(User.normalized_login == "admin")
    ).scalar_one()
    indexer = QdrantIndexer(client)
    storage = PrivateFileStorage(root)
    annotations = {}
    for rec in meta["documents"]:
        annotations.update(load_one(db, folder, rec, admin_id, storage, indexer))
    for relation in meta["relations"]:
        db.add(DocumentRelation(**fields(DocumentRelation, relation)))
    db.flush()
    if annotations:
        with (root / "reviewed_tables.json").open("x", encoding="utf8") as f:
            json.dump(dict(format=1, tables=annotations), f, ensure_ascii=False)
    return len(meta["documents"]), sum(r["points"] for r in meta["documents"])


def main():
    action, folder = sys.argv[1], Path(sys.argv[2])
    client = qdrant()
    try:
        ready(client)
        with SessionLocal.begin() as db:
            if action in ("catalog", "export"):
                db.execute(
                    text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                )
                require(not any(folder.iterdir()), "输出目录非空")
                if action == "catalog":
                    with (folder / "review.json").open("x", encoding="utf8") as fp:
                        json.dump(inventory(db), fp, ensure_ascii=False, indent=2)
                    print("已生成内部逐份审核清单，默认均不允许导出。")
                else:
                    export(
                        db,
                        client,
                        folder,
                        json.loads(Path("/approval.json").read_bytes()),
                    )
            elif action == "import":
                docs, points = initialize(db, client, folder)
            else:
                raise ValueError("未知操作")
        if action == "import":
            result = audit(client)
            require(
                result["documents"] == docs and result["points"] == points,
                "导入清单核对失败",
            )
    finally:
        client.close()


if __name__ == "__main__":
    main()
