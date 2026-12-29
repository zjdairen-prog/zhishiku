"""Check observable evidence in the returned passage before labelling a subquery."""

from __future__ import annotations

import re

from occupational_health.services.retrieval.engineering import engineering_task
from occupational_health.services.retrieval.methods import analyte, mentions_analyte
from occupational_health.services.retrieval.terms import limit_subject

# Require the subject and a relevant action in the displayed passage. A table
# listing substances at a workplace is not an analytical method.
_ACTION = re.compile(
    r"采集|采样|解吸|消解|测定方法|比色|滴定|光谱|色谱|吸收液|进样|测量步骤|"
    r"吸收于|氧化成|测得|通过.{0,6}管|显色反应"
)
_MEDIUM = re.compile(r"装有|加入|使用|用(?!于)|吸收液|解吸剂|洗脱剂|溶剂为|采集后")
_FRONT = re.compile(r"^(?:封面|目录|目次|前言)|\.{5,}|…{3,}")


def method_passage(name: str, hit: dict) -> bool:
    body = hit["text"]
    if hit.get("table") and not re.search(r"采样方法|测定方法|分析方法", body[:240]):
        return False
    if _FRONT.search(body[:100]) or not mentions_analyte(name, body):
        return False
    # Test the analyte before the sampling medium, so that a reagent such
    # as sodium hydroxide cannot stand in for the measured substance.
    for excerpt in (body, hit.get("clause_context") or ""):
        for sentence in re.split(r"[。；;\n]", excerpt):
            subject = _MEDIUM.split(sentence, maxsplit=1)[0]
            if mentions_analyte(name, subject) and _ACTION.search(sentence):
                return True
    return False


# The first pattern identifies an intent, the others describe evidence.
# No standard number, document id, answer value or page is inferred.
_RULES = (
    ("喷雾", ("喷雾", "压力|水压|mpa"), "喷雾 供水 压力"),
    ("水处理", ("水处理", "检测内容|检测项目|采样/检测"), "水处理车间 检测岗位 表"),
    ("资料性附件", ("附件", "附录", "编制|编写"), "报告 附件 编写 参见附录"),
    ("试运行", ("试运行", "简述|项目性质|应包括"), "试运行情况 简述"),
    ("采样对象", ("采样对象", "选择|选取|代表性"), "采样对象 现场调查"),
    ("清洗", ("容器|压壶", "清洗|清洁"), "清洗作业 容器 防护措施"),
    ("导料槽", ("导料槽", "密封|抑尘|除尘|防尘"), "转运 导料槽 密封"),
    ("诱导风", ("诱导风", "落料|转运|降低"), "物料转运 落料位差"),
    ("超标", ("超标", "原因", "整改|改进|建议"), "检测结果 超标原因 整改措施"),
    ("签字", ("报告", "参与人员|审核人|签发人", "签字|签名"), "报告审核人 签字 职责"),
    ("审核与签发", ("检测报告", "编写人|签发人", "签字|签名"), "检测报告 审核人 签发人 签名"),
    ("接触时间", ("噪声", "分级|接触时间"), "噪声作业 分级方法"),
    ("非稳态", ("非稳态|不稳定", "时段|时间段|分段|分时"), "非稳态噪声 测量时间段"),
    ("健康检查周期", ("检查周期", "年|月"), "在岗期间 健康检查 周期"),
    ("听力保护", ("听力保护", "制定|实施|落实|措施"), "听力保护计划 实施"),
    ("权重", ("权重", "二氧化硅|粉尘|sio"), "含量 权重 分级"),
    ("焦磷酸", ("焦磷酸", "溶|加热|消解"), "焦磷酸法 原理"),
    ("分级依据", ("分级", "依据|级别"), "作业分级 分级方法"),
    ("主报告", ("主报告", "章节|内容|编制"), "主报告 章节组成"),
    ("个人防护用品", ("防护用品", "配备|维护|选用"), "个体防护用品 调查"),
    ("评价范围", ("可行性研究|评价范围", "工程内容|范围"), "评价范围 工程内容"),
    ("类比法", ("类比", "相似|相同|类比对象"), "类比对象 相似企业"),
    ("排烟", ("焊", "排烟|局部通风"), "焊接 作业通风 排烟"),
    ("控制面", ("控制面", "罩|断面|选取"), "排风罩 控制面"),
    ("电镀", ("槽边|电镀", "通风|排风"), "槽边 局部排风"),
)


def passage_requirements(focus: str) -> tuple[str, ...]:
    if "签字" in focus and "原始记录" in focus:
        return ("原始记录", "报告", "签字|签名", "参与人员|审核人|项目负责人")
    if "噪声" in focus and "限值" in focus:
        return ("噪声", "限值|等效声级|db")
    if "噪声" in focus and "健康检查周期" in focus:
        return ("噪声|听力|听阈", "检查周期", "年|月")
    if "噪声" in focus and "测量方法" in focus:
        return ("噪声|声级", "测量|测定")
    if "听力保护计划" in focus:
        return ("听力保护计划", "建立|实施|控制|选择|评价")
    if "浓度计算公式" in focus:
        return ("公式|按式|=|计算", "总尘|总粉尘" if "总粉尘" in focus else "呼尘|呼吸性粉尘")
    return next((checks for key, checks, _ in _RULES if key in focus), ())


def supports(hit: dict, requirements: tuple[str, ...], *, context: bool = False) -> bool:
    # Search only the text that can be displayed for this citation.
    if "水处理" in requirements:
        table = hit.get("table") or {}
        rows = table.get("rows", [])
        if not any(
            "水处理" in re.sub(r"\s+", "", cell["text"])
            for index in table.get("matched_row_indices", [])
            if 0 <= index < len(rows)
            for cell in rows[index]
        ):
            return False
    excerpt = hit.get("clause_context") if context else hit["text"]
    body = re.sub(r"\s+", "", excerpt or "").casefold()
    return all(re.search(regex, body) for regex in requirements)


def alternate(focus: str) -> str:
    """One alternative wording per missed intent. Keep qualifiers and material names."""
    if task := engineering_task(focus):
        return f"{task.focus.split()[0]} {task.keywords}"
    if focus.startswith("空气中") and analyte(focus):
        subject = focus.split("的", 1)[0].split()[0]
        method = "气相色谱" if "气相色谱" in focus else ""
        return f"工作场所{subject}的{method}测定 采样方法"
    substance = limit_subject(focus)
    if substance and "噪声" not in focus:
        if focus.endswith("职业接触限值"):
            return f"工作场所空气中 {focus}表"
        return f"{focus} 职业接触限值表"
    for key, _, expansion in _RULES:
        if key in focus:
            return f"{focus.split()[0]} {expansion}"
    if "公式" in focus:
        return focus.replace("公式", " 按式计算")
    return f"工作场所 {focus}"
