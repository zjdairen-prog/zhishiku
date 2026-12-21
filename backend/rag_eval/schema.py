"""题库（JSONL）的加载与校验。

每行一道题，字段固定（见 README）。校验出错时给出中文说明和行号，例如：

    第 12 行（id=g1-benzene）：expect[0].value 必须是字符串（加引号），实际是数字 0.05

命令行检查一个或多个题库文件：

    .venv\\Scripts\\python.exe -X utf8 -m rag_eval.schema 题库.jsonl ^
        [--corpus D:\\职业健康知识库原件]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CATEGORIES = (
    "limit_value",
    "tiered_limit",
    "amendment",
    "dust_limit",
    "formula",
    "clause_value",
    "grading",
    "provenance",
    "scan_value",
    "format",
    "negative",
)
DOC_TYPES = ("text", "scan", "md")
VERIFIED_BY = ("text_layer", "page_image", "both")
KNOWN_TAGS = (
    "tiered",
    "greek",
    "sci_notation",
    "multi_header",
    "superscript",
    "subscript",
    "range_tilde",
    "roman_numeral",
    "cross_page",
    "scan_watermark",
    "footnote",
    "unit_variant",
    "synonym",
    "cas",
    "mac_only",
    "skin_mark",
    "amendment",
)
REQUIRED_FIELDS = (
    "id",
    "group",
    "category",
    "query",
    "alt_queries",
    "source",
    "doc_type",
    "expected_docs",
    "reference_contexts",
    "answer",
    "key",
    "expect",
    "forbidden",
    "formula",
    "verified_by",
    "evidence",
)
OPTIONAL_FIELDS = ("difficulty_tags", "verified_twice")  # verified_twice：二次复核标记，不参与判分
_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_GROUP_RE = re.compile(r"^[a-z0-9]+$")
_TAG_RE = re.compile(r"^[a-z0-9_]+$")


@dataclass(frozen=True)
class Expect:
    field: str | None
    value: str
    unit: str | None = None


@dataclass(frozen=True)
class Forbidden:
    field: str | None
    value: str
    reason: str = ""


@dataclass(frozen=True)
class FormulaSpec:
    number: str | None
    must_tokens: tuple[str, ...] = ()
    variables: tuple[str, ...] = ()
    definitions: tuple[str, ...] = ()


@dataclass(frozen=True)
class Source:
    file: str | None
    standard: str | None = None
    pdf_page: int | None = None
    printed_page: str | None = None
    locator: str | None = None


@dataclass(frozen=True)
class GoldenItem:
    id: str
    group: str
    category: str
    query: str
    alt_queries: tuple[str, ...]
    source: Source | None
    doc_type: str | None
    expected_docs: tuple[str, ...]
    reference_contexts: tuple[str, ...]
    answer: str
    key: str | None
    expect: tuple[Expect, ...]
    forbidden: tuple[Forbidden, ...]
    formula: FormulaSpec | None
    verified_by: str
    evidence: str
    difficulty_tags: tuple[str, ...] = ()
    line_no: int = 0
    raw: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def is_negative(self) -> bool:
        return self.category == "negative"

    def queries(self) -> list[tuple[str, str]]:
        """[(问法编号, 问句)]：主问法记为 q，改写问法依次 a1、a2、a3。"""
        variants = [("q", self.query)]
        variants.extend((f"a{index}", text) for index, text in enumerate(self.alt_queries, 1))
        return variants


class GoldenValidationError(ValueError):
    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        preview = "\n".join(errors[:20])
        more = f"\n……另有 {len(errors) - 20} 条" if len(errors) > 20 else ""
        super().__init__(f"题库有 {len(errors)} 处错误：\n{preview}{more}")


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "布尔值"
    if isinstance(value, (int, float)):
        return f"数字 {value!r}"
    if isinstance(value, str):
        return "字符串"
    if isinstance(value, list):
        return "数组"
    if isinstance(value, dict):
        return "对象"
    return type(value).__name__


class _Checker:
    def __init__(self, line_no: int, record: dict) -> None:
        self.line_no = line_no
        self.record = record
        ident = record.get("id") if isinstance(record.get("id"), str) else None
        self.prefix = f"第 {line_no} 行" + (f"（id={ident}）" if ident else "")
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, message: str) -> None:
        self.errors.append(f"{self.prefix}：{message}")

    def warn(self, message: str) -> None:
        self.warnings.append(f"{self.prefix}：{message}")

    def string(self, value: Any, name: str, *, allow_null: bool = False, nonempty: bool = True):
        if value is None and allow_null:
            return None
        if not isinstance(value, str):
            hint = (
                "（加引号）"
                if isinstance(value, (int, float)) and not isinstance(value, bool)
                else ""
            )
            self.error(f"{name} 必须是字符串{hint}，实际是{_type_name(value)}")
            return None
        if nonempty and not value.strip():
            self.error(f"{name} 不能为空字符串")
            return None
        return value

    def string_list(self, value: Any, name: str, *, max_items: int | None = None) -> list[str]:
        if not isinstance(value, list):
            self.error(f"{name} 必须是数组，实际是{_type_name(value)}")
            return []
        result: list[str] = []
        for index, item in enumerate(value):
            text = self.string(item, f"{name}[{index}]")
            if text is not None:
                result.append(text)
        if max_items is not None and len(value) > max_items:
            self.error(f"{name} 最多 {max_items} 项，实际 {len(value)} 项")
        return result


def _parse_record(line_no: int, record: dict) -> tuple[GoldenItem | None, list[str], list[str]]:
    check = _Checker(line_no, record)
    for name in REQUIRED_FIELDS:
        if name not in record:
            check.error(f"缺少字段 {name}")
    for name in record:
        if name not in REQUIRED_FIELDS and name not in OPTIONAL_FIELDS:
            check.warn(f"多出未定义的字段 {name}（会被忽略）")
    if check.errors:
        return None, check.errors, check.warnings

    ident = check.string(record["id"], "id")
    group = check.string(record["group"], "group")
    if ident and not _ID_RE.match(ident):
        check.error("id 只能用小写字母、数字和连字符（如 g1-benzene）")
    if group and not _GROUP_RE.match(group):
        check.error("group 只能用小写字母和数字（如 g1）")
    if ident and group and not ident.startswith(f"{group}-"):
        check.error(f"id 必须以组号开头（应以 “{group}-” 开头）")

    category = check.string(record["category"], "category")
    if category and category not in CATEGORIES:
        check.error(f"category 取值“{category}”不在允许范围：{'|'.join(CATEGORIES)}")
    negative = category == "negative"

    query = check.string(record["query"], "query")
    alt_queries = check.string_list(record["alt_queries"], "alt_queries", max_items=3)
    if query:
        for index, alt in enumerate(alt_queries):
            if alt.strip() == query.strip():
                check.error(f"alt_queries[{index}] 与 query 完全相同")
    if len({alt.strip() for alt in alt_queries}) != len(alt_queries):
        check.error("alt_queries 里有重复的问法")

    source = _parse_source(check, record["source"], negative)

    doc_type = record["doc_type"]
    if doc_type is None and negative:
        doc_type_value = None
    else:
        doc_type_value = check.string(doc_type, "doc_type")
        if doc_type_value and doc_type_value not in DOC_TYPES:
            check.error(f"doc_type 取值“{doc_type_value}”不在允许范围：{'|'.join(DOC_TYPES)}")

    expected_docs = check.string_list(record["expected_docs"], "expected_docs")
    reference_contexts = check.string_list(record["reference_contexts"], "reference_contexts")
    if negative:
        if expected_docs:
            check.error("negative 题的 expected_docs 必须是 []")
    else:
        if not expected_docs and isinstance(record["expected_docs"], list):
            check.error("expected_docs 不能为空（negative 题除外）")
        if not reference_contexts and isinstance(record["reference_contexts"], list):
            check.error("reference_contexts 不能为空（negative 题除外），请抄原件里回答本题的原文")

    answer = check.string(record["answer"], "answer")
    key = check.string(record["key"], "key", allow_null=True)

    expect = _parse_expect(check, record["expect"])
    forbidden = _parse_forbidden(check, record["forbidden"])
    formula = _parse_formula(check, record["formula"])
    if negative and expect:
        check.error("negative 题的 expect 必须是 []")
    if category == "formula" and formula is None and record.get("formula") is None:
        check.error("formula 类题目必须填写 formula（式号、must_tokens 等）")
    if not negative and not expect and formula is None:
        check.error("expect 为空且没有 formula：这道题没有可判分的内容")

    verified_by = check.string(record["verified_by"], "verified_by")
    if verified_by and verified_by not in VERIFIED_BY:
        check.error(f"verified_by 取值“{verified_by}”不在允许范围：{'|'.join(VERIFIED_BY)}")
    evidence = check.string(record["evidence"], "evidence")

    tags: list[str] = []
    if "difficulty_tags" in record and record["difficulty_tags"] is not None:
        tags = check.string_list(record["difficulty_tags"], "difficulty_tags")
        for tag in tags:
            if not _TAG_RE.match(tag):
                check.error(f"difficulty_tags 里的“{tag}”只能用小写字母、数字和下划线")
            elif tag not in KNOWN_TAGS:
                check.warn(f"difficulty_tags 里的“{tag}”不在常用列表里（仍会按此标签统计）")

    if check.errors:
        return None, check.errors, check.warnings
    item = GoldenItem(
        id=ident or "",
        group=group or "",
        category=category or "",
        query=query or "",
        alt_queries=tuple(alt_queries),
        source=source,
        doc_type=doc_type_value,
        expected_docs=tuple(expected_docs),
        reference_contexts=tuple(reference_contexts),
        answer=answer or "",
        key=key,
        expect=tuple(expect),
        forbidden=tuple(forbidden),
        formula=formula,
        verified_by=verified_by or "",
        evidence=evidence or "",
        difficulty_tags=tuple(tags),
        line_no=line_no,
        raw=record,
    )
    return item, check.errors, check.warnings


def _parse_source(check: _Checker, value: Any, negative: bool) -> Source | None:
    if value is None or (negative and value == {}):
        if not negative:
            check.error("source 必须是对象（含 file、pdf_page 等），实际是 null")
        return None
    if not isinstance(value, dict):
        check.error(f"source 必须是对象，实际是{_type_name(value)}")
        return None
    for name in value:
        if name not in {"file", "standard", "pdf_page", "printed_page", "locator"}:
            check.warn(f"source 里多出未定义的字段 {name}")
    file_name = check.string(value.get("file"), "source.file", allow_null=negative)
    standard = check.string(value.get("standard"), "source.standard", allow_null=True)
    pdf_page = value.get("pdf_page")
    if pdf_page is not None and (
        isinstance(pdf_page, bool) or not isinstance(pdf_page, int) or pdf_page < 1
    ):
        check.error(f"source.pdf_page 必须是从 1 开始的整数或 null，实际是{_type_name(pdf_page)}")
        pdf_page = None
    printed = value.get("printed_page")
    if printed is not None and not isinstance(printed, str):
        check.error(f"source.printed_page 必须是字符串或 null，实际是{_type_name(printed)}")
        printed = None
    locator = check.string(value.get("locator"), "source.locator", allow_null=True)
    return Source(file_name, standard, pdf_page, printed, locator)


def _parse_expect(check: _Checker, value: Any) -> list[Expect]:
    if not isinstance(value, list):
        check.error(f"expect 必须是数组，实际是{_type_name(value)}")
        return []
    result = []
    for index, item in enumerate(value):
        name = f"expect[{index}]"
        if not isinstance(item, dict):
            check.error(f"{name} 必须是对象，实际是{_type_name(item)}")
            continue
        for extra in item:
            if extra not in {"field", "value", "unit"}:
                check.warn(f"{name} 多出未定义的字段 {extra}")
        if "value" not in item:
            check.error(f"{name} 缺少 value")
            continue
        field_name = check.string(item.get("field"), f"{name}.field", allow_null=True)
        text = check.string(item.get("value"), f"{name}.value")
        unit = check.string(item.get("unit"), f"{name}.unit", allow_null=True)
        if text is not None:
            result.append(Expect(field_name, text, unit))
    return result


def _parse_forbidden(check: _Checker, value: Any) -> list[Forbidden]:
    if not isinstance(value, list):
        check.error(f"forbidden 必须是数组，实际是{_type_name(value)}")
        return []
    result = []
    for index, item in enumerate(value):
        name = f"forbidden[{index}]"
        if not isinstance(item, dict):
            check.error(f"{name} 必须是对象，实际是{_type_name(item)}")
            continue
        for extra in item:
            if extra not in {"field", "value", "reason"}:
                check.warn(f"{name} 多出未定义的字段 {extra}")
        if "value" not in item:
            check.error(f"{name} 缺少 value")
            continue
        field_name = check.string(item.get("field"), f"{name}.field", allow_null=True)
        text = check.string(item.get("value"), f"{name}.value")
        reason = check.string(item.get("reason"), f"{name}.reason", allow_null=True) or ""
        if not reason:
            check.warn(f"{name} 没写 reason（为什么这个值会误导）")
        if text is not None:
            result.append(Forbidden(field_name, text, reason))
    return result


def _parse_formula(check: _Checker, value: Any) -> FormulaSpec | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        check.error(f"formula 必须是对象或 null，实际是{_type_name(value)}")
        return None
    for extra in value:
        if extra not in {"number", "must_tokens", "variables", "definitions"}:
            check.warn(f"formula 多出未定义的字段 {extra}")
    number = check.string(value.get("number"), "formula.number", allow_null=True)
    must = check.string_list(value.get("must_tokens", []), "formula.must_tokens")
    variables = check.string_list(value.get("variables", []), "formula.variables")
    definitions = check.string_list(value.get("definitions", []), "formula.definitions")
    if not number and not must and not definitions:
        check.error("formula 至少要有 number、must_tokens、definitions 之一")
    return FormulaSpec(number, tuple(must), tuple(variables), tuple(definitions))


@dataclass
class ValidationReport:
    items: list[GoldenItem]
    errors: list[str]
    warnings: list[str]

    @property
    def ok(self) -> bool:
        return not self.errors


def validate_lines(
    lines: Iterable[str], *, corpus_files: set[str] | None = None
) -> ValidationReport:
    items: list[GoldenItem] = []
    errors: list[str] = []
    warnings: list[str] = []
    seen: dict[str, int] = {}
    for line_no, line in enumerate(lines, 1):
        text = line.strip()
        if not text or text.startswith("#") or text.startswith("//"):
            continue
        try:
            record = json.loads(text)
        except json.JSONDecodeError as exc:
            errors.append(f"第 {line_no} 行：不是合法的 JSON（第 {exc.colno} 列附近：{exc.msg}）")
            continue
        if not isinstance(record, dict):
            errors.append(f"第 {line_no} 行：每行必须是一个 JSON 对象，实际是{_type_name(record)}")
            continue
        item, item_errors, item_warnings = _parse_record(line_no, record)
        errors.extend(item_errors)
        warnings.extend(item_warnings)
        ident = record.get("id")
        if isinstance(ident, str):
            if ident in seen:
                errors.append(f"第 {line_no} 行：id “{ident}” 与第 {seen[ident]} 行重复")
                continue
            seen[ident] = line_no
        if item is None:
            continue
        if corpus_files is not None:
            for name in item.expected_docs:
                if name not in corpus_files:
                    errors.append(
                        f"第 {line_no} 行（id={item.id}）：expected_docs 里的“{name}”"
                        "在原件目录里找不到（文件名必须完全一致）"
                    )
        items.append(item)
    return ValidationReport(items, errors, warnings)


def validate_file(path: str | Path, *, corpus_dir: str | Path | None = None) -> ValidationReport:
    corpus_files = None
    if corpus_dir:
        corpus_files = {entry.name for entry in Path(corpus_dir).iterdir() if entry.is_file()}
    text = Path(path).read_text(encoding="utf-8-sig")
    return validate_lines(text.splitlines(), corpus_files=corpus_files)


def load_golden(path: str | Path, *, corpus_dir: str | Path | None = None) -> list[GoldenItem]:
    """加载题库；有任何错误就抛出 GoldenValidationError（带全部中文报错）。"""
    report = validate_file(path, corpus_dir=corpus_dir)
    if report.errors:
        raise GoldenValidationError(report.errors)
    return report.items


def load_many(paths: Iterable[str | Path], **kwargs: Any) -> list[GoldenItem]:
    """加载多个题库文件；跨文件的 id 也不能重复。"""
    items: list[GoldenItem] = []
    errors: list[str] = []
    owners: dict[str, str] = {}
    for path in paths:
        report = validate_file(path, **kwargs)
        errors.extend(f"{Path(path).name} {message}" for message in report.errors)
        for item in report.items:
            if item.id in owners:
                errors.append(
                    f"{Path(path).name} 第 {item.line_no} 行："
                    f"id “{item.id}” 与 {owners[item.id]} 重复"
                )
                continue
            owners[item.id] = f"{Path(path).name} 第 {item.line_no} 行"
            items.append(item)
    if errors:
        raise GoldenValidationError(errors)
    return items


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检查评测题库（JSONL）格式")
    parser.add_argument("files", nargs="+", help="题库文件，可以给多个")
    parser.add_argument("--corpus", help="原件目录：核对 expected_docs 文件名是否存在")
    args = parser.parse_args(argv)
    total_items = 0
    total_errors = 0
    for path in args.files:
        report = validate_file(path, corpus_dir=args.corpus)
        total_items += len(report.items)
        total_errors += len(report.errors)
        print(
            f"== {path}：通过 {len(report.items)} 题，错误 {len(report.errors)} 处，"
            f"提醒 {len(report.warnings)} 处"
        )
        for message in report.errors:
            print(f"  [错误] {message}")
        for message in report.warnings:
            print(f"  [提醒] {message}")
    print(f"合计：{total_items} 题通过，{total_errors} 处错误")
    return 1 if total_errors else 0


if __name__ == "__main__":
    sys.exit(main())
