"""Engineering questions have two independent signals: the process and the requested property.

A matching title can narrow the source, but only a displayed passage that
expresses the property can be credited. No document identifiers are assumed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold()


@dataclass(frozen=True)
class EngineeringTask:
    subject: str
    attribute: str
    title: str
    focus: str
    keywords: str
    requirements: tuple[str, ...]
    qualifier: str = ""

    def source(self, title: str) -> bool:
        return bool(re.search(self.title, _compact(title)))

    def asks_for_property(self, text: str) -> bool:
        return bool(
            re.search(self.attribute, text)
            and (not self.qualifier or re.search(self.qualifier, text))
        )

    def supports(self, text: str) -> bool:
        body = _compact(text)
        if re.search(r"目次|目录|\.{5,}|…{3,}", body[:80]):
            return False
        # Neighbouring numbered items in a long context must not jointly
        # satisfy a condition that neither expresses on its own.
        return any(
            all(re.search(term, clause) for term in self.requirements)
            for clause in re.split(r"(?<=[。；;])(?=\d+(?:\.\d+)+)", body)
        )


_WELD = "焊接与切割|焊接.*安全"
_BAG = "袋式除尘|布袋除尘"
_SCR = r"选择性催化还原|(?<![a-z])scr(?![a-z])"
_SNCR = r"选择性非催化还原|(?<![a-z])sncr(?![a-z])"
_AMMONIA = "氨法(?:烟气)?脱硫"
_LOCAL_FAN = "局部通风机|局扇"


def process_titles(query: str) -> tuple[str, ...]:
    """Keep equipment lookups useful even when no specific clause is requested."""
    text = _compact(query)
    aliases = (_SCR, _SNCR, _AMMONIA, "粉尘(?:浓度)?传感器", _BAG, "电除尘")
    return tuple(pattern for pattern in aliases if re.search(pattern, text))


_TASKS = (
    EngineeringTask(
        "焊接|电焊|切割",
        "氧气.{0,18}(?:通风|换气|送风|空气)|(?:通风|换气|送风).{0,16}氧气",
        _WELD,
        "焊接与切割 通风用气体 氧气",
        "氧气 其他气体 混合气 通风",
        ("氧气(?!切割)", "通风|换气", "气体|混合气|空气", "应|不得|禁止|允许"),
    ),
    EngineeringTask(
        "焊接|电焊|切割",
        "辅助人员|协助人员|辅助工|帮工",
        _WELD,
        "焊接与切割 辅助人员 眼部防护",
        "辅助人员 佩戴 眼保护装置",
        ("辅助人员|协助人员", "眼保护|护目|眼部防护", "应|须|佩戴"),
        "眼|目镜|面罩",
    ),
    EngineeringTask(
        "焊接|切割|电焊",
        "监护人|外部监护|外面.*监护",
        _WELD,
        "有限空间 焊接 外部监护人员",
        "有限空间 外面 设置 监护人员",
        ("有限空间|受限空间", "外面|外部|外侧", "监护"),
        "有限空间|受限空间|罐内",
    ),
    EngineeringTask(
        "等离子(?:弧)?切割",
        "烟雾|烟尘|局部通风|机械通风|排烟",
        _WELD,
        "等离子切割 烟雾 局部机械通风",
        "等离子切割 通风 去除 烟雾",
        ("等离子(?:弧)?切割", "通风|排烟", "烟雾|烟尘"),
    ),
    EngineeringTask(
        "焊接|电焊|钎焊",
        "通风条件|自然通风|(?:焊接|切割|钎焊)(?:作业)?通风要求",
        _WELD,
        "焊接与切割 作业通风条件",
        "通风条件 自然通风 机械通风",
        ("通风条件|通风要求", "自然通风|机械通风"),
    ),
    EngineeringTask(
        _BAG,
        "压差|差压|进出口压力",
        _BAG,
        "袋式除尘器 进出口压差 监控",
        "进出口压差 压力 监控",
        ("除尘器", "进出口压差|进出口差压", "监控|监测"),
    ),
    EngineeringTask(
        _BAG,
        "运行记录|运行台账|运行档案",
        _BAG,
        "袋式除尘系统 运行记录 归档",
        "运行记录 整理成册 运行历史档案",
        ("运行记录", "成册|归档|上报|档案"),
    ),
    EngineeringTask(
        "电除尘|静电收尘",
        "运行记录|运行台账|运行档案",
        "电除尘",
        "电除尘工程 运行记录 报送",
        "运行记录 交接班 上报 生产管理",
        ("运行记录", "上报|报送|归档|成册"),
    ),
    EngineeringTask(
        "通风净化|净化装置",
        "风速.{0,6}风量|风量.{0,6}风速",
        "通风净化",
        "通风净化装置 风速与风量的测定",
        "风速与风量的测定 应符合",
        ("风速", "风量", r"测定|测量", r"(?:gb|hj|aq|ws|jj)[/t]*\d"),
    ),
    EngineeringTask(
        "高压喷雾|采掘工作面",
        "用水|水质|过滤|供水系统",
        "高压喷雾",
        "采掘工作面 高压喷雾 防尘用水 水质",
        "防尘供水系统 防尘用水 过滤",
        ("防尘供水|防尘用水", "过滤|水质|悬浮物"),
    ),
    EngineeringTask(
        "粉尘(?:浓度)?传感器|粉尘(?:浓度)?探头",
        "连续工作|连续运行|工作稳定性",
        "粉尘(?:浓度)?传感器",
        "粉尘浓度传感器 工作稳定性 连续工作 基本误差",
        "传感器连续工作 基本误差",
        # A test may also say that the instrument must not be adjusted.
        # Bind the normative verb to the error, not to the whole paragraph.
        ("连续工作|连续运行", r"(?:基本|允许)误差[^。；;]{0,6}(?:符合|应|不得超过|不大于)"),
    ),
    EngineeringTask(
        "矿井.*阻力|通风阻力",
        "测定路线|测线|阻力路线|路线选择",
        "通风阻力",
        "矿井通风阻力 测定路线选择",
        "选择 测定路线 包含 阻力路线",
        ("测定路线|测线", "阻力路线|阻力线路", "包含|包括|通过|覆盖"),
    ),
    EngineeringTask(
        "通风阻力|分风点|汇风点",
        "分风点|汇风点",
        "通风阻力",
        "矿井通风阻力 测点 分风点 汇风点",
        "测点 分风点 汇风点 选定",
        ("测点", "分风点|汇风点", "选定|选取|距离"),
        "测点",
    ),
    EngineeringTask(
        _LOCAL_FAN,
        "检修|上井|升井|大修",
        "煤矿.*通风|井工.*通风",
        "煤矿井下 局部通风机 上井检修",
        "局部通风机 运转 检修",
        ("局部通风机|局扇", "检修|大修", "运转|运行|上井|升井"),
        "井下|煤矿|掘进|矿井|上井|升井",
    ),
    EngineeringTask(
        _LOCAL_FAN,
        "负责|指定|专人|谁来管",
        "煤矿.*通风|井工.*通风",
        "煤矿井下 局部通风机 管理责任 指定人员",
        "局部通风机 负责管理 运转",
        ("局部通风机|局扇", "管理|负责", "指定|专人|专职"),
        "井下|煤矿|掘进|矿井",
    ),
    EngineeringTask(
        "煤矿.*口罩|矿用.*口罩|井下.*口罩",
        "过滤效率|效率级别|过滤级别|过滤等级",
        "煤矿.*口罩",
        "煤矿用自吸过滤式防尘口罩 过滤效率级别",
        "口罩 按过滤效率 分为 级别",
        ("过滤效率", "分为|分成|分级|类别"),
        "级|档|分类|分为|分成",
    ),
    EngineeringTask(
        "煤矿.*口罩|矿用.*口罩|井下.*口罩",
        "按结构|结构(?:类型|分类|分为|形式)|面罩类型",
        "煤矿.*口罩",
        "煤矿用自吸过滤式防尘口罩 按结构分类",
        "防尘口罩 按结构 分为 面罩",
        ("结构", "分为|分成|分类", "口罩|面罩"),
    ),
    EngineeringTask(
        _SCR,
        "泄漏|检漏|报警",
        _SCR,
        "选择性催化还原法 还原剂区 泄漏报警",
        "还原剂区 气体泄漏 检测报警装置",
        ("还原剂区|储罐区", "泄漏", "报警"),
    ),
    EngineeringTask(
        _SNCR,
        "尿素.{0,10}稀释|稀释设备",
        _SNCR,
        "选择性非催化还原法 尿素溶液稀释设备 布置",
        "尿素溶液稀释设备 布置",
        ("尿素", "稀释设备|稀释装置", "布置|设置|靠近"),
    ),
    EngineeringTask(
        _SNCR,
        "防雨|防晒|喷淋",
        _SNCR,
        "选择性非催化还原法 氨站 防雨 防晒 喷淋",
        "氨站 防雨 防晒 喷淋措施",
        ("氨站|供氨区", "防雨|防晒", "喷淋|喷雾"),
        "氨站|供氨区",
    ),
    EngineeringTask(
        _AMMONIA,
        "泄漏|检漏|报警",
        _AMMONIA,
        "氨法烟气脱硫 氨泄漏检测报警仪",
        "设置 氨泄漏 检测报警仪",
        ("氨泄漏", "报警", "应|设置|安装"),
    ),
    EngineeringTask(
        _AMMONIA,
        "围堰|防火堤",
        _AMMONIA,
        "氨法烟气脱硫 储罐 围堰容积",
        "储罐 围堰容积 有效容积",
        ("围堰|防火堤", "容积|容量", "满足|不小于|应|不得"),
        "容量|容积|能装多少",
    ),
    EngineeringTask(
        "石灰石|石膏湿法",
        "粉仓|仓顶|卸料点",
        "石灰石.*脱硫|石膏湿法",
        "石灰石石膏湿法脱硫 石灰石粉仓仓顶 除尘",
        "石灰石粉仓 仓顶 除尘装置",
        ("粉仓|仓顶|卸料点", "除尘|收尘", "应|设置"),
        "除尘|扬尘|收尘",
    ),
    *(
        EngineeringTask(
            pattern,
            "洗眼|防毒面罩",
            pattern,
            f"{name} 储存与供应区域 洗眼器 防毒面罩",
            "储存与供应区域 消防系统 洗眼器 防毒面罩",
            ("储存|供应", "洗眼器|防毒面罩"),
        )
        for pattern, name in ((_SCR, "选择性催化还原法"), (_SNCR, "选择性非催化还原法"))
    ),
    EngineeringTask(
        _AMMONIA,
        "洗眼",
        _AMMONIA,
        "氨法烟气脱硫 洗眼器 保护半径",
        "洗眼器 保护半径 用水",
        ("洗眼器", "保护半径|设置|水质"),
    ),
    EngineeringTask(
        _BAG,
        "旁路|旁通",
        _BAG,
        "袋式除尘器 旁路设置",
        "除尘器 设置旁路",
        ("除尘器", "设置旁路|设旁通", "应|不得|严禁|禁止"),
    ),
    EngineeringTask(
        "电除尘",
        "联锁|连锁",
        "电除尘",
        "电除尘 高压电源 开关设备 安全联锁",
        "开关设备 高压电源系统 安全联锁装置",
        ("开关设备|高压电源", "安全联锁|安全连锁"),
        "高压|开关",
    ),
)


def _local_text(task: EngineeringTask, text: str) -> str:
    """Associate a shared list with one property, without crossing a change of equipment."""
    # If both units are present, use the process names in follow-ups to
    # resolve the shared reagent. 一套脱硫、一套脱硝 can both involve ammonia.
    if (
        task.subject in {_AMMONIA, _SCR, _SNCR}
        and re.search("脱硫", text)
        and re.search(f"脱硝|{_SCR}|{_SNCR}", text)
    ):
        desulfurization = task.subject == _AMMONIA
        keep = False
        scoped = []
        for part in re.split(r"[，,。；;！!？?]", text):
            sulfur = "脱硫" in part
            nitrogen = bool(re.search(f"脱硝|{_SCR}|{_SNCR}", part))
            if sulfur or nitrogen:
                keep = sulfur if desulfurization else nitrogen
            if keep:
                scoped.append(part)
        text = "，".join(scoped)
    rivals = {_BAG: "电除尘|静电收尘", "电除尘|静电收尘": _BAG, _SCR: _SNCR, _SNCR: _SCR}
    other = rivals.get(task.subject)
    if not other or not re.search(other, text):
        return text
    local = []
    active = False
    for part in re.split(r"[，,。；;！!？?]", text):
        if re.search(task.subject, part):
            active = True
        elif re.search(other, part):
            active = False
        if active:
            local.append(part)
    return "，".join(local)


def engineering_tasks(query: str) -> list[EngineeringTask]:
    text = _compact(query)
    if re.search(r"目次|前言|技术变化|修订历史|记录表格式|表格模板|样表", text):
        return []
    text = re.sub(r"袋式(?:和|与|、)电除尘", "袋式除尘和电除尘", text)
    tasks = []
    for task in _TASKS:
        if not re.search(task.subject, text):
            continue
        local = _local_text(task, text)
        if not task.asks_for_property(local):
            continue
        tasks.append(task)
    return tasks


def engineering_task(query: str) -> EngineeringTask | None:
    tasks = engineering_tasks(query)
    return tasks[0] if len(tasks) == 1 else None
