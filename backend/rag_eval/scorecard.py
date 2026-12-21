"""成绩单：把逐题结果（items）汇总成 scorecard.json / scorecard.md，并与上一次对比。"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from typing import Any

SCHEMA = "rag_eval.scorecard/v1"
RAGAS_KEYS = ("context_recall", "context_precision", "id_context_recall", "id_context_precision")
INTERFACE_NAMES = {"api": "HTTP 检索接口（网页同源）", "mcp": "MCP（Claude 拿到的）"}
SHORT_INTERFACE = {"api": "HTTP", "mcp": "MCP"}
CATEGORY_NAMES = {
    "limit_value": "限值",
    "tiered_limit": "分档限值",
    "amendment": "修改单",
    "dust_limit": "粉尘限值",
    "formula": "公式",
    "clause_value": "条款数值",
    "grading": "分级",
    "provenance": "出处/版本",
    "scan_value": "扫描件数值",
    "format": "报告编写格式",
    "negative": "反例（库里没有）",
}
COMPARE_METRICS = (
    "found_at_1",
    "found_at_5",
    "found_with_parent_at_5",
    "found_any_doc_at_5",
    "doc_at_5",
    "forbidden_rate",
    "forbidden_doc_notice_rate",
    "formula_rate",
    "formula_with_parent_rate",
    "no_header",
    "superscript_lost",
    "ragas_context_recall",
    "ragas_context_precision",
    "ragas_id_context_recall",
    "ragas_id_context_precision",
    "provenance_standard_no",
    "errors",
    "latency_p50_ms",
    "latency_p95_ms",
)
# 这些指标越低越好
LOWER_IS_BETTER = {
    "forbidden_rate",
    "forbidden_doc_notice_rate",
    "no_header",
    "superscript_lost",
    "errors",
    "latency_p50_ms",
    "latency_p95_ms",
}
RAGAS_NOTE = "只作参考、不作验收（验收看 found、误导值、公式）"


def _ratio(numerator: int, denominator: int) -> dict:
    return {
        "value": round(numerator / denominator, 4) if denominator else None,
        "num": numerator,
        "den": denominator,
    }


def _mean(values: Iterable[float | None]) -> dict:
    clean = [float(value) for value in values if value is not None and not math.isnan(float(value))]
    return {"value": round(sum(clean) / len(clean), 4) if clean else None, "n": len(clean)}


def percentile(values: Sequence[float], fraction: float) -> float | None:
    data = sorted(float(value) for value in values if value is not None)
    if not data:
        return None
    if len(data) == 1:
        return round(data[0], 1)
    position = (len(data) - 1) * fraction
    low = math.floor(position)
    high = math.ceil(position)
    value = data[low] + (data[high] - data[low]) * (position - low)
    return round(value, 1)


def scored(items: Sequence[dict]) -> list[dict]:
    """计分的样本：自检判为“题目无效”的题不计分。"""
    return [item for item in items if not item.get("invalid")]


def group_metrics(items: Sequence[dict]) -> dict:
    invalid = [item for item in items if item.get("invalid")]
    items = scored(items)
    positives = [item for item in items if item.get("category") != "negative"]
    negatives = [item for item in items if item.get("category") == "negative"]
    found_items = [item for item in positives if item.get("found_applicable")]
    doc_items = [item for item in positives if item.get("doc_applicable")]
    forbidden_items = [item for item in positives if item.get("forbidden_applicable")]
    formula_items = [item for item in positives if item.get("formula_applicable")]
    results_total = sum((item.get("provenance") or {}).get("results", 0) for item in positives)
    latencies = [
        item["latency_ms"]
        for item in items
        if item.get("ok") and item.get("latency_ms") is not None
    ]
    metrics: dict[str, Any] = {
        "samples": len(items),
        "questions": len({item.get("id") for item in items}),
        "invalid_samples": len(invalid),
        "invalid_questions": len({item.get("id") for item in invalid}),
        "found_at_1": _ratio(
            sum(1 for item in found_items if item.get("found_rank") == 1), len(found_items)
        ),
        "found_at_5": _ratio(
            sum(1 for item in found_items if item.get("found_rank") is not None), len(found_items)
        ),
        "found_with_parent_at_5": _ratio(
            sum(1 for item in found_items if item.get("found_with_parent_rank") is not None),
            len(found_items),
        ),
        "found_any_doc_at_5": _ratio(
            sum(1 for item in found_items if item.get("found_any_doc_rank") is not None),
            len(found_items),
        ),
        "loose_at_5": _ratio(
            sum(1 for item in found_items if item.get("loose_rank") is not None), len(found_items)
        ),
        "parent_only": sum(1 for item in found_items if item.get("reason") == "parent_only"),
        "no_header": sum(1 for item in found_items if item.get("reason") == "no_header"),
        "superscript_lost": sum(int(item.get("superscript_lost") or 0) for item in positives),
        "doc_at_1": _ratio(
            sum(1 for item in doc_items if item.get("doc_rank") == 1), len(doc_items)
        ),
        "doc_at_5": _ratio(
            sum(1 for item in doc_items if item.get("doc_rank") is not None), len(doc_items)
        ),
        "forbidden_rate": _ratio(
            sum(1 for item in forbidden_items if item.get("forbidden_hit")), len(forbidden_items)
        ),
        "forbidden_doc_notice_rate": _ratio(
            sum(1 for item in forbidden_items if item.get("forbidden_hit_doc_notice")),
            len(forbidden_items),
        ),
        "formula_rate": _ratio(
            sum(1 for item in formula_items if item.get("formula_rank") is not None),
            len(formula_items),
        ),
        "formula_with_parent_rate": _ratio(
            sum(1 for item in formula_items if item.get("formula_with_parent_rank") is not None),
            len(formula_items),
        ),
        "provenance_standard_no": _ratio(
            sum((item.get("provenance") or {}).get("with_standard_no", 0) for item in positives),
            results_total,
        ),
        "provenance_lifecycle": _ratio(
            sum(
                (item.get("provenance") or {}).get("with_lifecycle_status", 0) for item in positives
            ),
            results_total,
        ),
        "provenance_amendment_notice": _ratio(
            sum(
                (item.get("provenance") or {}).get("with_amendment_notice", 0) for item in positives
            ),
            results_total,
        ),
        "latency_p50_ms": percentile(latencies, 0.5),
        "latency_p95_ms": percentile(latencies, 0.95),
        "errors": sum(1 for item in items if not item.get("ok")),
        "degraded": sum(1 for item in items if item.get("degraded")),
    }
    for key in RAGAS_KEYS:
        metrics[f"ragas_{key}"] = _mean((item.get("ragas") or {}).get(key) for item in positives)
        metrics[f"ragas_with_parent_{key}"] = _mean(
            (item.get("ragas_with_parent") or item.get("ragas") or {}).get(key)
            for item in positives
        )
    if negatives:
        neg = [item.get("negative") or {} for item in negatives]
        metrics["negative"] = {
            "samples": len(negatives),
            "with_results": sum(1 for item in neg if item.get("result_count")),
            "mean_top_score": _mean(item.get("top_score") for item in neg)["value"],
            "max_top_score": max((item.get("top_score") or 0 for item in neg), default=None),
            "standard_echoed": sum(1 for item in neg if item.get("standard_echoed")),
        }
    return metrics


def _grouped(items: Sequence[dict], key_fn) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for item in items:
        keys = key_fn(item)
        for key in keys if isinstance(keys, (list, tuple, set)) else [keys]:
            if key is not None and key != "":
                groups[str(key)].append(item)
    return dict(sorted(groups.items()))


def source_document(item: dict) -> str:
    if item.get("source_doc"):
        return str(item["source_doc"])
    return "（反例题，无出处）" if item.get("category") == "negative" else "（未注明）"


def stability(items: Sequence[dict]) -> dict:
    out: dict[str, dict] = {}
    for interface, group in _grouped(items, lambda item: item.get("interface")).items():
        latencies = [
            item["latency_ms"]
            for item in group
            if item.get("ok") and item.get("latency_ms") is not None
        ]
        out[interface] = {
            "calls": len(group),
            "ok": sum(1 for item in group if item.get("ok")),
            "errors": dict(Counter(item.get("error") for item in group if not item.get("ok"))),
            "retries": sum(len(item.get("retried_errors") or []) for item in group),
            "retried_errors": dict(
                Counter(error for item in group for error in (item.get("retried_errors") or []))
            ),
            "degraded": sum(1 for item in group if item.get("degraded")),
            "latency_p50_ms": percentile(latencies, 0.5),
            "latency_p95_ms": percentile(latencies, 0.95),
            "latency_max_ms": max(latencies) if latencies else None,
        }
    return out


def sample_summary(item: dict) -> dict:
    return {
        "id": item.get("id"),
        "interface": item.get("interface"),
        "variant": item.get("variant"),
        "category": item.get("category"),
        "query": item.get("query"),
        "ok": item.get("ok"),
        "found_rank": item.get("found_rank"),
        "found_any_doc_rank": item.get("found_any_doc_rank"),
        "found_with_parent_rank": item.get("found_with_parent_rank"),
        "found_applicable": item.get("found_applicable"),
        "reason": item.get("reason"),
        "invalid": bool(item.get("invalid")),
        "doc_rank": item.get("doc_rank"),
        "doc_applicable": item.get("doc_applicable"),
        "forbidden_hit": item.get("forbidden_hit"),
        "forbidden_hit_doc_notice": item.get("forbidden_hit_doc_notice"),
        "formula_rank": item.get("formula_rank"),
        "formula_applicable": item.get("formula_applicable"),
        "diagnosis": item.get("diagnosis"),
    }


def build_scorecard(items: Sequence[dict], run_meta: dict, baseline: dict | None = None) -> dict:
    groups = {
        "overall": {"all": group_metrics(items)},
        "interface": {
            key: group_metrics(group)
            for key, group in _grouped(items, lambda i: i.get("interface")).items()
        },
        "category": {
            f"{category}|{interface}": group_metrics(group)
            for (category, interface), group in _pairs(items, lambda i: i.get("category")).items()
        },
        "doc_type": {
            f"{doc_type}|{interface}": group_metrics(group)
            for (doc_type, interface), group in _pairs(
                items, lambda i: i.get("doc_type") or "（无）"
            ).items()
        },
        "difficulty": {
            f"{tag}|{interface}": group_metrics(group)
            for (tag, interface), group in _pairs(
                items, lambda i: i.get("difficulty_tags") or []
            ).items()
        },
        "variant": {
            f"{variant}|{interface}": group_metrics(group)
            for (variant, interface), group in _pairs(
                items, lambda i: i.get("variant_type")
            ).items()
        },
        "document": {
            f"{document}|{interface}": group_metrics(group)
            for (document, interface), group in _pairs(items, source_document).items()
        },
    }
    diagnoses = {
        interface: dict(
            Counter(
                item.get("diagnosis")
                for item in scored(group)
                if item.get("found_applicable") and item.get("found_rank") is None
            ).most_common()
        )
        for interface, group in _grouped(items, lambda i: i.get("interface")).items()
    }
    invalid: dict[str, dict] = {}
    for item in items:
        if item.get("invalid") and item.get("id") not in invalid:
            invalid[str(item.get("id"))] = {
                "status": item.get("invalid_status"),
                "reasons": list(item.get("invalid_reasons") or []),
                "category": item.get("category"),
                "source_doc": item.get("source_doc"),
            }
    scorecard = {
        "schema": SCHEMA,
        "run": run_meta,
        "groups": groups,
        "stability": stability(items),
        "diagnoses": diagnoses,
        "invalid_questions": invalid,
        "samples": {item["key"]: sample_summary(item) for item in items},
        "comparison": None,
    }
    if baseline:
        scorecard["comparison"] = compare(scorecard, baseline)
    return scorecard


def _pairs(items: Sequence[dict], key_fn) -> dict[tuple[str, str], list[dict]]:
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for item in items:
        keys = key_fn(item)
        for key in keys if isinstance(keys, (list, tuple, set)) else [keys]:
            if key is None or key == "":
                continue
            groups[(str(key), str(item.get("interface")))].append(item)
    return dict(sorted(groups.items()))


# ---------------------------------------------------------------------------
# 对比
# ---------------------------------------------------------------------------


def _metric_value(metrics: dict, name: str) -> float | None:
    value = metrics.get(name)
    if isinstance(value, dict):
        return value.get("value")
    return value


def _found(sample: dict) -> bool | None:
    if not sample.get("found_applicable"):
        return None
    return sample.get("found_rank") is not None


def _doc(sample: dict) -> bool | None:
    if not sample.get("doc_applicable"):
        return None
    return sample.get("doc_rank") is not None


def _formula(sample: dict) -> bool | None:
    if not sample.get("formula_applicable"):
        return None
    return sample.get("formula_rank") is not None


def compare(new: dict, old: dict) -> dict:
    deltas: dict[str, dict] = {}
    for dimension in ("overall", "interface"):
        for group, metrics in (new.get("groups", {}).get(dimension) or {}).items():
            previous = (old.get("groups", {}).get(dimension) or {}).get(group)
            if not previous:
                continue
            row = {}
            for name in COMPARE_METRICS:
                now, before = _metric_value(metrics, name), _metric_value(previous, name)
                if now is None and before is None:
                    continue
                row[name] = {
                    "old": before,
                    "new": now,
                    "delta": (
                        round(now - before, 4) if now is not None and before is not None else None
                    ),
                }
            deltas[f"{dimension}|{group}"] = row
    new_samples, old_samples = new.get("samples") or {}, old.get("samples") or {}
    regressions, progressions, rank_worse = [], [], []
    for key in sorted(set(new_samples) & set(old_samples)):
        now, before = new_samples[key], old_samples[key]
        if now.get("invalid") or before.get("invalid"):
            continue  # 题目无效（不计分）的不比
        lost, gained = [], []
        for label, getter in (("关键数值", _found), ("出处", _doc), ("公式", _formula)):
            a, b = getter(before), getter(now)
            if a is True and b is False:
                lost.append(label)
            elif a is False and b is True:
                gained.append(label)
        if not before.get("forbidden_hit") and now.get("forbidden_hit"):
            lost.append("新出现误导值")
        elif before.get("forbidden_hit") and now.get("forbidden_hit") is False:
            gained.append("误导值消失")
        entry = {
            "key": key,
            "id": now.get("id"),
            "interface": now.get("interface"),
            "variant": now.get("variant"),
            "query": now.get("query"),
            "old_found_rank": before.get("found_rank"),
            "new_found_rank": now.get("found_rank"),
            "diagnosis": now.get("diagnosis"),
        }
        if lost:
            regressions.append({**entry, "changes": lost})
        if gained:
            progressions.append({**entry, "changes": gained})
        if (
            _found(before)
            and _found(now)
            and (now.get("found_rank") or 0) > (before.get("found_rank") or 0)
        ):
            rank_worse.append(entry)
    old_golden = (old.get("run") or {}).get("golden_sha256")
    new_golden = (new.get("run") or {}).get("golden_sha256")
    return {
        "baseline_label": (old.get("run") or {}).get("label"),
        "baseline_started_at": (old.get("run") or {}).get("started_at"),
        "same_golden": bool(old_golden) and old_golden == new_golden,
        "metric_deltas": deltas,
        "regressions": regressions,
        "progressions": progressions,
        "rank_worse": rank_worse,
        "added": sorted(set(new_samples) - set(old_samples)),
        "removed": sorted(set(old_samples) - set(new_samples)),
    }


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------


def _pct(entry: dict | None, *, with_count: bool = True) -> str:
    if not entry or entry.get("value") is None:
        return "—"
    text = f"{entry['value'] * 100:.1f}%"
    if with_count and "num" in entry:
        text += f"（{entry['num']}/{entry['den']}）"
    return text


def _num(entry: dict | None) -> str:
    if not entry or entry.get("value") is None:
        return "—"
    return f"{entry['value']:.3f}"


def _ms(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value / 1000:.2f}s" if value >= 1000 else f"{value:.0f}ms"


def _md(cells: Iterable[Any]) -> str:
    return "| " + " | ".join(str(cell) for cell in cells) + " |"


def _short(interface: str | None) -> str:
    return SHORT_INTERFACE.get(str(interface), str(interface))


_TABLE_COLUMNS = (
    "分组",
    "样本",
    "第1条就对 found@1",
    "前K条找到 found@5",
    "含上下文 found@5",
    "不限出处 found@5",
    "出处 doc@5",
    "误导值率",
    "其中仅文档级提示",
    "公式完整率",
    "标准号齐全",
    "耗时 p50/p95",
    "出错",
)
_TABLE_HEAD = _md(_TABLE_COLUMNS)
_TABLE_RULE = "|" + "---|" * len(_TABLE_COLUMNS)


def _row(label: str, metrics: dict) -> str:
    latency = f"{_ms(metrics['latency_p50_ms'])}/{_ms(metrics['latency_p95_ms'])}"
    return _md(
        [
            label,
            metrics["samples"],
            _pct(metrics["found_at_1"]),
            _pct(metrics["found_at_5"]),
            _pct(metrics.get("found_with_parent_at_5")),
            _pct(metrics.get("found_any_doc_at_5")),
            _pct(metrics["doc_at_5"]),
            _pct(metrics["forbidden_rate"]),
            _pct(metrics.get("forbidden_doc_notice_rate")),
            _pct(metrics["formula_rate"]),
            _pct(metrics["provenance_standard_no"], with_count=False),
            latency,
            metrics["errors"],
        ]
    )


_DETAIL_COLUMNS = (
    "分组",
    "样本",
    "只在 parent_text 里（网页默认不显示）",
    "表格丢表头无法定位列 no_header",
    "列名缺失/对不上（不看列名能找到）",
    "误导值只有文档级提示",
    "上标丢失（6×107 这类）",
    "公式含上下文才完整",
)


def _detail_row(label: str, metrics: dict) -> str:
    formula_gap = None
    if metrics.get("formula_with_parent_rate") and metrics.get("formula_rate"):
        formula_gap = (metrics["formula_with_parent_rate"].get("num") or 0) - (
            metrics["formula_rate"].get("num") or 0
        )
    loose_gap = (metrics.get("loose_at_5") or {}).get("num", 0) - (
        metrics.get("found_at_5") or {}
    ).get("num", 0)
    return _md(
        [
            label,
            metrics["samples"],
            metrics.get("parent_only", 0),
            metrics.get("no_header", 0),
            max(0, loose_gap),
            (metrics.get("forbidden_doc_notice_rate") or {}).get("num", 0),
            metrics.get("superscript_lost", 0),
            "—" if formula_gap is None else formula_gap,
        ]
    )


_RAGAS_COLUMNS = (
    "分组",
    "RAGAS召回",
    "RAGAS精确",
    "RAGAS ID召回",
    "RAGAS ID精确",
    "召回（含上下文）",
    "精确（含上下文）",
)


def _ragas_row(label: str, metrics: dict) -> str:
    return _md(
        [
            label,
            _num(metrics.get("ragas_context_recall")),
            _num(metrics.get("ragas_context_precision")),
            _num(metrics.get("ragas_id_context_recall")),
            _num(metrics.get("ragas_id_context_precision")),
            _num(metrics.get("ragas_with_parent_context_recall")),
            _num(metrics.get("ragas_with_parent_context_precision")),
        ]
    )


def _split_label(key: str, names: dict | None = None) -> str:
    group, _, interface = key.partition("|")
    shown = f"{group} {names[group]}" if names and group in names else group
    return f"{shown} · {_short(interface)}"


def conclusions(scorecard: dict) -> list[str]:
    """给不懂编程的人看的三五句结论。"""
    run = scorecard.get("run") or {}
    overall = scorecard["groups"]["overall"]["all"]
    top_k = run.get("top_k", 5)
    interfaces = scorecard["groups"].get("interface") or {}
    names = "、".join(INTERFACE_NAMES.get(name, name) for name in interfaces) or "无"
    lines = [
        f"本次共测 {overall['questions']} 道题、{overall['samples']} 次检索"
        f"（每道题的主问法和改写问法都问；接口：{names}）。"
    ]
    invalid = scorecard.get("invalid_questions") or {}
    if invalid:
        lines.append(
            f"另有 {len(invalid)} 道题没通过“完美检索自检”（拿原文本身去判也判不对，或永远判对），"
            "列为“题目无效（不计分）”，不算进下面的任何比例，题目要先修。"
        )
    for name, metrics in interfaces.items():
        if not metrics["found_at_5"]["den"]:
            continue
        first = _pct(metrics["found_at_1"], with_count=False)
        within = _pct(metrics["found_at_5"], with_count=False)
        doc = _pct(metrics["doc_at_5"], with_count=False)
        lines.append(
            f"{INTERFACE_NAMES.get(name, name)}：关键数值第 1 条就给对（且出处是指定原件）"
            f"的占 {first}，"
            f"前 {top_k} 条里能找到的占 {within}；出处文件进前 {top_k} 条的占 {doc}。"
        )
        parent_only = metrics.get("parent_only", 0)
        if parent_only:
            lines.append(
                f"{INTERFACE_NAMES.get(name, name)}：另有 {parent_only} 次数值只在 parent_text"
                "（上下文）里，"
                "网页默认不显示，不算找到。"
            )
    forbidden = overall["forbidden_rate"]
    doc_notice = overall.get("forbidden_doc_notice_rate") or {}
    if forbidden["den"] and forbidden["num"]:
        lines.append(
            f"有 {forbidden['num']} 次检索把已被修改单改掉的旧值或解析粘连的错值当成正常数值给出"
            f"（占设了误导值的 {_pct(forbidden, with_count=False)}；"
            f"其中 {doc_notice.get('num', 0)} 次"
            "只有文档级的“有修改单”提示、该行本身没标），这类最容易让报告写错，应优先处理。"
        )
    elif forbidden["den"]:
        lines.append("没有发现把旧值、粘连值当成正常数值给出的情况。")
    formula = overall["formula_rate"]
    if formula["den"]:
        lines.append(
            "公式题里，式号、关键符号和“式中”说明都齐全的占 " f"{_pct(formula, with_count=False)}。"
        )
    diagnosis_counts: Counter = Counter()
    for counts in (scorecard.get("diagnoses") or {}).values():
        diagnosis_counts.update(counts)
    if diagnosis_counts:
        top = "；".join(f"{reason} {count} 次" for reason, count in diagnosis_counts.most_common(3))
        lines.append(f"没找对的主要原因：{top}。")
    lines.append(
        f"接口出错 {overall['errors']} 次（重试后仍失败的），"
        f"检索耗时中位数 {_ms(overall['latency_p50_ms'])}。"
    )
    comparison = scorecard.get("comparison")
    if comparison:
        label = comparison.get("baseline_label") or comparison.get("baseline_started_at") or "基线"
        note = "" if comparison.get("same_golden") else "（两次题库不完全相同，只比相同的问法）"
        lines.append(
            f"和上次（{label}）比：{len(comparison['regressions'])} 个问法退步、"
            f"{len(comparison['progressions'])} 个进步{note}。"
        )
    return lines


_EXPLANATIONS = (
    "found@1 / found@5：证据必须来自题目指定的原件（expected_docs）；"
    "物质名等锚点（key）和全部期望值"
    "出现在同一表格行或同一句话里；表格能解析出列名时，值必须落在对应列（如 PC-TWA 列）；"
    "分档物质的子项（铅尘/铅烟）要在同一子行，挤在一格里时顺序要对得上；"
    "表格丢了表头时，只有 1 个列的题才按整行判，2 个及以上列的判“无法定位列”（no_header）。",
    "HTTP 一路只用网页默认显示的正文/表格判 found；只在 parent_text（上下文）里才有的记为"
    "“含上下文 found@5”。“不限出处 found@5”不看文档是不是指定原件。",
    "数值比较：比较符（≤ ≥ < >）要一致，不带比较符的期望只认不带比较符的数；范围（1.05～1.20）"
    "只和范围相等；单位规范化后整体相等（3 m≠3 mm，90 d≠90 dB）；上标丢失的科学计数（6×107）"
    "仍算相等，但单独统计次数。",
    "出处 doc@5：前 K 条结果里有没有题目指定的原件文件。",
    "误导值率：设了误导值的题里，有多少次把旧值/粘连值与物质名绑在同一行（对应列）或同一句给出，"
    "且该行/该句附近没有写明修改单/已修订（或接口的 row_amendments 没标这一行）。只有文档级"
    "“有修改单”提示的照样算误导，另列“其中仅文档级提示”。",
    "公式完整率：式号原样（带括号）出现、必须出现的符号全在、“式中”变量说明至少一半在；"
    "HTTP 的 parent_text 里才齐全的单独统计。",
    "RAGAS：非 LLM 版本（字符串相似度，阈值 0.5），" + RAGAS_NOTE + "。每条结果先拆成表格行/句子，"
    "取与参考原文最像的一段再算；ID 指标按文档名计算（期望文档有两份时只找到一份记 0.5）。",
    "标准号齐全：返回结果里带 standard_no 的比例"
    "（lifecycle_status、amendment_notice 的比例见 scorecard.json）。",
    "题目无效（不计分）：运行前用每道题自己的参考原文造“完美检索结果”自检，判不对或永远判对的题"
    "不计入任何比例，单列出来待修。",
    "接口出错的检索按“没找到”计入命中率。",
)


def _golden_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return "、".join(str(part) for part in value)
    return str(value or "")


def render_markdown(
    scorecard: dict, items: Sequence[dict] | None = None, *, max_list: int = 60
) -> str:
    run = scorecard.get("run") or {}
    groups = scorecard["groups"]
    out: list[str] = [
        f"# 检索正确性评测成绩单：{run.get('label') or run.get('started_at', '')}",
        "",
        "## 结论",
        "",
    ]
    out.extend(f"- {line}" for line in conclusions(scorecard))
    out.append("")
    out.append(
        "运行信息："
        + "；".join(
            [
                f"{run.get('started_at', '')} → {run.get('finished_at', '')}",
                f"服务 {run.get('base_url', '')}",
                f"题库 {_golden_text(run.get('golden'))}（{run.get('n_questions', '?')} 题）",
                f"top_k={run.get('top_k')}，mode={run.get('mode')}，MCP detail={run.get('detail')}",
                f"RAGAS {run.get('ragas_version', '')}",
                f"LLM 指标：{run.get('llm_metrics', '未开启')}",
            ]
        )
        + "。"
    )
    for warning in run.get("warnings") or []:
        out.extend(["", f"> 注意：{warning}"])
    out.extend(["", "## 总体", "", _TABLE_HEAD, _TABLE_RULE])
    out.append(_row("全部（两路合计）", groups["overall"]["all"]))
    for name, metrics in groups.get("interface", {}).items():
        out.append(_row(INTERFACE_NAMES.get(name, name), metrics))
    out.append("")
    out.extend(["## 判分细节（没找对的原因分类、上标丢失等）", ""])
    out.extend([_md(_DETAIL_COLUMNS), "|" + "---|" * len(_DETAIL_COLUMNS)])
    out.append(_detail_row("全部（两路合计）", groups["overall"]["all"]))
    for name, metrics in groups.get("interface", {}).items():
        out.append(_detail_row(INTERFACE_NAMES.get(name, name), metrics))
    out.append("")
    doc_type_names = {"text": "文字版", "scan": "扫描件", "md": "Markdown"}
    variant_names = {"main": "主问法", "alt": "改写问法"}
    for title, dimension, names in (
        ("按题型（category）", "category", CATEGORY_NAMES),
        ("按文档（题目出处原件）", "document", None),
        ("按文档类型（doc_type）", "doc_type", doc_type_names),
        ("按难点标签（difficulty_tags）", "difficulty", None),
        ("按问法（main=主问法，alt=改写问法）", "variant", variant_names),
    ):
        rows = groups.get(dimension) or {}
        if not rows:
            continue
        shown = {key: metrics for key, metrics in rows.items() if metrics["samples"]}
        if not shown:
            continue
        out.extend([f"## {title}", "", _TABLE_HEAD, _TABLE_RULE])
        out.extend(_row(_split_label(key, names), metrics) for key, metrics in shown.items())
        out.append("")
    _render_negative(out, groups)
    _render_ragas(out, groups)
    _render_invalid(out, scorecard.get("invalid_questions") or {}, max_list)
    _render_stability(out, scorecard.get("stability") or {})
    comparison = scorecard.get("comparison")
    if comparison:
        _render_comparison(out, comparison, max_list)
    if items is not None:
        _render_failures(out, items, max_list)
        _render_forbidden(out, items, max_list)
    out.extend(["## 指标说明", ""])
    out.extend(f"- {line}" for line in _EXPLANATIONS)
    out.append("")
    return "\n".join(out)


def _render_ragas(out: list[str], groups: dict) -> None:
    out.extend(["## 参考指标（RAGAS）", "", f"RAGAS {RAGAS_NOTE}。", ""])
    out.extend([_md(_RAGAS_COLUMNS), "|" + "---|" * len(_RAGAS_COLUMNS)])
    out.append(_ragas_row("全部（两路合计）", groups["overall"]["all"]))
    for name, metrics in groups.get("interface", {}).items():
        out.append(_ragas_row(INTERFACE_NAMES.get(name, name), metrics))
    out.append("")


def _render_invalid(out: list[str], invalid: dict, max_list: int) -> None:
    if not invalid:
        return
    out.extend([f"## 题目无效（不计分）：{len(invalid)} 道", ""])
    out.append(
        "运行前的“完美检索自检”没通过：拿题目自己的参考原文去判也判不对，或者改错了值也判对。"
    )
    out.append("这些题不计入任何比例，先按原因改题（详见输出目录里的 selfcheck.json）。")
    out.append("")
    out.append(_md(["题号", "自检结果", "题型", "出处", "原因（前两条）"]))
    out.append("|---|---|---|---|---|")
    status_names = {"fail": "判不中", "insensitive": "不敏感（永远判对）"}
    for ident, entry in list(invalid.items())[:max_list]:
        reasons = [
            reason
            for reason in entry.get("reasons") or []
            if not reason.startswith(("HTTP：完美结果", "MCP：完美结果"))
        ] or list(entry.get("reasons") or [])
        out.append(
            _md(
                [
                    ident,
                    status_names.get(str(entry.get("status")), entry.get("status")),
                    CATEGORY_NAMES.get(str(entry.get("category")), entry.get("category")),
                    _cell(entry.get("source_doc"), 30),
                    _cell("；".join(reasons[:2]), 120),
                ]
            )
        )
    if len(invalid) > max_list:
        out.append(_md(["……", "", "", "", f"另有 {len(invalid) - max_list} 道，见 scorecard.json"]))
    out.append("")


def _score_text(value: float | None) -> str:
    return "—" if value is None else str(round(value, 4))


def _render_negative(out: list[str], groups: dict) -> None:
    rows = [
        (name, metrics["negative"])
        for name, metrics in (groups.get("interface") or {}).items()
        if metrics.get("negative")
    ]
    if not rows:
        return
    out.extend(["## 反例题（库里没有的内容，只统计）", ""])
    out.append(
        _md(["接口", "样本", "有返回结果", "最高分均值", "最高分最大", "结果里出现问句中的标准号"])
    )
    out.append("|---|---|---|---|---|---|")
    for name, neg in rows:
        out.append(
            _md(
                [
                    INTERFACE_NAMES.get(name, name),
                    neg["samples"],
                    neg["with_results"],
                    _score_text(neg["mean_top_score"]),
                    _score_text(neg["max_top_score"]),
                    neg["standard_echoed"],
                ]
            )
        )
    out.append("")


def _render_stability(out: list[str], data: dict) -> None:
    if not data:
        return
    out.extend(["## 稳定性", ""])
    out.append(
        _md(
            [
                "接口",
                "调用",
                "成功",
                "失败（按类别）",
                "重试次数",
                "降级返回",
                "耗时 p50",
                "p95",
                "最长",
            ]
        )
    )
    out.append("|---|---|---|---|---|---|---|---|---|")
    for name, row in data.items():
        errors = "、".join(f"{key} {value}" for key, value in row["errors"].items()) or "0"
        out.append(
            _md(
                [
                    INTERFACE_NAMES.get(name, name),
                    row["calls"],
                    row["ok"],
                    errors,
                    row["retries"],
                    row["degraded"],
                    _ms(row["latency_p50_ms"]),
                    _ms(row["latency_p95_ms"]),
                    _ms(row["latency_max_ms"]),
                ]
            )
        )
    out.append("")


_DELTA_NAMES = {
    "found_at_1": "found@1",
    "found_at_5": "found@5",
    "found_with_parent_at_5": "含上下文 found@5",
    "found_any_doc_at_5": "不限出处 found@5",
    "doc_at_5": "出处 doc@5",
    "forbidden_rate": "误导值率",
    "forbidden_doc_notice_rate": "误导值（仅文档级提示）",
    "formula_rate": "公式完整率",
    "formula_with_parent_rate": "公式完整率（含上下文）",
    "no_header": "丢表头无法定位列（次）",
    "superscript_lost": "上标丢失（次）",
    "ragas_context_recall": "RAGAS 召回",
    "ragas_context_precision": "RAGAS 精确",
    "ragas_id_context_recall": "RAGAS ID 召回",
    "ragas_id_context_precision": "RAGAS ID 精确",
    "provenance_standard_no": "标准号齐全",
    "errors": "出错数",
    "latency_p50_ms": "耗时 p50（ms）",
    "latency_p95_ms": "耗时 p95（ms）",
}
_COUNT_METRICS = {"errors", "latency_p50_ms", "latency_p95_ms", "no_header", "superscript_lost"}


def _fmt_delta(name: str, entry: dict) -> tuple[str, str, str, str]:
    def fmt(value: float | None) -> str:
        if value is None:
            return "—"
        if name in _COUNT_METRICS:
            return f"{value:.0f}"
        if name.startswith("ragas_"):
            return f"{value:.3f}"
        return f"{value * 100:.1f}%"

    delta = entry.get("delta")
    if delta is None:
        return fmt(entry.get("old")), fmt(entry.get("new")), "—", ""
    if name in _COUNT_METRICS:
        shown = f"{delta:+.0f}"
    elif name.startswith("ragas_"):
        shown = f"{delta:+.3f}"
    else:
        shown = f"{delta * 100:+.1f} 个百分点"
    better = delta < 0 if name in LOWER_IS_BETTER else delta > 0
    verdict = "变好" if delta and better else ("变差" if delta else "持平")
    return fmt(entry.get("old")), fmt(entry.get("new")), shown, verdict


def _render_comparison(out: list[str], comparison: dict, max_list: int) -> None:
    out.extend(["## 与上次对比", ""])
    label = comparison.get("baseline_label") or comparison.get("baseline_started_at") or "基线"
    same = comparison.get("same_golden")
    out.append(f"基线：{label}。" + ("" if same else "两次题库不同，只比相同的问法。"))
    out.append("")
    for group_key, row in comparison.get("metric_deltas", {}).items():
        dimension, _, group = group_key.partition("|")
        title = "全部" if dimension == "overall" else INTERFACE_NAMES.get(group, group)
        out.extend([f"### 指标变化：{title}", "", "| 指标 | 上次 | 本次 | 变化 | 判断 |"])
        out.append("|---|---|---|---|---|")
        for name, entry in row.items():
            out.append(_md([_DELTA_NAMES.get(name, name), *_fmt_delta(name, entry)]))
        out.append("")
    for title, key in (
        ("退步的题（原来对，现在错）", "regressions"),
        ("进步的题（原来错，现在对）", "progressions"),
    ):
        entries = comparison.get(key) or []
        out.extend([f"### {title}：{len(entries)} 个问法", ""])
        if entries:
            out.append(_md(["题号", "接口", "问法", "变化", "名次（上次→本次）", "本次诊断"]))
            out.append("|---|---|---|---|---|---|")
            for entry in entries[:max_list]:
                ranks = f"{entry.get('old_found_rank') or '—'}→{entry.get('new_found_rank') or '—'}"
                out.append(
                    _md(
                        [
                            entry["id"],
                            _short(entry["interface"]),
                            f"{entry['variant']}：{_cell(entry.get('query'))}",
                            "、".join(entry["changes"]),
                            ranks,
                            _cell(entry.get("diagnosis")),
                        ]
                    )
                )
            if len(entries) > max_list:
                out.append(
                    _md(
                        [
                            "……",
                            "",
                            f"另有 {len(entries) - max_list} 个，见 scorecard.json",
                            "",
                            "",
                            "",
                        ]
                    )
                )
        out.append("")
    worse = comparison.get("rank_worse") or []
    if worse:
        out.append(
            f"名次变差但仍能找到的问法：{len(worse)} 个"
            "（见 scorecard.json 的 comparison.rank_worse）。"
        )
        out.append("")
    added, removed = comparison.get("added") or [], comparison.get("removed") or []
    if added or removed:
        out.extend([f"新增问法 {len(added)} 个，删除问法 {len(removed)} 个。", ""])


def _cell(text: Any, limit: int = 60) -> str:
    value = str(text or "").replace("|", "\\|").replace("\n", " ")
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _render_failures(out: list[str], items: Sequence[dict], max_list: int) -> None:
    failures = [
        item
        for item in scored(items)
        if item.get("found_applicable") and item.get("found_rank") is None
    ]
    out.extend([f"## 本次没找对的问法：{len(failures)} 个", ""])
    if failures:
        out.append(_md(["题号", "接口", "问法", "题型", "诊断", "第 1 条结果"]))
        out.append("|---|---|---|---|---|---|")
        for item in failures[:max_list]:
            top = (item.get("top_docs") or [None])[0]
            top_text = (
                f"{top.get('document', '')} 第{top.get('pages', '')}页" if top else "（无结果）"
            )
            out.append(
                _md(
                    [
                        item["id"],
                        _short(item["interface"]),
                        f"{item['variant']}：{_cell(item.get('query'))}",
                        item.get("category"),
                        _cell(item.get("diagnosis")),
                        _cell(top_text, 40),
                    ]
                )
            )
        if len(failures) > max_list:
            out.append(
                _md(["……", "", f"另有 {len(failures) - max_list} 个，见 items.jsonl", "", "", ""])
            )
    out.append("")


def _render_forbidden(out: list[str], items: Sequence[dict], max_list: int) -> None:
    rows = [
        (item, hit)
        for item in scored(items)
        for hit in (item.get("forbidden_hits") or [])
        if not hit.get("annotated")
    ]
    if not rows:
        return
    out.extend([f"## 误导值明细（该行/该句没有修改单标注）：{len(rows)} 处", ""])
    out.append(
        _md(["题号", "接口", "问法", "名次", "文档", "列/子项", "误导值", "文档级提示", "原文片段"])
    )
    out.append("|---|---|---|---|---|---|---|---|---|")
    for item, hit in rows[:max_list]:
        out.append(
            _md(
                [
                    item["id"],
                    _short(item["interface"]),
                    item["variant"],
                    hit.get("rank"),
                    _cell(hit.get("document"), 30),
                    _cell(hit.get("field"), 20),
                    _cell(hit.get("value"), 20),
                    _cell(hit.get("doc_notice") or "无", 20),
                    _cell(hit.get("text"), 60),
                ]
            )
        )
    out.append("")
