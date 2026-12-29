"""Offline maintenance on a disposable, restored generation. Never update a live volume."""

from __future__ import annotations

import json
import os
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import UUID

import apply_reviews
from occupational_health.services.standard_access import (
    DIGESTS,
    authorized,
    import_record,
)
import repair_extraction
from check_index_alignment import expected_ids
from ops import check_idle, qdrant, ready
from release_library import APPROVED, check, choices, fingerprints, sha, validate
from seed import load_one, sources
from sqlalchemy import select, text

from occupational_health.core.config import get_settings
from occupational_health.db.models.documents import (
    Document,
    DocumentVersion,
    StoredFile,
)
from occupational_health.db.models.identity import User
from occupational_health.db.models.taxonomy import Category, DocumentRelation
from occupational_health.db.session import SessionLocal
from occupational_health.domain.enums import DocumentRole, LifecycleStatus, RelationKind
from occupational_health.services.documents.service import DocumentService
from occupational_health.services.indexing.qdrant import QdrantIndexer
from occupational_health.services.retrieval.table_upgrade import run
from occupational_health.storage.files import PrivateFileStorage
from occupational_health.workers.pipeline import process_document


class LocalUpload(DocumentService):
    def _enqueue(self, job_id, storage_key):
        # Publish synchronously only after catalog metadata has been written.
        self.stored = self.storage_root / storage_key


def snapshot(db):
    # Include private, pending, historical and soft-deleted records in preservation checks.
    return {
        "documents": set(
            db.execute(
                select(
                    Document.id,
                    Document.current_version_id,
                    Document.active_pipeline_revision,
                    Document.status,
                    Document.title,
                    Document.deleted_at,
                )
            )
        ),
        "versions": set(
            db.execute(
                select(
                    DocumentVersion.id,
                    DocumentVersion.file_id,
                    DocumentVersion.content_sha256,
                )
            )
        ),
        "files": set(
            db.execute(select(StoredFile.id, StoredFile.sha256, StoredFile.storage_key))
        ),
        "users": set(
            db.execute(select(User.id, User.password_hash, User.status, User.role))
        ),
        "index": expected_ids(db),
    }


def conflicts(db, root, data):
    # Same edition may have more than one approved file. Only catalog-managed,
    # unchanged copies can coexist automatically. Users always own their uploads.
    registry = root / "installed_catalog.json"
    managed = json.loads(registry.read_bytes()) if registry.is_file() else {}
    known = {r["sha256"]: r["number"] for r in choices(data["documents"])}
    valid = {
        doc.id
        for doc, ver, f, category in sources(db)
        if managed.get(f.sha256) == str(doc.id)
        and known.get(f.sha256) == doc.standard_no
    }
    return {
        no
        for did, no in db.execute(select(Document.id, Document.standard_no))
        if no and did not in valid
    }


def inventory(data):
    from collections import defaultdict

    spans = defaultdict(list)
    root = get_settings().storage_root.resolve()
    with SessionLocal() as db:
        check_idle(db)
        wanted = {r["sha256"] for r in choices(data["documents"])}
        counts = dict(
            db.execute(
                text("""
            SELECT f.sha256,count(*) FROM documents d
            JOIN document_versions v ON v.id=d.current_version_id AND v.document_id=d.id
            JOIN stored_files f ON f.id=v.file_id AND v.content_sha256=f.sha256
            JOIN chunks c ON c.version_id=v.id AND c.document_id=d.id AND c.pipeline_revision=d.active_pipeline_revision
            WHERE d.status='searchable' AND v.status='current' AND d.deleted_at IS NULL
            AND c.index_visible AND c.chunk_role!='parent' GROUP BY f.sha256
        """)
            ).all()
        )
        stored = set(db.scalars(select(StoredFile.sha256))) & wanted
        wanted -= {h for h in DIGESTS if not authorized(h, root)}
        numbers = conflicts(db, root, data) & {
            r["number"] for r in data["documents"] if r["number"]
        }
        review = run(root, "check", verify_pdfs=True)
        return dict(
            searchable=sorted(set(counts) & wanted),
            stored=sorted(stored),
            numbers=sorted(numbers),
            points=sum(v for k, v in counts.items() if k in wanted),
            reviews=review["matched"],
            bound_reviews=apply_reviews.active_reviews(root, spans=spans),
            native_tables=apply_reviews.active_native(root),
            grids=apply_reviews.active_grids(root, reviewed_spans=spans),
        )


def add_document(path, row, admin):
    settings = get_settings().model_copy(
        update={"require_chunk_confirmation": False, "mineru_enabled": False}
    )
    service = LocalUpload(settings)
    check(
        path.stat().st_size == row["size"] and sha(path) == row["sha256"],
        "待入库原件与目录不符",
    )
    with SessionLocal() as db:
        category = db.scalar(
            select(Category.id).where(Category.code == row["category"])
        )
        check(category, "目标分类不存在")
    result = service.upload(
        path, path.name, admin, row["title"], category, [], row.get("url") or None, None
    )
    check(
        not result["duplicate"] and sha(service.stored) == row["sha256"],
        "原件发生变化或已存在",
    )
    with SessionLocal.begin() as db:
        doc = db.get(Document, UUID(result["document_id"]))
        ver = db.get(DocumentVersion, UUID(result["version_id"]))
        doc.standard_no = ver.standard_no = row["number"] or None
        doc.standard_key = row["key"]
        doc.edition_year = ver.edition_year = row["edition"]
        doc.document_role = DocumentRole(row["role"])
        if row["issued"]:
            doc.issue_date = datetime.fromisoformat(row["issued"])
        if row["effective"]:
            doc.effective_date = ver.effective_date = datetime.fromisoformat(
                row["effective"]
            )
        if row["status"] != "eligible":
            doc.lifecycle_status = LifecycleStatus.PENDING
    process_document(
        UUID(result["job_id"]),
        service.stored,
        settings,
        page_rules=repair_extraction.RULES.get(row["sha256"]),
    )
    with SessionLocal() as db:
        doc = db.get(Document, UUID(result["document_id"]))
        check(doc.status.value in ("searchable", "needs_review"), "标准处理未完成")
        return str(doc.id)


def update(data, folder, items):
    root = get_settings().storage_root.resolve()
    import_record(folder, root)
    registry = root / "installed_catalog.json"
    managed = json.loads(registry.read_bytes()) if registry.is_file() else {}
    with SessionLocal() as db:
        check_idle(db)
        before = snapshot(db)
        admin = db.scalar(
            select(User.id)
            .where(User.role == "admin", User.status == "active")
            .order_by(User.id)
        )
        check(admin, "缺少管理员")
        numbers = conflicts(db, root, data)
        stored = {s[1] for s in before["files"]}
    rows = {r["sha256"]: r for r in choices(data["documents"])}
    paired = {h: fingerprints(r) for r in data["documents"] for h in fingerprints(r)}
    check(
        all(len(fingerprints(r).intersection(items)) <= 1 for r in data["documents"]),
        "同一个目录项存在两份候选",
    )
    check(len(items) == len(set(items)) and set(items) <= rows.keys(), "增量清单异常")
    added = set()
    for n, h in enumerate(items, 1):
        row = rows[h]
        check(h not in DIGESTS or authorized(h, root), "GB 39800.1 机构使用范围未核实")
        if paired[h].intersection(stored) or (
            row["number"] and row["number"] in numbers
        ):
            continue
        check(row["mode"] != "catalog", "目录条目不允许自动导入")
        print(
            f"正在建立检索索引 {n}/{len(items)} #{row['id']} {row['number']}",
            file=sys.stderr,
            flush=True,
        )
        if row["mode"] == "bundle":
            check(
                h in APPROVED and data["weights"] == os.environ["KB_WEIGHTS"],
                "预建索引不兼容",
            )
            with closing(qdrant()) as client, SessionLocal.begin() as db:
                ready(client)
                notes = load_one(
                    db,
                    folder,
                    row,
                    admin,
                    PrivateFileStorage(root),
                    QdrantIndexer(client),
                )
                check(not notes, "公开包中出现未经确认的校订")
                managed[h] = str(
                    db.scalar(
                        select(DocumentVersion.document_id).where(
                            DocumentVersion.content_sha256 == h
                        )
                    )
                )
        else:
            managed[h] = add_document(folder / (h + row["suffix"]), row, admin)
        added.add(h)
    with SessionLocal.begin() as db:
        visible = {f.sha256: d.id for d, v, f, c in sources(db)}
        for a, b, kind in data["relations"]:
            if not added.intersection((a, b)) or a not in visible or b not in visible:
                continue
            if managed.get(a) != str(visible[a]) or managed.get(b) != str(visible[b]):
                continue
            db.add(
                DocumentRelation(
                    source_document_id=visible[a],
                    target_document_id=visible[b],
                    relation_type=RelationKind(kind),
                )
            )
        after = snapshot(db)
        check(all(before[k] <= after[k] for k in before), "原有数据发生变化，拒绝切换")
        check({s[1] for s in after["files"]} == stored | added, "文件清单变化异常")
    retired = repair_extraction.migrate(root, managed, rows, added, admin)
    entries = apply_reviews.merge(folder, root, visible)
    retired += apply_reviews.attach(root, entries, managed)
    if added:
        registry.write_text(json.dumps(managed), "utf8")
    return retired


if __name__ == "__main__":
    retired = 0
    if sys.argv[1] == "apply":
        directory = Path("/sync")
        spec = json.loads((directory / "plan.json").read_bytes())
        data = validate(spec["catalog"])
        retired = update(data, directory, spec["apply"])
    else:
        data = validate(json.load(sys.stdin))
    print(
        "OH_LIBRARY " + json.dumps(dict(inventory(data), reindexed_old_points=retired))
    )
