"""Rerank visible evidence, keeping title, edition and clause signals separate."""

from __future__ import annotations

import re
from collections import Counter

from occupational_health.services.retrieval.engineering import engineering_task, process_titles
from occupational_health.services.retrieval.intent import EvidenceIntent, normalize_phrases
from occupational_health.services.retrieval.methods import analyte, mentions_analyte, method_weight
from occupational_health.services.retrieval.terms import (
    CAS,
    LIMIT,
    STANDARD,
    cas_numbers,
    clause_number,
    limit_subject,
    standard_matches,
    standard_number,
)

FORMULA = re.compile(r"公式|怎么算|如何计算|怎么计算|计算方法|计算式|计算过程|换算方法")
_AMENDMENT = re.compile(r"第\s*([一二三四五六七八九十\d]+)\s*号\s*(?:修改单|勘误)")
_FRONT = re.compile(
    r"本部分由.{0,32}中分出|历次版本|本(?:标准|部分|文件)代替|主要技术变化|起草单位|起草人"
)
_HEADER = re.compile(r"职业接触限值|容许浓度|PC-?(?:TWA|STEL)|\bMAC\b|OELs?|限值", re.I)
_GENERIC = re.compile(
    r"工作场所|空气中|职业卫生|有毒物质|中华人民共和国|国家标准|请问|怎么|如何|什么|多少"
)
_SPACE = re.compile(r"\s+")
_ACTIONS = re.compile(r"称量|干燥|过载|校正|校准|空白|保存|运输|消解|分级|增重|选用|布置")
_PROCEDURE = re.compile(r"测定|检测|采集|采样|分析|方法|试剂|色谱|光度")
_METHOD_HEADING = re.compile(r"(?m)^\s*\d+(?:\.\d+)*\s+(?:原理|[^。\n]{2,48}法\s*$)")
_SCOPE = re.compile(r"本(?:部分|标准|文件)(?:规定|适用)|规范性引用文件|标准制定指南|^1范围")
_DEVICE = re.compile(r"采样器|采样泵|检测仪|测量仪|分析仪|声级计")
_REQUIREMENT = re.compile(r"技术要求|技术条件|设计要求|性能要求|负载能力|流量误差|流量稳定性")
_REQUIREMENT_HEADING = re.compile(r"^\s*\d+(?:\.\d+)*\s+(?:" + _REQUIREMENT.pattern + ")")
_DEVICE_FRONT = re.compile(r"目次|目录|出版社|前言|^附录|定义\d|主要(?:技术)?变化|名称改为")
_NORMATIVE = re.compile(r"应|不得|不大于|不小于|不超过")
_DUST = re.compile("呼吸性粉尘|总粉尘")
_CARD = re.compile(r"告知卡|有毒物品\s*注意防护")
_SAMPLING_CHOICE = re.compile(r"采样对象|采样点|采样时段|采样时间")
_AGGREGATE = re.compile(r"人群|全矿|几何平均|算术平均|时间加权|平均浓度")
_INDUSTRY = re.compile(r"矿山|煤矿|全矿|选矿|火电|火力发电|冶炼|建筑施工")
_SECONDARY_TABLE = re.compile(r"告知卡|有毒物品\s*注意防护|限值比值|岗位.{0,8}混合职业接触")
_EXAMPLE = re.compile(r"告知|示例|举例|算例|案例|分级|比值")


def expand_synonyms(text: str) -> str:
    return text.replace("呼尘", "呼吸性粉尘").replace("总尘", "总粉尘").replace("称重", "称量")


def compact(text: str) -> str:
    return expand_synonyms(_SPACE.sub("", text).casefold()).replace("小时", "h")


def _device_request(query: str) -> tuple[str, str]:
    device = _DEVICE.search(query)
    requirement = _REQUIREMENT.search(query) if device else None
    if not device or not requirement or re.search("修订|变化|代替|前言|目录", query):
        return "", ""
    return device[0], requirement[0]


def supplemental_query(query: str) -> str:
    """One short keyword query for measurement methods or instrument requirements."""
    if not STANDARD.search(query) and not CAS.search(query):
        if task := engineering_task(query):
            return task.keywords
        if "防尘防毒" in query and re.search("破碎|输送", query):
            process = " ".join(term for term in ("破碎", "输送") if term in query)
            return f"{process} 除尘 设备 吸尘罩"
        if "疑似职业病" in query and "界定" in query and "原则" in query:
            return "疑似职业病的界定 应 处理原则"
        if "评价范围" in query and re.search("可研|可行性研究", query):
            return "可行性研究报告 工程内容 评价范围"
        if "工种" in query and "禁忌" in query:
            return "特定 工种 职业病危害因素"
    if subject := analyte(query):
        return f"{subject} 测定 原理"
    if STANDARD.search(query) or CAS.search(query) or LIMIT.search(query):
        return ""
    normalized = normalize_phrases(query)
    if normalized != query:
        return normalized
    instrument, requirement = _device_request(compact(query))
    if not instrument:
        return ""
    if requirement in {"技术要求", "技术条件"}:
        requirement = "设计要求"
    return f"{instrument} {requirement}"


def _requirement_weight(topic: str, text: str, evidence: str) -> float:
    # Contents, change logs and references can repeat every technical term.
    if _DEVICE_FRONT.search(text) or re.search(r"符合\s*(?:AQ|GB|WS)", text, re.I):
        return 0.25
    if not _NORMATIVE.search(text):
        return 1.0
    if topic in text and re.search(r"应(?:在|为|不|达到|符合)|不得|不大于|不小于", text):
        return 10.0
    if _REQUIREMENT_HEADING.match(evidence):
        return 12.0 if topic in text else 6.0
    return 1.0


def catalog_identity(number: str | None, title: str, cover: str) -> tuple[str | None, str]:
    """Fill missing bibliographic fields only when the cover agrees with the filename."""
    identifier = number or standard_number(title)
    if not identifier:
        return None, title
    first = STANDARD.search(cover)
    if not first:
        return identifier, title
    named = standard_number(identifier)
    if not named or not standard_matches(named, first[0]):
        return identifier, title
    if not number:
        identifier = first[0]
    # Some corrections put the full title before the standard number.
    if re.search(r"第\s*[一二三四五六七八九十\d]+\s*号\s*(?:修改单|勘误)", cover):
        caption = re.search(r"《([^》\n]{3,90})》", cover[: first.start()])
        if caption and compact(caption[1]) not in compact(title):
            title += " · " + caption[1]
    # Stop before prefaces, dates and citations. Never treat the superseded title as the topic.
    lines = cover[first.end() :].splitlines()
    for line in lines:
        line = line.strip()
        if not line or line.startswith("代替"):
            continue
        if re.search(r"[\u4e00-\u9fff]{3}", line) and not re.search(r"发布|实施|前言|引用", line):
            if compact(line) not in compact(title):
                title += " · " + line[:90]
        break
    return identifier, title


def _phrases(text: str, size: int) -> set[str]:
    return {
        term[i : i + size]
        for term in re.findall(r"[\u4e00-\u9fff]+", _GENERIC.sub(" ", text))
        for i in range(len(term) - size + 1)
    }


class QueryProfile:
    def __init__(self, query: str):
        self.query = query
        self.body = STANDARD.sub(" ", query).strip() if STANDARD.search(query) else query
        self.compact = compact(self.body)
        self.intent = EvidenceIntent(self.compact)
        self.pairs = _phrases(self.compact, 2)
        self.triples = _phrases(self.compact, 3)
        self.actions = set(_ACTIONS.findall(self.compact))
        self.sampling_stage = re.search(r"采样(?:之)?(前|后)(?!后)", self.compact)
        self.procedure = bool(_PROCEDURE.search(self.compact)) and not re.search(
            r"范围|适用|引用|规定了|前言|代替|修订", self.compact
        )
        self.method = self.procedure and (
            not self.actions or bool(re.search("试剂|色谱|光度|光谱|滴定|比色", self.compact))
        )
        self.limit = bool(LIMIT.search(query))
        self.subject = compact(limit_subject(query))
        self.cas = set(cas_numbers(query))
        self.analyte = analyte(query)
        self.instrument, self.requirement = _device_request(self.compact)
        self.sampling_choice = (
            _SAMPLING_CHOICE.search(self.compact)
            if re.search(r"选|确定|布设", self.compact)
            else None
        )
        self.direct_limit = (self.limit or bool(self.cas)) and not _EXAMPLE.search(query)
        self.formula = bool(FORMULA.search(query))
        self.aggregate = bool(_AGGREGATE.search(self.compact))
        self.durations = set(re.findall(r"\d+(?:\.\d+)?h", self.compact))
        clause = clause_number(query)
        self.clause = re.compile(r"(?m)^\s*" + re.escape(clause) + r"(?=\s|$)") if clause else None
        self.correction = _AMENDMENT.search(query)
        self.identified = bool(STANDARD.search(query))
        self.engineering = (
            None if self.clause or self.identified or self.cas else engineering_task(query)
        )
        self.processes = (
            () if self.identified or self.cas or self.engineering else process_titles(query)
        )

    def document_weight(self, context: dict) -> float:
        number = context.get("standard_no") or standard_number(context.get("name", ""))
        title = context.get("search_title") or context.get("name", "")
        role = context.get("document_role", "main")
        weight = 1.0
        if self.identified:
            if standard_matches(self.query, number):
                weight = 9.0
            elif any(
                STANDARD.fullmatch(t["name"]) and standard_matches(self.query, t["name"])
                for t in context.get("tags", [])
            ):
                weight = 5.0
            if not self.body and role == "main":
                weight *= 2
        if self.correction and role in {"amendment", "corrigendum"}:
            requested = compact(self.correction[0])
            weight *= 4 if requested in compact(f"{title} {number or ''}") else 0.5
        if not self.pairs:
            return weight
        title = compact(STANDARD.sub(" ", title))
        if not self.identified:
            weight *= self.intent.title_weight(title)
        if self.engineering and self.engineering.source(title):
            weight *= 4
        elif any(re.search(pattern, title) for pattern in self.processes):
            weight *= 4
        pair_hits = sum(term in title for term in self.pairs)
        triple_hits = sum(term in title for term in self.triples)
        weight *= 1 + min(4.0, 0.45 * pair_hits + 0.9 * triple_hits)
        # 分册标题与同系列其他分册的大段通用文字相比，能更可靠地区分对象。
        parts = re.findall(r"第\d+部分[:：]?([\u4e00-\u9fff、]+)", title)
        for part in parts:
            subject = re.sub(r"浓度$|含量$", "", part)
            if any(len(x) >= 2 and x in self.compact for x in re.split("、|和|及其", subject)):
                weight *= 2.5
                break
        if "分级" in self.compact and "分级" in title:
            weight *= 4
        if self.formula and re.search("测量|测定", title):
            weight *= 2.0
        if self.formula and not self.identified and not self.aggregate:
            # Sector-specific equations are useful alternatives, but should not
            # displace the general method when the question has no sector.
            if _INDUSTRY.search(title) and not _INDUSTRY.search(self.compact):
                weight *= 0.35
        if self.direct_limit and "职业接触限值" in title:
            weight *= 3.0
        if self.analyte and re.search(r"测定|检测方法", title):
            weight *= 3.0 if mentions_analyte(self.analyte, title) else 1.25
        if self.instrument and self.instrument in title:
            weight *= 2.5
        return weight

    def relevant_lead(self, lead: str) -> bool:
        description = compact(lead)
        return any(t in description for t in self.pairs if t not in {"公式", "计算", "方法"})

    def passage_weight(
        self, evidence: str, kind: str, lead: str = "", correction: bool = False
    ) -> float:
        text = compact(evidence)
        # The index sometimes keeps the caption inside an equation and sometimes
        # in a separate preceding block. Give both layouts the same text coverage.
        if self.formula and kind == "formula" and lead:
            text = compact(lead) + "\n" + text
        weight = 1.0
        if not self.clause:
            weight *= self.intent.passage_weight(text, kind)
        if self.engineering and self.engineering.supports(text):
            weight *= 16
        if self.clause and self.clause.search(evidence):
            weight *= 20
        if self.body and self.pairs:
            hits = sum(term in text for term in self.pairs)
            weight *= 1 + min(1.8, 0.35 * hits)
        if self.actions and any(action in text for action in self.actions):
            weight *= 3
        if "防护" in self.compact and _NORMATIVE.search(text):
            if any(t in self.compact and t in text for t in ("清洗", "分装", "储存", "运输")):
                # Prefer practical controls over warnings about other uses.
                weight *= (
                    5
                    if re.search(
                        r"应(?:当)?(?:使用|设置|配备|安装|采用)|降低.{0,10}(?:浓度|风险)", text
                    )
                    else 2
                )
        if self.analyte:
            weight *= method_weight(self.analyte, evidence)
        if self.requirement and not self.clause:
            weight *= _requirement_weight(self.requirement, text, evidence)
        if self.sampling_choice and not self.clause:
            topic = self.sampling_choice[0]
            # Prefer the section itself over a sentence pointing at another standard.
            if re.match(r"^\d+(?:\.\d+)*" + topic + r"的?(?:选择|确定|布设|选取|选定)", text):
                weight *= 16 if len(text) > 30 else 6
        if self.sampling_stage:
            desired = "采样" + self.sampling_stage[1]
            opposite = "采样后" if desired == "采样前" else "采样前"
            if "采样前后" in text:
                weight *= 0.75
            elif desired in text:
                weight *= 2
            elif opposite in text:
                weight *= 0.12
            heading = re.match(r"^\d+(?:\.\d+)+\s+(\w{2})", evidence)
            if heading and compact(heading[1]) in self.actions:
                weight *= 3
        if self.procedure or self.actions:
            if _SCOPE.search(text[:160]):
                weight *= 0.28
            # A named method carries more information than generic handling instructions.
            if (
                self.method
                and _METHOD_HEADING.search(evidence)
                and any(
                    term in text
                    for term in self.pairs
                    if term not in {"采样", "测定", "检测", "方法"}
                )
            ):
                weight *= 1.3 if "采集" in self.compact else 3.0
            if "采集" in self.compact and re.search(r"定点采样|个体采样|样品采集", text):
                weight *= 2.5
        if self.body and not re.search(r"前言|替代|代替|沿革|起草|版本|修订|发布|实施", self.body):
            if _FRONT.search(text[:140]) or re.match(r"^[—-]+第\d+部分", text):
                weight *= 0.35
        if self.formula and kind == "formula":
            weight *= 10
            description = compact(lead)
            caption = description or text.split("=")[0]
            # Identical equations occur in the total and respirable dust parts.
            requested = set(_DUST.findall(self.compact))
            measured = set(_DUST.findall(caption))
            if requested and measured and requested.isdisjoint(measured):
                weight *= 0.2
            aggregate = bool(_AGGREGATE.search(caption))
            if self.aggregate != aggregate:
                weight *= 0.2
            if (
                self.aggregate
                and aggregate
                and "几何平均" in self.compact
                and "几何平均" in description
            ):
                weight *= 2
            weight *= 1 + min(
                3,
                sum(
                    term in description
                    for term in self.pairs
                    if term not in {"公式", "计算", "方法"}
                ),
            )
            if self.relevant_lead(lead):
                weight *= 2.5
            if (
                not self.identified
                and re.search(r"(?:参见|参照|引用|按照)\s*", lead)
                and STANDARD.search(lead)
            ):
                # Prefer the source equation to an application citing it.
                weight *= 0.12
            if re.search("校正系数|转换系数", text) and "系数" not in self.compact:
                weight *= 0.3
            if self.durations:
                hours = re.findall(r"\d+(?:\.\d+)?h", description)
                if hours:
                    weight *= 4 if hours[0] in self.durations else 0.35
        if kind == "table":
            if re.search(r"权重数?|分级表|对照表|取值表", self.body):
                weight *= 2.5
            if "告知卡" in self.body and _CARD.search(evidence[:240]):
                # Match the full substance caption, e.g. a named warning card.
                caption = re.sub(r"^\d+(?:\.\d+)*", "", compact(evidence.split("|", 1)[0]))
                if caption and caption in self.compact:
                    weight *= 4
            if "检测内容" in self.body and "检测内容" in text[:40]:
                weight *= 6
            if self.limit or self.cas:
                weight *= self._table_weight(evidence, correction)
        return weight

    def _table_weight(self, text: str, correction: bool) -> float:
        header = text[:400]
        if self.direct_limit and not self.identified and _SECONDARY_TABLE.search(header):
            return 0.1
        if not _HEADER.search(header):
            return 0.5
        if re.search("起草单位|立项名称|示例", header):
            return 0.25
        if "生物" not in self.body and re.search(r"生物监测指标|生物限值", header):
            return 0.2
        exact = 5 if correction else 1
        if self.cas:
            return 2.0 * exact if self.cas.intersection(cas_numbers(text)) else 1.0
        if not self.subject:
            return 1
        cells = [compact(c) for c in re.split(r"\||<br>|\n", text)]
        if any(re.split(r"[（(]", c, maxsplit=1)[0] == self.subject for c in cells):
            # A substance in the name column of an OEL table is stronger than a
            # mention in a warning card or an example of a measured exposure.
            if self.direct_limit and re.search(r"化学文摘|CAS号|临界不良健康效应", header, re.I):
                return 8.0 * exact
            return 4.0 * exact
        if self.subject in compact(header):
            return 2.0
        return 0.75


def diversify(entries: list[tuple]) -> list[tuple]:
    """Discount repeated passages after the first two per document, without dropping any."""
    counts = Counter()
    weighted = []
    for entry in entries:
        score, item = entry[:2]
        key = item["document_id"]
        counts[key] += 1
        penalty = 1 + 2 * max(0, counts[key] - 2)
        weighted.append((score / penalty, entry))
    return [entry for _, entry in sorted(weighted, key=lambda pair: pair[0], reverse=True)]
