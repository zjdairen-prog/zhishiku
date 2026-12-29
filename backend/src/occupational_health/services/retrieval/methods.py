"""Extract an analyte only for a measurement question, never as a search filter."""

from __future__ import annotations

import re

from occupational_health.services.retrieval.terms import CAS, LIMIT, STANDARD

_METHOD = re.compile(r"测定|检测|采集|采样|分析|色谱|光度|比色")
_OTHER = re.compile(
    r"防护|防治|分级|告知|风险|控制效果|评价|限值|危害因素|计算|公式|采样器|仪器|"
    r"技术要求|采样对象|采样点|检测内容|噪声|粉尘|总尘|呼尘|石棉纤维|滤膜|前言|范围|适用|修订|直读式|检测仪|控制风速"
)
_CONTEXT = re.compile(
    r"空气(?:样品)?[中里](?:的)?|工作场所空气(?![中里])|工作场所|岗位|工位|车间|接触(?:到)?(?:的)?|"
    r"作业中|焊接时|作业时|发泡时"
)
_END = re.compile(
    r"的|浓度|含量|如何|怎么|怎样|用|采用|采取|需要|测定|检测|分析|采样|采集|"
    r"及其|和|与|、|[，,。？?]|样品|进行|时"
)
# Only expand an unbranched alkane name for retrieval. Keep the original string
# in the query, the source and any limit or CAS lookup.
_NORMAL_ALKANE = re.compile(r"正([丁戊己庚辛壬癸]烷)")
_METHOD_STEP = re.compile(r"采集|解吸|色谱|光度|比色|光谱|滴定|吸收|样品测定")
_PRINCIPLE = re.compile(r"(?m)^\s*\d+(?:\.\d+)*\s+(?:原理|[^。\n]{2,60}法\s*$)")
_NON_CHEMICAL = re.compile(
    r"前者|后者|二者|哪一|哪行|哪列|哪项|哪条|内容|依据|"
    r"风速|风量|风压|压差|压力|阻力|流量|温度|湿度|频率|风机|报警|传感器|效率|"
    r"选择性|运行记录|供水|水质|罩口|排气筒|气流|测点|断面|排风量"
)


def non_chemical(name: str) -> bool:
    """Reject references and engineering quantities after isolating a candidate name."""
    return bool(_NON_CHEMICAL.search(name))


def analyte(query: str) -> str:
    """Keep the object before a reagent or procedure, dropping workplace context."""
    if not _METHOD.search(query) or _OTHER.search(query) or LIMIT.search(query):
        return ""
    if CAS.search(query) or STANDARD.search(query):
        return ""
    text = re.sub(r"\s+", "", query)
    # In '用…法测定 X' the words before 测定 describe the method.
    text = re.sub(r"^(?:用|采用|使用).{1,32}?(?:测定|检测)(?=.)", "", text)
    # A subject can also precede a trailing context ('锰及其化合物 工作场所空气测定').
    text = re.sub(
        r"(?<=.)的?(?:工作场所空气|在(?:工作场所)?空气中)(?=的?(?:测定|检测|采样))", "", text
    )
    text = _CONTEXT.split(text)[-1]
    text = re.sub(r"^(?:请问|请查|请|查|如何|怎样|怎么|测定|检测|分析|空气中|的)+", "", text)
    name = _END.split(text, maxsplit=1)[0]
    if name in {"空气", "气体", "有毒物质", "总则", "金属", "方法", "样品"}:
        return ""
    if not re.fullmatch(r"[\u4e00-\u9fff]{1,12}", name) or non_chemical(name):
        return ""
    normal = _NORMAL_ALKANE.fullmatch(name)
    return normal[1] if normal else name


def mentions_analyte(name: str, text: str) -> bool:
    # In particular, 肼 is not 甲基肼, and 己烷 must not match 环己烷.
    if not name or name not in text:
        return False
    term = ("正?" if _NORMAL_ALKANE.fullmatch("正" + name) else "") + re.escape(name)
    return bool(
        re.search(
            r"(?:^|[、，,：:（(\s和及与的态]|空气中|包括|例如|如|测得)"
            + term
            + r"(?=$|[、，,：:（(）)。/及和与用的在以或样由经通被等\s]|"
            r"总?浓度|含量|测定|采集|吸收)",
            text,
        )
    )


def method_weight(name: str, evidence: str) -> float:
    """Prefer the named method and its principle over incidental mentions."""
    if not mentions_analyte(name, evidence):
        return 1.0
    if _PRINCIPLE.search(evidence) and _METHOD_STEP.search(evidence):
        return 4.0 if re.search(r"原理|采集|进样|反应|吸收液", evidence) else 2.0
    if _METHOD_STEP.search(evidence) and not re.search("干扰|共存|本部分适用", evidence):
        return 1.6
    return 1.0
