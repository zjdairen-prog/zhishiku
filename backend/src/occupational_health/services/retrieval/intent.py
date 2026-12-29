"""Prefer the part of a standard that can answer a procedural or reporting question."""

from __future__ import annotations

import re

_COVER = re.compile(r"^(?:ics[\d.]+.{0,30})?中华人民共和国.{0,12}(?:国家|行业|卫生)标准")
_CONTENTS = re.compile(r"\.{4,}|…{3,}|^(?:目录|目次)")
_BIBLIOGRAPHY = re.compile(r"封面|目录|目次|前言|版本|发布|实施日期|代替|起草|修订|沿革|英文名")
_SCOPE = re.compile(r"本(?:标准|文件|部分)(?:规定|适用)|规范性引用文件")
_HEADING = re.compile(r"^(?:[a-z]\.)?\d+(?:\.\d+)*|^[—-]+")
_SIGNATURE = re.compile(r"签字|签发|签署|签名")
_FORM = re.compile(r"样式|格式|模板|范本|附录|样表")
_SIGNING_DUTY = re.compile(r"应有|应由|按(?:照)?职责|在.{0,32}上签字|由.{0,28}签发")
# Substantive anchors, less common than boilerplate such as 评价, 工作场所 or 要求.
_ANCHORS = re.compile(
    r"可行性研究报告|评价范围|类比法|相似企业|试运行情况|检查周期|文件准备|文书准备|证件准备|"
    r"提前告知|主要章节|报告编制|附件编制|车身制造|焊接工艺|焊接方法|焊条|排烟|自动焊|局部通风|"
    r"源头控制|工种|控制面|槽边|听力保护计划|接触时间|权重数|清洗容器|原料破碎"
)


def normalize_phrases(text: str) -> str:
    return (
        text.replace("可研报告", "可行性研究报告")
        .replace("体检周期", "健康检查周期")
        .replace("火电厂", "火力发电厂")
    )


class EvidenceIntent:
    def __init__(self, text: str):
        self.text = normalize_phrases(text)
        self.direct = bool(text) and not _BIBLIOGRAPHY.search(text)
        self.anchors = set(_ANCHORS.findall(self.text))
        self.appendix = "附录" in text and "附件" in text and "报告" in text
        self.period = "检查周期" in self.text
        self.signing = "报告" in text and bool(_SIGNATURE.search(text)) and not _FORM.search(text)
        self.method = bool(re.search("原理|测定|测量", text))
        self.hygiene = "防尘防毒" in text and not re.search("细则|设计|专篇|编制|评价", text)
        sector = re.search(r"([\u4e00-\u9fff]{2,4})(?:企业|工厂|厂区)", text)
        self.sector = sector[1] if sector and self.hygiene else ""

    def title_weight(self, title: str) -> float:
        weight = 1.0
        if ("采煤机" in self.text) != ("掘进机" in self.text):
            preferred, other = ("综采", "综掘") if "采煤机" in self.text else ("综掘", "综采")
            if preferred in title:
                weight *= 2
            elif other in title:
                weight *= 0.35
        if self.hygiene and "防尘防毒" in title:
            weight *= 1.8
            # The same handling process appears in many unrelated industries.
            if self.sector and self.sector in title:
                weight *= 2.5
        if "界定" in self.text and "界定" in title:
            weight *= 2
        if self.period and "健康监护" in title:
            weight *= 2
        if "监管人员" in self.text and "监管人员" in title:
            weight *= 2
        if "预评价" in self.text and "预评价" in title and "评价范围" in self.anchors:
            weight *= 3 if "技术标准" in title else 1.5
            if "编制" in title and "编制" not in self.text:
                weight *= 0.55
        if "火力发电" in self.text and "火力发电" in title:
            weight *= 1.6
        return weight

    def passage_weight(self, text: str, kind: str) -> float:
        if not self.direct:
            return 1.0
        if kind == "text" and (_CONTENTS.search(text[:130]) or _COVER.search(text[:65])):
            return 0.12
        weight = 1.0
        # A signature box alone does not say who is responsible for signing.
        if (
            self.signing
            and "报告" in text
            and _SIGNATURE.search(text)
            and _SIGNING_DUTY.search(text)
        ):
            weight *= 3
        if self.anchors:
            hits = [t for t in self.anchors if t in text]
            if hits:
                weight *= 1 + min(5, 1.5 * len(hits))
                heading = _HEADING.sub("", text)[:16]
                if any(heading.startswith(t) for t in hits):
                    weight *= 2
            if _SCOPE.search(text[:135]) and "适用范围" not in self.text:
                weight *= 0.4
        if "评价范围" in self.anchors and "可行性研究报告" in text and "为准" in text:
            weight *= 3
        if "试运行情况" in self.anchors and "试运行情况" in text[:25] and "简述" in text:
            weight *= 2
        if "自动焊" in self.anchors and "自动焊" in text and re.search("排烟|通风", text):
            weight *= 3 if "应" in text else 1.5
        if "听力保护计划" in self.anchors and "听力保护计划" in text:
            if re.search("落实|制定|实施|建立", self.text):
                weight *= 3 if re.search(r"落实|实施|建立|制定.{0,5}计划", text) else 0.25
        if "焊条" in self.anchors and "焊条" in text and "应说明" in text:
            weight *= 2
        if "权重数" in self.anchors and kind == "table" and "权重数" in text[:50]:
            weight *= 4
        if self.period and "检查周期" in text and re.search(r"年|月", text):
            weight *= 4 if "噪声" not in self.text or "噪声" in text else 0.35
        if self.appendix and "报告" in text and "附件" in text and "附录" in text:
            weight *= 7 if re.search(r"参(?:见|照)附录", text) and text.count("附录") >= 2 else 1.5
        if "主要章节" in self.anchors and text.startswith("附录") and len(text) > 45:
            weight *= 4
        if "控制面" in self.anchors and re.search("应为|应选|应取", text):
            weight *= 3
        if "槽边" in self.anchors and "槽边" in text and "应" in text:
            weight *= 4
        if "工种" in self.anchors and "特定" in text and "工种" in text:
            weight *= 4
        if self.hygiene and re.search(r"破碎|输送", self.text) and "应" in text:
            operations = sum(t in text and t in self.text for t in ("破碎", "输送"))
            if operations and re.search("除尘|抑尘|吸尘|密闭|排风", text):
                weight *= 2 + 3 * operations
            elif "噪声" not in self.text and re.search("噪声|隔声|消声", text):
                weight *= 0.35
        if "疑似职业病" in self.text and "界定" in self.text and "原则" in self.text:
            if "界定" in text and re.match(r"^\d+\.\d+", text) and "应" in text:
                weight *= 4
            elif re.fullmatch(r"\d+.{2,18}原则", text):
                weight *= 0.3
        if self.method and re.match(r"^\d+(?:\.\d+)*原理", text):
            weight *= 1.6
        return weight
