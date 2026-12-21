"""rag_eval.scorecard：汇总、对比、中文成绩单。"""

from __future__ import annotations

from rag_eval.scorecard import build_scorecard, compare, group_metrics, percentile, render_markdown


def item(key: str, **overrides) -> dict:
    ident, interface, variant = key.split("#")
    base = {
        "key": key,
        "id": ident,
        "interface": interface,
        "variant": variant,
        "variant_type": "main" if variant == "q" else "alt",
        "category": "limit_value",
        "doc_type": "text",
        "difficulty_tags": ["multi_header"],
        "query": f"{ident} 的问法 {variant}",
        "ok": True,
        "error": None,
        "latency_ms": 100.0,
        "retried_errors": [],
        "degraded": False,
        "found_applicable": True,
        "found_rank": 1,
        "loose_rank": 1,
        "doc_applicable": True,
        "doc_rank": 1,
        "forbidden_applicable": True,
        "forbidden_hit": False,
        "forbidden_hits": [],
        "formula_applicable": False,
        "formula_rank": None,
        "diagnosis": "命中",
        "provenance": {
            "results": 5,
            "with_standard_no": 1,
            "with_lifecycle_status": 5,
            "with_amendment_notice": 0,
        },
        "ragas": {
            "context_recall": 1.0,
            "context_precision": 0.5,
            "id_context_recall": 1.0,
            "id_context_precision": 0.2,
        },
        "top_docs": [{"rank": 1, "document": "GBZ2.1规范.pdf", "pages": "7-8"}],
    }
    base.update(overrides)
    return base


def sample_items() -> list[dict]:
    return [
        item("g1-a#api#q"),
        item(
            "g1-a#mcp#q",
            found_rank=None,
            loose_rank=1,
            diagnosis="目标行在，但列名缺失或对不上（分不清是哪一列的值）",
        ),
        item("g1-b#api#q", found_rank=3, latency_ms=300.0, category="tiered_limit"),
        item(
            "g1-b#mcp#q",
            found_rank=None,
            loose_rank=None,
            forbidden_hit=True,
            forbidden_hits=[
                {
                    "rank": 1,
                    "document": "GBZ2.1规范.pdf",
                    "field": "PC-TWA",
                    "value": "0.050.03",
                    "annotated": False,
                    "text": "224 | 铅尘铅烟 | 0.050.03",
                }
            ],
            diagnosis="目标行/句在，但数值不对或缺失",
            category="tiered_limit",
        ),
        item(
            "g1-c#api#q",
            ok=False,
            error="timeout",
            latency_ms=None,
            found_rank=None,
            loose_rank=None,
            doc_rank=None,
            diagnosis="接口出错：timeout",
        ),
        item(
            "g1-neg#api#q",
            category="negative",
            found_applicable=False,
            doc_applicable=False,
            forbidden_applicable=False,
            ragas=None,
            negative={"result_count": 5, "top_score": 0.03, "standard_echoed": False},
            diagnosis="（反例题，只统计不判对错）",
        ),
    ]


def test_percentile_and_group_metrics() -> None:
    assert percentile([100, 200, 300, 400], 0.5) == 250.0
    assert percentile([5], 0.95) == 5.0 and percentile([], 0.5) is None
    metrics = group_metrics(sample_items())
    assert metrics["samples"] == 6 and metrics["questions"] == 4
    assert metrics["found_at_1"] == {"value": 0.2, "num": 1, "den": 5}
    assert metrics["found_at_5"]["num"] == 2
    assert metrics["forbidden_rate"]["num"] == 1
    assert metrics["errors"] == 1
    assert metrics["provenance_standard_no"]["value"] == 0.2
    assert metrics["ragas_context_precision"]["value"] == 0.5
    assert metrics["negative"]["samples"] == 1 and metrics["negative"]["mean_top_score"] == 0.03


def test_scorecard_groups_and_markdown() -> None:
    scorecard = build_scorecard(sample_items(), {"label": "测试", "top_k": 5, "started_at": "t0"})
    assert set(scorecard["groups"]["interface"]) == {"api", "mcp"}
    assert "tiered_limit|mcp" in scorecard["groups"]["category"]
    assert "multi_header|api" in scorecard["groups"]["difficulty"]
    assert scorecard["stability"]["api"]["errors"] == {"timeout": 1}
    assert scorecard["samples"]["g1-b#api#q"]["found_rank"] == 3
    markdown = render_markdown(scorecard, sample_items())
    for heading in (
        "## 结论",
        "## 总体",
        "## 按题型（category）",
        "## 按文档类型（doc_type）",
        "## 按难点标签（difficulty_tags）",
        "## 稳定性",
        "## 本次没找对的问法",
        "## 误导值明细",
        "## 指标说明",
    ):
        assert heading in markdown, heading
    assert "MCP（Claude 拿到的）：关键数值第 1 条就给对（且出处是指定原件）的占 0.0%" in markdown
    assert "有 1 次检索把已被修改单改掉的旧值或解析粘连的错值当成正常数值给出" in markdown
    assert "0.050.03" in markdown


def test_compare_lists_regressions_and_progressions() -> None:
    old = build_scorecard(sample_items(), {"label": "上次", "golden_sha256": "abc"})
    new_items = sample_items()
    new_items[0] = item(
        "g1-a#api#q", found_rank=None, loose_rank=None, diagnosis="出处文件没进前几条"
    )
    new_items[1] = item("g1-a#mcp#q", found_rank=2)
    new_items.append(item("g1-d#api#q"))
    new = build_scorecard(new_items, {"label": "本次", "golden_sha256": "abc"}, old)
    comparison = new["comparison"]
    assert comparison["same_golden"] is True
    assert [entry["key"] for entry in comparison["regressions"]] == ["g1-a#api#q"]
    assert comparison["regressions"][0]["changes"] == ["关键数值"]
    assert [entry["key"] for entry in comparison["progressions"]] == ["g1-a#mcp#q"]
    assert comparison["added"] == ["g1-d#api#q"]
    deltas = comparison["metric_deltas"]["interface|api"]["found_at_1"]
    assert deltas["old"] == 0.3333 and deltas["new"] == 0.25
    markdown = render_markdown(new, new_items)
    assert "## 与上次对比" in markdown and "1 个问法退步、1 个进步" in markdown
    assert compare(new, {"samples": {}, "groups": {}})["regressions"] == []


def test_invalid_questions_documents_ragas_section_and_new_stats() -> None:
    from rag_eval.scorecard import CATEGORY_NAMES

    items = sample_items()
    items[0] = item("g1-a#api#q", source_doc="GBZ2.1规范.pdf", superscript_lost=1)
    items[1] = item(
        "g1-a#mcp#q",
        source_doc="GBZ2.1规范.pdf",
        found_rank=None,
        loose_rank=1,
        reason="no_header",
        diagnosis="表格没有表头（续表丢表头），题目有多个列，无法定位列",
    )
    items.append(
        item(
            "g3-fmt#api#q",
            category="format",
            source_doc="GBZT 196—2025.pdf",
            found_rank=None,
            found_with_parent_rank=2,
            reason="parent_only",
            forbidden_hit=True,
            forbidden_hit_doc_notice=True,
            forbidden_hits=[
                {
                    "rank": 1,
                    "document": "GBZT 196—2025.pdf",
                    "field": "PC-TWA",
                    "value": "6",
                    "annotated": False,
                    "doc_notice": "amendment_notice",
                    "text": "苯 6",
                }
            ],
        )
    )
    items.append(
        item(
            "g3-bad#api#q",
            invalid=True,
            invalid_status="fail",
            invalid_reasons=["expect[0]「分档界限」=85 dB：比较符不一致：原文是「≥85」"],
            source_doc="GBZ 188—2025.pdf",
            found_rank=None,
        )
    )
    metrics = group_metrics(items)
    assert metrics["invalid_samples"] == 1 and metrics["samples"] == len(items) - 1
    assert metrics["no_header"] == 1 and metrics["parent_only"] == 1
    assert metrics["found_with_parent_at_5"]["num"] == 1  # 只有 g3-fmt 记了 found_with_parent
    assert metrics["forbidden_doc_notice_rate"]["num"] == 1
    assert metrics["superscript_lost"] == 1
    card = build_scorecard(items, {"label": "x", "top_k": 5})
    assert set(card["invalid_questions"]) == {"g3-bad"}
    assert "GBZ2.1规范.pdf|api" in card["groups"]["document"]
    assert card["groups"]["document"]["GBZ 188—2025.pdf|api"]["samples"] == 0  # 无效题不计分
    markdown = render_markdown(card, items)
    assert "## 题目无效（不计分）：1 道" in markdown and "比较符不一致" in markdown
    assert "## 按文档（题目出处原件）" in markdown
    assert "## 参考指标（RAGAS）\n\nRAGAS 只作参考、不作验收" in markdown
    head = markdown.split("## 总体", 1)[1].split("\n\n", 2)[1].splitlines()[0]
    assert "RAGAS" not in head and "含上下文 found@5" in head
    assert "## 判分细节" in markdown and "no_header" in markdown
    assert CATEGORY_NAMES["format"] == "报告编写格式" and "format 报告编写格式" in markdown
    assert "上传格式" not in markdown
    # 题目无效的样本不参与与基线的对比
    new_card = build_scorecard(items, {"label": "y"}, card)
    assert all(entry["id"] != "g3-bad" for entry in new_card["comparison"]["regressions"])
