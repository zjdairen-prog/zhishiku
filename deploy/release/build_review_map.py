"""Generate publishing-side page locators for independently reviewed local copies.

Never serialize an unlocated cell, OCR body, original HTML, user ID, or local path.
A recipe is usable only on the exact PDF and only if its rebuilt record matches
the independently registered SHA-256. Review the editorial fields before issuing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from occupational_health.services.extraction.pdf_reader import layout

from occupational_health.services.retrieval.table_updates import (
    checked_record,
    expected,
    manifest,
)

ORDER = "f1f0151530922fe8e57d22a270a9fd41642d84cd40a83144f918f218540125c2"


def source_words(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text) if c.isalnum())


def locator(text, stream):
    """Whole cells/words only. Keep spacing, punctuation and typography separate."""
    if not isinstance(text, str):
        raise ValueError("不支持的单元格")

    # Locate the longest contiguous text first. Splitting is restricted to
    # explicit separators in the original transcription, not isolated glyphs.
    def piece(part, depth=0):
        body = source_words(part)
        if not body:
            if len(part) > 32 or any(
                unicodedata.category(c)[0] not in "PSZ" and c not in "\t\r\n"
                for c in part
            ):
                raise ValueError("该内容无法按版式处理")
            return [part] if part else []
        pos = stream.find(body)
        variant = 0
        if pos < 0 and len(body) > 1:
            pos = stream.lower().find(body.lower())
            variant = 1
        if pos < 0:
            if depth >= 3:
                raise ValueError("缺少连续原文")
            for sep in (
                "\n",
                " ",
                "（",
                "(",
                "，",
                ",",
                "、",
                "：",
                ":",
                "/",
                "。",
                "；",
                ";",
                "—",
                "-",
            ):
                if sep not in part:
                    continue
                parts = part.split(sep)
                if len(parts) > 12:
                    continue
                try:
                    out = []
                    for i, val in enumerate(parts):
                        if i:
                            out.append(sep)
                        out.extend(piece(val, depth + 1))
                    return out
                except ValueError:
                    continue
            raise ValueError("原件中没有该字段")
        shape = []
        n = 0
        for i, c in enumerate(part):
            plain = source_words(c)
            if not plain:
                if c.isalnum() or (
                    unicodedata.category(c)[0] not in "PSZ" and c not in "\t\r\n"
                ):
                    raise ValueError("拒绝文字常量")
                shape.append([i, c])
                continue
            word = stream[pos + n : pos + n + len(plain)]
            if c != word:
                if c != plain and word == plain and len(c) == 1:
                    shape.append(
                        [i, "compat", len(plain), unicodedata.name(c).split(" ")[0]]
                    )
                elif variant and len(plain) == 1 and c.lower() == word.lower():
                    shape.append([i, "swap"])
                else:
                    raise ValueError("不支持的字符变换")
            n += len(plain)
        return [[pos, len(body), shape]]

    if text.endswith("【待核，原件缺末位】\n—"):
        return piece(text.split("【")[0]) + [{"flag": "missing_digit"}, "\n—"]
    return piece(text)


def encode(data, text):
    stream = source_words(text)
    if not stream:
        raise ValueError("无可用文字层")
    result = {k: v for k, v in data.items() if k not in ("rows", "text")}
    if data.get("non_table"):
        result["prose"] = locator(data["text"], stream)
    else:
        result["cells"] = [
            [
                [locator(c, stream)]
                if isinstance(c, str)
                else [locator(c[0], stream), *c[1:]]
                for c in row
            ]
            for row in data["rows"]
        ]
    return result


def build(storage, with_ocr=True):
    source = manifest((storage / "reviewed_tables.json").read_bytes())["tables"]
    registered = {digest: tid for tid, digest in expected().items()}
    records = {}

    from contextlib import ExitStack

    with ExitStack() as handles:
        return _build(storage, with_ocr, source, registered, records, handles)


def _build(storage, with_ocr, source, registered, records, handles):
    from occupational_health.services.retrieval.local_reviews import (
        reconstruct,
        page_text,
        recover_noise,
        scan_page,
    )

    @lru_cache(maxsize=64)
    def pdf(h):
        path = storage / "objects" / h[:2] / (h + ".pdf")
        if (
            not re.fullmatch(r"[a-f0-9]{64}", h)
            or storage.resolve() not in path.resolve().parents
        ):
            raise ValueError("原件路径异常")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != h:
                raise ValueError("原件指纹不符")
        return handles.enter_context(layout(path)).pages

    @lru_cache(maxsize=64)
    def scan(h, number):
        return scan_page(storage / "objects" / h[:2] / (h + ".pdf"), number)

    for key, entry in sorted(source.items()):
        reviewed = checked_record(key, entry)
        checksum = reviewed["checksum"]
        if checksum not in registered:
            continue
        h = key.split(":")[0]
        data = reviewed["data"]
        tid = registered[checksum]
        if tid in records:
            raise ValueError("重复的校订条目")
        rec = {"key": key, "pages": data["pages"], "mode": "licensed"}
        body = page_text(pdf(h), data["pages"])
        if h == ORDER:
            rec.update(mode="order", regulation=data)
        else:
            try:
                recipe = encode(data, body)
                test = reconstruct(recipe, body)
                if test == data:
                    rec.update(mode="local", recipe=recipe)
            except ValueError:
                pass
        if rec["mode"] == "licensed" and with_ocr and not source_words(body):
            a, b = data["pages"]
            try:
                recognized = "".join(scan(h, j) for j in range(a, b + 1))
                if (
                    data["caption"].startswith("表9 ")
                    and a == b == 8
                    and h
                    == "83d7899361586aeb1c7a0af1c9b3ad4da690caaca8178534eb5603d128701da9"
                ):
                    metadata = {k: v for k, v in data.items() if k != "rows"}
                    if recover_noise(metadata, recognized) == data:
                        rec.update(mode="noise", recipe=metadata)
                else:
                    recipe = encode(data, recognized)
                    if reconstruct(recipe, recognized) == data:
                        rec.update(mode="scan", recipe=recipe)
            except (ValueError, IndexError):
                pass
        records[tid] = rec
    if set(records) != set(registered.values()):
        raise ValueError("登记校订不全")
    return {"format": 1, "records": records}


def add_secondary(document, storage, cache):
    """Record only independently reproducible layout coordinates, never the OCR text."""
    from occupational_health.services.retrieval.local_reviews import reconstruct

    records = manifest((storage / "reviewed_tables.json").read_bytes())["tables"]
    for tid, entry in document["records"].items():
        if entry["mode"] != "scan":
            continue
        key = entry["key"]
        h = key[:64]
        a, b = entry["pages"]
        try:
            pages = []
            for n in range(a, b + 1):
                p = cache / f"{h}.{n}.json"
                if cache.resolve() not in p.resolve().parents:
                    raise ValueError("扫描输入路径异常")
                row = json.loads(p.read_bytes())
                if row.get("source_hash") != h or row.get("page") != n:
                    raise ValueError("扫描页不属于目标原件")
                pages.append(row["text"])
            text = "".join(pages)
            data = checked_record(key, records[key], expected()[tid])["data"]
            try:
                if reconstruct(entry["recipe"], text) == data:
                    continue
            except (ValueError, IndexError):
                pass
            alternative = encode(data, text)
            if reconstruct(alternative, text) != data:
                continue
            coord = {k: v for k, v in alternative.items() if k in ("cells", "prose")}
            entry.setdefault("ocr_layouts", {})[
                hashlib.sha256(text.encode()).hexdigest()
            ] = coord
        except (FileNotFoundError, ValueError, IndexError):
            # Missing words or non-reproducible coordinates stay pending.
            continue
    return document


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("storage", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--secondary-ocr", type=Path, help="可选，另一次独立识别生成的本机缓存目录"
    )
    args = parser.parse_args()
    document = build(args.storage)
    if args.secondary_ocr:
        add_secondary(document, args.storage, args.secondary_ocr)
    with args.output.open("x", encoding="utf8") as fp:
        json.dump(
            document,
            fp,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
