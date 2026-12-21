"""完美检索自检：检查题库里的每道题，判分程序能不能判对“完美的检索结果”。

做法（每道正题）：

1. 用这道题自己的 reference_contexts 和 expected_docs[0]，各造一份 HTTP 形状和 MCP 形状的
   “完美检索结果”：表格行（“列名路径/单元格 | …”或 GBZ 2.1 的“标签 值 | …”）还原成带多层
   表头的表格（HTTP 用 rows+rowspan/colspan，MCP 用和服务端一样的 table_markdown），
   正文按 text 给出。
2. 跑判分：必须判“找到”（有公式的，公式也必须完整）；误导值定义不能命中正确证据本身。
3. 扰动：把每个期望值换成一个原文里没有的数、或者从原文里删掉这个值，必须判“没找到”；
   公式题把式号、每个 must_token 从原文里删掉，公式必须判“不完整”。
   扰动后仍判对的，标 insensitive（这道题永远判对，不能区分对错）。

每题输出 pass / fail / insensitive 和原因；fail 的会逐个期望值说明卡在哪里
（比较符不一致、单位不一致、子项名不在同一句、列名在表头里找不到……），方便改题。

    .venv\\Scripts\\python.exe -X utf8 -m rag_eval.selfcheck 题库.jsonl [更多题库…] ^
        [--json 输出.json] [--ids g1-benzene …] [--verbose]

退出码：0 全部通过；1 有 fail 或 insensitive 的题；2 题库格式错误。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from rag_eval.matching import (
    _ROLE_ALIASES,
    _STATUS_ALIASES,
    COLUMNS_IGNORE,
    META_FIELDS,
    MatchContext,
    Result,
    Unit,
    evaluate,
    expect_in_row,
    expect_in_sentence,
    find_evidence,
    is_meta,
    key_in_cells,
    key_in_sentence,
    resolve_columns,
    result_satisfies,
    results_from_api,
    results_from_mcp,
    split_path,
    sub_item_in_cell,
    sub_item_in_sentence,
)
from rag_eval.numbers import (
    find_value,
    match_form,
    must_token_spans,
    normalize_text,
    parse_value,
    tokenize,
    tokens_equal,
    unit_follows,
)
from rag_eval.references import (
    mcp_table_markdown,
    parse_references,
    table_dict,
)
from rag_eval.schema import Expect, GoldenItem, GoldenValidationError, load_many

PASS = "pass"  # noqa: S105 - 状态名，不是密码
FAIL = "fail"
INSENSITIVE = "insensitive"
SKIP = "skip"
STATUS_NAMES = {
    PASS: "通过",
    FAIL: "判不中",
    INSENSITIVE: "不敏感（永远判对）",
    SKIP: "跳过（反例）",
}
SHAPES = ("http", "mcp")
SHAPE_NAMES = {"http": "HTTP", "mcp": "MCP"}


def _meta(item: GoldenItem) -> dict:
    meta: dict[str, Any] = {
        "standard_no": item.source.standard if item.source else None,
        "lifecycle_status": "current",
        "document_role": "main",
        "amendment_notice": None,
    }
    for expect in item.expect:
        attribute = META_FIELDS.get((expect.field or "").strip())
        value = (expect.value or "").strip()
        if attribute == "standard_no":
            meta["standard_no"] = value
        elif attribute == "lifecycle_status":
            meta["lifecycle_status"] = _STATUS_ALIASES.get(value, value)
        elif attribute == "document_role":
            meta["document_role"] = _ROLE_ALIASES.get(value, value)
        elif attribute == "amendment_notice":
            meta["amendment_notice"] = (
                "存在关联amends文件" if value in {"有", "存在", "是", "true", "True"} else value
            )
    return meta


def perfect_results(item: GoldenItem, refs: Sequence[str] | None = None) -> dict[str, list[Result]]:
    """{"http": [...], "mcp": [...]}：用参考原文造的“完美检索结果”，全部来自 expected_docs[0]。"""
    parsed = parse_references(item.reference_contexts if refs is None else refs)
    document = item.expected_docs[0] if item.expected_docs else ""
    meta = _meta(item)
    api_items: list[dict] = []
    mcp_items: list[dict] = []
    for kind, index in parsed.order:
        common = {
            "document_id": "selfcheck-doc",
            "related_documents": [],
            "scores": {"rrf": 1.0},
            "page_start": 1,
            "page_end": 1,
            **meta,
        }
        if kind == "table":
            table = table_dict(parsed.tables[index])
            api_items.append(
                {"document_name": document, "kind": "table", "text": "", "table": table, **common}
            )
            mcp_items.append(
                {
                    "document": document,
                    "kind": "table",
                    "table_markdown": mcp_table_markdown(table),
                    "pages": "1",
                    "score": 1.0,
                    **{
                        k: v
                        for k, v in common.items()
                        if k not in {"scores", "page_start", "page_end"}
                    },
                }
            )
        else:
            text = "\n".join(parsed.prose)
            api_items.append(
                {"document_name": document, "kind": "chunk", "text": text, "table": None, **common}
            )
            mcp_items.append(
                {
                    "document": document,
                    "kind": "chunk",
                    "text": text,
                    "pages": "1",
                    "score": 1.0,
                    **{
                        k: v
                        for k, v in common.items()
                        if k not in {"scores", "page_start", "page_end"}
                    },
                }
            )
    return {
        "http": results_from_api({"items": api_items}),
        "mcp": results_from_mcp({"results": mcp_items}),
    }


# ---------------------------------------------------------------------------
# 扰动
# ---------------------------------------------------------------------------

_ROMAN = "ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫ"


def _present(spec_raw: str, texts: Sequence[str]) -> bool:
    spec = parse_value(spec_raw)
    return any(find_value(spec, text) for text in texts)


def different_value(raw: str, texts: Sequence[str]) -> str:
    """一个和原值不同、且在原文里找不到的值（保持比较符、单位写法）。"""
    spec = parse_value(raw)
    op = spec.op or ""
    candidates: list[str] = []
    if spec.kind in {"number", "sci"} and isinstance(spec.value, Decimal):
        base = spec.value
        for factor, offset in ((3, 1), (7, 3), (11, 9)):
            value = base * factor + offset
            candidates.append(f"{op}{value.normalize():f}")
        candidates.append(f"{op}987654.321")
    elif spec.kind == "range" and isinstance(spec.value, tuple):
        (op_l, low), (op_r, high) = spec.value  # type: ignore[misc]
        if isinstance(low, Decimal) and isinstance(high, Decimal):
            for offset in (7, 13, 101):
                candidates.append(
                    f"{op_l}{(low + offset).normalize():f}~{op_r}{(high + offset).normalize():f}"
                )
    elif spec.kind == "roman":
        candidates.extend(letter for letter in _ROMAN if _ROMAN.index(letter) + 1 != spec.value)
    elif spec.kind == "date" and isinstance(spec.value, tuple):
        year, month, day = spec.value
        candidates.append(f"{year + 11}年{month or 1}月{day or 1}日")
    elif spec.kind == "standard" and isinstance(spec.value, tuple):
        family, t_flag, number, year = spec.value
        series = f"{family}/{t_flag}" if t_flag else family
        candidates.append(f"{series} {number}9" + (f"—{year}" if year else ""))
    elif spec.kind == "dash":
        candidates.append("987")
    for candidate in candidates:
        if not _present(candidate, texts):
            return candidate
    return f"{raw}※"


def delete_value(refs: Sequence[str], raw: str) -> list[str]:
    """把原文里与这个值相等的地方换成“□”（数值按记号，文字按字面，“—”按单独的横线）。"""
    spec = parse_value(raw)
    out = []
    for ref in refs:
        text = normalize_text(ref, keep_minus=True)
        if spec.kind == "text":
            chars = [char for char in normalize_text(raw) if not char.isspace()]
            pattern = r"\s*".join(re.escape(char) for char in chars)
            text = re.sub(pattern, "□", text, flags=re.IGNORECASE) if pattern else text
        elif spec.kind == "dash":
            text = re.sub(r"(?<!\S)-{1,3}(?!\S)", "□", text)
        else:
            for token in sorted(
                (token for token in tokenize(text) if tokens_equal(spec, token)),
                key=lambda token: token.start,
                reverse=True,
            ):
                text = text[: token.start] + "□" + text[token.end :]
        out.append(text)
    return out


def _delete_spans(refs: Sequence[str], finder) -> list[str]:
    out = []
    for ref in refs:
        text = normalize_text(ref, keep_minus=True)
        for start, end in sorted(finder(text), reverse=True):
            text = text[:start] + "□" + text[end:]
        out.append(text)
    return out


def delete_formula_number(refs: Sequence[str], number: str) -> list[str]:
    core = re.sub(r"^式|[()（）\s]", "", normalize_text(number))
    pattern = r"\(\s*" + r"\s*".join(re.escape(char) for char in core) + r"\s*\)"
    return _delete_spans(
        refs, lambda text: [m.span() for m in re.finditer(pattern, text, re.IGNORECASE)]
    )


def delete_must_token(refs: Sequence[str], token: str) -> list[str]:
    return _delete_spans(refs, lambda text: must_token_spans(token, text))


# ---------------------------------------------------------------------------
# 判不中时的逐项说明
# ---------------------------------------------------------------------------


def _expect_label(index: int, expect: Expect) -> str:
    unit = f" {expect.unit}" if expect.unit else ""
    return f"expect[{index}]「{expect.field or '（无 field）'}」={expect.value}{unit}"


def _near_miss(spec_raw: str, unit: str | None, texts: Sequence[str]) -> str | None:
    """值没找到时，看原文里是不是写法差一点：比较符、范围、单位。"""
    spec = parse_value(spec_raw)
    for text in texts:
        source = normalize_text(text, keep_minus=True)
        for token in tokenize(text):
            if spec.kind in {"number", "sci"} and token.kind in {"number", "sci"}:
                if token.value == spec.value and (token.op or None) != (spec.op or None):
                    return (
                        f"比较符不一致：原文是「{token.raw}」，期望写的是「{spec_raw}」"
                        "（期望值要带上同样的比较符）"
                    )
                if token.value == spec.value and unit:
                    status = unit_follows(unit, token.unit, source[token.end :])
                    if status == "other":
                        shown = token.unit or source[token.end : token.end + 6].strip()
                        return (
                            f"单位不一致：原文「{token.raw}」后面是「{shown}」，期望单位「{unit}」"
                        )
            if spec.kind in {"number", "sci"} and token.kind == "range":
                ends = [end[1] for end in token.value]  # type: ignore[union-attr]
                if spec.value in ends:
                    return (
                        f"原文是范围「{token.raw}」，期望写的是单个数「{spec_raw}」"
                        "（期望可写成范围）"
                    )
            if spec.kind == "range" and token.kind == "range" and spec.value != token.value:
                low = spec.value[0][1] if isinstance(spec.value, tuple) else None
                if isinstance(token.value, tuple) and token.value[0][1] == low:
                    return f"范围写法不一致：原文「{token.raw}」，期望「{spec_raw}」"
    return None


def _unit_texts(units: Sequence[Unit]) -> list[str]:
    texts: list[str] = []
    for unit in units:
        texts.extend(unit.cells if unit.kind == "row" else [unit.text])
    return texts


def _with_key(units: Sequence[Unit], item: GoldenItem, expect: Expect) -> list[Unit]:
    if not item.key:
        return list(units)
    out = []
    for unit in units:
        if unit.kind == "row":
            if key_in_cells(item.key, unit.cells):
                out.append(unit)
                continue
            _, sub = resolve_columns(unit.paths if unit.header_ok else [], expect.field)
            if sub and any(sub_item_in_cell(sub, cell) for cell in unit.cells):
                if any(match_form(part) in match_form(sub) for part in item.key.split("|")):
                    out.append(unit)
        elif key_in_sentence(item.key, unit.text):
            out.append(unit)
    return out


def _value_somewhere(units: Sequence[Unit], expect: Expect) -> bool:
    spec = parse_value(expect.value)
    for unit in units:
        if unit.kind == "row":
            if any(find_value(spec, cell) for cell in unit.cells):
                return True
        elif expect_in_sentence(unit, Expect(None, expect.value, expect.unit)):
            return True
    return False


def explain_expect(results: Sequence[Result], item: GoldenItem, index: int) -> str | None:
    """单个期望值为什么判不中（None 表示单独看是能找到的）。"""
    expect = item.expect[index]
    ctx = MatchContext.for_item(item)
    units = [unit for result in results for unit in result.visible_units]
    single = MatchContext(ctx.key, (expect,), ctx.columns_mode, ctx.allow_headerless)
    for result in results:
        if result_satisfies(result.visible_units, item.key, [expect], ctx=single):
            return None
    label = _expect_label(index, expect)
    keyed = _with_key(units, item, expect)
    if item.key and not keyed:
        return (
            f"{label}：key「{item.key}」在原文的行/句里找不到"
            "（表格里要在数据行的格子里，按边界匹配）"
        )
    if not _value_somewhere(keyed, expect):
        if _value_somewhere([unit for unit in units if unit not in keyed], expect):
            return f"{label}：值在原文里有，但不在含 key「{item.key}」的同一行/句里"
        near = _near_miss(expect.value, expect.unit, _unit_texts(keyed)) or _near_miss(
            expect.value, expect.unit, _unit_texts(units)
        )
        if near:
            return f"{label}：{near}"
        return f"{label}：原文里找不到这个值"
    rows = [unit for unit in keyed if unit.kind == "row"]
    sentences = [unit for unit in keyed if unit.kind == "sentence"]
    spec = parse_value(expect.value)
    if rows:
        if not ctx.allow_headerless and not any(unit.header_ok for unit in rows):
            return f"{label}：表格没有表头，题目有多个 field，无法定位列（no_header）"
        resolved = [
            (unit, *resolve_columns(unit.paths if unit.header_ok else [], expect.field))
            for unit in rows
        ]
        if all(columns == [] for _, columns, _ in resolved):
            shown = "、".join(dict.fromkeys(path for path in rows[0].paths if path)) or "（空）"
            return f"{label}：列名「{expect.field}」在表头里找不到（表头列：{shown}）"
        with_sub = [
            (unit, columns, sub)
            for unit, columns, sub in resolved
            if columns != []
            and (not sub or any(sub_item_in_cell(sub, cell) for cell in unit.cells))
        ]
        if not with_sub:
            subs = {sub for _, _, sub in resolved if sub}
            return (
                f"{label}：子项名「{'、'.join(sorted(subs))}」不在含 key 的任何一行里"
                "（每段都要整格或按边界出现在这一行的某一格里）"
            )
        for unit, _, _ in with_sub:
            if expect_in_row(unit, expect, columns_mode=COLUMNS_IGNORE, ctx=ctx):
                near = _near_miss(expect.value, expect.unit, unit.cells)
                if near:
                    return f"{label}：{near}"
                return f"{label}：值在这一行，但不在「{expect.field}」对应的列里"
    for unit in sentences:
        if not find_value(spec, unit.text):
            continue
        parts = split_path(expect.field)[1:]
        missing = [part for part in parts if not sub_item_in_sentence(part, unit.text)]
        if missing:
            return (
                f"{label}：句子题 field 第二段以后的子项名「{'/'.join(missing)}」不在同一句里"
                "（句子题的子项名要原样出现在句中；只作说明的文字不要用“/”分段）"
            )
        near = _near_miss(expect.value, expect.unit, [unit.text])
        return f"{label}：{near or '单位对不上'}"
    near = _near_miss(expect.value, expect.unit, _unit_texts(keyed))
    return f"{label}：{near or '没有一行/一句同时满足 key、子项和值'}"


def explain(results: Sequence[Result], item: GoldenItem) -> list[str]:
    content = [index for index, expect in enumerate(item.expect) if not is_meta(expect)]
    reasons = [text for index in content if (text := explain_expect(results, item, index))]
    if not reasons and content:
        reasons.append(
            "每个期望值单独都能找到，但不在同一行/同一句：不带子项的期望要求出现在同一句"
            "（含 key）；分散在几句里的，要么拆成几道题，要么给 field 写上句中原样出现的子项名"
        )
    return reasons


# ---------------------------------------------------------------------------
# 逐题自检
# ---------------------------------------------------------------------------


def _judge(item: GoldenItem, results: Sequence[Result]) -> dict:
    outcome = evaluate(results, item)
    return {
        "found": outcome["found_rank"] is not None if outcome["found_applicable"] else None,
        "formula": (outcome["formula_rank"] is not None if outcome["formula_applicable"] else None),
        "outcome": outcome,
    }


def _evidence_texts(results: Sequence[Result]) -> list[str]:
    texts: list[str] = []
    for result in results:
        texts.extend(_unit_texts(result.units))
        texts.append(result.display_text())
    return texts


def check_item(item: GoldenItem) -> dict:
    """一道题的自检结果。"""
    entry: dict[str, Any] = {
        "id": item.id,
        "group": item.group,
        "category": item.category,
        "document": item.expected_docs[0] if item.expected_docs else None,
        "status": PASS,
        "reasons": [],
        "warnings": [],
        "shapes": {},
        "perturbations": [],
    }
    if item.is_negative:
        entry["status"] = SKIP
        return entry
    refs = [normalize_text(ref, keep_minus=True) for ref in item.reference_contexts]
    perfect = perfect_results(item, refs)
    failed_shapes: list[str] = []
    for shape in SHAPES:
        results = perfect[shape]
        judged = _judge(item, results)
        outcome = judged["outcome"]
        info = {
            "found_rank": outcome["found_rank"],
            "formula_rank": outcome["formula_rank"],
            "reason": outcome.get("reason"),
            "evidence": (outcome.get("evidence") or {}).get("text"),
            "formula_detail": outcome.get("formula_detail"),
        }
        entry["shapes"][shape] = info
        name = SHAPE_NAMES[shape]
        if judged["found"] is False:
            failed_shapes.append(shape)
            entry["reasons"].append(f"{name}：完美结果判不中（{outcome.get('diagnosis')}）")
        if judged["formula"] is False:
            failed_shapes.append(shape)
            detail = outcome.get("formula_detail") or {}
            parts = []
            if not detail.get("number_ok", True):
                parts.append(f"式号 {item.formula.number if item.formula else ''} 没有原样出现")
            if detail.get("tokens_missing"):
                parts.append("缺 must_tokens：" + "、".join(detail["tokens_missing"]))
            if (
                detail.get("definitions_total")
                and detail.get("definitions_found", 0) * 2 < detail["definitions_total"]
            ):
                parts.append(
                    "“式中”说明只找到 "
                    f"{detail.get('definitions_found')}/{detail.get('definitions_total')}"
                )
            entry["reasons"].append(f"{name}：公式判不完整（{'；'.join(parts) or '原因不明'}）")
        evidence_text = (outcome.get("evidence") or {}).get("text") or ""
        for hit in outcome.get("forbidden_hits") or []:
            if hit.get("annotated"):
                continue
            message = f"误导值 {hit['field']}={hit['value']} 在完美结果里被判中：{hit['text'][:60]}"
            if judged["found"] and hit["text"][:200] == evidence_text[:200]:
                failed_shapes.append(shape)
                entry["reasons"].append(f"{name}：{message}（就是正确证据本身，误导值定义有误）")
            else:
                entry["warnings"].append(f"{name}：{message}（参考原文里含旧值/对照内容）")
    if failed_shapes:
        entry["status"] = FAIL
        shape = failed_shapes[0]
        entry["explain"] = explain(perfect[shape], item) if item.expect else []
        entry["reasons"].extend(entry["explain"])
        headerless = [table for table in parse_references(refs).tables if table.headerless]
        if headerless:
            entry["reasons"].append(
                "参考原文里有表格行没写列名（只有单元格），还原不出表头：请写成“列名路径/单元格”，"
                "或在前面加一行“表N 表题 | 列名1 | 列名2 …”，或用“标签 值”（GBZ 2.1 风格）"
            )
        return entry
    entry["perturbations"] = perturb(item, refs, perfect)
    for case in entry["perturbations"]:
        if case["still_ok"] and case.get("warning_only"):
            entry["warnings"].append(
                f"{case['description']}，仍判对（{'、'.join(case['shapes'])}）："
                "field 可能对应了多列，分不清这一行里的几个值"
            )
    insensitive = [
        case for case in entry["perturbations"] if case["still_ok"] and not case.get("warning_only")
    ]
    if insensitive:
        entry["status"] = INSENSITIVE
        for case in insensitive:
            entry["reasons"].append(f"{case['description']}，仍判对（{'、'.join(case['shapes'])}）")
    return entry


def _row_neighbors(item: GoldenItem, perfect: dict[str, list[Result]], expect: Expect) -> list[str]:
    """证据是表格行时，这一行里别的格的数值（用来做“换成同一行别的列的值”的扰动）。"""
    hit = find_evidence(perfect["http"], item, docs="expected", include_parent=False)
    if hit is None or hit[1] is None or hit[1].kind != "row":
        return []
    spec = parse_value(expect.value)
    out: list[str] = []
    for cell in hit[1].cells:
        if find_value(spec, cell):
            continue  # 期望值自己所在的格
        for token in tokenize(cell):
            if token.kind in {"number", "sci"} and not tokens_equal(spec, token):
                raw = token.raw.strip()
                if raw not in out:
                    out.append(raw)
    return out[:2]


def perturb(item: GoldenItem, refs: list[str], perfect: dict[str, list[Result]]) -> list[dict]:
    cases: list[dict] = []
    texts = [text for shape in SHAPES for text in _evidence_texts(perfect[shape])]
    for index, expect in enumerate(item.expect):
        if is_meta(expect):
            continue
        label = _expect_label(index, expect)
        if parse_value(expect.value).kind in {"number", "sci"}:
            for neighbor in _row_neighbors(item, perfect, expect):
                expects = list(item.expect)
                expects[index] = replace(expect, value=neighbor)
                variant = replace(item, expect=tuple(expects))
                still = [shape for shape in SHAPES if _judge(variant, perfect[shape])["found"]]
                cases.append(
                    {
                        "expect": index,
                        "kind": "swap_column",
                        "description": f"{label} 换成同一行别的列的值「{neighbor}」",
                        "still_ok": bool(still),
                        "warning_only": True,
                        "shapes": [SHAPE_NAMES[shape] for shape in still],
                    }
                )
        changed = different_value(expect.value, texts)
        expects = list(item.expect)
        expects[index] = replace(expect, value=changed)
        variant = replace(item, expect=tuple(expects))
        still = [shape for shape in SHAPES if _judge(variant, perfect[shape])["found"]]
        cases.append(
            {
                "expect": index,
                "kind": "change_value",
                "description": f"{label} 改成「{changed}」",
                "still_ok": bool(still),
                "shapes": [SHAPE_NAMES[shape] for shape in still],
            }
        )
        deleted = perfect_results(item, delete_value(refs, expect.value))
        still = [shape for shape in SHAPES if _judge(item, deleted[shape])["found"]]
        cases.append(
            {
                "expect": index,
                "kind": "delete_value",
                "description": f"从原文里删掉 {label} 的值",
                "still_ok": bool(still),
                "shapes": [SHAPE_NAMES[shape] for shape in still],
            }
        )
    if item.formula is not None:
        removals: list[tuple[str, list[str]]] = []
        if item.formula.number:
            removals.append(
                (
                    f"从原文里删掉式号 {item.formula.number}",
                    delete_formula_number(refs, item.formula.number),
                )
            )
        for token in item.formula.must_tokens:
            removals.append((f"从原文里删掉 must_token「{token}」", delete_must_token(refs, token)))
        for description, changed_refs in removals:
            altered = perfect_results(item, changed_refs)
            still = [shape for shape in SHAPES if _judge(item, altered[shape])["formula"]]
            cases.append(
                {
                    "expect": None,
                    "kind": "formula",
                    "description": description,
                    "still_ok": bool(still),
                    "shapes": [SHAPE_NAMES[shape] for shape in still],
                }
            )
    return cases


def check_items(items: Sequence[GoldenItem]) -> list[dict]:
    return [check_item(item) for item in items]


def invalid_map(entries: Sequence[dict]) -> dict[str, dict]:
    """题号 → 自检结果（只含 fail / insensitive 的题），供 run.py 标“题目无效（不计分）”。"""
    return {
        entry["id"]: {
            "status": entry["status"],
            "reasons": entry["reasons"],
        }
        for entry in entries
        if entry["status"] in {FAIL, INSENSITIVE}
    }


def summarize(entries: Sequence[dict]) -> dict:
    by_group: dict[str, Counter] = defaultdict(Counter)
    for entry in entries:
        by_group[entry["group"]][entry["status"]] += 1
    total: Counter = Counter(entry["status"] for entry in entries)
    return {
        "by_group": {group: dict(counts) for group, counts in sorted(by_group.items())},
        "total": dict(total),
    }


def render_text(entries: Sequence[dict], *, verbose: bool = False) -> str:
    summary = summarize(entries)
    lines = [
        "完美检索自检（用每道题自己的参考原文造检索结果，判分程序必须判对、且扰动后必须判错）",
        "",
    ]
    lines.append("| 组 | 通过 | 判不中 | 不敏感 | 反例（跳过） |")
    lines.append("|---|---|---|---|---|")
    for group, counts in summary["by_group"].items():
        lines.append(
            f"| {group} | {counts.get(PASS, 0)} | {counts.get(FAIL, 0)} | "
            f"{counts.get(INSENSITIVE, 0)} | {counts.get(SKIP, 0)} |"
        )
    total = summary["total"]
    lines.append(
        f"| 合计 | {total.get(PASS, 0)} | {total.get(FAIL, 0)} | {total.get(INSENSITIVE, 0)} | "
        f"{total.get(SKIP, 0)} |"
    )
    lines.append("")
    for entry in entries:
        if entry["status"] in {PASS, SKIP} and not verbose:
            continue
        if entry["status"] == SKIP:
            continue
        lines.append(f"[{STATUS_NAMES[entry['status']]}] {entry['id']}（{entry['category']}）")
        for reason in entry["reasons"]:
            lines.append(f"    - {reason}")
        for warning in entry["warnings"]:
            lines.append(f"    · 提醒：{warning}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(errors="replace")
    parser = argparse.ArgumentParser(
        prog="python -m rag_eval.selfcheck",
        description="完美检索自检：用题目自己的参考原文检查判分程序能否判对、且不会永远判对",
    )
    parser.add_argument("files", nargs="+", help="题库 JSONL，可给多个")
    parser.add_argument("--json", dest="json_path", help="把每题的详细结果写进这个 JSON 文件")
    parser.add_argument("--ids", nargs="+", help="只查这些题号（空格或逗号分隔）")
    parser.add_argument("--verbose", action="store_true", help="通过的题也列出来")
    args = parser.parse_args(argv)
    try:
        items = load_many(args.files)
    except GoldenValidationError as exc:
        print(str(exc))
        return 2
    if args.ids:
        wanted = {part.strip() for value in args.ids for part in value.split(",") if part.strip()}
        items = [item for item in items if item.id in wanted]
    entries = check_items(items)
    print(render_text(entries, verbose=args.verbose))
    if args.json_path:
        payload = {"summary": summarize(entries), "items": entries}
        Path(args.json_path).write_text(
            json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
        )
    return 1 if any(entry["status"] in {FAIL, INSENSITIVE} for entry in entries) else 0


if __name__ == "__main__":
    sys.exit(main())
