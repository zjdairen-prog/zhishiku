"""Build an offline Windows media directory from trusted images and the model.

Never include private volumes or an unreviewed seed. Public additions require an exact digest.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import release_library as library
from kbctl import BASE, MODEL, MODEL_FILES, digest, docker, local_release, need, write

PART_SIZE = 1500 * 1024**2
WEIGHTS = "0437e45c94563b09e13cb7a64478fc406947a93cb34a7e05870fc8dcd48e23fd"


class Parts:
    """Only expose complete, hashed chunks to the manifest."""

    def __init__(self, out, size=PART_SIZE):
        self.out, self.size = out, size
        self.fp = None
        self.parts = []

    def finish(self):
        if self.fp:
            length = self.fp.tell()
            self.fp.close()
            self.parts.append(
                dict(name=self.path.name, size=length, sha256=self.hash.hexdigest())
            )
            self.fp = None

    def write(self, buf):
        data = memoryview(buf)
        while data:
            if self.fp is None:
                self.path = self.out / f"images.tar.gz.{len(self.parts) + 1:03d}"
                self.fp = self.path.open("xb")
                self.hash = hashlib.sha256()
            amount = min(len(data), self.size - self.fp.tell())
            self.fp.write(data[:amount])
            self.hash.update(data[:amount])
            data = data[amount:]
            if self.fp.tell() == self.size:
                self.finish()
        return len(buf)

    def flush(self):
        if self.fp:
            self.fp.flush()


def save_images(info, out):
    sink = Parts(out)
    cmd = [
        shutil.which("docker") or "docker",
        "image",
        "save",
        *info["images"].values(),
    ]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:  # noqa: S603
        try:
            with gzip.GzipFile(
                filename="", fileobj=sink, mode="wb", compresslevel=1, mtime=0
            ) as stream:
                shutil.copyfileobj(proc.stdout, stream, 1024 * 1024)
        finally:
            proc.stdout.close()
            sink.finish()
        need(proc.wait() == 0 and sink.parts, "离线镜像导出失败")
    return sink.parts


def pack(models, out, version):
    need(not out.exists(), "输出目录必须是新目录")
    from audit_components import check_distribution

    info = local_release(models, version)
    check_distribution(info)
    need(info["model"]["model.safetensors"] == WEIGHTS, "向量权重与公开版本不匹配")
    need(shutil.disk_usage(out.parent).free > 6 * 1024**3, "打包空间不足")
    for role, image_id in info["images"].items():
        arch = docker(
            "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image_id
        )
        need(arch == "linux/amd64", f"{role} 镜像平台与发行包不符")
    out.mkdir()
    print("正在导出离线镜像分卷…", flush=True)
    info["parts"] = save_images(info, out)
    print("正在打包模型…", flush=True)
    with ZipFile(out / "model.zip", "x") as z:
        for name in MODEL_FILES:
            z.write(models / MODEL / name, name)
    with ZipFile(out / "model.zip") as z:
        for name, h in info["model"].items():
            with z.open(name) as fp:
                need(
                    hashlib.file_digest(fp, "sha256").hexdigest() == h,
                    "模型在复制时变更",
                )
    info["model_zip"] = digest(out / "model.zip")
    info["model_origin"] = "https://huggingface.co/Qwen/Qwen3-Embedding-0.6B"
    write(out / "release.json", info)
    shutil.copyfile(BASE / "stack.yaml", out / "stack.yaml")
    return info


def sign_list(out):
    files = sorted(p for p in out.iterdir() if p.name != "SHA256SUMS.txt")
    lines = []
    for p in files:
        need(
            p.is_file() and not p.is_symlink() and p.stat().st_size < 2**31,
            "发行文件类型或大小异常",
        )
        lines.append(digest(p) + "  " + p.name)
    (out / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf8")


def finish(folder, info, *, exe=None, setup=None, public=None):
    """Only add named program files plus independently fingerprinted public entries."""
    if exe:
        shutil.copyfile(exe, folder / "OHKB.exe")
        info["cli"] = digest(folder / "OHKB.exe")
        shutil.copyfile(
            Path(sys.base_prefix) / "LICENSE.txt", folder / "Python-LICENSE.txt"
        )
        for name in ("Backup.cmd", "Verify.cmd", "Stop.cmd", "Upgrade.cmd"):
            shutil.copyfile(BASE / name, folder / name)
    else:
        for name in ("kbctl.py", "release_library.py", "public_runtime.py"):
            shutil.copyfile(BASE / name, folder / name)
    shutil.copyfile(BASE.parents[1] / "LICENSE", folder / "LICENSE.txt")
    for name in ("OFFLINE.md", "Apache-2.0.txt"):
        shutil.copyfile(BASE / name, folder / name)
    if public:
        catalog = library.validate(json.loads((BASE / "catalog.json").read_bytes()))
        need(
            catalog["weights"] == info["model"]["model.safetensors"],
            "标准索引使用不同的向量模型",
        )
        for row in catalog["documents"]:
            if row["mode"] != "bundle":
                continue
            file = library.public_path(public, row)
            with ZipFile(file) as z:
                need(
                    sorted(z.namelist()) == ["indexed.json", "original", "vectors.f32"],
                    "异常发行包",
                )
                with z.open("original") as src:
                    need(
                        hashlib.file_digest(src, "sha256").hexdigest() == row["sha256"],
                        "原件与授权不符",
                    )
                indexed = json.loads(z.read("indexed.json"))
                need(not indexed["annotations"], "拒绝携带私有表格")
                need(
                    z.getinfo("vectors.f32").file_size == row["points"] * 4096,
                    "向量数据不完整",
                )
            shutil.copyfile(file, folder / file.name)
            library.public_path(folder, row)
        shutil.copyfile(BASE / "catalog.json", folder / "catalog.json")
        info.update(
            catalog=digest(folder / "catalog.json"), catalog_version=catalog["version"]
        )
    if setup:
        need(exe and public, "图形向导需要命令行启动器和标准目录")
        shutil.copyfile(setup, folder / "Setup.exe")
        for name in (
            "kbctl.py",
            "release_library.py",
            "wizard.py",
            "public_runtime.py",
        ):
            shutil.copyfile(BASE / name, folder / name)
    shutil.copyfile(BASE / "DISTRIBUTION.md", folder / "DISTRIBUTION.md")
    write(folder / "release.json", info)
    if setup:
        from audit_components import generate

        notices = folder / "THIRD-PARTY.zip"
        generate(folder, notices)
        info.update(third_party=digest(notices), public_release_cleared=False)
        write(folder / "release.json", info)
    sign_list(folder)


def attachments(folder, destination):
    # A directory is not a publication allowlist. Reject unrelated files, even
    # when this command is run from a developer's working copy.
    from kbctl import read, BSD_REDIS

    info = read(folder / "release.json")
    need(info["images"]["REDIS"] == BSD_REDIS, "禁止分发私有旧版 Redis")
    large = {"model.zip", *(p["name"] for p in info["parts"])}
    small = {
        "OHKB.exe",
        "Setup.exe",
        "kbctl.py",
        "public_runtime.py",
        "release_library.py",
        "wizard.py",
        "DISTRIBUTION.md",
        "THIRD-PARTY.zip",
        "catalog.json",
        "release.json",
        "stack.yaml",
        "OFFLINE.md",
        "LICENSE.txt",
        "Python-LICENSE.txt",
        "Apache-2.0.txt",
        "Backup.cmd",
        "Verify.cmd",
        "Stop.cmd",
        "Upgrade.cmd",
        "SHA256SUMS.txt",
    }
    need(
        info.get("third_party") == digest(folder / "THIRD-PARTY.zip"),
        "组件清单与介质不一致",
    )
    with ZipFile(folder / "THIRD-PARTY.zip") as z:
        check = json.loads(z.read("components.json"))
        need(
            check["images"] == info["images"]
            and check["model"] == info["model"]
            and check["catalog"] == info["catalog"],
            "依赖清单与实际发布组件不符",
        )
    for row in library.catalog(folder, info)["documents"]:
        if row["mode"] == "bundle":
            small.add(library.public_path(folder, row).name)
    need(
        {p.name for p in folder.iterdir()} == small | large,
        "目录出现额外文件或缺少交付组件",
    )
    need(not destination.exists(), "请选择新的附件输出目录")
    destination.mkdir()
    with ZipFile(
        destination / "OHKB-Setup.zip", "x", compression=8, compresslevel=3
    ) as z:
        for name in sorted(small):
            z.write(folder / name, name)
    for name in sorted(large):
        shutil.copyfile(folder / name, destination / name)
    sign_list(destination)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--models", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--exe", type=Path, help="仅可使用从本目录的 kbctl.py 构建的程序")
    p.add_argument("--setup", type=Path, help="从 wizard.py 构建的 Setup.exe")
    p.add_argument("--public", type=Path, help="包含逐份复核通过的公开 ZIP 的目录")
    p.add_argument("--assets", type=Path, help="另生成可供 Releases 使用的分件")
    args = p.parse_args()
    folder = args.out.resolve()
    folder.parent.mkdir(parents=True, exist_ok=True)
    info = pack(args.models.resolve(), folder, args.version)
    finish(folder, info, exe=args.exe, setup=args.setup, public=args.public)
    if args.assets:
        attachments(folder, args.assets.resolve())
    print(
        "离线介质校验清单生成完成。镜像分卷", len(info["parts"]), "，不含私有知识库。"
    )


if __name__ == "__main__":
    main()
