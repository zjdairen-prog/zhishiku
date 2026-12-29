"""Assemble a public edition using a positive file list and a verified official order.

No private volumes, Docker layer archives, PDF collections or table correction data.
"""

from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED

import kbctl as k
import public_runtime as public
import release_library as library
from build_media import sign_list, WEIGHTS

ROOT = k.BASE.parents[1]
PRIVATE_TABLES = Path("backend/src/occupational_health/services/retrieval")
ORDER_ARCHIVE = "037d8378d0cfa54167aac21119494420d051e29fc718735ef08fc3ffa37b3a19"
PUBLIC_VERSION = "2026.12.29.5"
TOOLS = (
    "ops.py",
    "release_library.py",
    "sync_library.py",
    "apply_reviews.py",
    "repair_extraction.py",
    "ocr_fixes.json",
    "cold.py",
    "seed.py",
    "Dockerfile",
    "Dockerfile.dockerignore",
)
FILES = (
    "PUBLIC.md",
    "PUBLIC-RIGHTS.md",
    "kbctl.py",
    "wizard.py",
    "release_library.py",
    "public_runtime.py",
    "Apache-2.0.txt",
    "Backup.cmd",
    "Upgrade.cmd",
    "Stop.cmd",
    "Verify.cmd",
    "stack.yaml",
)
BASE_IMAGES = {
    "node:24-bookworm-slim": "57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202",
    "python:3.12-slim-bookworm": "632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2",
}


def public_catalog():
    data = library.validate(k.read(k.BASE / "catalog.json"))
    data["version"] = PUBLIC_VERSION
    for r in data["documents"]:
        if r["mode"] == "online":
            r["mode"] = "manual"
            for field in ("url", "transport", "bytes", "referrer"):
                r.pop(field, None)
            r["rights"] = "仅提供来源与指纹核对。原件由用户按合法使用范围自备。"
    k.need(
        [r["sha256"] for r in data["documents"] if r["mode"] == "bundle"]
        == [library.ORDER],
        "只可提供已核实的部令",
    )
    k.need(
        all("url" not in r and "transport" not in r for r in data["documents"]),
        "出现自动获取入口",
    )
    return library.validate(data)


def runtime_tree(dst):
    dst.mkdir()
    paths = {
        "LICENSE",
        "backend/pyproject.toml",
        "backend/alembic.ini",
        "frontend/package.json",
        "frontend/package-lock.json",
        "frontend/tsconfig.json",
        "frontend/vite.config.ts",
        "frontend/index.html",
        "deploy/scripts/check_index_alignment.py",
        "deploy/scripts/bootstrap_admin.py",
    }
    paths.update("deploy/release/" + s for s in TOOLS)
    tracked = (
        subprocess.check_output(
            [
                "git",
                "ls-files",
                "-z",
                "backend/src/occupational_health",
                "backend/alembic",
                "frontend/src",
                "frontend/public",
            ],
            cwd=ROOT,
        )
        .decode()
        .split("\x00")
    )
    for name in tracked:
        p = Path(name)
        if not name or p.name in public.PRIVATE or p.name == "demo.py":
            continue
        if name.startswith("backend/") and (
            p.suffix == ".py"
            or name.startswith("backend/src/occupational_health/services/reporting/")
            and p.suffix == ".json"
            or p.name == "reviewed_table_checksums.json"
        ):
            paths.add(name)
        if (
            name.startswith("frontend/")
            and p.suffix in {".ts", ".tsx", ".css", ".svg", ".ico"}
            and ".test." not in name
            and p.name != "test-setup.ts"
        ):
            paths.add(name)
    for name in sorted(paths):
        src = ROOT / name
        k.need(
            src.is_file() and src.resolve() == src and not src.is_symlink(),
            "源码路径异常 " + name,
        )
        dest = dst / name
        dest.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(src, dest)
    f = dst / "deploy/release/Dockerfile"
    text = f.read_text("utf8")
    for image, sha in BASE_IMAGES.items():
        k.need(text.count("FROM " + image + " AS") == 1, "基础镜像定义已改变")
        text = text.replace(
            "FROM " + image + " AS", "FROM " + image + "@sha256:" + sha + " AS"
        )
    f.write_text(text, "utf8", newline="\n")
    source = ROOT / PRIVATE_TABLES
    previous = [
        row["before"]
        for row in k.read(source / "reviewed_table_updates.json")["updates"]
    ]
    variants = {
        key: v["checksum"]
        for key, v in k.read(source / "verified_page_variants.json").items()
    }
    k.need(
        previous
        and variants
        and all(library.is_sha(v) for v in [*previous, *variants.values()]),
        "校订核验指纹缺失",
    )
    k.write(
        dst / public.MARKER,
        dict(
            format=1,
            distribution=public.PUBLIC,
            old_checksums=previous,
            variants=variants,
        ),
    )
    return public.manifest(dst)


def include_order(archive, dst):
    k.need(k.digest(archive) == ORDER_ARCHIVE, "部令包不是已核对版本")
    with ZipFile(archive) as z:
        k.need(
            sorted(z.namelist()) == ["indexed.json", "original", "vectors.f32"],
            "部令包成员错误",
        )
        k.need(
            hashlib.sha256(z.read("original")).hexdigest() == library.ORDER,
            "部令原件错误",
        )
        data = json.loads(z.read("indexed.json"))
        k.need(
            not data["annotations"]
            and z.getinfo("vectors.f32").file_size == 2417 * 4096,
            "禁止携带校订正文或更换索引",
        )
    shutil.copyfile(archive, dst / (library.ORDER + ".zip"))


def windows_licenses(dst):
    from importlib.metadata import distribution
    import tkinter

    versions = {
        "CPython": sys.version.split()[0],
        "Tcl/Tk": tkinter.Tcl().eval("info patchlevel"),
    }
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", dst / "Python-LICENSE.txt")
    packer = distribution("pyinstaller")
    versions["PyInstaller"] = packer.version
    payload = [
        Path(packer.locate_file(p))
        for p in packer.files
        if p.name == "COPYING.txt" and ".dist-info/licenses/" in str(p)
    ]
    k.need(len(payload) == 1, "缺少打包器许可")
    for folder in ["tcl8.6", "tk8.6"]:
        found = list((Path(sys.base_prefix) / "tcl" / folder).glob("license*"))
        if not found and folder == "tcl8.6" and versions["Tcl/Tk"] == "8.6.12":
            found = [k.BASE / "notices/Tcl-8.6.12.txt"]
        k.need(bool(found), "缺少图形组件声明")
        payload.extend(found)
    body = [json.dumps(versions), "https://pyinstaller.org/en/stable/license.html"]
    for path in payload:
        body.append(path.read_text("utf8"))
    (dst / "Windows-LICENSES.txt").write_text("\n\n".join(body), "utf8")
    return versions


def build(work, bin_path, order, model, version):
    folder = work / "Windows"
    assets = work / "assets"
    assets.mkdir(exist_ok=True)
    k.need(
        not folder.exists() and not (assets / "OHKB-Setup.zip").exists(),
        "请选择新的输出目录",
    )
    folder.mkdir()
    runtime = runtime_tree(folder / "runtime")
    for name in FILES:
        shutil.copyfile(k.BASE / name, folder / name)
    for name in ("OHKB.exe", "Setup.exe"):
        shutil.copyfile(bin_path / name, folder / name)
    shutil.copyfile(ROOT / "LICENSE", folder / "LICENSE.txt")
    win = windows_licenses(folder)
    cat = public_catalog()
    k.write(folder / "catalog.json", cat)
    include_order(order, folder)
    archive = assets / "model.zip"
    if model.resolve() != archive.resolve():
        shutil.copyfile(model, archive)
    metadata = {}
    with ZipFile(archive) as z:
        k.need(
            sorted(z.namelist()) == sorted((*k.MODEL_FILES, "Apache-2.0.txt")),
            "模型清单异常",
        )
        k.need(
            z.read("Apache-2.0.txt") == (folder / "Apache-2.0.txt").read_bytes(),
            "模型包许可不符",
        )
        for name in k.MODEL_FILES:
            with z.open(name) as f:
                metadata[name] = hashlib.file_digest(f, "sha256").hexdigest()
    k.need(metadata["model.safetensors"] == WEIGHTS, "模型指纹不符")
    info = dict(
        format=1,
        version=version,
        platform="linux/amd64",
        schema="pg16-qd1.20",
        distribution=public.PUBLIC,
        stack=k.digest(folder / "stack.yaml"),
        images={role: r[1] for role, r in public.SERVERS.items()},
        model=metadata,
        model_zip=k.digest(archive),
        model_origin="https://huggingface.co/Qwen/Qwen3-Embedding-0.6B",
        runtime=runtime,
        catalog=k.digest(folder / "catalog.json"),
        catalog_version=cat["version"],
        cli=k.digest(folder / "OHKB.exe"),
        windows=win,
    )
    k.write(folder / "release.json", info)
    membership = (
        set(FILES)
        | {
            "OHKB.exe",
            "Setup.exe",
            "LICENSE.txt",
            "Python-LICENSE.txt",
            "Windows-LICENSES.txt",
            "catalog.json",
            "release.json",
            library.ORDER + ".zip",
        }
        | {"runtime/" + p for p in runtime}
    )
    k.need(
        {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}
        == membership,
        "出现未审核文件",
    )
    with ZipFile(assets / "OHKB-Setup.zip", "x", ZIP_DEFLATED, compresslevel=4) as z:
        for name in sorted(membership):
            z.write(folder / name, name)
    k.need(
        {p.name for p in assets.iterdir()} == {"model.zip", "OHKB-Setup.zip"},
        "公开版不得有其他附件",
    )
    sign_list(assets)
    print(version, len(runtime), len(cat["documents"]), "public order only")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for option in ("work", "bin", "order", "model"):
        parser.add_argument("--" + option, required=True, type=Path)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    build(args.work, args.bin, args.order, args.model, args.version)
