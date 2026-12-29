"""Local operator tool for a private, stopped V1 installation. Never part of public media."""

import argparse
import re
from pathlib import Path

from kbctl import (
    INFRA,
    Instance,
    docker,
    fresh_keys,
    locked,
    need,
    prepare,
    preserve_redis,
)

COPY = """
set -eu
test -f /from/PG_VERSION
test "$(cat /from/PG_VERSION)" = 16
test ! -e /from/postmaster.pid
test -d /index/collections/oh_chunks_v1
test -d /source/objects
for target in /to /vectors /queue /storage; do
  test -z "$(ls -A "$target")"
done
cp -a /from/. /to/
cp -a /index/. /vectors/
cp -a /oldqueue/. /queue/
cp -a /source/objects /storage/
for name in reviewed_tables.json settings.json; do
  if test -f "/source/$name"; then
    cp "/source/$name" /storage/
  fi
done
"""


def migrate(home, bundle, models, storage, deploy_env, port, minimum, offline=False):
    need(
        not (home / "current.json").exists() and not (home / "instances").exists(),
        "必须使用新的私有实例目录",
    )
    info = prepare(bundle, home, models)
    sources = {
        "postgres": ("PG", "postgres-data", "/from"),
        "qdrant": ("QD", "qdrant-data", "/index"),
        "redis": ("REDIS", "redis-data", "/oldqueue"),
    }
    mounts = []
    for service, (role, volume, where) in sources.items():
        name = "occupational-health-" + service + "-1"
        source = "occupational-health_" + volume
        need(
            docker("inspect", name, "--format", "{{.State.Status}}") == "exited",
            "请先正常停止旧部署",
        )
        if role == "REDIS":
            info = preserve_redis(
                info, docker("inspect", name, "--format", "{{.Image}}")
            )
        need(
            docker("inspect", name, "--format", "{{.Image}}") == info["images"][role],
            "数据库服务镜像版本不同，请按同版本迁移",
        )
        names = docker(
            "inspect", name, "--format", "{{range .Mounts}}{{.Name}} {{end}}"
        ).split()
        need(
            source in names and not docker("ps", "-q", "--filter", f"volume={source}"),
            "无法确认旧卷归属或仍有运行中的容器",
        )
        mounts += ["--mount", f"type=volume,source={source},target={where},readonly"]
    need(
        (storage / "objects").is_dir() and "," not in str(storage), "请核实旧库原件目录"
    )
    mounts += ["--mount", f"type=bind,source={storage},target=/source,readonly"]
    keys = fresh_keys()
    config = {}
    for line in deploy_env.read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() in {"POSTGRES_USER", "POSTGRES_DB", "POSTGRES_PASSWORD"}:
            config[key.strip()] = value.strip().strip('"').strip("'")
    keys.update(
        pg=config["POSTGRES_PASSWORD"],
        owner=config.get("POSTGRES_USER", "oh_app"),
        database=config.get("POSTGRES_DB", "occupational_health"),
    )
    need(
        keys["pg"]
        and all(re.fullmatch("[a-zA-Z0-9_]+", keys[k]) for k in ("owner", "database")),
        "请检查旧库 PostgreSQL 配置",
    )
    replica = Instance.create(home, bundle, info, port, keys)
    replica.validate()
    for key, where in dict(
        pg="/to", redis="/queue", qdrant="/vectors", files="/storage"
    ).items():
        mounts += [
            "--mount",
            f"type=volume,source={replica.volumes[key]},target={where}",
        ]
    # The source is only ever mounted read-only; cp never runs on the host.
    docker(
        "run",
        "--rm",
        "--network",
        "none",
        *mounts,
        replica.tags["APP"],
        "sh",
        "-ec",
        COPY,
    )
    try:
        replica.services(*INFRA)
        replica.tools("tools/ops.py", "migrate")
        stats = replica.audit()
        need(stats["documents"] == minimum, "迁移文档数与预期不一致，未启用")
        if offline:
            replica.stop()
        else:
            replica.start()
        replica.activate()
        print("私有副本已通过校验，禁止分发此目录、数据库或备份。", replica.url)
    except BaseException:
        replica.stop()
        raise


if __name__ == "__main__":
    p = argparse.ArgumentParser(
        description="把完全停止的原部署复制到新的本机私有实例。保留账号与私人内容。"
    )
    for key in ("home", "bundle", "models", "storage", "deploy-env"):
        p.add_argument("--" + key, type=Path, required=True)
    p.add_argument("--port", type=int, default=18080)
    p.add_argument(
        "--offline", action="store_true", help="只导入和验证，不启动网页和任务队列"
    )
    p.add_argument("--expected-documents", type=int, required=True)
    args = p.parse_args()
    target = args.home.resolve()
    need(
        1024 <= args.port <= 65535 and args.expected_documents >= 1,
        "检查端口及预计可检索数",
    )
    need(
        args.storage.resolve() not in target.parents
        and target != args.storage.resolve(),
        "副本目录不能位于旧存储内",
    )
    with locked(target):
        migrate(
            target,
            args.bundle.resolve(),
            args.models.resolve(),
            args.storage.resolve(),
            args.deploy_env.resolve(),
            args.port,
            args.expected_documents,
            args.offline,
        )
