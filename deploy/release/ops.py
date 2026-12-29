"""Maintenance commands executed inside the release image, never exposed over HTTP."""

import hashlib
import json
import sys
import time
from contextlib import closing

from alembic.config import Config
from qdrant_client import QdrantClient
from sqlalchemy import select, text

from alembic import command
from occupational_health.core.config import get_settings
from occupational_health.core.security import hash_password, normalize_login
from occupational_health.db.models.identity import User
from occupational_health.db.session import SessionLocal
from occupational_health.domain.enums import AccountStatus, UserRole
from occupational_health.services.indexing.schema import ensure_collection
from occupational_health.services.retrieval.table_upgrade import run


def qdrant():
    cfg = get_settings()
    return QdrantClient(
        url=cfg.qdrant_url, api_key=cfg.qdrant_api_key.get_secret_value(), timeout=60
    )


def ready(client):
    for attempt in range(45):
        try:
            client.get_collections()
            return
        except Exception:
            if attempt == 44:
                raise
            time.sleep(1)


def bootstrap(password):
    if len(password) < 12 or not password.strip():
        raise ValueError("初始密码至少 12 个字符")
    with SessionLocal.begin() as db:
        if db.scalar(select(User.id).limit(1)) or db.scalar(text("SELECT count(*) FROM documents")):
            raise ValueError("已有数据，拒绝初始化")
        db.add(
            User(
                login_name="admin",
                normalized_login=normalize_login("admin"),
                display_name="管理员",
                password_hash=hash_password(password),
                role=UserRole.ADMIN,
                status=AccountStatus.ACTIVE,
            )
        )


def check_idle(db):
    if db.scalar(
        text(
            "SELECT count(*) FROM processing_jobs WHERE status IN ('queued','parsing','embedding')"
        )
    ):
        raise ValueError("仍有排队或运行的任务，请等待处理完成")


def audit(client):
    from check_index_alignment import compare, expected_ids

    root = get_settings().storage_root.resolve()
    with SessionLocal() as db:
        check_idle(db)
        identity = hashlib.sha256()
        count = 0
        rows = db.execute(
            text("""
            SELECT d.id,d.current_version_id,d.active_pipeline_revision,
                f.storage_key,f.sha256,v.content_sha256
            FROM documents d LEFT JOIN document_versions v ON v.id=d.current_version_id
            LEFT JOIN stored_files f ON f.id=v.file_id
            WHERE d.status='searchable' AND d.deleted_at IS NULL ORDER BY d.id
        """)
        )
        for did, vid, revision, key, sha, expected in rows:
            if not key or not sha or sha != expected:
                raise ValueError("缺少当前原件记录")
            file = (root / key).resolve()
            if root not in file.parents or not file.is_file():
                raise ValueError("缺少当前原件")
            with file.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                    raise ValueError("原件校验失败")
            identity.update(f"{did}:{vid}:{revision}:{sha}\n".encode())
            count += 1
        expected = expected_ids(db)
        index = compare(client, expected)
        if index["missing"] or index["unexpected"] or index["inactive"] < 0:
            raise ValueError("有效索引与原件不一致")
        account_ids = db.execute(text("SELECT id FROM users ORDER BY id")).scalars().all()
        if not db.scalar(text("SELECT count(*) FROM users WHERE role='admin' AND status='active'")):
            raise ValueError("缺少启用的管理员")
        review = run(root, "check", verify_pdfs=True)
    return dict(
        documents=count,
        points=len(expected),
        reviews=review["records"],
        accounts=len(account_ids),
        identity=identity.hexdigest(),
        account_ids=hashlib.sha256(",".join(map(str, account_ids)).encode()).hexdigest(),
        index_ids=hashlib.sha256(",".join(sorted(expected)).encode()).hexdigest(),
    )


def main():
    action = sys.argv[1]
    with closing(qdrant()) as client:
        ready(client)
        if action == "init":
            command.upgrade(Config("alembic.ini"), "head")
            bootstrap(sys.stdin.readline().rstrip("\r\n"))
            ensure_collection(client)
        elif action == "migrate":
            command.upgrade(Config("alembic.ini"), "head")
            run(get_settings().storage_root, "apply", verify_pdfs=True)
        elif action == "idle":
            with SessionLocal() as db:
                check_idle(db)
        elif action == "audit":
            print("OH_RESULT " + json.dumps(audit(client)))
        else:
            raise ValueError("未知维护操作")


if __name__ == "__main__":
    main()
