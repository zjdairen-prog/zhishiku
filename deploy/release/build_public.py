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
ORDER_ARCHIVE = "037d8378d0cfa54167aac21119494420d051e29fc718735ef08fc3ffa37b3a19"
PUBLIC_VERSION = "2026.12.29.7"
TOOLS = (
    "ops.py",
    "release_library.py",
    "sync_library.py",
    "apply_reviews.py",
    "official_web.py",
    "native_grid.py",
    "grading_grid.py",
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
    "official_web.py",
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


def apply_origin_audit(data):
    """Apply individually checked additions without changing the legacy inventory."""
    audit = k.read(k.BASE / "origin_audit.json")
    records = audit["entries"]
    index = {
        r["id"]: r for r in data["documents"] if r["mode"] not in ("online", "bundle")
    }
    k.need(
        len(index) == len(records) == 67 and set(index) == {x["id"] for x in records},
        "待补清单与来源核验记录不一致",
    )
    for item in records:
        i = item["id"]
        r = index[i]
        k.need(
            item["original"] == r["sha256"] and item["number"] == r["number"],
            "待补文件的题录或摘要已变化",
        )
        r.update(
            evidence=item["evidence"],
            references=list(dict.fromkeys([*item["references"], *r["references"]])),
            source_review=item["verdict"],
        )
        if "file" not in item:
            if i == 203:
                r["status"] = "review"
            if item["verdict"] == "confirmed_manual":
                r["rights"] = (
                    "已核对正式文件。按平台要求自行下载，确认存储与索引权限，使用补件目录导入。"
                )
            continue
        f = item["file"]
        k.need(
            r["mode"] == "manual"
            and r["status"] != "excluded"
            and item["verdict"]
            in {"exact", "alternate", "variant", "official_pdf", "official_html"}
            and set(f)
            == {
                "url",
                "sha256",
                "size",
                "transport",
                "bytes",
                "title",
                "issued",
                "effective",
                "suffix",
            }
            and (item["verdict"] == "exact") == (r["sha256"] == f["sha256"])
            and (
                item["pages"] > 0 if f["suffix"] == ".pdf" else i in library.WEB_SOURCES
            )
            and item["binding"] == library.eligibility({**r, **f}),
            "新增官网附件未核准",
        )
        if f["sha256"] != r["sha256"]:
            r["legacy"] = {key: r[key] for key in library.LEGACY_FIELDS}
        r.update(f, mode="online")
        domain = library.urlsplit(r["url"]).hostname
        publisher, terms = {
            "www.mem.gov.cn": (
                "应急管理部",
                "https://www.mem.gov.cn/hd/gzly/lyhf/202106/t20210628_390119.shtml",
            ),
            "www.nhc.gov.cn": (
                "国家卫生健康委",
                "https://www.nhc.gov.cn/jgfwzx/pzfxxgk/gywm.shtml",
            ),
            "www.chinamine-safety.gov.cn": (
                "国家矿山安全监察局",
                item["references"][1],
            ),
            "rsj.wuhan.gov.cn": ("武汉市人力资源和社会保障局", r["url"]),
            "www.gjxfj.gov.cn": ("国家信访局", r["url"]),
        }[domain]
        if i in library.WEB_SOURCES:
            terms = r["url"]
        r["basis"] = list(dict.fromkeys([terms, *r["basis"]]))
        r["permission"] = dict(
            source=domain,
            publisher=publisher,
            source_terms=terms,
            binding=item["binding"],
            pages=item["pages"],
            extractable=True,
            copyright_pages=item["copyright_pages"],
            limited_use_pages=[],
            checked_on=audit["checked_on"],
            condition="confirm_existing_rights",
            automatic_download="user_authority_required",
            local_index="user_authority_required",
            redistribution=False,
            professional_use="not_granted",
        )
        notice = (
            "仅提取法规正文，使用条号和原网址核对，分段位置不代表印刷页码。"
            if i in library.WEB_SOURCES
            else "官网版单独解析，不继承其他版式的页码和校订。"
            if r.get("legacy")
            else "官网正式附件。"
        )
        if item["copyright_pages"]:
            notice += "原件有版权提示。"
        r["rights"] = (
            notice
            + "仅在已有自动下载、保存和索引权利时勾选。未授予报告使用或再分发权。"
        )
        k.need(library.reviewed(r), "新增附件不满足获取条件")


def public_catalog():
    """Only previously audited files may be proposed for a consented download."""
    data = library.validate(k.read(k.BASE / "catalog.json"))
    data.update(version=PUBLIC_VERSION, acquisition=library.ACQUISITION)
    policy = k.read(k.BASE / "official_permissions.json")
    ids = {str(r["id"]) for r in data["documents"] if r["mode"] == "online"}
    k.need(
        policy["format"] == 1 and ids == set(policy["entries"]) and len(ids) == 502,
        "官网文件清单变化，必须逐项复核权利和来源",
    )
    for r in data["documents"]:
        if r["mode"] != "online":
            continue
        item = policy["entries"][str(r["id"])]
        k.need(
            item["binding"] == library.eligibility(r)
            and item["source"] == library.urlsplit(r["url"]).hostname
            and item["pages"] > 0
            and item["condition"] in ("manual_review", "confirm_existing_rights"),
            "官网文件与逐项核验记录不一致",
        )
        publisher, terms, reference, note = policy["sources"][item["source"]]
        r["basis"] = list(
            dict.fromkeys(
                [
                    terms,
                    reference,
                    *r["basis"],
                    "https://www.samr.gov.cn/zw/zfxxgk/fdzdgknr/bzcxs/art/2025/art_382e63d487424d19b7ca80971c7ff13d.html",
                    "https://www.samr.gov.cn/zw/zfxxgk/zc/xzgfxwj/art/2023/art_0f7397e86f194e65ad04fe3b2abb14c2.html",
                ]
            )
        )
        r["permission"] = dict(
            item,
            source_terms=terms,
            publisher=publisher,
            checked_on=policy["checked_on"],
            redistribution=False,
            professional_use="not_granted",
            automatic_download="user_authority_required",
            local_index="user_authority_required",
        )
        if (
            item["condition"] != "confirm_existing_rights"
            or not item["extractable"]
            or item["limited_use_pages"]
        ):
            r["mode"] = "manual"
            for key in ("url", "bytes", "transport", "referrer"):
                r.pop(key, None)
            r["rights"] = "使用范围受限，未开放自动获取，须另核授权后自备。"
        else:
            notice = ""
            if item.get("alternate"):
                alt = item["alternate"]
                alt_terms = policy["sources"]["www.nhc.gov.cn"][1]
                r["references"] = list(dict.fromkeys([*r["references"], alt["url"]]))
                r["basis"] = list(dict.fromkeys([*r["basis"], alt_terms]))
                r["permission"].update(
                    alternate_terms=alt_terms,
                    alternate_binding=library.eligibility(
                        dict(r, url=alt["url"], referrer=None)
                    ),
                )
                notice += "主站技术故障时可从国家卫健委主站取得已核验的同一文件，须同时核对两站权限。"

            if item["copyright_pages"]:
                notice = (
                    "原件第"
                    + "、".join(map(str, item["copyright_pages"]))
                    + "页有版权提示。"
                )
            if item.get("reprint_restricted"):
                notice += "原件标明不得翻印，须另核相应许可。"
            if r["transport"] != r["sha256"]:
                notice += "需接收官网完整压缩包，仅导入所选文件。"
            r["rights"] = (
                note
                + notice
                + "仅在已有自动下载、保存和索引权利时勾选。未授予报告使用或再分发权。"
            )
            k.need(library.reviewed(r), "官网文件未满足准入条件")
    k.need(
        [r["sha256"] for r in data["documents"] if r["mode"] == "bundle"]
        == [library.ORDER],
        "只可提供已核实的部令",
    )
    apply_origin_audit(data)
    return library.validate(data)


def write_rights(folder, data):
    """Export conclusions and their provenance, never excerpts from standards."""
    import csv

    def safe(value):
        s = str(value)
        if s.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + s
        return s

    def lines():
        yield [
            "序号",
            "资料名称",
            "目录号",
            "来源",
            "登记附件",
            "同指纹备用入口",
            "发布或使用依据",
            "原件 SHA-256",
            "PDF页数",
            "版权提示页（筛查线索）",
            "获取条件",
            "本地入库及索引",
            "专业报告使用",
            "公开再分发",
            "复核日期",
            "说明",
        ]
        for row in data["documents"]:
            p = row.get("permission")
            if not p:
                continue
            yield [
                row["id"],
                row["title"],
                row["number"],
                p["publisher"],
                row.get("url", row["references"][0]),
                p.get("alternate", {}).get("url", ""),
                p["source_terms"],
                row["sha256"],
                p["pages"] or "网页正文",
                "、".join(map(str, p["copyright_pages"])) or "未检出明确标记，仍须核权",
                "须先核实自动下载权限"
                if row["mode"] == "online"
                else "停止自动获取，须人工核权",
                "须自行确认使用依据",
                "未确认，单独核实",
                "无随包再分发许可",
                p["checked_on"],
                row["rights"],
            ]

    with (folder / "OFFICIAL-ACCESS.csv").open(
        "x", encoding="utf-8-sig", newline=""
    ) as f:
        writer = csv.writer(f)
        for row in lines():
            writer.writerow([safe(cell) for cell in row])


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
    # The verification-only marker is identical to the public v1.1 starter.
    # Do not consult the developer's correction history, recipes or data.
    marker = k.read(k.BASE / "public_signatures.json")
    k.need(
        set(marker)
        == {"format", "distribution", "acquisition", "old_checksums", "variants"}
        and marker["distribution"] == public.PUBLIC
        and marker["format"] == 1
        and marker["acquisition"] == library.ACQUISITION
        and marker["old_checksums"]
        and marker["variants"]
        and all(
            library.is_sha(v)
            for v in [*marker["old_checksums"], *marker["variants"].values()]
        )
        and set(marker["variants"])
        <= set(
            k.read(dst / Path(public.MARKER).with_name("reviewed_table_checksums.json"))
        ),
        "公开校验标识不完整",
    )
    k.write(dst / public.MARKER, marker)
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
    write_rights(folder, cat)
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
        acquisition=library.ACQUISITION,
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
            "OFFICIAL-ACCESS.csv",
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
