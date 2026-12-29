"""Host-side Docker deployment manager. Python 3.11+ standard library only."""

from __future__ import annotations

import argparse
import contextlib
import getpass
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
import zipfile
from pathlib import Path
from urllib.parse import quote
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

import release_library as library
import public_runtime

BASE = (
    Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
)
VOLUMES = ("pg", "qdrant", "redis", "files")
IMAGES = {
    "APP": "ohkb-app:20270101-r3",
    "VECTOR": "ohkb-vector:20270101-r3",
    "PG": "postgres:16-alpine",
    "REDIS": "redis@sha256:2f66de68111e64c3927859f158f8e666066dae2b97d9f82770a6f37a5aa1c335",
    "QD": "qdrant/qdrant:v1.20.0",
}
MODEL = "Qwen3-Embedding-0.6B"
MODEL_FILES = (
    "config.json",
    "config_sentence_transformers.json",
    "modules.json",
    "1_Pooling/config.json",
    "model.safetensors",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.json",
    "merges.txt",
    "generation_config.json",
    "README.md",
)
INFRA = ("postgres", "redis", "qdrant")
SERVICES = (*INFRA, "vector", "api", "worker", "indexing")
WEB = ("api", "worker", "indexing")
CLIENT = build_opener(ProxyHandler({}))


def need(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        f.write(json.dumps(data, ensure_ascii=False, indent=2).encode())
        f.flush()
        os.fsync(f.fileno())
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def image_id(ref):
    return docker("image", "inspect", "--format", "{{.Id}}", ref, optional=True)


def docker(*args, env=None, input_bytes=None, optional=False, live=False):
    cmd = [shutil.which("docker") or "docker", *map(str, args)]
    r = subprocess.run(  # noqa: S603 - docker argv, never a shell
        cmd,
        env=env,
        input=input_bytes,
        stdout=None if live else subprocess.PIPE,
        stderr=subprocess.PIPE if optional else None,
        check=False,
    )
    if r.returncode:
        if optional:
            return ""
        raise RuntimeError(f"Docker 操作失败（{args[0]}，退出码 {r.returncode}）")
    return (r.stdout or b"").decode("utf8", "replace").strip()


def model_hashes(root):
    folder = root / MODEL
    need(folder.is_dir(), "缺少模型目录 " + MODEL)
    hashes = {}
    for name in MODEL_FILES:
        path = folder / name
        need(
            path.is_file() and folder.resolve() in path.resolve().parents,
            "缺少或无效的模型文件 " + name,
        )
        hashes[name] = digest(path)
    return hashes


def local_release(root, version):
    images = {name: image_id(ref) for name, ref in IMAGES.items()}
    need(images["REDIS"] == BSD_REDIS, "发行镜像必须匹配已核验的 Redis 7.2.17 BSD 版本")
    need(all(images.values()), "缺少运行镜像，请先完成构建")
    return dict(
        format=1,
        version=version,
        platform="linux/amd64",
        schema="pg16-qd1.20",
        stack=digest(BASE / "stack.yaml"),
        model=model_hashes(root),
        images=images,
    )


# The release always ships the reviewed BSD line. A private 7.4 volume must
# never be opened by the 7.2 executable, including during backup recovery.
BSD_REDIS = "sha256:80e30606f3b71dd33a2bd4c915ad9af30882ed738815829b35a19b111a0f923d"
PREVIOUS_REDIS = (
    "sha256:f84b0c4678011602b9b98c227a4dcd5468bf8b088b02fdd4165cb7758bad8058"
)


def preserve_redis(info, installed):
    target = info["images"]["REDIS"]
    if target == installed:
        return info
    need(
        target == BSD_REDIS and installed == PREVIOUS_REDIS,
        "原 Redis 版本与当前介质不兼容，拒绝打开现有卷。请使用相同版本的可信备份。",
    )
    need(
        image_id(installed) == installed,
        "原库使用 Redis 7.4.11，须先在本机恢复本人已有权使用的同一镜像，不能用 7.2 直接读写旧数据。",
    )
    print("已有库沿用本机原 Redis 7.4.11，原始持久化数据不会降级。", flush=True)
    return dict(
        info,
        images={**info["images"], "REDIS": installed},
        redis_source="retained-private",
    )


def validate_release(info):
    need(
        info.get("format") == 1
        and info["schema"] == "pg16-qd1.20"
        and info["platform"] == "linux/amd64"
        and set(info["images"]) == set(IMAGES)
        and set(info["model"]) == set(MODEL_FILES),
        "不兼容的发行清单",
    )
    for image in info["images"].values():
        need(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "镜像标识无效")


def model_install(home, bundle, info, source=None):
    folder = home / "models"
    if not (folder / MODEL).is_dir():
        folder.mkdir(exist_ok=True)
        target = folder / ("model-" + uuid4().hex)
        target.mkdir()
        if source:
            need(model_hashes(source) == info["model"], "所选模型与发行指纹不匹配")
            for name in MODEL_FILES:
                (target / name).parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(source / MODEL / name, target / name)
        else:
            archive = bundle / "model.zip"
            need(
                archive.is_file() and digest(archive) == info.get("model_zip"),
                "缺少或损坏的 model.zip",
            )
            with zipfile.ZipFile(archive) as z:
                parts = list(MODEL_FILES)
                if info.get("distribution") == public_runtime.PUBLIC:
                    parts.append("Apache-2.0.txt")
                    need(
                        z.read("Apache-2.0.txt")
                        == (bundle / "Apache-2.0.txt").read_bytes(),
                        "模型授权声明不匹配",
                    )
                need(sorted(z.namelist()) == sorted(parts), "模型包文件清单异常")
                for name in MODEL_FILES:
                    need(z.getinfo(name).file_size < 2**31, "模型文件过大")
                    (target / name).parent.mkdir(exist_ok=True, parents=True)
                    with z.open(name) as src, (target / name).open("xb") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
        for name, h in info["model"].items():
            need(digest(target / name) == h, "模型指纹不匹配")
        target.rename(folder / MODEL)
    need(model_hashes(folder) == info["model"], "模型已变化，不能直接沿用现有向量")


def prepare_images(bundle, info, *, force=False):
    need(digest(bundle / "stack.yaml") == info["stack"], "部署配置与发行清单不符")
    if info.get("distribution") == public_runtime.PUBLIC:
        public_runtime.provision(bundle, info, docker, image_id, force)
        validate_release(info)
        return
    validate_release(info)
    if not force and all(image_id(i) == i for i in info["images"].values()):
        return
    parts = info.get("parts", [])
    need(parts, "缺少镜像或离线镜像分卷")
    files = []
    for n, p in enumerate(parts, 1):
        name = f"images.tar.gz.{n:03d}"
        f = bundle / name
        need(
            name == p["name"]
            and f.is_file()
            and f.stat().st_size == p["size"]
            and digest(f) == p["sha256"],
            "分卷缺失或损坏 " + name,
        )
        files.append(f)
    print("校验通过，正在加载本地镜像…", flush=True)
    with subprocess.Popen(  # noqa: S603 - fixed docker image load argv
        [shutil.which("docker") or "docker", "image", "load"], stdin=subprocess.PIPE
    ) as proc:
        try:
            for f in files:
                with f.open("rb") as src:
                    shutil.copyfileobj(src, proc.stdin, 1024 * 1024)
        finally:
            proc.stdin.close()
        need(proc.wait() == 0, "加载离线镜像失败")
    need(all(image_id(i) == i for i in info["images"].values()), "镜像版本不符")


def pin(info):
    pinned = {}
    for role, i in info["images"].items():
        tag = f"ohkb-local/{role.lower()}:{i[7:27]}"
        if image_id(tag) != i:
            need(image_id(i) == i, "本机缺少实例所用镜像，请先载入原发行包")
            docker("tag", i, tag)
        pinned[role] = tag
    return pinned


@contextlib.contextmanager
def locked(home):
    home.mkdir(exist_ok=True, parents=True, mode=0o700)
    lock = home / "control.lock"
    with lock.open("x") as fp:
        fp.write(str(os.getpid()))
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def fresh_keys():
    return dict(
        owner="oh_app",
        database="occupational_health",
        pg=secrets.token_hex(24),
        redis=secrets.token_hex(24),
        qdrant=secrets.token_hex(32),
        session=secrets.token_hex(32),
    )


class Instance:
    def __init__(self, home, cfg):
        self.home = home
        self.cfg = cfg
        self.name = cfg["name"]
        need(re.fullmatch(r"ohkb-[a-f0-9]{16}", self.name), "实例名称无效")
        self.directory = home / "instances" / self.name
        self.stack = self.directory / "stack.yaml"
        validate_release(cfg["release"])
        need(digest(self.stack) == cfg["release"]["stack"], "实例配置校验失败")
        self.url = f"http://127.0.0.1:{cfg['port']}"
        self.tags = pin(cfg["release"])
        self.volumes = {k: f"{self.name}_{k}" for k in VOLUMES}

    @classmethod
    def create(cls, home, bundle, info, port, keys=None):
        name = "ohkb-" + uuid4().hex[:16]
        directory = home / "instances" / name
        directory.mkdir(parents=True, mode=0o700)
        shutil.copyfile(bundle / "stack.yaml", directory / "stack.yaml")
        cfg = dict(name=name, release=info, port=port, keys=keys or fresh_keys())
        write(directory / "instance.json", cfg)
        obj = cls(home, cfg)
        for volume in obj.volumes.values():
            need(
                not docker("volume", "inspect", volume, optional=True),
                "已存在同名卷，拒绝初始化",
            )
            docker("volume", "create", "--label", "ohkb.owner=" + name, volume)
        return obj

    @classmethod
    def current(cls, home):
        active = read(home / "current.json")
        name = active["name"]
        need(re.fullmatch(r"ohkb-[a-f0-9]{16}", name), "当前实例指针无效")
        obj = cls(home, read(home / "instances" / name / "instance.json"))
        need(obj.name == name, "实例不匹配")
        obj.validate()
        return obj

    def validate(self):
        for volume in self.volumes.values():
            label = docker(
                "volume",
                "inspect",
                "--format",
                '{{index .Labels "ohkb.owner"}}',
                volume,
            )
            need(label == self.name, "数据卷丢失或不属于本实例，请恢复备份")

    def activate(self):
        write(self.home / "current.json", {"name": self.name})

    def compose(self, *args, stdin=None):
        k = self.cfg["keys"]
        env = {
            a: b for a, b in os.environ.items() if not a.startswith(("KB_", "COMPOSE_"))
        }
        password = quote(k["pg"], safe="")
        url = f"postgresql+psycopg://{k['owner']}:{password}@postgres:5432/{k['database']}"
        env.update(
            COMPOSE_DISABLE_ENV_FILE="1",
            KB_DB_URL=url,
            KB_POSTGRES=k["pg"],
            KB_OWNER=k["owner"],
            KB_DATABASE=k["database"],
            KB_SESSION=k["session"],
            KB_QDRANT=k["qdrant"],
            KB_REDIS=k["redis"],
            KB_MODELS=(self.home / "models").as_posix(),
            KB_PORT=str(self.cfg["port"]),
            KB_INSTANCE=self.name,
            KB_REVISION="master",
        )
        env.update({"KB_" + r + "_IMAGE": v for r, v in self.tags.items()})
        env["KB_WEIGHTS"] = self.cfg["release"]["model"]["model.safetensors"]
        return docker(
            "compose",
            "-p",
            self.name,
            "-f",
            self.stack,
            *args,
            env=env,
            input_bytes=stdin,
        )

    def tools(self, *args, stdin=None, mounts=()):
        return self.compose(
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "--pull",
            "never",
            *mounts,
            "tools",
            "python",
            "-B",
            *args,
            stdin=stdin,
        )

    def services(self, *what):
        self.compose(
            "up",
            "--pull",
            "never",
            "--no-build",
            "-d",
            "--wait",
            "--wait-timeout",
            "360",
            *what,
        )

    def stop(self):
        self.compose("stop", "-t", "150", *WEB)
        self.compose("stop", "-t", "90", *INFRA, "vector")

    def wait(self):
        for _ in range(35):
            try:
                with CLIENT.open(self.url + "/api/v1/health", timeout=10) as res:
                    health = json.load(res)["data"]
                if health["status"] == "ready":
                    return
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(2)
        raise RuntimeError("服务健康检查未通过")

    def start(self):
        self.validate()
        need(
            model_hashes(self.home / "models") == self.cfg["release"]["model"],
            "安装后的模型文件已发生变化，请从匹配的原发行包恢复",
        )
        self.services(*INFRA, "vector")
        self.services(*WEB)
        self.wait()

    def audit(self):
        result = self.tools("tools/ops.py", "audit")
        stats = json.loads(result.split("OH_RESULT ")[-1])
        print(
            f"可检索 {stats['documents']} 份，索引 {stats['points']} 点，"
            f"校订 {stats['reviews']} 条。"
        )
        return stats

    def archive(self, action, folder, mounts=None):
        need(action in ("backup", "restore"), "未知归档操作")
        self.validate()
        args = ["run", "--pull", "never", "--rm", "--network", "none"]
        exporting = action == "backup"
        for key, value in (mounts or self.volumes).items():
            kind = "bind" if isinstance(value, Path) else "volume"
            need("," not in str(value), "数据路径不能包含逗号")
            args.extend(
                [
                    "--mount",
                    f"type={kind},source={value},target=/cold/{key}"
                    + (",readonly" if exporting else ""),
                ]
            )
        need("," not in str(folder), "备份路径不能包含逗号")
        args.extend(
            [
                "--mount",
                f"type=bind,source={folder},target=/vault"
                + ("" if exporting else ",readonly"),
            ]
        )
        docker(*args, self.tags["APP"], "python", "-B", "tools/cold.py", action)

    def freeze(self):
        self.services(*INFRA)
        self.compose("stop", "-t", "90", "api")
        self.tools("tools/ops.py", "idle")
        self.compose("stop", "-t", "150", "worker", "indexing")
        stats = self.audit()
        self.compose("stop", "-t", "90", *INFRA, "vector")
        for volume in self.volumes.values():
            need(
                not docker("ps", "-q", "--filter", f"volume={volume}"),
                "数据卷仍被使用，不能备份",
            )
        folder = (
            self.home
            / "backups"
            / (time.strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8])
        )
        folder.mkdir(mode=0o700, parents=True)
        self.archive("backup", folder)
        archive = folder / "private.tar"
        write(
            folder / "receipt.json",
            dict(
                kind="ohkb-private-v1",
                release=self.cfg["release"],
                keys=self.cfg["keys"],
                sha256=digest(archive),
                size=archive.stat().st_size,
                audit=stats,
            ),
        )
        print("已生成私有备份（含账号和本机配置，禁止分发）", folder, flush=True)
        return folder


def private_backup(folder, info):
    receipt = read(folder / "receipt.json")
    need(receipt["kind"] == "ohkb-private-v1", "请选择私人备份，不能使用发行数据包")
    old = receipt["release"]
    need(
        old["schema"] == info["schema"] and old["model"] == info["model"],
        "数据格式或模型不兼容",
    )
    for key in ("PG", "QD", "REDIS"):
        need(
            info["images"][key] == old["images"][key],
            "请先用原版基础服务镜像恢复再升级",
        )
    tar = folder / "private.tar"
    need(
        tar.stat().st_size == receipt["size"] and digest(tar) == receipt["sha256"],
        "备份摘要不匹配",
    )
    return receipt


def prepare(bundle, home, model):
    info = read(bundle / "release.json")
    prepare_images(bundle, info)
    model_install(home, bundle, info, model)
    return info


def library_state(instance, data, plan=None):
    if plan:
        output = instance.tools(
            "tools/sync_library.py", "apply", mounts=("-v", str(plan) + ":/sync:ro")
        )
    else:
        output = instance.tools(
            "tools/sync_library.py", "status", stdin=json.dumps(data).encode()
        )
    return json.loads(output.split("OH_LIBRARY ")[-1])


def retained_failures(instance, data):
    """Keep unresolved file failures across verification and unrelated batches."""
    if not instance:
        return {}
    path = instance.directory / "coverage.json"
    if not path.is_file():
        return {}
    previous = read(path)
    if previous.get("catalog") != data["version"]:
        return {}
    details = previous.get("failure_details") or {}
    return {
        r["sha256"]: details.get(str(r["id"]), "上次获取未完成")
        for r in data["documents"]
        if r["mode"] == "online"
        and r["id"] in previous.get("failed_ids", [])
        and previous.get("failed_fingerprints", {}).get(str(r["id"])) == r["sha256"]
    }


def requested_ids(args, data, previous):
    ids = set(args.ids or [])
    if args.retry_failed:
        failures = retained_failures(previous, data)
        ids = {
            r["id"]
            for r in data["documents"]
            if r["sha256"] in failures and (not args.ids or r["id"] in ids)
        }
        need(ids, "当前目录没有可重试的失败项。请先核对实例，不会自动扩大范围。")
    if args.action == "install" and ids:
        ids.update(r["id"] for r in data["documents"] if r["mode"] == "bundle")
    return ids


def confirmed_scope(args, info):
    accepted = getattr(args, "confirmed_catalog", None)
    if accepted is not None:
        need(
            args.official
            and library.is_sha(accepted)
            and accepted == info.get("catalog"),
            "授权确认后标准目录已变化，请重开安装向导并重新核实范围。",
        )


def queue_for_download(data, failures):
    if not failures:
        return data
    # A site outage at the start of the list should not starve later batches.
    return dict(
        data,
        documents=sorted(data["documents"], key=lambda row: row["sha256"] in failures),
    )


def check_request(args, bundle):
    if args.retry_failed:
        need(
            args.action == "sync"
            and args.official
            and not (args.folder or args.reviews or args.gb_license),
            "重试仅能用于上次失败的官网条目，不能与其他补件混用",
        )
    need(
        not args.official or args.confirm_rights,
        "请逐项核实官网自动下载、本地存储和索引权利。仅确认有权处理本次指定范围后才可使用 --official --confirm-rights。",
    )
    need(
        args.official or not (args.confirm_rights or args.limit),
        "请将授权确认和下载上限与 --official 一起使用",
    )
    if (
        args.action not in ("install", "restore", "upgrade", "sync", "load")
        or not (bundle / "release.json").is_file()
    ):
        return
    info = read(bundle / "release.json")
    confirmed_scope(args, info)
    if info.get("distribution") != public_runtime.PUBLIC:
        return
    need(not (args.seed or (bundle / "seed").exists()), "公开版禁止导入自定义初始库")
    data = library.catalog(bundle, info)
    allow = info.get("acquisition") == data.get("acquisition") == library.ACQUISITION
    need(allow or not args.official, "当前基础版不提供官网补件")
    need(
        all(
            r["mode"] != "online" or (allow and library.reviewed(r))
            for r in data["documents"]
        ),
        "官网条目与许可核对记录不一致",
    )


def record_status(instance, data, state, failures=None):
    prior = retained_failures(instance, data)
    result = library.report(data, state, {**prior, **(failures or {})})
    result["failed_fingerprints"] = {
        str(r["id"]): r["sha256"]
        for r in data["documents"]
        if r["id"] in result["failed_ids"]
    }
    write(instance.directory / "coverage.json", result)
    print(
        f"官网范围可检索 {result['official_searchable']}/{result['official_total']}，待重试 {len(result['failed_ids'])}，已存待核 {len(result['review_ids'])}。",
        flush=True,
    )
    print(
        f"目标原件 {result['stored']}/{result['total']}，可检索 {result['searchable']}/{result['total']}，"
        f"其中参考原件 {result['exact']} 份，其他官网版本 {len(result['variants'])} 份。"
        f"有效索引 {result['points']} 点（参照 {result['expected_points']}），"
        f"登记校订 {result['reviews']}/{result['expected_reviews']}，已关联 {result['bound_reviews']} 条。另有原件自动核验 {result['native_tables']} 个表格证据块。"
        f"另核验限值表序号 {result.get('grids', {}).get('serials', 0)} 个、分级表 {result.get('grids', {}).get('grading', 0)} 张，"
        f"待复核 {len(result.get('grids', {}).get('rejected', []))} 项。",
        flush=True,
    )
    if (
        result["exact"] != result["total"]
        or result["reviews"] != result["expected_reviews"]
        or result["bound_reviews"] != result["expected_reviews"]
        or result["points"] != result["expected_points"]
    ):
        print("与参考库仍有差异，请按标准目录查看缺件。", flush=True)
    else:
        print("原件及数量指标一致，案例质量仍须单独验证。", flush=True)


@contextlib.contextmanager
def library_plan(args, home, bundle, info, previous=None):
    if "catalog" not in info:
        need(
            args.action != "sync"
            and not (args.official or args.folder or args.reviews or args.gb_license),
            "当前介质不含标准目录",
        )
        yield None
        return
    confirmed_scope(args, info)
    data = library.catalog(bundle, info)
    if previous:
        info = preserve_redis(info, previous.cfg["release"]["images"]["REDIS"])
        version = previous.cfg["release"].get("catalog_version")
        if version:
            need(
                tuple(map(int, data["version"].split(".")))
                >= tuple(map(int, version.split("."))),
                "标准目录版本较旧，请使用同版或更新介质",
            )
    state = None
    installed = set()
    if previous and args.action == "sync":
        old = previous.cfg["release"]
        need(
            "catalog" in old
            and old["images"] == info["images"]
            and old["model"] == info["model"]
            and old["stack"] == info["stack"],
            "请先用当前发行包升级程序，再增量补齐标准",
        )
    if previous and "catalog" in previous.cfg["release"]:
        previous.services(*INFRA)
        # Inventory probes never fetch files. Older images only understand
        # their original catalog schema and their own list of download hosts.
        probe = data
        if previous.cfg["release"].get("catalog_version") != data["version"]:
            probe = library.inventory_probe(data)
        state = library_state(previous, probe)
        if probe is not data and any(r.get("legacy") for r in data["documents"]):
            other = library_state(previous, library.inventory_probe(data, legacy=True))
            for field in ("stored", "searchable", "numbers"):
                state[field] = list(set(state[field]) | set(other[field]))
        installed = set(state["stored"])
        installed.update(
            r["sha256"]
            for r in data["documents"]
            if r["number"] and r["number"] in state["numbers"]
        )
    license_sha = (
        library.license_record(args.gb_license)["sha256"] if args.gb_license else None
    )
    if license_sha:
        need(
            license_sha in library.PRIVATE_GB,
            "授权对应其他排印件，须另核版本及页码，原记录保留",
        )
        if state:
            stored_gb = set(state["stored"]).intersection(library.PRIVATE_GB)
            need(
                not stored_gb or license_sha in stored_gb,
                "授权与存档原件不一致，原记录保留",
            )
    prior = retained_failures(previous, data)
    prepared, failed = library.stage(
        bundle,
        home,
        queue_for_download(data, prior)
        if args.official and not args.retry_failed
        else data,
        args.folder,
        installed,
        online=args.official,
        ids=requested_ids(args, data, previous),
        confirmed=args.confirm_rights,
        limit=args.limit,
        license_sha=license_sha,
        log=lambda s: print(s, flush=True),
    )
    newly_failed = len(failed)
    failed = {**prior, **failed}
    if license_sha:
        need(
            license_sha in prepared or (state and license_sha in state["stored"]),
            "找不到与审核记录对应的标准原件，请核实文件夹和编号",
        )
    print(f"此次新增候选 {len(prepared)} 份，下载未通过 {newly_failed} 份。", flush=True)
    if (
        args.action == "sync"
        and not prepared
        and not args.reviews
        and not args.gb_license
    ):
        previous.audit()
        record_status(previous, data, state, failed)
        print("无可写入的增量，保留当前实例。")
        yield None
        return
    with tempfile.TemporaryDirectory(prefix="import-", dir=home) as temp:
        library.materialize(Path(temp), data, prepared, args.reviews, args.gb_license)
        yield (
            data,
            Path(temp),
            failed,
            bool(
                prepared or args.reviews or args.gb_license or args.action == "upgrade"
            ),
            bool(prepared or args.reviews or args.action == "upgrade"),
        )


def bootstrap(
    home, bundle, info, port, *, password=None, backup=None, seed=None, plan=None
):
    need(1024 <= port <= 65535, "本机端口范围为 1024 到 65535")
    if backup:
        prior = read(backup / "receipt.json")
        info = preserve_redis(info, prior["release"]["images"]["REDIS"])
    receipt = private_backup(backup, info) if backup else None
    if seed:
        need((seed / "manifest.json").is_file(), "无有效的发行资料清单")
    instance = Instance.create(
        home, bundle, info, port, receipt["keys"] if receipt else None
    )
    try:
        if backup:
            instance.archive("restore", backup)
        instance.services(*INFRA)
        if backup:
            instance.tools("tools/ops.py", "migrate")
        else:
            need(password is not None and len(password) >= 12, "初始密码至少12位")
            instance.tools("tools/ops.py", "init", stdin=(password + "\n").encode())
        if seed:
            instance.tools(
                "tools/seed.py",
                "import",
                "/pack",
                mounts=("-v", str(seed) + ":/pack:ro"),
            )
        report = instance.audit()
        if receipt:
            need(report == receipt["audit"], "还原结果与备份清单不同，拒绝切换")
        if plan:
            data, folder, failures, has_work, vector = plan
            if vector:
                instance.services("vector")
            state = library_state(instance, data, folder if has_work else None)
            if has_work:
                verified = instance.audit()
                need(
                    verified["documents"] >= report["documents"]
                    and verified["points"]
                    >= report["points"] - state.get("reindexed_old_points", 0)
                    and verified["reviews"] >= report["reviews"]
                    and verified["account_ids"] == report["account_ids"],
                    "更新后的数据或账号不完整，拒绝切换",
                )
            record_status(instance, data, state, failures)
        elif backup and "catalog" in info:
            data = library.catalog(bundle, info)
            record_status(instance, data, library_state(instance, data))
        instance.start()
        instance.activate()
    except BaseException:
        with contextlib.suppress(Exception):
            instance.stop()
        print("新实例未启用，保留诊断卷：" + instance.name, file=sys.stderr)
        raise
    return instance


def change(home, bundle, model=None, backup_only=False, plan=None):
    previous = Instance.current(home)
    if not backup_only:
        info = prepare(bundle, home, model)
        info = preserve_redis(info, previous.cfg["release"]["images"]["REDIS"])
        need(
            info["model"] == previous.cfg["release"]["model"],
            "模型不同，请单独执行重建",
        )
    try:
        folder = previous.freeze()
        if not backup_only:
            return bootstrap(
                home, bundle, info, previous.cfg["port"], backup=folder, plan=plan
            )
    except BaseException:
        print("操作未完成，正在恢复原环境。", file=sys.stderr)
        previous.start()
        raise
    previous.start()
    return previous


def main(argv=None):
    parser = argparse.ArgumentParser(description="职业健康知识库 · Docker 独立部署")
    parser.add_argument(
        "action",
        nargs="?",
        choices=(
            "install",
            "start",
            "stop",
            "verify",
            "sync",
            "backup",
            "restore",
            "upgrade",
            "export",
            "catalog",
            "load",
            "recreate",
        ),
    )
    parser.add_argument(
        "--home",
        default=Path(os.getenv("LOCALAPPDATA", Path.home())) / "OHKB",
        type=Path,
        help="私有实例配置与备份目录",
    )
    parser.add_argument(
        "--bundle", default=BASE, type=Path, help="含 release.json 的发行目录"
    )
    parser.add_argument("--models", type=Path, help="可选，已有相同模型的上级目录")
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument("--backup", type=Path, help="来自本人设备的可信私有备份目录")
    parser.add_argument(
        "--seed", type=Path, help="首次安装时导入的已核准发行数据包目录"
    )
    parser.add_argument("--out", type=Path)
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--password-stdin", action="store_true")
    parser.add_argument(
        "--official", action="store_true", help="按指纹从已核实的官方入口获取缺失原件"
    )
    parser.add_argument(
        "--folder", type=Path, help="用户有权使用的原件目录，递归按指纹匹配"
    )
    parser.add_argument(
        "--reviews",
        type=Path,
        help="用户有权使用的 reviewed_tables.json，仅补已登记且缺失的校订",
    )
    parser.add_argument(
        "--gb-license",
        type=Path,
        help="机构已核实的 GB 39800.1 授权记录，须配同目录 evidence.pdf 和相应使用权",
    )
    parser.add_argument("--ids", type=int, nargs="+", help="仅补指定目录序号")
    parser.add_argument("--limit", type=int, help="本次官网补件上限")
    parser.add_argument(
        "--confirm-rights",
        action="store_true",
        help="本人已逐项确认所选资料的官网自动获取、保存和索引使用权，按许可范围使用",
    )
    parser.add_argument(
        "--retry-failed", action="store_true", help="仅重试同一版目录之前尚未成功的条目"
    )
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--confirmed-catalog", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    home = args.home.resolve()
    bundle = args.bundle.resolve()
    if not args.action:
        args.action = "start" if (home / "current.json").exists() else "install"
        args.open = True
    a = args.action
    need(args.limit is None or args.limit > 0, "下载上限必须大于 0")
    need(
        not (
            args.folder
            or args.official
            or args.ids
            or args.limit
            or args.reviews
            or args.gb_license
        )
        or a in ("install", "upgrade", "sync"),
        "当前操作不支持补件参数",
    )
    check_request(args, bundle)
    need(not args.seed or a == "install", "现有库不能导入初始化包")
    need(not args.backup or a == "restore", "私有备份只能用于独立还原")
    print("职业健康知识库  |  本机 Docker 部署", flush=True)
    print("实例目录", home, flush=True)
    need(shutil.which("docker"), "请安装并启动 Docker Desktop 的 Linux 容器模式")
    need(
        docker("version", "--format", "{{.Server.Os}}/{{.Server.Arch}}")
        == "linux/amd64",
        "此版需要 Linux x86-64 Docker 引擎",
    )
    docker("compose", "version")
    if a == "load":
        prepare_images(bundle, read(bundle / "release.json"), force=True)
        return
    with locked(home):
        if a in ("install", "restore"):
            need(
                home != bundle and bundle not in home.parents,
                "私有配置目录必须独立于发行包",
            )
            need(
                not (home / "current.json").exists()
                and not (home / "instances").exists(),
                "当前目录已有实例或未完成的安装。请选择其他空目录，禁止重复初始化",
            )
            need(not (home / "backups").exists(), "检测到已有备份，请在空目录恢复")
            password = None
            if a == "install":
                if args.password_stdin:
                    password = sys.stdin.readline().rstrip("\r\n")
                else:
                    password = getpass.getpass("设置本机 admin 密码（至少12位）：")
                    need(password == getpass.getpass("再次输入密码："), "两次密码不同")
                need(len(password) >= 12 and password.strip(), "初始密码至少12位")
                seed = args.seed or (
                    bundle / "seed"
                    if (bundle / "seed/manifest.json").is_file()
                    else None
                )
            else:
                need(args.backup, "恢复需要 --backup；请使用自己生成的可信备份")
                seed = None
            if a == "install":
                print(
                    "即将导入经核准的资料包。"
                    if seed
                    else "将核验随包标准目录，未提供目录的旧版介质将建立独立空库。",
                    flush=True,
                )
            print("正在校验镜像和向量模型，首次安装可能需要几分钟。", flush=True)
            info = prepare(bundle, home, args.models)
            plan_context = (
                library_plan(args, home, bundle, info)
                if a == "install"
                else contextlib.nullcontext()
            )
            with plan_context as plan:
                active = bootstrap(
                    home,
                    bundle,
                    info,
                    args.port,
                    password=password,
                    backup=args.backup.resolve() if args.backup else None,
                    seed=seed.resolve() if seed else None,
                    plan=plan,
                )
        elif a == "backup":
            active = change(home, bundle, backup_only=True)
        elif a in ("sync", "upgrade"):
            active = Instance.current(home)
            info = read(bundle / "release.json")
            if info.get("distribution") == public_runtime.PUBLIC:
                prepare_images(bundle, info)
            with library_plan(args, home, bundle, info, active) as plan:
                if plan or a == "upgrade":
                    active = change(home, bundle, args.models, plan=plan)
                else:
                    active.start()
        else:
            active = Instance.current(home)
            if a == "stop":
                active.stop()
                return
            if a == "recreate":
                active.services(*INFRA)
                active.tools("tools/ops.py", "idle")
                active.stop()
                active.compose("down")
            active.start()
            if a == "verify":
                active.audit()
                if "catalog" in active.cfg["release"]:
                    data = library.catalog(bundle, read(bundle / "release.json"))
                    record_status(active, data, library_state(active, data))
            if a in ("export", "catalog"):
                need(args.out and not args.out.exists(), "请选择不存在的输出目录")
                out = args.out.resolve()
                need(home != out and home not in out.parents, "不能导出到私人数据目录")
                opts = ["-v", str(out) + ":/output"]
                if a == "export":
                    need(
                        args.approval and args.approval.is_file(),
                        "需要明确的逐份授权清单",
                    )
                    opts.extend(
                        ["-v", str(args.approval.resolve()) + ":/approval.json:ro"]
                    )
                out.mkdir(parents=True)
                print(active.tools("tools/seed.py", a, "/output", mounts=opts))
        print("本机地址", active.url, "   MCP", active.url + "/mcp/")
        if args.open:
            webbrowser.open(active.url)


if __name__ == "__main__":
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if stream and not stream.isatty():
            stream.reconfigure(encoding="utf8", errors="replace", line_buffering=True)
    try:
        main()
    except (
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        EOFError,
        zipfile.BadZipFile,
    ) as exc:
        print(f"执行未完成：{exc}", file=sys.stderr)
        if getattr(sys, "frozen", False) and len(sys.argv) == 1 and sys.stdin.isatty():
            input("请记录以上提示，按回车退出。")
        sys.exit(1)
