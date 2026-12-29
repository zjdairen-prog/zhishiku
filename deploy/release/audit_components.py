"""Build a disclosure archive from a specific runtime image set and locked UI.

This inventories the delivered software. It cannot determine the publisher's
license choice, obtain permissions, or certify legal compliance.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile
from kbctl import BASE, BSD_REDIS, read, need, validate_release

RAPID_UPSTREAM = "https://github.com/RapidAI/RapidOCR/blob/7273a2a8f96ec140036b21888f7256e4d035078f/python/"
OCR_MODELS = {
    "d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9": "ch_PP-OCRv4_det_mobile.onnx",
    "48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b": "ch_PP-OCRv4_rec_mobile.onnx",
    "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c": "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
}
MODEL_NOTICE = (
    "PaddleOCR model weights, copyright Baidu and/or the respective PaddleOCR rights holders. "
    "Converted to ONNX and packaged by RapidOCR (engineering components copyright RapidOCR Authors). "
    "These model files are distributed unchanged here under Apache-2.0. "
    "See " + RAPID_UPSTREAM + "MODEL_LICENSES.md for attribution and provenance."
)
QD_INTERNAL = {
    "bm25": "bm25",
    "edge-shard-query": "edge/tools/shard_query",
    "edge-shard-update": "edge/tools/shard_update",
    "edge-tool": "edge/tools/edge_tool",
    "io_bridge": "common/io_bridge",
    "io_bridge_object_store": "common/io_bridge_object_store",
    "io_bridge_uio_grpc": "common/io_bridge_uio_grpc",
}


def model_notices(filename, value):
    need(value in OCR_MODELS, "出现未核对的 OCR 权重，须另核许可和来源")
    return dict(
        name=filename,
        version=value,
        registered_name=OCR_MODELS[value],
        license="Apache-2.0",
        url=RAPID_UPSTREAM + "rapidocr/default_models.yaml",
        license_source=RAPID_UPSTREAM + "MODEL_LICENSES.md",
        texts=[MODEL_NOTICE, (BASE / "Apache-2.0.txt").read_text("utf8")],
    )


RUNTIME = """import importlib.metadata as m,json
out=[]
for pkg in m.distributions():
 meta=pkg.metadata
 names=[str(p) for p in pkg.files or [] if '.dist-info/licenses/' in str(p) or p.name.lower().startswith(('license','licence','copyright','notice','copying','thirdpartynotices')) and p.suffix.lower() in ('','.txt','.rst','.md','.html','.terms')]
 texts=[]
 for filename in names:
  p=pkg.locate_file(filename)
  if p.is_file() and p.stat().st_size<3500000:
   try:texts.append(p.read_text("utf8"))
   except UnicodeDecodeError:
    if meta["Name"].lower()=="pypdfium2":texts.append(p.read_text("latin1"))
 fields=[s.split(" :: ")[-1] for s in meta.get_all("Classifier",[])if s.startswith("License :: ")]
 name=meta["Name"]
 lic=meta.get("License-Expression") or " / ".join(fields) or meta.get("License") or "unverified"
 out.append(dict(name=name,version=pkg.version,license=lic.strip().splitlines()[0][:155],url="https://pypi.org/project/"+name+"/"+pkg.version+"/",texts=texts))
print(json.dumps(out))"""


def extract(image, script):
    result = subprocess.run(
        [
            "docker",
            "run",
            "--pull",
            "never",
            "--rm",
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--read-only",
            "--entrypoint",
            "sh",
            image,
            "-ec",
            script,
        ],
        check=True,
        stdout=subprocess.PIPE,
    )
    return result.stdout.decode("utf8", "replace")


def system_packages(raw):
    if "P:" in raw and "\nV:" in raw:
        for rec in raw.split("\n\n"):
            fields = {
                s[0]: s[2:] for s in rec.splitlines() if len(s) > 2 and s[1] == ":"
            }
            if "P" in fields:
                yield dict(
                    name=fields["P"],
                    version=fields["V"],
                    license=fields.get("L") or "virtual",
                    source=fields.get("o", fields["P"]),
                )
    else:
        for line in raw.splitlines():
            if "|" in line:
                name, ver = line.split("|", 1)
                yield dict(
                    name=name,
                    version=ver,
                    license="see image /usr/share/doc/"
                    + name.split(":")[0]
                    + "/copyright",
                )


def debian_notices(image):
    # The image can contain arbitrary packages. Carry only documentation text,
    # without unpacking a container archive or trusting any input path.
    script = """if [ -d /usr/share/doc ]; then
    for p in /usr/share/doc/*/copyright /usr/share/common-licenses/*; do
      if [ -f "$p" ] && ! [ -L "$p" ]; then
        printf '\\036%s\\037' "$p"
        cat "$p"
      fi
    done
    fi"""
    raw = extract(image, script)
    files = {}
    for part in raw.split(chr(30)):
        key, mark, body = part.partition(chr(31))
        if mark and re.fullmatch(
            r"/usr/share/(?:doc/[A-Za-z0-9.+_-]+/copyright|common-licenses/[A-Za-z0-9.+_-]+)",
            key,
        ):
            files[key] = body
    return files


def check_distribution(info):
    need(info["images"]["REDIS"] == BSD_REDIS, "公开介质不得包含旧库的 Redis")
    for role in ("APP", "VECTOR"):
        result = extract(
            info["images"][role],
            """python -B - <<'PY'
import importlib.metadata as m,importlib.util as u
excluded={"fitz","pymupdf","pymupdf4llm","mupdf","pymupdfb"}
names={d.metadata["Name"].lower() for d in m.distributions()}
if names.intersection(excluded) or any(u.find_spec(n) for n in excluded):
    raise RuntimeError("Unapproved PDF library")
import pypdfium2,pdfplumber
print(m.version("pypdfium2"),m.version("pdfplumber"))
PY""",
        )
        need(result.strip() == "5.15.2 0.11.11", "PDF 组件版本与核验版本不一致")


def inventory(info):
    validate_release(info)
    check_distribution(info)
    entries = []
    texts = {}
    upstream = read(BASE / "notices/sources.json")
    pinned = {
        ("Qdrant", "1.20.0"): "Qdrant-1.20.0.txt",
        ("PostgreSQL", "16.16"): "PostgreSQL-16.16.txt",
        ("Redis", "7.2.17"): "Redis-7.2.17.txt",
        ("rapidocr-onnxruntime", "1.4.4"): "RapidOCR-1.4.4.txt",
        ("tokenizers", "0.22.2"): "Tokenizers-0.22.2.txt",
        ("tcl8.6", "8.6.12"): "Tcl-8.6.12.txt",
    }

    def add(group, rec):
        row = {k: v for k, v in rec.items() if k != "texts"}
        notices = []
        payload = list(rec.get("texts", []))
        file = pinned.get((row["name"], row["version"]))
        if file:
            raw = (BASE / "notices" / file).read_bytes()
            normalized = raw.replace(b"\r\n", b"\n")
            need(
                upstream[file]["sha256"] == hashlib.sha256(normalized).hexdigest(),
                "上游声明指纹不符",
            )
            row["license_source"] = upstream[file]["source"]
            payload.append(normalized.decode("utf8"))
        for text in payload:
            if not text.strip():
                continue
            key = hashlib.sha256(text.encode()).hexdigest()
            texts[key] = text
            notices.append("notices/" + key + ".txt")
        row.update(group=group, notices=sorted(set(notices)))
        entries.append(row)

    for group, image in info["images"].items():
        if group in ("APP", "VECTOR"):
            for row in json.loads(
                extract(image, "python -B - <<'PY'\n" + RUNTIME + "\nPY")
            ):
                if row["name"].lower() == "pypdfium2":
                    need(
                        len(row["texts"]) > 15
                        and any("PDFium" in t for t in row["texts"]),
                        "缺少 PDFium 上游许可文件",
                    )
                add(group + ".python", row)
        cmd = """if test -e /etc/alpine-release; then cat /lib/apk/db/installed; else dpkg-query -W -f='${Package}|${Version}\\n'; fi"""
        packages = list(system_packages(extract(image, cmd)))
        need(bool(packages), "系统组件清单为空")
        declarations = debian_notices(image) if group in ("APP", "VECTOR", "QD") else {}
        for row in packages:
            path = "/usr/share/doc/" + row["name"].split(":")[0] + "/copyright"
            if path in declarations:
                row["texts"] = [declarations[path]]
            add(group + ".os", row)
        if declarations:
            add(
                group + ".licenses",
                dict(
                    name="common-licenses",
                    version=image,
                    license="Debian reference texts",
                    texts=[
                        v
                        for name, v in declarations.items()
                        if "/common-licenses/" in name
                    ],
                ),
            )
        if group == "QD":
            spdx = json.loads(extract(image, "cat /qdrant/qdrant.spdx.json"))
            for pkg in spdx.get("packages", []):
                add(
                    "QD.cargo",
                    dict(
                        name=pkg["name"],
                        version=pkg.get("versionInfo", "unversioned"),
                        license=pkg.get("licenseDeclared")
                        or pkg.get("licenseConcluded", "NOASSERTION"),
                        spdx_id=pkg["SPDXID"],
                        **(
                            {
                                "source_manifest": "https://github.com/qdrant/qdrant/blob/v1.20.0/lib/"
                                + QD_INTERNAL[pkg["name"]]
                                + "/Cargo.toml"
                            }
                            if pkg["name"] in QD_INTERNAL
                            else {}
                        ),
                    ),
                )
        if group in ("APP", "VECTOR"):
            weights = extract(
                image,
                "sha256sum /usr/local/lib/python*/site-packages/rapidocr_onnxruntime/models/*.onnx",
            )
            seen = set()
            for line in weights.splitlines():
                value, path = line.split(maxsplit=1)
                seen.add(value)
                add(group + ".ocr", model_notices(Path(path).name, value))
            need(seen == set(OCR_MODELS), "OCR 权重缺失")
        if group in {"PG", "REDIS", "QD"}:
            tool, version, lic, url = {
                "PG": (
                    "postgres --version",
                    "PostgreSQL",
                    "PostgreSQL",
                    "https://www.postgresql.org/about/licence/",
                ),
                "QD": (
                    "/qdrant/qdrant --version",
                    "Qdrant",
                    "Apache-2.0",
                    "https://github.com/qdrant/qdrant/blob/master/LICENSE",
                ),
                "REDIS": (
                    "redis-server --version",
                    "Redis",
                    "BSD-3-Clause",
                    "https://redis.io/legal/licenses/",
                ),
            }[group]
            output = extract(image, tool).strip()
            ver = re.search(r"\d+\.\d+(?:\.\d+)?", output)[0]
            if group == "REDIS":
                need(ver == "7.2.17", "非核验版本的 Redis，不能发行该介质")
            add(
                group + ".server", dict(name=version, version=ver, license=lic, url=url)
            )
    frontend = BASE.parents[1] / "frontend"
    for key, rec in read(frontend / "package-lock.json")["packages"].items():
        if not key or rec.get("dev"):
            continue
        folder = (frontend / key).resolve()
        need(frontend in folder.parents and folder.is_dir(), "缺少前端依赖 " + key)
        name = key.split("node_modules/")[-1]
        need(
            read(folder / "package.json")["version"] == rec["version"],
            "已安装前端包版本不同 " + name,
        )
        add(
            "Web",
            dict(
                name=name,
                version=rec["version"],
                license=rec.get("license", "unverified"),
                url="https://www.npmjs.com/package/" + name,
                texts=[
                    f.read_text("utf8")
                    for f in folder.iterdir()
                    if f.is_file()
                    and f.name.lower().startswith(("license", "notice", "copying"))
                ],
            ),
        )
    tcl = Path(sys.base_prefix) / "tcl"
    from importlib.metadata import PackageNotFoundError, distribution

    try:
        packer = distribution("pyinstaller")
        ver = packer.version
        notices = [
            Path(packer.locate_file(f)).read_text("utf8")
            for f in packer.files or []
            if f.name == "COPYING.txt" and ".dist-info/licenses/" in str(f)
        ]
    except PackageNotFoundError:
        ver, notices = "unverified", []
    add(
        "Windows.builder",
        dict(
            name="PyInstaller",
            version=ver,
            license="GPL-2.0 with special exception",
            texts=notices,
            url="https://pyinstaller.org/en/stable/license.html",
        ),
    )
    import tkinter

    patchlevel = tkinter.Tcl().eval("info patchlevel")
    for lib in ("tk8.6", "tcl8.6"):
        add(
            "Windows",
            dict(
                name=lib,
                version=patchlevel if lib == "tcl8.6" else "8.6",
                license="Tcl/Tk",
                url="https://www.tcl-lang.org/software/tcltk/license.html",
                texts=[p.read_text("utf8") for p in (tcl / lib).glob("license*")],
            ),
        )
    add(
        "Windows",
        dict(
            name="CPython",
            version=sys.version.split()[0],
            license="PSF",
            texts=[(Path(sys.base_prefix) / "LICENSE.txt").read_text("utf8")],
        ),
    )
    add(
        "Embedding",
        dict(
            name=info["model_origin"],
            version=info["model"]["model.safetensors"],
            license="Apache-2.0",
            texts=[(BASE / "Apache-2.0.txt").read_text("utf8")],
        ),
    )
    return sorted(entries, key=lambda e: (e["group"], e["name"])), texts


def generate(bundle, out):
    need(not out.exists(), "请选择新的审查文件名")
    info = read(bundle / "release.json")
    entries, texts = inventory(info)
    note = BASE / "DISTRIBUTION.md"
    doc = dict(
        format=1,
        version=info["version"],
        images=info["images"],
        model=info["model"],
        catalog=info["catalog"],
        public_release_cleared=False,
        components=entries,
    )
    with ZipFile(out, "x", compression=8, compresslevel=6) as z:
        z.writestr("components.json", json.dumps(doc, indent=2, ensure_ascii=False))
        z.write(note, "DISTRIBUTION.md")
        for key, body in sorted(texts.items()):
            z.writestr("notices/" + key + ".txt", body)
    return len(entries), len(texts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("bundle", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    print(generate(args.bundle, args.out))
