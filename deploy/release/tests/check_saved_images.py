"""Read Docker save archives without restoring containers or unpacking files.

Checks the exact IDs and every layer, including files hidden by later layers.
This is a packaging regression check, not an assessment of rights.
"""

from __future__ import annotations
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import tarfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kbctl as k

EXCLUDED = re.compile(
    r"(?:^|/)(?:(?:py)?mupdf(?:b|4llm)?(?:[-.][^/]*)?|fitz(?:[-._][^/]*)?|"
    r"libmupdf[^/]*|reviewed_tables[.]json|gb39800[.]1[.]json|evidence[.]pdf|"
    r"installed_catalog[.]json|private[.]tar|[a-f0-9]{64}[.]pdf)(?:$|/)",
    re.I,
)


class Volumes(io.RawIOBase):
    def __init__(self, paths):
        self.remaining = iter(paths)
        self.active = None

    def readable(self):
        return True

    def close(self):
        if self.active is not None:
            self.active.close()
        super().close()

    def readinto(self, buffer):
        while True:
            if self.active is None:
                path = next(self.remaining, None)
                if path is None:
                    return 0
                self.active = path.open("rb")
            count = self.active.readinto(buffer)
            if count:
                return count
            self.active.close()
            self.active = None


def verify(bundle):
    info = k.read(bundle / "release.json")
    k.validate_release(info)
    k.need(
        info["images"]["REDIS"] == k.BSD_REDIS, "版本错误，介质不得带入私人旧版 Redis"
    )
    paths = []
    for i, part in enumerate(info["parts"], 1):
        filename = f"images.tar.gz.{i:03d}"
        p = bundle / filename
        k.need(
            part["name"] == filename
            and not p.is_symlink()
            and p.stat().st_size == part["size"]
            and k.digest(p) == part["sha256"],
            "分卷校验失败",
        )
        paths.append(p)
    manifest = None
    layers = {}
    configs = set()
    with (
        Volumes(paths) as data,
        tarfile.open(fileobj=data, mode="r|gz", bufsize=1024**2) as tar,
    ):
        for item in tar:
            if item.isdir():
                continue
            k.need(item.isfile(), "非预期介质成员")
            fp = tar.extractfile(item)
            if item.name == "manifest.json":
                k.need(manifest is None and item.size < 4 * 1024**2, "镜像清单异常")
                manifest = json.load(fp)
                continue
            if item.name in ("index.json", "oci-layout", "repositories"):
                continue
            k.need(
                re.fullmatch(r"blobs/sha256/[0-9a-f]{64}", item.name), "未知归档内容"
            )
            if fp.peek(512)[:512].lstrip().startswith((b"{", b"[")):
                k.need(item.size < 16 * 1024**2, "配置异常")
                blob = fp.read()
                k.need(
                    hashlib.sha256(blob).hexdigest() == item.name.split("/")[-1],
                    "镜像配置损坏",
                )
                if "rootfs" in json.loads(blob):
                    configs.add(item.name)
                continue
            files = pdfium = 0
            with tarfile.open(
                fileobj=fp, mode="r|*", bufsize=1024**2, errors="replace"
            ) as nested:
                for f in nested:
                    k.need(
                        not EXCLUDED.search(f.name) and not EXCLUDED.search(f.linkname),
                        "扫描发现旧 PDF 库、私人原件或内部记录，请检查镜像构建目录",
                    )
                    files += 1
                    if f.name.endswith("/libpdfium.so"):
                        pdfium += 1
            k.need(item.name not in layers, "存在重复的镜像层")
            layers[item.name] = (files, pdfium)
    wanted = {"blobs/sha256/" + h[7:] for h in info["images"].values()}
    k.need(
        manifest and {r["Config"] for r in manifest} == configs == wanted,
        "镜像标识与清单不同",
    )
    k.need(
        set(layers) == {p for r in manifest for p in r["Layers"]}, "存在未核层或缺失层"
    )
    for r in manifest:
        role = next(
            key for key, h in info["images"].items() if r["Config"].endswith(h[7:])
        )
        if role in ("APP", "VECTOR"):
            k.need(any(layers[p][1] for p in r["Layers"]), "PDFium 缺失")
    return dict(
        images=len(wanted),
        layers=len(layers),
        members=sum(n for n, _ in layers.values()),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("bundle", type=Path)
    print(json.dumps(verify(parser.parse_args().bundle)))
