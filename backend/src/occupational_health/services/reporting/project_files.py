"""Read local project records for the CLI. No upload, indexing or execution of document content."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.etree import ElementTree as ET

from occupational_health.services.extraction.pdf_reader import layout, render_png

_KINDS = {"auto", "feasibility", "design", "measurement", "sds", "equipment", "survey"}
_MIB = 1024 * 1024
_UNIT = re.compile(
    r"(.+?)\s*([（(/／])\s*(mg/m[³3]|[uμµ]g/m[³3]|dB(?:\(A\)|（A）)?|"
    r"ppm|%|h|min|d|天|m/s|m[³3]/h|台|人)\s*([)）]?)$",
    re.I,
)


class _Records:
    def __init__(self):
        self.segments: list[dict[str, str]] = []
        self.warnings: list[str] = []
        self.chars = 0

    def warn(self, message: str):
        if message not in self.warnings:
            if len(self.warnings) >= 100:
                raise ValueError("资料存在过多异常，请先核实原件并分批导入")
            self.warnings.append(message)

    def add(self, locator: str, content: str):
        text = content.strip()
        if not text:
            return
        if len(locator) > 150 or len(text) > 20_000:
            raise ValueError(f"{locator[:100]}过长，请按原件位置分段")
        self.chars += len(text)
        if len(self.segments) >= 2_000 or self.chars > 400_000:
            raise ValueError("单份资料超过 2000 段或 40 万字，请按原件位置分批导入")
        if "\ufffd" in text or "\x00" in text:
            self.warn(f"{locator}含异常字符，请复核识别结果")
        self.segments.append({"locator": locator, "text": text})


def _field(label: str, value: str) -> str:
    # A unit may be printed only in the column heading. Never infer it from another row.
    m = _UNIT.fullmatch(label)
    if m and bool(m[4]) == (m[2] in "（(") and re.fullmatch(r"[<>≤≥]?\s*\d+(?:\.\d+)?", value):
        return f"{m[1]}：{value} {m[3]}"
    return f"{label}：{value}"


def _table(out: _Records, name: str, rows):
    header = []
    n = 0
    for pos, row in rows:
        loc = f"{name}第{pos}行"
        if len(row) > 128:
            raise ValueError(f"{loc}超过 128 列，请拆表后导入")
        values = [" ".join((v or "").split()) for v in row]
        if not any(values):
            continue
        if not header:
            if sum(bool(v) for v in values) == 1:
                out.add(loc, "".join(values))
                continue
            if (
                not all(values)
                or len(set(values)) != len(values)
                or any(len(v) > 80 or v.startswith("=") for v in values)
                or not any(
                    re.search(
                        r"岗位|工种|设备|工艺|物料|名称|产品|因素|成分|测点|地点|"
                        r"检测|项目|参数|浓度|噪声|实测|部位|设施|序号|工序|编号|"
                        r"原料|工位|车间|班次|时间|样品|调查|CAS|结果|数量",
                        v,
                        re.I,
                    )
                    for v in values
                )
            ):
                out.warn(f"{loc}表头不明确，以下行未自动配列，请核对原表")
                return
            header = values
            continue
        if values == header:
            continue
        if len(set(header).intersection(values)) >= 2:
            out.warn(f"{loc}疑似表头变化，以下行未沿用上一表头，请拆表后导入")
            return
        if len(values) < len(header) and name.startswith("工作表"):
            values.extend([""] * (len(header) - len(values)))
        if len(values) != len(header) or any(
            (not v and k not in {"备注", "注释", "附注"}) or v.startswith("=")
            for k, v in zip(header, values, strict=True)
        ):
            out.warn(f"{loc}有缺项、公式或列数变化，未按表头关联，请核对原表")
            continue
        out.add(loc, "；".join(_field(k, v) for k, v in zip(header, values, strict=True) if v))
        n += 1
    if n == 0:
        out.warn(f"{name or '表格'}未找到可按表头关联的数据行")


def _text(out: _Records, raw: bytes, ext: str):
    try:
        text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("gb18030")
        out.warn("按 GB18030 保留文本，请核实编码")
    if "\0" in text or len(text) > 800_000:
        raise ValueError("文本编码异常或篇幅过长，请检查文件并分批导入")
    if ext in {".csv", ".tsv"}:
        reader = csv.reader(
            io.StringIO(text), delimiter="," if ext == ".csv" else "\t", strict=True
        )

        def rows():
            start = 1
            for row in reader:
                yield start if reader.line_num == start else f"{start}–{reader.line_num}", row
                start = reader.line_num + 1

        _table(out, "", rows())
        return
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        if (
            i + 1 < len(lines)
            and "|" in lines[i]
            and "|" in lines[i + 1]
            and re.fullmatch(r"[\s|:-]+", lines[i + 1])
        ):
            start = i
            i += 2
            while i < len(lines) and "|" in lines[i]:
                i += 1
            _table(
                out,
                "",
                (
                    (j + 1, lines[j].strip().removeprefix("|").removesuffix("|").split("|"))
                    for j in range(start, i)
                    if j != start + 1
                ),
            )
        else:
            out.add(f"第{i + 1}行", lines[i])
            i += 1


def _xml(archive: zipfile.ZipFile, name: str) -> ET.Element:
    # Only open known parts in memory. Reject DTDs, external entities and non-UTF8 XML.
    if archive.getinfo(name).file_size > 8 * _MIB:
        raise ValueError("Office XML 部件过大，请按章节或工作表拆分")
    xml = archive.read(name).decode("utf-8-sig")
    if "\0" in xml or re.search(r"<!DOCTYPE|<!ENTITY", xml, flags=re.I):
        raise ValueError("Office XML 含不支持的声明")
    return ET.fromstring(xml)  # noqa: S314 - UTF-8, bounded, no DTD or entity declarations


def _office(out: _Records, raw: bytes, ext: str):
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        files = package.infolist()
        if (
            len(files) > 1_000
            or len(set(package.namelist())) != len(files)
            or sum(f.file_size for f in files) > 96 * _MIB
            or any(
                f.flag_bits & 1
                or f.compress_type not in {zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED}
                or f.file_size > 300 * max(f.compress_size, 1)
                for f in files
            )
        ):
            raise ValueError("Office 文件加密、重复部件或解压规模异常，请另存后导入")
        if any(
            re.search(r"media/|drawings/|embeddings/|externalLinks/|vbaProject", f.filename)
            for f in files
        ):
            out.warn("未读取图形、嵌入对象、宏及外部文件，请对照原件补核")
        if ext == ".docx":
            _docx(out, package)
        else:
            _xlsx(out, package)


def _docx(out: _Records, package: zipfile.ZipFile):
    body = _xml(package, "word/document.xml").find("{*}body")
    if body is None:
        raise ValueError("Word 正文缺失")
    if any(re.search(r"^word/(header|footer|footnotes|endnotes)", n) for n in package.namelist()):
        out.warn("Word 仅提取正文，页眉、页脚及脚注尾注请另查")
    t = p = 0

    def plain(node):
        # Word often splits one Chinese word into multiple formatting runs.
        return "".join(
            (x.text or "") if x.tag.endswith("}t") else " "
            for x in node.iter()
            if x.tag.endswith(("}t", "}tab", "}br"))
        )

    for block in body:
        tag = block.tag.rsplit("}", 1)[-1]
        if tag == "sectPr":
            continue
        if tag not in ("p", "tbl"):
            out.warn("存在特殊 Word 内容控件，未自动读取，请转为普通段落或表格")
            continue
        p += tag == "p"
        t += tag == "tbl"
        loc = f"正文第{p}段" if tag == "p" else f"表{t}"
        if any(
            x.tag.endswith(
                (
                    "}ins",
                    "}del",
                    "}moveFrom",
                    "}moveTo",
                    "}fldSimple",
                    "}instrText",
                    "}vanish",
                    "}txbxContent",
                    "}sdt",
                )
            )
            for x in block.iter()
        ):
            out.warn(f"{loc}有修订、隐藏文字、文本框或域，未自动读取")
            continue
        if tag == "p":
            out.add(loc, plain(block))
            continue
        if block.find(".//{*}tbl") is not None or any(
            x.tag.endswith(("}gridSpan", "}vMerge", "}hMerge", "}gridBefore", "}gridAfter"))
            for x in block.iter()
        ):
            out.warn(f"{loc}有合并、错位或嵌套单元格，未自动配列")
            continue
        _table(
            out,
            loc,
            (
                (
                    i,
                    [
                        " ".join(plain(q) for q in cell.findall("{*}p"))
                        for cell in row.findall("{*}tc")
                    ],
                )
                for i, row in enumerate(block.findall("{*}tr"), 1)
            ),
        )


def _xlsx(out: _Records, package: zipfile.ZipFile):
    def rich(node: ET.Element):
        return "".join(t.text or "" for t in node.iterfind(".//{*}t"))

    names = package.namelist()
    strings = (
        [rich(n) for n in _xml(package, "xl/sharedStrings.xml").findall("{*}si")]
        if "xl/sharedStrings.xml" in names
        else []
    )
    workbook = _xml(package, "xl/workbook.xml")
    props = workbook.find("{*}workbookPr")
    is_1904 = props is not None and props.get("date1904") in {"1", "true"}
    styles = []
    dates = {"14", "15"}
    if "xl/styles.xml" in names:
        root = _xml(package, "xl/styles.xml")
        styles = [n.get("numFmtId", "0") for n in root.findall("{*}cellXfs/{*}xf")]
        for fmt in root.findall("{*}numFmts/{*}numFmt"):
            if re.fullmatch(r"[yY]{2,4}[-/.][mM]{1,2}[-/.][dD]{1,2}", fmt.get("formatCode", "")):
                dates.add(fmt.get("numFmtId", ""))

    def value(cell: ET.Element):
        kind = cell.get("t", "n")
        text = cell.findtext("{*}v") or ""
        if cell.find("{*}f") is not None or kind in {"e", "b", "str"}:
            return ""
        if kind == "inlineStr":
            return rich(cell)
        if kind == "s" and text.isdecimal() and 0 <= int(text) < len(strings):
            return strings[int(text)]
        if kind == "d":
            return text
        if kind != "n" or not re.fullmatch(r"-?\d{1,18}(?:\.\d{1,18})?", text):
            return ""
        style = int(cell.get("s", "0"))
        fmt = styles[style] if 0 <= style < len(styles) else "0" if style == 0 else ""
        if fmt in ("9", "10"):
            return f"{(Decimal(text) * 100).normalize():f}%"
        if fmt in dates and text.isdigit() and 61 <= int(text) <= 2_950_000:
            origin = date(1904, 1, 1) if is_1904 else date(1899, 12, 30)
            return (origin + timedelta(days=int(text))).isoformat()
        # Excel can hide units or use date serials under a numeric cell.
        return text if fmt in ("0", "1", "2", "3", "4", "49") else ""

    def sheet_rows(sheet, name):
        last = 0
        for row in sheet.findall("{*}sheetData/{*}row"):
            n = int(row.get("r", str(last + 1)))
            if n <= last or n > 1_048_576:
                raise ValueError("Excel 行号异常，请核实工作表")
            last = n
            if row.get("hidden") in {"true", "1"}:
                out.warn(f"{name}含隐藏行，未自动读取，请另查")
                continue
            values = []
            risky = False
            for cell in row.findall("{*}c"):
                match = re.fullmatch(r"([A-Z]{1,3})([1-9]\d{0,6})", cell.get("r", ""))
                if not match or int(match[2]) != n:
                    raise ValueError("Excel 单元格坐标异常")
                col = 0
                for ch in match[1]:
                    col = col * 26 + ord(ch) - 64
                if col <= len(values) or col > 128:
                    raise ValueError(f"{name}列位置异常或超过 128 列，请拆表")
                values += [""] * (col - len(values) - 1)
                val = value(cell)
                if len(val) > 20_000:
                    raise ValueError(f"{name}第{n}行单元格过长，请拆分")
                values.append(val)
                if cell.find("{*}f") is not None or (cell.findtext("{*}v") and not val):
                    risky = True
            if risky:
                out.warn(f"{name}第{n}行有公式或特殊格式，未自动关联")
                continue
            yield n, values

    rels = {
        x.get("Id"): x.get("Target", "")
        for x in _xml(package, "xl/_rels/workbook.xml.rels")
        if x.get("TargetMode") != "External"
    }
    seen = set()
    opened = set()
    for info in workbook.findall("{*}sheets/{*}sheet"):
        title = info.get("name", "")
        if not title or len(title) > 31 or title in seen:
            raise ValueError("Excel 工作表名称异常")
        seen.add(title)
        name = f"工作表「{title}」"
        rid = next((v for k, v in info.attrib.items() if k.endswith("}id")), None)
        target = rels.get(rid, "")
        if info.get("state", "visible") != "visible" or not re.fullmatch(
            r"(?:/xl/)?worksheets/[^/\\:]+\.xml", target
        ):
            out.warn(f"{name}隐藏或类型不受支持，未自动读取")
            continue
        part = target[1:] if target.startswith("/") else "xl/" + target
        if part in opened:
            raise ValueError("Excel 多个工作表指向同一部件，请核对文件")
        opened.add(part)
        sheet = _xml(package, part)
        if any(
            not re.fullmatch(r"A1:[A-Z]{1,3}1", merged.get("ref", ""))
            for merged in sheet.findall("{*}mergeCells/{*}mergeCell")
        ) or any(col.get("hidden") in {"true", "1"} for col in sheet.findall("{*}cols/{*}col")):
            out.warn(f"{name}有合并单元格或隐藏列，未自动配列，请拆分后导入")
            continue
        _table(out, name, sheet_rows(sheet, name))


def _scan(page, engine):
    """Bounded, local recognition. No layout inference for rows without a text layer."""
    if engine is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:
            raise ValueError("扫描页需要本机 RapidOCR，请安装项目的 pipeline 依赖") from exc
        engine = RapidOCR()
    image = render_png(page.pdf.stream.getvalue(), page.page_number, scale=2.5, max_side=2250)
    hits, _ = engine(image)
    return engine, "\n".join(str(hit[1]) for hit in hits or [] if hit[1])


def _pdf(out: _Records, raw: bytes, *, ocr: bool = False):
    if not raw.startswith(b"%PDF-"):
        raise ValueError("PDF 文件标识无效")
    with layout(raw) as doc:
        pdf = doc.pages
        if not pdf or len(pdf) > 500:
            raise ValueError("PDF 已加密、格式异常或超过 500 页，请核实原件")
        engine = None
        for n, page in enumerate(pdf, 1):
            where = f"第{n}页"
            blocks = [
                (b["x0"], b["top"], b["x1"], b["bottom"], b["text"], 0, 0)
                for b in page.extract_text_lines(return_chars=False)
            ]
            if not any(b[6] == 0 and b[4].strip() for b in blocks):
                if ocr and page.images:
                    engine, content = _scan(page, engine)
                    if content:
                        out.warn("含 OCR 文字，仅供定位。需回查扫描原图、列位、单位和原文。")
                        out.add(where + " OCR", content)
                        continue
                out.warn(f"{where}为空白或扫描件，未读取文字，请核对原件或先做 OCR")
                continue
            if page.images:
                out.warn("PDF 含图像或扫描层，需回查原图及文字识别质量")
            try:
                tables = page.find_tables()
            except (ValueError, RuntimeError, IndexError, TypeError):
                out.warn(f"{where}表格识别异常，未自动读取，请核实原件")
                continue
            rects = []
            start = len(out.segments)
            positions = {}
            for j, table in enumerate(tables, 1):
                rects.append(table.bbox)
                name = f"{where}表{j}"
                rows = table.extract()
                if any(v is None for row in rows for v in row):
                    out.warn(f"{name}有合并或缺失单元格，未自动配列")
                    continue
                first = len(out.segments)
                _table(out, name, enumerate(rows, 1))
                for row in out.segments[first:]:
                    positions[row["locator"]] = (table.bbox[1], table.bbox[0])
            for j, block in enumerate(blocks, 1):
                if block[6] != 0 or not block[4].strip():
                    continue
                left, top, right, bottom = block[:4]
                if any(
                    left < x2 and right > x1 and top < y2 and bottom > y1
                    for x1, y1, x2, y2 in rects
                ):
                    if not any(
                        x1 <= left and x2 >= right and y1 <= top and y2 >= bottom
                        for x1, y1, x2, y2 in rects
                    ):
                        out.warn(f"{where}有文字与表格边界重叠，请对照原件核实")
                    continue
                if not tables and re.search(r"\S {4,}\S|\t|\||(?:[^ \n]{1,8}\n){3,}", block[4]):
                    out.warn(f"{where}疑有无框表格，未按列关联，请核实原件")
                loc = f"{where}文本块{j}"
                positions[loc] = (top, left)
                out.add(loc, block[4])
            out.segments[start:] = sorted(
                out.segments[start:], key=lambda item: positions[item["locator"]]
            )


def read_project_file(
    path: Path, *, kind: str = "auto", simulated: bool = False, ocr: bool = False
) -> dict:
    """Return source-addressable text for an explicitly selected local CLI file."""
    if kind not in _KINDS:
        raise ValueError("不支持的项目资料种类")
    if (
        path.as_posix().startswith("//")
        or ":" in path.as_posix()[len(path.drive) :]
        or len(path.name) > 255
        or path.is_symlink()
        or not path.is_file()
    ):
        raise ValueError("请选择本地普通文件")
    ext = path.suffix.lower()
    if ext not in {".docx", ".xlsx", ".pdf", ".txt", ".md", ".markdown", ".csv", ".tsv"}:
        raise ValueError("不支持此格式，旧版 DOC、XLS 请另存为 DOCX、XLSX")
    with path.open("rb") as file:
        raw = file.read(32 * _MIB + 1)
    if len(raw) > 32 * _MIB:
        raise ValueError("单个文件超过 32 MiB，请按章节拆分")
    if ext == ".pdf":
        from hashlib import sha256
        from occupational_health.services.standard_access import allowed, UNKNOWN

        if not allowed(sha256(raw).hexdigest(), title=path.name):
            raise ValueError(UNKNOWN)
    out = _Records()
    try:
        if ext in {".docx", ".xlsx"}:
            _office(out, raw, ext)
        elif ext == ".pdf":
            _pdf(out, raw, ocr=ocr)
        else:
            _text(out, raw, ext)
    except (
        UnicodeError,
        csv.Error,
        zipfile.BadZipFile,
        ET.ParseError,
        RuntimeError,
        InvalidOperation,
        KeyError,
        OSError,
    ) as exc:
        raise ValueError("无法读取资料，请核实编码、格式及文件完整性") from exc
    if not out.segments:
        raise ValueError("没有可用文字，请核实原件。" + "。".join(out.warnings[:3]))
    return dict(
        name=path.name, kind=kind, simulated=simulated, segments=out.segments, warnings=out.warnings
    )
