"""Plan questions from project descriptions, independently of retrieval results.

The patterns recognise leads, never applicability or compliance. A positive
match means only that material was mentioned. A reviewer still has to check
its source, representativeness, edition and applicability to each job.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date

from occupational_health.services.reporting.rules import FURNITURE, add_requirements
from occupational_health.services.reporting.verified import change_rows

_REPORTS = {
    "预评价": (
        r"预评价|预评(?!估)",
        "建设项目职业病危害预评价 评价范围 可行性研究报告",
        ("GBZ/T 196", "GBZ 331"),
    ),
    "控制效果评价": (
        r"控制效果评价|控评",
        "评价范围 以建设项目工程分析 试运行期间 职业病危害评价范围",
        ("GBZ/T 197", "GBZ 331"),
    ),
    "现状评价": (
        r"现状评价|现评",
        "用人单位职业病危害现状评价 评价范围 评价单元",
        ("WS/T 751", "GBZ 331"),
    ),
    "待确认": (r"(?!)", "职业卫生技术服务工作规范 职业病危害评价 适用范围", ()),
}

_INDUSTRY = (
    r"家具|木器|木材加工|木制品|汽车制造|机械制造|金属加工|化工|制药|电子制造|"
    r"造船|钢铁|冶金|铸造|水泥|陶瓷|煤矿|矿山|采矿|发电|电厂|建材|纺织|印刷|"
    r"造纸|皮革|橡胶|塑料制品|食品加工|建筑施工|医院"
)
_PROCESS = (
    r"喷漆|喷涂|涂装|打磨|砂磨|抛光|切割|焊接|电焊|破碎|粉碎|筛分|投料|清洗|"
    r"电镀|酸洗|冶炼|熔炼|装卸|工艺流程图|工艺清单"
)
_CHEMICALS = {
    "苯": "benzene",
    "甲苯": "toluene",
    "二甲苯": "xylene",
    "乙苯": "ethylbenzene",
    "苯乙烯": "styrene",
    "氯苯": "chlorobenzene",
    "氨": "ammonia",
    "丙酮": "acetone",
    "乙醇": "ethanol",
    "甲醇": "methanol",
    "甲醛": "formaldehyde",
    "正己烷": "hexane",
    "乙酸乙酯": "ethyl_acetate",
    "乙草胺": "acetochlor",
    "三甲基氯化锡": "trimethyltin_chloride",
    "硫化氢": "hydrogen_sulfide",
    "氯气": "chlorine",
    "一氧化碳": "carbon_monoxide",
    "二氧化碳": "carbon_dioxide",
    "二硫化碳": "carbon_disulfide",
    "三氯乙烯": "trichloroethylene",
    "四氯乙烯": "tetrachloroethylene",
    "二氯甲烷": "dichloromethane",
}


# Do not interpret a shorter name inside a different chemical as a second
# analyte. Names outside this small vocabulary require manual identification.
def _chemical_pattern(names: str) -> str:
    return (
        r"(?<![一二三四五六甲乙丙丁氯氟溴碘硝羟基氧聚异偏环酚硫苯])"
        rf"(?:{names})(?!乙烯|乙醇|乙酸酯|二异氰酸酯|[二三]?(?:胺|酚)|酸|酐|基|环|甲酸|甲醛|醚|钠|钾|类|纶)"
    )


_CHEMICAL_NAME = _chemical_pattern("|".join(sorted(_CHEMICALS, key=len, reverse=True)))
ETHANOL_ALIAS = (
    r"(?<![\d-])64-17-5(?![\d-])|(?<![a-z-])(?:ethanol|ethyl\s+alcohol|etoh)(?![a-z-])"
    r"|酒精(?!灯|计|测试仪)"
)
_NEGATION = re.compile(
    r"(?:没有|不存在|不含|不再|不涉及|不使用|不接触|不产生|不从事|不生产|不属于|不做|无需|取消|排除|"
    r"未(?:提供|给出?|说明|明确|检测|核实|见到?|使用|涉及|接触|配置|开展|发现|含有?|采用|进行)|"
    r"无(?!机|纺|缝|线|关|法)|缺少|缺乏|缺失|尚缺|未知|待查|不确定|待补)"
    r"[\u4e00-\u9fff、 :]{0,18}$|(?:不|未|非|缺)\s*$"
)
_MISSING = re.compile(
    r"^(?:的)?(?:检测|测量|监测|使用|接触|检查)?(?:数据|情况|结果|记录|资料|报告)?"
    r"[: ]*(?:未提供|暂无|未知|待核|待补|不明|未测|不详|缺失|未说明|未确定|为无|无$)"
)
_HOURS = r"(?:\d{1,2}(?:\.\d+)?|十二|十一|十|九|八|七|六)\s*(?:小时|h(?![a-z]))"
_DAILY = (
    rf"(?:(?:每日|每天|每班|日工作|日接触|班次|工时|工作|上班|作业|接触)"
    rf"(?:工作|作业|接触|上班|时长|时间|制|为|约|[: ]){{0,3}}{_HOURS}|"
    rf"{_HOURS}\s*(?:/\s*[日天班]|工作制|班制|一班))"
)
_WEEK = (
    r"(?:每周|一周|周工作)\s*(?:工作|上班|出勤)?\s*"
    r"[一二三四五六七1-7]\s*(?:[天日]|d\b|d(?=工作))"
)
_LEVEL = r"(?:等效(?:连续)?(?:A计权|A)?声级|L[Ee][Xx]|L[Aa][Ee][Qq])[^,。;]{0,14}\d+(?:\.\d+)?\s*dB"
_VELOCITY = r"(?:控制|断面|平均|实测|设计)?风速\s*(?:为|约|[:=])?\s*\d+(?:\.\d+)?\s*(?:m/s|米/秒)"


def _date(value: str) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        return ""
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return ""


def _long_shift(text: str) -> bool:
    match = re.search(r"\d+(?:\.\d+)?|十二|十一|十|九", text)
    if not match:
        return False
    return not match[0].isascii() or float(match[0]) > 8


class _Plan:
    def __init__(self, text: str, report_type: str, as_of: str):
        # Separate negated lists from affirmative clauses. Never convert a
        # missing document into evidence that a hazard or device is absent.
        self.parts = [
            p.strip() for p in re.split(r"[,。;!?\n]|但|然而|实际使用|改用|而是", text) if p.strip()
        ]
        self.items: list[dict] = []
        types = [
            name
            for name, (pattern, _, _) in _REPORTS.items()
            if (re.search(pattern, report_type) if report_type else self.find(pattern))
        ]
        self.report = types[0] if len(types) == 1 else "待确认"
        self.proposed = self.report == "预评价"
        self.date = _date(as_of)
        self.missing: list[str] = []
        if self.report == "待确认":
            self.missing.append("本次评价类型（预评价、控制效果评价或现状评价）")
        if not self.date:
            self.missing.append("有效的评价基准日（YYYY-MM-DD）")
        if not self.find(_INDUSTRY):
            self.missing.append("所属行业及适用的行业文件")
        if not self.find(r"所在地[:为]|位于.{2,12}[省市县区]|[\u4e00-\u9fff]{2,6}省.{1,6}市"):
            self.missing.append("项目所在地和地方要求")
        if not self.find(r"第\d+页|记录号|编号[:为]|图号|附件\d+|资料来源[:为]"):
            self.missing.append("项目资料名称、版次及页码或记录号")

    def hits(self, pattern: str):
        for part in self.parts:
            for match in re.finditer(pattern, part, re.I):
                before = part[max(0, match.start() - 30) : match.start()].rstrip()
                after = part[match.end() : match.end() + 35].lstrip()
                if _NEGATION.search(before) or _MISSING.search(after):
                    continue
                yield match[0], part[max(0, match.start() - 25) : match.end() + 35]

    def find(self, pattern: str) -> str:
        return next((excerpt for _, excerpt in self.hits(pattern)), "")

    def require(self, label: str, pattern: str) -> tuple[str, str]:
        return label, self.find(pattern)

    def measurement(self, label: str, pattern: str) -> tuple[str, str]:
        # Do not substitute a design value for an observation or vice versa.
        estimate = r"设计|类比|预测|预计|拟设"
        for _, excerpt in self.hits(pattern):
            if bool(re.search(estimate, excerpt)) == self.proposed:
                return label, excerpt
        return label, ""

    def add(
        self,
        key: str,
        topic: str,
        trigger: str,
        kind: str,
        timing: str,
        query: str,
        standards: tuple[str, ...],
        *facts: tuple[str, str],
        subject: str = "",
    ) -> None:
        self.items.append(
            {
                "id": key,
                "topic": topic,
                "trigger": trigger,
                "kind": kind,
                "timing": timing,
                "query": query,
                "standards": list(standards),
                "required_facts": [label for label, _ in facts],
                "fact_leads": {label: lead for label, lead in facts if lead},
                "missing_facts": [label for label, lead in facts if not lead],
                **({"subject": subject} if subject else {}),
            }
        )


def _scope(p: _Plan) -> None:
    _, query, standards = _REPORTS[p.report]
    step = "确定评价范围和划分单元前"
    p.add(
        "scope",
        "评价类型、范围和适用文件",
        f"本次报告类型为{p.report}",
        "scope",
        step,
        query,
        standards,
        ("报告类型", "" if p.report == "待确认" else p.report),
        ("评价基准日", p.date),
        p.require("项目边界和评价单元", r"评价范围[:为]|评价单元[:为]|范围清单|边界图"),
        p.require(
            "可研或设计文件" if p.proposed else "生产布局或项目资料",
            r"可研|可行性研究报告|设计文件" if p.proposed else r"平面图|布置图|项目资料清单",
        ),
    )
    reuse = p.find(r"利旧|沿用|继续(?:使)?用(?:老|原|现有)|依托(?:原|现有)|保留原有")
    change = p.find(r"技术改造|技改|改扩建|扩建|改建")
    excluded = any(re.search(r"(?:无|不涉及|不|未)(?:利旧|沿用)", part) for part in p.parts)
    if reuse or (change and not excluded):
        topic = "利旧设施及管理边界" if reuse else "改造范围及是否涉及利旧"
        prefix = "建设项目职业病危害预评价" if p.proposed else "建设项目职业病危害评价"
        p.add(
            "reuse",
            topic,
            reuse or change,
            "scope",
            step,
            f"{prefix} 技术改造项目 利旧 评价范围 职业卫生管理情况",
            ("GBZ/T 196",) if p.proposed else (),
            p.require("新建、改造与利旧清单", r"利旧清单|新旧设施清单|利旧设备明细"),
            (
                "共用系统边界与负荷",
                p.find(r"共用系统边界|共用系统图") and p.find(r"共用系统负荷|负荷核算"),
            ),
            p.require("原有职业卫生管理资料", r"职业卫生管理(?:记录|档案|台账)"),
        )
    if p.report == "控制效果评价":
        p.add(
            "trial_operation",
            "试运行工况与评价代表性",
            p.report,
            "scope",
            "采用试运行检测结果前",
            "控制效果评价 试运行情况 生产负荷 防护设施",
            ("GBZ/T 197", "GBZ 331"),
            p.require("试运行记录", r"试运行(?:记录|日志|报告)"),
            p.require("生产负荷与设计能力", r"(?:负荷|达产率)[约为: ]*\d+%"),
            p.require("防护设施同步运行记录", r"防护设施.{0,6}运行(?:记录|台账)"),
        )
    p.add(
        "hazard_identification",
        "逐工序识别危害因素及接触岗位",
        p.find(_PROCESS) or "核对各评价单元，补查未识别的工艺和物质",
        "identification",
        "确定危害清单或排除某因素前",
        "职业病危害因素调查内容 生产过程中产生的职业病危害因素"
        if p.report == "控制效果评价"
        else "职业病危害因素识别 原辅材料 生产工艺 接触岗位",
        standards,
        p.require("工艺与设备", _PROCESS),
        p.require("原辅材料成分清单", r"原辅材料清单|成分表|配方表|SDS|安全技术说明书"),
        p.require("岗位及作业内容", r"岗位清单|岗位说明|工种清单|\w{2,6}岗位"),
    )


def _baseline(p: _Plan) -> None:
    """Do not rely on explicit hazard words to discover basic report topics."""
    if p.report == "待确认":
        return
    _, _, standards = _REPORTS[p.report]
    query = {
        "预评价": "建设项目职业病危害预评价 主报告 章节与内容",
        "控制效果评价": "建设项目职业病危害控制效果评价 主报告 章节与内容",
        "现状评价": "GBZ 331 6.2.9.2.4 职业病危害防护措施调查与评价",
    }[p.report]
    p.add(
        "report_content",
        f"{p.report}报告编制与内容完整性",
        p.report,
        "scope",
        "拟定提纲前及交稿前逐项复核",
        query,
        standards,
        p.require("报告提纲与附件目录", r"报告提纲|附件目录|报告目录"),
        p.require("评价单元及项目资料目录", r"评价单元清单|资料目录"),
    )
    if p.report == "现状评价":
        for key, topic, section in (
            ("report_conclusion", "评价结论", "6.2.9.2.5"),
            ("report_recommendations", "补充措施和建议", "6.2.9.2.6"),
        ):
            p.add(
                key,
                topic,
                p.report,
                "management",
                f"汇总{topic}前",
                f"GBZ 331 {section} {topic}",
                ("GBZ 331",),
                p.require("各单元核查记录与未解决问题", r"分项核查记录|问题清单|评价单元核查表"),
            )
    phase = "拟建设计" if p.proposed else "现场调查"
    trigger = f"{p.report}需逐项核实适用范围"
    p.add(
        "site_layout",
        "总平面布置与功能分区的适用要求",
        trigger,
        "control",
        "评述选址、分区和相邻影响前",
        "工业企业 总平面布置 功能分区 风向",
        ("GBZ 1",),
        p.require(f"{phase}总平面布置图", r"总平面(?:布置)?图|总图"),
        p.require("相邻设施和风向资料", r"风玫瑰图|风向资料|相邻设施清单"),
    )
    p.add(
        "building_hygiene",
        "建筑卫生学及工作场所条件",
        trigger,
        "control",
        "评价厂房和作业环境前",
        "厂房设计 建筑方位 自然通风 自然采光 照明",
        ("GBZ 1",),
        p.require(f"{phase}建筑和车间布置图", r"建筑图|建筑平面图|车间布置图"),
        p.require("采光、照明和通风资料", r"建筑卫生学资料|采光设计|照明检测报告"),
    )
    p.add(
        "auxiliary_rooms",
        "辅助用室的设置及适用条件",
        trigger,
        "control",
        "确定卫生特征和辅助设施需求前",
        "工业企业 辅助用室 车间卫生特征 更衣室",
        ("GBZ 1",),
        p.require("岗位卫生特征及污染情况", r"卫生特征分类|污染情况调查"),
        p.require("最大班人数及用室配置", r"最大班.{0,5}\d+人|辅助用室清单"),
    )
    p.add(
        "work_organization",
        "岗位、劳动组织与接触时间",
        trigger,
        "identification",
        "划分接触组和选取代表性工况前",
        "建设项目 工程分析 劳动定员 劳动组织 工作制度 接触时间"
        if p.report == "控制效果评价"
        else f"职业病危害{p.report} 劳动组织 岗位 接触时间",
        standards,
        p.require("岗位定员", r"定员.{0,4}\d+人|岗位人数表"),
        p.require("每日作业安排", _DAILY),
        p.require("每周工作日数", _WEEK),
    )
    p.add(
        "occupational_management",
        "职业卫生管理安排及执行资料",
        trigger,
        "management",
        "评述管理要求和措施前",
        "职业病危害预评价 职业卫生管理制度 培训 告知"
        if p.proposed
        else "职业卫生管理情况 职业卫生管理制度与操作规程及执行情况 职业病危害告知 职业卫生培训",
        standards,
        p.require("管理机构和制度资料", r"职业卫生管理制度|管理机构文件"),
        p.require(
            "拟定培训及告知安排" if p.proposed else "培训及告知记录",
            r"培训计划|告知方案" if p.proposed else r"培训记录|告知记录",
        ),
    )


def _noise(p: _Plan, trigger: str) -> None:
    hours = p.require("岗位每日接触时间", rf"(?:接触|暴露)(?:时间|时长)?[为约: ]*{_HOURS}")
    days = p.require("每周工作日数", _WEEK)
    level = p.measurement(
        "类比或预测等效声级及单位" if p.proposed else "等效声级实测值及单位", _LEVEL
    )
    record = p.require(
        "类比工况与可比性资料" if p.proposed else "代表性测量记录和工况",
        r"可比性分析|类比调查记录" if p.proposed else r"噪声(?:测量|检测)(?:记录|报告)",
    )
    p.add(
        "noise_method",
        "噪声测量方法及代表性",
        trigger,
        "method",
        "选择测量方法或采信声级数据前",
        "工作场所 噪声 测量方法 等效声级",
        ("GBZ/T 189.8",),
        p.require("噪声类型和作业时段", r"非稳态|稳态噪声|脉冲噪声"),
        hours,
        record,
    )
    p.add(
        "noise_limit",
        "噪声职业接触限值及工时条件",
        trigger,
        "limit",
        "选取限值、换算或判断达标前",
        "噪声职业接触限值 每天工作时间 8小时 等效声级",
        ("GBZ 2.2",),
        hours,
        days,
        level,
        record,
    )
    p.add(
        "noise_grading",
        "噪声作业分级的适用性与计算依据",
        trigger,
        "grading",
        "决定是否分级和计算级别前",
        "噪声作业 分级依据 接触时间 接触噪声水平",
        ("GBZ/T 229.4",),
        hours,
        days,
        level,
    )
    p.add(
        "hearing_protection",
        "听力保护计划与防护措施",
        trigger,
        "control",
        "判断听力保护措施是否充分前",
        "噪声风险管理 听力保护计划 制定与落实",
        ("WS/T 754",),
        level,
        p.require("听力保护计划资料", r"听力保护计划(?:文本|文件|记录|草案)"),
        p.require("护听器选型和衰减资料", r"衰减值|SNR\s*\d+|护听器选型记录"),
    )
    p.add(
        "noise_surveillance",
        "噪声接触人员健康检查对象与周期",
        trigger,
        "surveillance",
        "确定检查对象、项目和周期前",
        "噪声作业岗位 在岗期间 健康检查周期 噪声暴露",
        ("GBZ 188",),
        level,
        hours,
        p.require("接触人员和监护阶段", r"上岗前|在岗期间|离岗时"),
    )


def _chemicals(p: _Plan, trigger: str, names: dict[str, str]) -> None:
    p.add(
        "chemical_identity",
        "核对原辅材料、混合物成分与可能接触的物质",
        trigger,
        "identification",
        "选用物质名称、类别和限值表行前",
        "工程分析 主要原辅材料 化学品的成分 用量 职业卫生调查"
        if p.report == "控制效果评价"
        else "职业病危害因素识别 原辅材料 成分 化学品安全技术说明书",
        (*_REPORTS[p.report][2], "GBZ/T 277"),
        p.require("完整成分与含量资料", r"组分及含量|成分及含量|配方表|SDS|安全技术说明书"),
        p.require("物质标识及形态", r"\d{2,7}-\d{2}-\d|物质标识清单"),
    )
    for name, excerpt in names.items():
        # A concentration supplied for a different analyte must not fill this field.
        subject = _chemical_pattern(name)
        value = (
            subject + r"(?:的|实测|检测|浓度|预测|类比|结果|值|PC-TWA|PC-STEL|"
            r"MAC|8\s*h\s*时间加权平均浓度|8\s*h\s*TWA|C-?TWA|为|[:= ]){0,9}"
            r"\d+(?:\.\d+)?\s*(?:mg|μg|g)\s*/\s*m3"
        )
        p.add(
            f"{_CHEMICALS[name]}_limit",
            f"{name}职业接触限值及修改单",
            excerpt,
            "limit",
            f"选用{name}的表行、指标或判定接触水平前",
            f"{name} 职业接触限值",
            ("GBZ 2.1",),
            p.require(f"{name}接触时段与时长", rf"{subject}接触.{{0,5}}{_HOURS}"),
            p.measurement(
                f"{name}类比或预测浓度及单位" if p.proposed else f"{name}实测浓度及单位", value
            ),
            p.require(
                f"{name}的采样和统计口径",
                rf"{subject}(?:的|实测|检测| ){{0,3}}(?:8\s*h\s*)?(?:PC-TWA|PC-STEL|"
                r"MAC|时间加权|C-?TWA|TWA)",
            ),
            subject=name,
        )
        # Never substitute a biological limit for an airborne concentration.
        changes = change_rows(p.date, subject=name)
        p.items[-1]["amendments"] = [c for c in changes if c["medium"] == "空气"]
        biological = [c for c in changes if c["medium"] != "空气"]
        if biological:
            p.add(
                f"{_CHEMICALS[name]}_biological",
                f"{name}生物监测指标及修改单",
                excerpt,
                "limit",
                "采用尿或血样结果前",
                f"{name} 尿中 血中 生物监测指标 生物限值 修改单",
                ("GBZ 2.1",),
                p.require("生物样品种类与采样资料", r"尿样|血样|生物监测报告"),
                p.require("实测指标、单位与检验记录", r"生物监测原始记录"),
                subject=name,
            )
            p.items[-1]["medium"] = "biological"
            p.items[-1]["amendments"] = biological
    if names:
        p.add(
            "chemical_method",
            "化学因素采样与检测资料适用性",
            trigger,
            "method",
            "选择采样方案或采用检测数据前",
            "工作场所空气 有害物质 采样对象 采样时间",
            ("GBZ 159",),
            p.require("采样对象、点位与时段资料", r"采样方案|采样记录"),
            p.require("检测方法及原始记录", r"检测原始记录|检测方法编号"),
        )
    if len(names) > 1:
        p.add(
            "combined_exposure",
            "核对多物质接触的评价条件",
            trigger,
            "method",
            "确定各物质能否分别评价或合并计算前",
            "A.3.2 混合接触的控制 毒理学资料 相互作用的类型",
            ("GBZ 2.1",),
            p.require("同一岗位的接触时序和共存条件", r"接触时序|同时接触记录|共存条件"),
            p.require("各成分、靶器官和作用机制", r"联合作用分析|作用机制资料"),
        )


def _processes(p: _Plan, spray: str, dust: str) -> None:
    if spray:
        furniture = p.find(FURNITURE)
        manual = p.find(r"手动喷漆|手工喷漆|人工喷漆")
        query = "家具制造业" if furniture else "涂装作业"
        query += "手动喷漆房" if manual else "喷漆"
        p.add(
            "spray_ventilation",
            "喷涂通风与防护效果",
            spray,
            "control",
            "判断通风设置和防护效果前",
            f"{query}通风设施 控制风速 测定要求",
            ("WS/T 758",) if furniture and manual else (),
            p.require("作业方式", r"(?:手工|手动|自动|机器人)(?:喷漆|喷涂)"),
            p.require("送排风方式与气流组织", r"上送下排|侧送侧排|横向气流|气流组织图|送排风图"),
            p.measurement("设计控制风速及单位" if p.proposed else "实测控制风速及单位", _VELOCITY),
            p.require(
                "设计与负荷核算资料" if p.proposed else "对应工况的检测报告",
                r"通风设计书|负荷核算" if p.proposed else r"检测报告|检测原始记录",
            ),
        )
        if not (furniture and manual):
            p.items[-1]["lookup_standards"] = (
                ["WS 704", "GBZ/T 194"] if furniture else ["GBZ/T 194"]
            )
    if dust:
        p.add(
            "dust_identification",
            "核实产尘环节、尘种和适用指标",
            dust,
            "identification",
            "判断是否接尘、选择尘种和限值前",
            "生产性粉尘 种类 游离二氧化硅 总尘 呼吸性粉尘",
            ("GBZ 2.1",),
            p.require("粉尘来源及成分", r"尘样成分|粉尘成分|木粉尘|矽尘|煤尘"),
            p.require("粉尘类别与检测依据", r"尘样分析报告|粉尘检测报告|类比粉尘资料"),
        )
        p.add(
            "dust_control",
            "产尘点密闭、排风和除尘措施",
            dust,
            "control",
            "评价防尘措施前",
            "产尘设备 局部排风 吸尘罩 密闭 除尘",
            (),
            p.require("产尘点和除尘布置", r"除尘布置图|除尘设计图|吸尘罩位置"),
            p.require("风量与运行参数", r"风量[为约: ]*\d+\s*m3/h"),
        )
    welding = p.find(r"焊接|电焊|弧焊")
    if welding:
        p.add(
            "welding_ventilation",
            "焊接烟尘及通风措施",
            welding,
            "control",
            "识别焊接危害及评价排烟措施前",
            "焊接工艺 局部通风 排烟",
            (),
            p.require("焊接方法和焊材", r"焊材清单|焊条型号|焊丝型号"),
            p.require("排烟方式及布置", r"排烟布置图|焊接排风设计"),
        )
    heat = p.find(r"高温(?!度计|计|炉型号)|热辐射|暑热|WBGT")
    if heat:
        p.add(
            "heat_limit",
            "高温作业接触条件与限值",
            heat,
            "limit",
            "判定热接触水平前",
            "高温作业 职业接触限值 WBGT 接触时间率 体力劳动强度",
            ("GBZ 2.2",),
            p.require("WBGT 指数与单位", r"WBGT.{0,8}\d+\s*°C"),
            p.require("劳动强度与接触时间率", r"接触时间率.{0,4}\d+%"),
        )


def build_plan(project_facts: str, report_type: str = "", as_of: str = "") -> dict:
    """Return uncapped review items. No result is an evaluation grade or a verified citation."""
    text = unicodedata.normalize("NFKC", project_facts)
    p = _Plan(text, report_type.strip(), as_of)
    _scope(p)
    spray = p.find(r"喷漆|喷涂|涂装")
    dust = p.find(r"粉尘|矽尘|煤尘|木尘|石棉尘|打磨|砂磨|破碎|粉碎|筛分")
    names = dict(p.hits(_CHEMICAL_NAME))
    # Match only standalone synonyms or a complete CAS. A commercial product
    # labelled 酒精 still needs an SDS; the match only starts a lookup.
    alias = p.find(ETHANOL_ALIAS)
    if alias and "乙醇" not in names:
        names["乙醇"] = alias
        p.missing.append("按 SDS 核实酒精或英文别名是否为乙醇（64-17-5），确认变性剂和实际组分")
    for part in p.parts:
        for m in re.finditer(_CHEMICAL_NAME, part):
            if re.match(
                r"(?:的)?(?:检测|测量|监测)(?:资料|数据|报告|结果|记录)?"
                r"(?:未提供|缺失|待补|未知)",
                part[m.end() :],
            ) and not _NEGATION.search(part[: m.start()]):
                names.setdefault(m[0], part[:90])
                p.missing.append(f"核实{m[0]}的接触事实及缺少的检测资料")
    chemical = (
        next(iter(names.values()), "")
        or p.find(
            r"化学品|化学物|稀释剂|溶剂|清洗剂|树脂|胶黏剂|胶粘剂|涂料|油漆|酸洗|电镀|"
            r"(?:未知|不明|成分不明)(?:物质|清洗剂|溶剂|化学品|涂料)|"
            r"溶液|苯乙烯|乙苯|氯苯|\d{2,7}-\d{2}-\d"
        )
        or spray
    )
    noise = p.find(r"噪声|噪音|声级|听力保护|护听器|耳塞|耳罩|\d+\s*dB")
    _processes(p, spray, dust)
    if chemical:
        _chemicals(p, chemical, names)
    if not noise:
        # Missing measurements still trigger investigation. Do not treat an explicit
        # exclusion of noise in the process as evidence of exposure.
        noise = next(
            (
                part[:80]
                for part in p.parts
                if re.search(
                    r"(?:未提供|缺少|未开展|未进行|未做|未见|尚无).{0,6}噪声(?:检测|测量|监测)|"
                    r"噪声(?:检测|测量|监测)(?:报告|结果|记录|数据)?(?:未提供|待补|缺失|未知)",
                    part,
                )
            ),
            "",
        )
    if noise:
        _noise(p, noise)
    shift = next((excerpt for hours, excerpt in p.hits(_DAILY) if _long_shift(hours)), "")
    shift = shift or p.find(r"超时工作|延长工时|超长班次|长班制|超时作业")
    special_week = next((part for week, part in p.hits(_WEEK) if not re.search("5|五", week)), "")
    if shift or special_week:
        p.add(
            "extended_shift",
            "非标准工时的接触时间与换算条件",
            shift or special_week,
            "method",
            "选择时间基准及换算方法前",
            "噪声 每天工作时间 每周工作日 等效声级"
            if noise
            else "不同工时制度 每周工作时间超过40 h 长时间工作 PC-TWA 调整",
            ("GBZ 2.2",) if noise else (("GBZ 2.1",) if chemical or dust else ()),
            p.require("每周工作日数", _WEEK),
            p.require("分时段接触和休息记录", r"接触时间表|作业时间记录|工时台账"),
        )
        if noise and (chemical or dust):
            p.add(
                "chemical_extended_shift",
                "非标准工时下化学有害因素的评价条件",
                shift or special_week,
                "method",
                "确定化学因素接触时间基准及换算方法前",
                "不同工时制度 每周工作时间超过40 h 长时间工作 PC-TWA 调整",
                ("GBZ 2.1",),
                p.require("每周工作日数", _WEEK),
                p.require("分时段接触和休息记录", r"接触时间表|作业时间记录|工时台账"),
            )
    exceptional = p.find(r"检修|维修|受限空间|有限空间|密闭空间|泄漏|应急|事故|异常工况")
    if exceptional or chemical:
        p.add(
            "emergency",
            "异常工况、急性危害及应急需求",
            exceptional or chemical,
            "emergency",
            "判定应急设施或处置措施是否适用前",
            "职业病危害 应急救援设施 急性职业损伤 事故处置",
            ("GBZ 1", "GBZ/T 225"),
            p.require("事故情景和可能受影响岗位", r"事故情景分析|应急风险清单"),
            p.require("应急设施及处置安排", r"应急预案|应急设施清单|应急设计图"),
        )
    hazard = chemical or dust or noise or p.find(r"焊接|电焊|高温|热辐射|WBGT")
    ppe = p.find(r"个体防护|个人防护|口罩|防毒面具|防护用品") or hazard
    if ppe:
        p.add(
            "ppe",
            "个体防护装备的选用与配备",
            ppe,
            "control",
            "判断装备是否适配或建议更换前",
            "个体防护装备 配备规范 选用 配备数量 维护",
            ("GB 39800.1",),
            p.require("岗位危害和防护装备选型资料", r"选型记录|选型依据"),
            p.require("配备与更换安排", r"配备清单|更换周期|领用记录"),
        )
    surveillance = (
        chemical or dust or p.find(r"职业健康检查|职业健康监护|体检|焊接|高温|热辐射|WBGT")
    )
    if surveillance and (not noise or chemical or dust or p.find("焊接|电焊|高温|热辐射|WBGT")):
        p.add(
            "health_surveillance",
            "按接触因素核对健康监护对象与阶段",
            surveillance,
            "surveillance",
            "制定监护建议或判断监护覆盖情况前",
            "职业健康监护 接触职业病危害因素 检查对象 在岗期间",
            ("GBZ 188",),
            p.require("岗位接触人员清单", r"人员清单|接触人员名册"),
            p.require("监护阶段和安排", r"健康监护计划|职业健康检查记录"),
        )
    _baseline(p)
    add_requirements(p, names, _CHEMICALS)
    # Read the scope of the applicable industry guide before reasoning about
    # individual processes. Keep the original order within each phase.
    p.items.sort(key=lambda item: item["kind"] != "scope")
    return {"report_type": p.report, "as_of": p.date, "missing_inputs": p.missing, "items": p.items}
