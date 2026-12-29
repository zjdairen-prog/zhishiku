"""Materialize local review records only when exact PDF and registered output agree."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from occupational_health.services.extraction.pdf_reader import layout as open_layout, glyphs
from occupational_health.services.retrieval.table_updates import (
    checked_record,
    expected,
    logical_digest,
    public_base,
)

ORDER = "f1f0151530922fe8e57d22a270a9fd41642d84cd40a83144f918f218540125c2"


def page_text(doc, pages):
    start, end = pages
    if not (1 <= start <= end <= len(doc)):
        raise ValueError("校订页码越界")
    return "".join(glyphs(doc[n - 1]) for n in range(start, end + 1)).replace("\uf06d", "μ")


@lru_cache(maxsize=1)
def compat():
    result = {}
    for start, end in (
        (0x1D00, 0x1E00),
        (0x2070, 0x21FF),
        (0x2160, 0x2188),
        (0xFF00, 0xFFEF),
        (0xB0, 0xC0),
    ):
        for n in range(start, end):
            char = chr(n)
            if char.isalnum() or char in ("℃", "℉"):
                result[
                    unicodedata.name(char, "").split(" ")[0],
                    "".join(c for c in unicodedata.normalize("NFKC", char) if c.isalnum()),
                ] = char
    return result


def decode(code, stream):
    out = []
    for part in code:
        if part == {"flag": "missing_digit"}:
            out.append("【待核，原件缺末位】")
            continue
        if isinstance(part, str):
            if any(c.isalnum() for c in part):
                raise ValueError("仅允许排版符号")
            out.append(part)
            continue
        pos, length, shape = part
        if pos < 0 or length <= 0 or pos + length > len(stream):
            raise ValueError("无法定位")
        word = list(stream[pos : pos + length])
        for offset, action, *rest in shape:
            if action == "swap":
                word[offset] = word[offset].swapcase()
            elif action == "compat":
                count, kind = rest
                value = compat().get((kind, "".join(word[offset : offset + count])))
                if not value:
                    raise ValueError("不支持的排版形式")
                word[offset : offset + count] = [value]
            elif len(action) == 1 and not action.isalnum():
                word.insert(offset, action)
            else:
                raise ValueError("排版命令无效")
        out.extend(word)
    return "".join(out)


def reconstruct(recipe, text):
    stream = "".join(c for c in unicodedata.normalize("NFKC", text) if c.isalnum())
    if not stream:
        raise ValueError("缺少文字层")
    data = {k: v for k, v in recipe.items() if k not in ("cells", "prose")}
    if "prose" in recipe:
        data["text"] = decode(recipe["prose"], stream)
    else:
        data["rows"] = [
            [
                decode(cell[0], stream) if len(cell) == 1 else [decode(cell[0], stream), *cell[1:]]
                for cell in row
            ]
            for row in recipe["cells"]
        ]
    return data


@lru_cache(maxsize=1)
def registry():
    if public_base():
        return {}
    meta = json.loads(Path(__file__).with_name("local_review_map.json").read_bytes())
    if meta["format"] != 1 or set(meta["records"]) != set(expected()):
        raise ValueError("校订定位信息与本版登记不符")
    seen = set()
    for rec in meta["records"].values():
        key = rec["key"]
        if key in seen or not re.fullmatch(
            "[0-9a-f]{64}:[1-9][0-9]*:[1-9][0-9]*:[0-9a-f]{64}", key
        ):
            raise ValueError("重复或错误的校订键")
        seen.add(key)
        if rec["mode"] == "order" and key.split(":")[0] != ORDER:
            raise ValueError("非核准的公开正文")
    return meta["records"]


def recover_noise(metadata, ocr_text):
    """Reconcile the three conditions in clause 11.2.1 with the OCR values in its table."""
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", ocr_text))
    section = text.partition("11.2.1")[2].partition("11.2.2")[0]
    clause, marker, table = section.partition("见表9")
    if not marker or not re.search(r"表9[·.]*工作场所噪声职业接触限值", table):
        raise ValueError("未定位噪声条款和表号")
    values = re.findall(r"(\d+)dB\(A\)", clause)
    standard = re.search(r"每周工作(\d+d)[,.]每天工作(\d+h)[,.]稳态", clause)
    different = re.search(
        r"每周工作(\d+d)[,.]每天工作时间不等于(\d+h)[,.]需(计算\d+h等效声级)", clause
    )
    weekly = re.search(r"每周工作不是(\d+d)[,.]需(计算\d+h等效声级)", clause)
    lines = re.findall(r"(\d+)((?:非稳态噪声)?计算\d+h等效声级)", table)
    if not (
        standard
        and different
        and weekly
        and len(values) == 4
        and len(lines) == 3
        and values[0] == values[1]
        and [v for v, _ in lines] == values[1:]
        and [d for _, d in lines[1:]] == [different[3], weekly[2]]
    ):
        raise ValueError("正文与表格未能交叉核实")
    contact = re.search(r"(接触时间)(接触限值)", table)
    unit = re.search(r"dB\(A\)", clause)
    if not (contact and unit and "备注" in table):
        raise ValueError("表头或单位不可复核")
    patterns = [
        f"{standard[1]}/w，={standard[2]}/d",
        f"{different[1]}/w，≠{different[2]}/d",
        f"≠{weekly[1]}/w",
    ]
    cells = [[contact[1], contact[2] + "[" + unit[0] + "]", "备注"]]
    for pattern, (value, note) in zip(patterns, lines, strict=True):
        cells.append([pattern, value, note])
    return dict(metadata, rows=cells)


@lru_cache(maxsize=1)
def _reader():
    from occupational_health.services.extraction.rapid_ocr import RapidOcrAdapter

    return RapidOcrAdapter()


def scan_page(path, number):
    # Optional: OCR backends vary; skip rather than filling a row by guesswork.
    try:
        result = _reader().recognize(path, number)
    except (OSError, ImportError, RuntimeError) as exc:
        raise ValueError("扫描校订未能读取，暂不应用") from exc
    if result.get("failed") or not result.get("text"):
        raise ValueError("文字识别未成功")
    return result["text"]


def bindings(records=None):
    from occupational_health.services.retrieval.table_updates import page_variants

    if public_base():
        # No rows, page layout or reconstruction recipes in the public package.
        # Locate each supplied record by its trusted key+data signature, never
        # by a title or by a table ID supplied by the importing user.
        registered = {signature: tid for tid, signature in expected().items()}
        for key, row in (records or {}).items():
            signature = row["checksum"]
            tid = registered.get(logical_digest(key, signature))
            if tid is None:
                continue
            if not re.fullmatch("[0-9a-f]{64}:[1-9][0-9]*:[1-9][0-9]*:[0-9a-f]{64}", key):
                raise ValueError("用户校订定位键无效")
            # The locator names the original fragment. A reviewed table can
            # span adjacent pages and its signed page range takes precedence.
            pages = checked_record(key, row, signature)["data"]["pages"]
            if (
                not isinstance(pages, list)
                or len(pages) != 2
                or any(type(p) is not int for p in pages)
                or not 1 <= pages[0] <= pages[1]
            ):
                raise ValueError("用户校订页码异常")
            yield tid, {"key": key, "pages": pages, "mode": "licensed"}, signature
        return
    variants = page_variants()
    for tid, rec in registry().items():
        yield tid, rec, expected().get(tid)
        if tid in variants:
            alt = variants[tid]
            if (
                rec["mode"] != "local"
                or alt["pages"] != rec["pages"]
                or not rec["key"].startswith(
                    "f4b6a87365090ce6377ad3fbe153b1e7046e331304bb681c5e65c13f9d6d153b:"
                )
            ):
                raise ValueError("同版定位与已校订页不一致")
            yield tid, dict(rec, key=alt["key"], text_hashes=alt["text"]), alt["checksum"]


def binding_for(tid, h, records=None):
    return next(
        (rec for t, rec, _ in bindings(records) if tid == t and rec["key"].startswith(h + ":")),
        None,
    )


def generate(path, h):
    selected = [
        (tid, r, signature)
        for tid, r, signature in bindings()
        if r["key"].startswith(h + ":") and r["mode"] != "licensed"
    ]
    if not selected:
        return {}
    with path.open("rb") as fp:
        if hashlib.file_digest(fp, "sha256").hexdigest() != h:
            raise ValueError("校订原件不匹配")
    result = {}

    @lru_cache(maxsize=32)
    def scan(number):
        return scan_page(path, number)

    with open_layout(path) as source:
        pdf = source.pages
        for tid, rec, signature in selected:
            key = rec["key"]
            try:
                if rec["mode"] == "order" and h == ORDER:
                    data = rec["regulation"]
                elif rec["mode"] in ("scan", "noise"):
                    begin, end = rec["pages"]
                    if not 1 <= begin <= end <= len(pdf):
                        raise ValueError("错误的扫描页")
                    text = "".join(scan(n) for n in range(begin, end + 1))
                    if rec["mode"] == "noise":
                        data = recover_noise(rec["recipe"], text)
                    else:
                        recipe = rec["recipe"]
                        layout = rec.get("ocr_layouts", {}).get(
                            hashlib.sha256(text.encode()).hexdigest()
                        )
                        if layout and set(layout) in ({"cells"}, {"prose"}):
                            recipe = dict(recipe, **layout)
                        data = reconstruct(recipe, text)
                else:
                    if rec.get("text_hashes"):
                        start, end = rec["pages"]
                        verified = [
                            hashlib.sha256(glyphs(pdf[i - 1]).encode()).hexdigest()
                            for i in range(start, end + 1)
                        ]
                        if verified != rec["text_hashes"]:
                            continue
                    data = reconstruct(rec["recipe"], page_text(pdf, rec["pages"]))
                result[key] = checked_record(key, {"checksum": signature, "data": data}, signature)
            except (ValueError, IndexError, KeyError, TypeError):
                # Different text layers/renderer versions fail closed per record.
                continue
    return result
