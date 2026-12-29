"""Build the public edition on the user's host, without shipping Docker layers."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from release_library import check, sha

PUBLIC = "public-base-v1"
SERVERS = {
    "PG": (
        "postgres@sha256:f377d590e5474681d4d7838635031a2b50647923b7abfa803ce9b5ff35d5c663",
        "sha256:3cbd775daa28461ef484ed88ca1e5a5a72ff126e196deeebce6fec764edf1200",
    ),
    "REDIS": (
        "redis@sha256:2f66de68111e64c3927859f158f8e666066dae2b97d9f82770a6f37a5aa1c335",
        "sha256:80e30606f3b71dd33a2bd4c915ad9af30882ed738815829b35a19b111a0f923d",
    ),
    "QD": (
        "qdrant/qdrant@sha256:9bfc89f9914fc14876a88c05270685921a55b8877b254a98bcc1cc2f0a424cd2",
        "sha256:8a80c5500151ab2b08eb5874698b81b6b8addbc53ef4fb0c47f516680cf413d2",
    ),
}
PRIVATE = frozenset(
    {
        "reviewed_table_updates.json",
        "local_review_map.json",
        "official_copies.json",
        "verified_page_variants.json",
        "reviewed_tables.json",
        "instance.json",
        "private.tar",
        "gb39800.1.json",
        "evidence.pdf",
        ".env",
    }
)
MARKER = "backend/src/occupational_health/services/retrieval/public_base.json"
LABEL = "org.ohkb.public-source"


def manifest(root: Path):
    check(
        root.is_dir()
        and not root.is_symlink()
        and root.resolve().parent == root.parent.resolve(),
        "缺少独立的 runtime 目录",
    )
    files = {}
    for p in sorted(root.rglob("*")):
        name = p.relative_to(root).as_posix()
        check(
            not p.is_symlink() and p.resolve() == root.resolve() / name,
            "运行源码目录不能含链接",
        )
        if p.is_dir():
            continue
        check(
            p.is_file()
            and p.name.lower() not in PRIVATE
            and p.suffix.lower()
            not in {
                ".pdf",
                ".zip",
                ".gz",
                ".onnx",
                ".bin",
                ".exe",
                ".tar",
                ".env",
                ".db",
                ".sql",
                ".sqlite",
                ".pem",
                ".pyc",
                ".dump",
            },
            "公开版源码出现额外文件，请重新解压",
        )
        files[name] = sha(p)
    check(
        MARKER in files
        and "deploy/release/Dockerfile" in files
        and json.loads((root / MARKER).read_bytes()).get("distribution") == PUBLIC,
        "缺少基础版标志或构建文件",
    )
    return files


def provision(bundle, info, docker, image_id, force=False):
    root = bundle / "runtime"
    files = manifest(root)
    check(
        info["runtime"] == files
        and not info.get("parts")
        and info["images"] == {k: v[1] for k, v in SERVERS.items()},
        "基础版源码或镜像配置不匹配",
    )
    fingerprint = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    images = dict(info["images"])
    for role, (ref, digest) in SERVERS.items():
        if image_id(digest) != digest:
            print(
                f"正在从 Docker Hub 获取固定版本的 {role}，请保持网络连接。", flush=True
            )
            docker("pull", "--platform", "linux/amd64", ref, live=True)
        check(image_id(digest) == digest, "基础服务镜像与登记摘要不符")
    for role in ("app", "vector"):
        tag = f"ohkb-base/{role}:{fingerprint[:24]}"

        def verified():
            return (
                docker(
                    "image",
                    "inspect",
                    "--format",
                    '{{index .Config.Labels "' + LABEL + '"}}',
                    tag,
                    optional=True,
                )
                == fingerprint
            )

        if force or not verified():
            print(
                f"正在本机构建 {role} 服务，首次获取上游依赖可能耗时较长。", flush=True
            )
            docker(
                "build",
                "--platform",
                "linux/amd64",
                "--target",
                role,
                "--label",
                LABEL + "=" + fingerprint,
                "-f",
                root / "deploy/release/Dockerfile",
                "-t",
                tag,
                root,
                live=True,
            )
        check(verified(), "构建标记不符")
        resolved = image_id(tag)
        check(bool(re.fullmatch("sha256:[0-9a-f]{64}", resolved)), "本机构建未完成")
        images[role.upper()] = resolved
    # Only resolved IDs enter private instance records. Never overwrite the download.
    info.update(images=images, source_fingerprint=fingerprint)
    info.pop("runtime")
