"""rag_eval.ragas_metrics：RAGAS 0.4.4 非 LLM 指标包装（不联网、不写用户目录）。"""

from __future__ import annotations

import os

import pytest
from rag_eval_samples import api_data, api_item, gbz21_table, golden

from rag_eval.matching import results_from_api
from rag_eval.ragas_metrics import (
    DEFAULT_LLM_MODEL,
    build_inputs,
    llm_metrics_status,
    ragas_version,
    score_inputs,
    score_inputs_sync,
)

pytest.importorskip("ragas")

BENZENE = dict(
    expected_docs=["GBZ2.1规范.pdf", "GBZ2.1修改单（第1号）.pdf"],
    reference_contexts=["12 | 苯 | Benzene | 71-43-2 | — | 6 | 10 | 头晕、头痛；白血病 | 皮，G1"],
)


def test_whole_table_needs_row_projection() -> None:
    results = results_from_api(
        api_data(api_item(table=gbz21_table()), api_item("无关文件.pdf", text="与本题无关的条文。"))
    )
    inputs = build_inputs(results, golden(**BENZENE))
    assert len(inputs.precision_contexts) == 2  # 每条结果一个名次
    assert inputs.precision_contexts[0].startswith("12 | 苯 | benzene")
    scores = score_inputs_sync(inputs)
    assert scores["context_recall"] == 1.0
    assert scores["context_precision"] == pytest.approx(1.0, abs=1e-6)
    # 直接拿整张表算：RAGAS 的整串编辑距离相似度接近 0，这正是要先投影到行的原因
    assert scores["raw_context_recall"] == 0.0
    # 期望两份文档只找到一份：RAGAS 的 ID 召回记 0.5；检索到的两份里一份相关：ID 精确 0.5
    assert scores["id_context_recall"] == 0.5
    assert scores["id_context_precision"] == 0.5


def test_irrelevant_first_result_lowers_precision() -> None:
    results = results_from_api(
        api_data(api_item("无关文件.pdf", text="与本题无关的条文。"), api_item(table=gbz21_table()))
    )
    scores = score_inputs_sync(build_inputs(results, golden(**BENZENE)))
    assert scores["context_recall"] == 1.0
    assert scores["context_precision"] == pytest.approx(0.5, abs=1e-6)


def test_no_results_and_negative() -> None:
    empty = score_inputs_sync(build_inputs([], golden(**BENZENE)))
    assert empty["context_recall"] == 0.0 and empty["context_precision"] == 0.0
    assert empty["id_context_recall"] == 0.0
    negative = golden(
        id="g1-neg",
        category="negative",
        expected_docs=[],
        reference_contexts=[],
        expect=[],
        key=None,
        answer="库中无此内容",
    )
    results = results_from_api(api_data(api_item(text="x")))
    scores = score_inputs_sync(build_inputs(results, negative))
    assert all(value is None for value in scores.values())


async def test_async_scoring_inside_event_loop() -> None:
    results = results_from_api(api_data(api_item(table=gbz21_table())))
    inputs = build_inputs(results, golden(**BENZENE))
    scores = await score_inputs(inputs)
    assert scores["context_recall"] == 1.0
    assert score_inputs_sync(inputs)["context_recall"] == 1.0  # 已在事件循环里也能同步调用


def test_tracking_disabled_and_no_user_dir_written() -> None:
    assert ragas_version().startswith("0.4")
    from ragas import _analytics

    assert os.environ.get("RAGAS_DO_NOT_TRACK") == "true"
    assert _analytics.do_not_track() is True
    user_id = _analytics.get_userid()
    assert user_id.startswith("anonymous-")  # 没有去用户目录读写 uuid.json


def test_llm_metrics_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RAGAS_LLM", raising=False)
    enabled, reason = llm_metrics_status()
    assert not enabled and "RAGAS_LLM=anthropic" in reason
    monkeypatch.setenv("RAGAS_LLM", "anthropic")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    enabled, reason = llm_metrics_status()
    assert not enabled and "ANTHROPIC_API_KEY" in reason
    monkeypatch.setenv("RAGAS_LLM", "openai")
    assert not llm_metrics_status()[0]
    assert DEFAULT_LLM_MODEL == "claude-opus-5-5"


def test_ragas_visible_vs_with_parent_and_reference_projection() -> None:
    item = golden(
        expected_docs=["GBZ2.1规范.pdf"],
        reference_contexts=[
            "表1 序号12 | 苯 | Benzene | CAS号 71-43-2 | MAC ― | PC-TWA 6 | PC-STEL 10"
        ],
    )
    hidden = api_item(text="见表1。", parent_text="12 | 苯 | Benzene | 71-43-2 | — | 6 | 10")
    results = results_from_api(api_data(hidden))
    visible = build_inputs(results, item)
    with_parent = build_inputs(results, item, include_parent=True)
    # 参考原文先去掉“CAS号 ”“PC-TWA ”这类标注，投影成知识库表格行的形状
    assert visible.reference_contexts == ["12 | 苯 | benzene | 71-43-2 | - | 6 | 10"]
    assert score_inputs_sync(visible)["context_recall"] == 0.0
    assert score_inputs_sync(with_parent)["context_recall"] == 1.0
