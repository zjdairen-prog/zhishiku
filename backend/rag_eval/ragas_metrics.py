"""RAGAS 0.4.4 检索指标的包装（默认只用不调大模型、不联网的 4 个指标）。

用到的指标（RAGAS 0.4.4 里从 ``ragas.metrics`` 导入会有弃用提示，这里直接从实现模块导入，
类和算法完全相同）：

- NonLLMContextRecall：每条参考原文，看检索内容里有没有字符串相似度 > 0.5 的片段，取比例。
- NonLLMContextPrecisionWithReference：按名次，每条检索内容与参考原文相似度 ≥ 0.5 算相关，
  算平均精度（相关的排得越靠前分越高）。
- IDBasedContextRecall / IDBasedContextPrecision：拿文档名（规范化后）当 ID，
  与题库 expected_docs 比较。注意 RAGAS 的 ID 召回是“期望文档里有几成被找到”，
  题库里列了正文和修改单两份时，只找到一份记 0.5；“命中任一即算”的口径看 doc@5。

为什么不直接把整段返回文字交给 RAGAS：RAGAS 的非 LLM 相似度是整串编辑距离，
一张 300 行的表即使包含答案那一行，和一行参考原文的相似度也接近 0（已实测）。
所以每条结果先拆成证据单元（表格行/句子），取与参考原文最像的那个单元交给 RAGAS：

- 精确率：每条结果取一个“最像的单元”，保持“一条结果一个名次”；
- 召回率：每条参考原文在每条结果里各取一个最像的单元；
- 同时保留“整段原样”的分数（raw_*）供对照，成绩单不展示。
- 默认只用网页/MCP 默认显示的内容；HTTP 的 parent_text 另算一份（ragas_with_parent）。
- RAGAS 只作参考、不作验收：验收看 found / 误导值 / 公式。

两边比对前都做同样的规范化（全角转半角、横线统一、上下标拍扁、空白合一）；参考原文先投影成
知识库返回的形状（rag_eval.references.reference_texts：表格行只留单元格值，表头行/表题不算）。

RAGAS 默认会往外网上报用量；本模块在导入 RAGAS 之前强制设置 RAGAS_DO_NOT_TRACK=true。

LLM 类指标（LLMContextRecall、LLMContextPrecisionWithReference，用题库 answer 作参考）
只在同时满足以下条件时启用，默认关闭：设置 RAGAS_LLM=anthropic、设置 ANTHROPIC_API_KEY
（或 ANTHROPIC_AUTH_TOKEN）、本机装有 anthropic 包。模型名默认 claude-opus-5-5，可用
RAGAS_LLM_MODEL 覆盖。开启后会把检索到的原文发给 Anthropic API 并产生费用。
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import threading
import warnings
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from rapidfuzz.distance import Levenshtein

from rag_eval.matching import Result, canonical_doc_id, doc_key
from rag_eval.numbers import similarity_form
from rag_eval.references import reference_texts
from rag_eval.schema import GoldenItem

DEFAULT_LLM_MODEL = "claude-opus-5-5"
_IMPORT_LOCK = threading.Lock()
_RAGAS: dict[str, Any] = {}


def _no_user_dir(*_args: Any, **_kwargs: Any) -> str:
    raise OSError("rag_eval: RAGAS 用量事件不需要用户目录")


def _disable_tracking() -> None:
    """关掉 RAGAS 的用量上报，并且不让它往用户目录写东西。

    RAGAS 每算一次分都会生成一条用量事件，事件的 user_id 默认值会在用户数据目录
    （Windows 上是 C:\\Users\\<用户>\\AppData\\Local\\ragas）写一个 uuid.json。
    这里让它拿不到目录，退回内存里的匿名 ID：既不上报，也不写 C 盘。
    RAGAS 内部结构变化时这两步静默跳过，不影响算分。
    """
    os.environ["RAGAS_DO_NOT_TRACK"] = "true"
    with contextlib.suppress(Exception):
        from ragas import _analytics

        _analytics.do_not_track.cache_clear()
        _analytics.user_data_dir = _no_user_dir


def _ragas() -> dict[str, Any]:
    """延迟导入 RAGAS（导入约需 5 秒），并缓存指标实例。"""
    with _IMPORT_LOCK:
        if _RAGAS:
            return _RAGAS
        os.environ["RAGAS_DO_NOT_TRACK"] = "true"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import ragas
            from ragas import SingleTurnSample
            from ragas.metrics._context_precision import (
                IDBasedContextPrecision,
                NonLLMContextPrecisionWithReference,
            )
            from ragas.metrics._context_recall import (
                IDBasedContextRecall,
                NonLLMContextRecall,
            )
        _disable_tracking()
        _RAGAS.update(
            version=getattr(ragas, "__version__", "unknown"),
            Sample=SingleTurnSample,
            recall=NonLLMContextRecall(),
            precision=NonLLMContextPrecisionWithReference(),
            id_recall=IDBasedContextRecall(),
            id_precision=IDBasedContextPrecision(),
        )
        return _RAGAS


def ragas_version() -> str:
    try:
        return str(_ragas()["version"])
    except Exception as exc:  # noqa: BLE001
        return f"unavailable: {type(exc).__name__}"


@dataclass
class RagasInputs:
    reference_contexts: list[str] = field(default_factory=list)
    recall_contexts: list[str] = field(default_factory=list)
    precision_contexts: list[str] = field(default_factory=list)
    raw_contexts: list[str] = field(default_factory=list)
    retrieved_ids: list[str] = field(default_factory=list)
    reference_ids: list[str] = field(default_factory=list)
    n_results: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


def _similarity(left: str, right: str) -> float:
    return float(Levenshtein.normalized_similarity(left, right))


def _candidates(result: Result, include_parent: bool = False) -> list[str]:
    units = result.units_for(include_parent)
    texts = [similarity_form(unit.text) for unit in units if unit.text.strip()]
    texts = [text for text in texts if text]
    if not texts:
        whole = similarity_form(result.display_text())
        texts = [whole] if whole else []
    return texts


def build_inputs(
    results: Sequence[Result],
    item: GoldenItem,
    doc_ids: dict[str, str] | None = None,
    *,
    include_parent: bool = False,
) -> RagasInputs:
    """把检索结果整理成 RAGAS 的输入（见模块说明里的“证据单元投影”）。

    默认只用网页/MCP 默认显示的内容（不含 HTTP 的 parent_text）；include_parent=True 时把
    parent_text 也算进去（成绩单里单独记为“含上下文”）。
    """
    # 参考原文先投影成知识库返回的形状（去掉“MAC ”“列名路径/”这类标注，表头行/表题不算），
    # 否则带标注的参考原文和知识库的表格行字符串相似度偏低。
    references = [similarity_form(text) for text in reference_texts(item.reference_contexts)]
    references = [text for text in references if text]
    inputs = RagasInputs(
        reference_contexts=references,
        reference_ids=[doc_key(name) for name in item.expected_docs if doc_key(name)],
        n_results=len(results),
    )
    for result in results:
        inputs.retrieved_ids.append(canonical_doc_id(result, item.expected_docs, doc_ids or {}))
        whole = similarity_form(result.display_text())
        inputs.raw_contexts.append(whole)
        candidates = _candidates(result, include_parent)
        if not references or not candidates:
            # 空结果也占一个名次（相似度为 0），保证精确率按名次计算不错位。
            inputs.precision_contexts.append(candidates[0] if candidates else "")
            continue
        best_text, best_score = candidates[0], -1.0
        for reference in references:
            local = max(candidates, key=lambda text, ref=reference: _similarity(text, ref))
            score = _similarity(local, reference)
            if local not in inputs.recall_contexts:
                inputs.recall_contexts.append(local)
            if score > best_score:
                best_text, best_score = local, score
        inputs.precision_contexts.append(best_text)
    return inputs


def _clean(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(number) else round(number, 4)


async def score_inputs(inputs: RagasInputs) -> dict[str, float | None]:
    """计算四个非 LLM 指标（另附整段原样的两个对照分）。不调用任何网络服务。"""
    lib = _ragas()
    sample_cls = lib["Sample"]
    scores: dict[str, float | None] = {
        "context_recall": None,
        "context_precision": None,
        "id_context_recall": None,
        "id_context_precision": None,
        "raw_context_recall": None,
        "raw_context_precision": None,
    }
    if inputs.reference_contexts:
        if inputs.n_results == 0:
            scores.update(
                context_recall=0.0,
                context_precision=0.0,
                raw_context_recall=0.0,
                raw_context_precision=0.0,
            )
        else:
            for prefix, recall_ctx, precision_ctx in (
                ("", inputs.recall_contexts, inputs.precision_contexts),
                ("raw_", inputs.raw_contexts, inputs.raw_contexts),
            ):
                if recall_ctx:
                    recall_sample = sample_cls(
                        retrieved_contexts=list(recall_ctx),
                        reference_contexts=list(inputs.reference_contexts),
                    )
                    scores[f"{prefix}context_recall"] = _clean(
                        await lib["recall"].single_turn_ascore(recall_sample)
                    )
                else:
                    scores[f"{prefix}context_recall"] = 0.0
                if precision_ctx:
                    precision_sample = sample_cls(
                        retrieved_contexts=list(precision_ctx),
                        reference_contexts=list(inputs.reference_contexts),
                    )
                    scores[f"{prefix}context_precision"] = _clean(
                        await lib["precision"].single_turn_ascore(precision_sample)
                    )
                else:
                    scores[f"{prefix}context_precision"] = 0.0
    if inputs.reference_ids:
        if not inputs.retrieved_ids:
            scores.update(id_context_recall=0.0, id_context_precision=0.0)
        else:
            id_sample = sample_cls(
                retrieved_context_ids=list(inputs.retrieved_ids),
                reference_context_ids=list(inputs.reference_ids),
            )
            scores["id_context_recall"] = _clean(
                await lib["id_recall"].single_turn_ascore(id_sample)
            )
            scores["id_context_precision"] = _clean(
                await lib["id_precision"].single_turn_ascore(id_sample)
            )
    return scores


def score_inputs_sync(inputs: RagasInputs) -> dict[str, float | None]:
    """同步版本：没有事件循环时直接 asyncio.run；已在事件循环里时放到子线程跑。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(score_inputs(inputs))
    box: dict[str, Any] = {}

    def runner() -> None:
        box["value"] = asyncio.run(score_inputs(inputs))

    thread = threading.Thread(target=runner)
    thread.start()
    thread.join()
    return box["value"]


# ---------------------------------------------------------------------------
# 可选：LLM 类指标（默认关闭）
# ---------------------------------------------------------------------------


def llm_metrics_status() -> tuple[bool, str]:
    flag = os.environ.get("RAGAS_LLM", "").strip().lower()
    if not flag:
        return False, "未开启（设置 RAGAS_LLM=anthropic 才启用）"
    if flag != "anthropic":
        return False, f"RAGAS_LLM={flag} 不支持，只支持 anthropic"
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        return False, "已设置 RAGAS_LLM=anthropic，但缺少 ANTHROPIC_API_KEY 环境变量"
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False, "缺少 anthropic 包（本机未安装，评测程序不会自动安装）"
    model = os.environ.get("RAGAS_LLM_MODEL", "").strip() or DEFAULT_LLM_MODEL
    return True, f"anthropic:{model}"


class LlmScorer:
    """LLMContextRecall + LLMContextPrecisionWithReference，参考答案用题库的 answer。"""

    def __init__(self) -> None:
        enabled, detail = llm_metrics_status()
        if not enabled:
            raise RuntimeError(detail)
        import anthropic
        from ragas.llms import llm_factory
        from ragas.metrics._context_precision import LLMContextPrecisionWithReference
        from ragas.metrics._context_recall import LLMContextRecall

        model = os.environ.get("RAGAS_LLM_MODEL", "").strip() or DEFAULT_LLM_MODEL
        # RAGAS 0.4.4 对 anthropic 走 JSON 模式、不发送 temperature，适配当前 Claude 模型。
        llm = llm_factory(
            model, provider="anthropic", client=anthropic.AsyncAnthropic(), max_tokens=16000
        )
        self.model = model
        self.recall = LLMContextRecall(llm=llm)
        self.precision = LLMContextPrecisionWithReference(llm=llm)
        self.sample_cls = _ragas()["Sample"]

    async def score(self, item: GoldenItem, query: str, contexts: Sequence[str]) -> dict:
        if item.is_negative or not contexts:
            return {"llm_context_recall": None, "llm_context_precision": None}
        sample = self.sample_cls(
            user_input=query, retrieved_contexts=list(contexts), reference=item.answer
        )
        out: dict[str, float | None] = {}
        for name, metric in (
            ("llm_context_recall", self.recall),
            ("llm_context_precision", self.precision),
        ):
            try:
                out[name] = _clean(await metric.single_turn_ascore(sample))
            except Exception:  # noqa: BLE001 - 可选指标，失败只记空值
                out[name] = None
        return out
