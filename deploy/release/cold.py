"""Offline cold archive of stopped, private volumes only. Never a public seed."""

import os
import sys
import tarfile
from pathlib import Path, PurePosixPath

ROOT = Path("/cold")
VOLUMES = ("pg", "qdrant", "redis", "files")
ARCHIVE = Path("/vault/private.tar")


def regular(info):
    path = PurePosixPath(info.name)
    if (
        path.is_absolute()
        or not path.parts
        or path.parts[0] not in VOLUMES
        or ".." in path.parts
        or not (info.isfile() or info.isdir())
        or info.mode & 0o6000
    ):
        raise ValueError("备份含路径、链接或类型异常的对象")
    return info


def backup():
    if (ROOT / "pg/postmaster.pid").exists() or not (ROOT / "pg/PG_VERSION").is_file():
        raise ValueError("数据库未正常关闭或卷为空")
    # Qdrant preallocates large empty segments. Compress them even on NTFS.
    with tarfile.open(ARCHIVE, "x:gz", format=tarfile.PAX_FORMAT, compresslevel=2) as out:
        for vol in VOLUMES:
            out.add(ROOT / vol, arcname=vol, filter=regular)
    # Windows FlushFileBuffers also requires write access for a completed file.
    with ARCHIVE.open("r+b") as f:
        os.fsync(f.fileno())


def restore():
    for vol in VOLUMES:
        if any((ROOT / vol).iterdir()):
            raise ValueError("只允许恢复到新建的空卷")
    seen = set()
    with tarfile.open(ARCHIVE, "r:*") as source:
        for entry in source:
            path = PurePosixPath(regular(entry).name)
            if path in seen:
                raise ValueError("备份存在重复路径")
            seen.add(path)
        if PurePosixPath("pg/PG_VERSION") not in seen:
            raise ValueError("缺少 PostgreSQL 数据")
        # All members are regular files or directories below fresh mount points.
        # Keep the original numeric owners and permissions required by PostgreSQL.
        source.extractall(ROOT, numeric_owner=True, filter=lambda info, _dest: regular(info))  # noqa: S202


if __name__ == "__main__":
    {"backup": backup, "restore": restore}[sys.argv[1]]()
