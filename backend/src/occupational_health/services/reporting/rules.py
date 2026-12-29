"""Select leads by report stage, activity and exposure. Never infer compliance."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from occupational_health.services.reporting.requirements import PARTS, ROWS, edition

if TYPE_CHECKING:
    from occupational_health.services.reporting.planning import _Plan

# Keys are source sheet rows. Each tuple is a set of independent lookups.
# Manufacturing a product and merely using it are different triggers.
FURNITURE = (
    r"家具(?:制造|生产|厂|加工|企业|行业|车间|项目)|(?:实木|木制|木质|木器|板式|金属|塑料)家具"
    r"|(?:所属行业|行业)[:为 ]*家具"
)
_INDUSTRIES = {
    FURNITURE: (337,),
    r"电子(?:制造|工业|元件生产|厂|产品制造|设备制造)": (334,),
    r"纺织|纺纱|织布|印染厂": (345,),
    r"纺织印染|印染(?:厂|企业|车间|工序|作业)": (324,),
    r"木材加工|木料加工|锯木厂": (331, 351),
    r"石棉(?:制品生产|制品制造|生产|制品厂|矿山|矿开采)": (288,),
    r"煤层气开采": (287,),
    r"铁矿(?:采|选|山)": (289,),
    r"金矿开采|黄金开采": (290,),
    r"农药(?:贮运|储运|销售|施用|使用)|施用农药": (294,),
    r"炭素生产|炭素厂": (295,),
    r"日用化学产品生产|日化厂": (296,),
    r"涂料(?:制造|生产|加工|厂)|油漆厂|生产涂料": (297,),
    r"焦化(?:厂|企业|行业)|炼焦": (298,),
    r"制药|药品生产": (299,),
    r"铸造": (301,),
    r"铅冶炼|炼铅": (303,),
    r"铝电解|电解铝": (304,),
    r"黑色金属冶炼|钢铁冶炼|轧钢": (305,),
    r"氧化铝厂|氧化铝生产": (307,),
    r"铝加工": (308,),
    r"轧钢": (309,),
    r"钢铁冶炼|炼钢厂": (310,),
    r"烧结球团|钢铁.{0,6}烧结": (311,),
    r"陶瓷(?:生产|厂|制造)": (312,),
    r"石英砂厂|石英粉厂|滑石粉厂": (313,),
    r"耐火材料(?:厂|企业|生产)": (314,),
    r"石材加工": (315,),
    r"水泥(?:厂|生产|制造)": (316,),
    r"玻璃(?:厂|生产|制造)": (317,),
    r"建筑施工|建筑行业|建筑工地": (318, 320),
    r"工程爆破|爆破炮烟": (319,),
    r"焊条生产|电焊条厂": (321,),
    r"亚麻原料生产": (322,),
    r"服装干洗|干洗店": (323,),
    r"汽车铸造|汽车.{1,5}铸造": (325,),
    r"中小(?:型)?箱包加工": (326,),
    r"造纸": (327, 349),
    r"中小(?:型)?制鞋": (328,),
    r"火力发电|火电厂|燃煤电厂": (329,),
    r"珠宝玉石加工|宝石加工": (330, 353),
    r"硅太阳能电池(?:生产|制造|厂)": (332,),
    r"城镇污水处理厂|城市污水处理厂": (335,),
    r"革类加工|皮革加工": (336,),
    r"制革": (338,),
    r"粮食加工": (339,),
    r"酿酒|酒类生产|酒厂": (340,),
    r"自来水厂|自来水生产": (341,),
    r"仓储业|仓储企业": (342,),
    r"印刷(?:厂|企业|行业)": (343,),
    r"城镇燃气": (344,),
    r"卷烟制造|卷烟厂": (346,),
    r"建材物流": (347,),
    r"汽车制造|整车生产|汽车厂": (348,),
    r"制鞋|鞋厂": (350,),
    r"箱包加工": (352,),
    r"隧道运营": (354,),
}

_PROCESSES = {
    r"无泵型采样|无泵采样": (104,),
    r"粉尘采样器": (106,),
    r"呼吸性粉尘个体采样器": (105,),
    r"粉尘物性": (30,),
    r"局部排风|控制风速": (265,),
    r"吸尘罩|排风罩|集气罩": (250,),
    r"通风除尘系统|除尘系统运行": (267,),
    r"袋式除尘|布袋除尘": (251,),
    r"焊接烟尘净化器|焊烟净化器": (252,),
    r"电镀": (306,),
    r"密闭空间|受限空间|有限空间": (274,),
    r"手持式机械|手传振动|手臂振动": (273,),
    r"硫化氢": (276,),
    r"氯气": (277,),
    r"正己烷": (279,),
    r"石棉": (280,),
    r"人造矿物纤维绝热棉": (281,),
    r"铅作业|铅烟|铅尘|铅冶炼": (272,),
    r"血源性病原体|针刺伤": (275,),
    r"煤尘": (115,),
    r"高毒物品": (357, 358),
    r"警示标识|警示标志": (356,),
    r"有毒气体检测报警|有毒气体报警": (359,),
    r"自吸过滤式.{0,5}适合性": (361,),
    r"低温作业": (108,),
    r"有毒作业.{0,6}分级": (116,),
    r"化学.{0,6}风险评估": (114,),
    r"毒物危害程度分级": (113,),
    r"职业健康促进": (269,),
}

_MEASURE = {
    "苯": "300.66",
    "甲苯": "300.66",
    "二甲苯": "300.66",
    "乙苯": "300.66",
    "苯乙烯": "300.68",
    "氯苯": "300.81",
    "丙酮": "300.103",
    "甲醇": "300.84",
    "甲醛": "300.99",
    "正己烷": "300.60",
    "乙草胺": "300.165",
    "三甲基氯化锡": "300.27",
    "乙酸乙酯": "300.59",
    "一氧化碳": "300.37",
    "二氧化碳": "300.37",
    "二硫化碳": "300.38",
    "氨": "160.29",
    "硫化氢": "160.33",
    "氯气": "160.37",
    "三氯乙烯": "300.78",
    "四氯乙烯": "300.78",
    "二氯甲烷": "300.73",
}

_METHODS = {
    r"手传振动|手臂振动": "189.9",
    r"紫外辐射|紫外线": "189.6",
    r"微波辐射": "189.5",
    r"激光辐射": "189.4",
    r"超高频电磁场": "189.1",
    r"(?<!超)高频电磁场": "189.2",
    r"石棉纤维": "192.5",
    r"游离二氧化硅|矽尘": "192.4",
    r"总粉尘|总尘": "192.1",
    r"呼吸性粉尘|呼尘": "192.2",
}


def add_requirements(p: _Plan, names: dict[str, str], chemical_ids: dict[str, str]) -> None:
    """Make each identified document an independently reviewable question."""
    existing = {r["id"]: r for r in p.items}
    covered = {edition(row["standards"][0]) for row in p.items if len(row["standards"]) == 1}
    seen = set()

    def check(ref: int | str, trigger: str, *, kind="control", need="", target="", key=""):
        if not trigger:
            return
        row = ROWS[ref] if isinstance(ref, int) else PARTS[edition("GBZ/T " + ref)]
        number = row["number"]
        if (number, key) in seen or (not key and number in covered):
            return
        seen.add((number, key))
        if kind == "scope":
            step = "划定评价范围、选用导则和拟定报告提纲前"
            target = target or "适用范围 评价内容 评价程序"
        elif kind == "method":
            step = "制订采样方案、选择方法或采信检测结果前"
            target = target or "适用范围 采样 测量方法"
        elif kind == "grading":
            step = "决定作业分级方法和分级参数前"
            target = "适用范围 分级依据"
        else:
            step = "识别工序危害、评价防护和提出措施前"
            target = target or "适用范围 工艺 防护措施"
        slug = re.sub(r"[^a-z0-9]+", "_", number.lower())
        facts = [("核对触发该项的工艺、对象或评价阶段", trigger)]
        if need:
            facts.append((need, ""))
        p.add(
            "req_" + slug + key,
            row["name"] + ("（" + target.split()[0] + "）" if key else ""),
            trigger,
            kind,
            step,
            f"{number} {target}",
            (number.rsplit("-", 1)[0],),
            *facts,
        )
        p.items[-1]["requirement"] = number

    stage = p.report
    if stage != "待确认":
        check(244, stage, kind="scope")
    furniture = p.find(FURNITURE)
    wood = p.find(r"(?:木制|木质|实木|板式木|木器)家具|家具.{0,8}以木材为主")
    other = p.find(r"(?:金属|塑料|非木制|非木质|钢制|玻璃)家具")
    if furniture and not (other and not wood):
        need = "" if wood else "先确认是否属于木制家具制造业，补产品材质及生产范围"
        if stage != "待确认":
            check(
                {"预评价": 248, "控制效果评价": 259, "现状评价": 264}[stage],
                furniture,
                kind="scope",
                need=need,
            )
        else:
            p.missing.append("确认产品材质及评价阶段后选择木制家具评价细则")
    for pattern, choices in [
        (r"石棉矿山|石棉矿开采", (246, 257, 262)),
        (r"石棉制品(?:业|厂|制造|生产|企业)", (247, 258, 263)),
    ]:
        if stage != "待确认":
            check(
                dict(zip(("预评价", "控制效果评价", "现状评价"), choices, strict=True))[stage],
                p.find(pattern),
                kind="scope",
            )
    if stage == "控制效果评价":
        check(260, p.find(r"火力发电|火电厂|燃煤电厂"), kind="scope")
    design = p.find("设计专篇|防护设施设计文件")
    if design:
        check(255, design, kind="scope")
        check(253, p.find("水泥生产|水泥厂"), kind="scope")
        check(254, p.find("汽车制造|汽车厂"), kind="scope")
    matched_industry = False
    for rules in (_INDUSTRIES, _PROCESSES):
        for pattern, refs in rules.items():
            lead = p.find(pattern)
            if not lead:
                continue
            if rules is _INDUSTRIES:
                matched_industry = True
            for ref in refs:
                need = ""
                if ref == 345 and p.find(r"石棉纺织|石棉等矿棉|矿棉纺织"):
                    p.missing.append("石棉等矿棉纺织不在 WS 717 范围，应核实专用防护依据")
                    continue
                if ref in (345, 337, 334) and not (
                    "chemical_identity" in existing
                    or "dust_control" in existing
                    or p.find("接尘|接毒|烟尘|有毒物质")
                ):
                    need = "确认是否存在产尘或接毒工序，不能据防尘防毒规范判断其他因素"
                if ref == 337:
                    check(ref, lead, need=need, target="工程防护措施 生产工艺 局部排风 尘毒控制")
                elif ref in (30, 104, 105, 106):
                    check(ref, lead, kind="method")
                else:
                    check(ref, lead, need=need)
    if matched_industry:
        p.missing = [s for s in p.missing if not s.startswith("所属行业")]
    # This industry-wide clause does not require a manual booth. Keep the
    # separate WS 704 checklist item for the remaining engineering requirements.
    if furniture and "spray_ventilation" in existing:
        spray = existing["spray_ventilation"]
        for row in p.items:
            if row.get("requirement") == "WS 704-2010":
                row["spray_applicable"] = True
        if not spray["standards"]:
            spray["standards"] = ["WS 704"]
            spray["lookup_standards"] = ["WS 704"]
            spray["query"] = (
                "家具制造业 7.13 喷漆或喷涂作业 独立的密闭喷漆间 操作人员工作位置处的风速"
            )
        spray["position_check"] = (
            "按作业位置核对风速、气流组织、密闭与净化，不用控制面均值代替人员位置测值"
        )
    if "spray_ventilation" in existing and furniture and p.find(r"(?:手工|人工|手动)喷涂"):
        check(
            355,
            existing["spray_ventilation"]["trigger"],
            need="确认涂料种类、喷涂设备和场所是否属于手动喷漆房",
        )
    if "welding_ventilation" in existing:
        existing["welding_ventilation"]["standards"] = ["WS 706"]
    if "dust_control" in existing:
        existing["dust_control"]["standards"] = ["GBZ/T 340"]
        dust = existing["dust_control"]["trigger"]
        check(
            109,
            dust,
            kind="grading",
            need=""
            if p.find("接触(?:生产性)?(?:煤尘|矽尘|木粉尘)|尘种已核实") and not p.proposed
            else "先核实是否接触生产性粉尘及尘种",
        )
        check(31, dust, kind="method")
        if not p.find("总尘|总粉尘|呼吸性粉尘|呼尘|石棉纤维"):
            p.missing.append("核实尘种与粒径组分后选择 GBZ/T 192 分册，区分总尘和呼吸性粉尘")
    if "heat_limit" in existing:
        heat = existing["heat_limit"]["trigger"]
        check(111, heat, kind="grading")
        check("189.7", heat, kind="method")
    if "chemical_identity" in existing:
        check(278, existing["chemical_identity"]["trigger"])
        if names:
            check(110, existing["chemical_identity"]["trigger"], kind="grading")
        if p.find("有机溶剂|稀释剂") or set(names) & {
            "苯",
            "甲苯",
            "二甲苯",
            "丙酮",
            "甲醇",
            "乙醇",
            "正己烷",
            "乙酸乙酯",
        }:
            check(
                360,
                existing["chemical_identity"]["trigger"],
                need=""
                if p.find(r"(?:用人单位|本单位|全厂)仅存在有机溶剂作业场所")
                and not p.find(r"粉尘|烟尘|其他有害气体|矽尘|木尘|电焊|打磨|还有其他")
                and not p.find(r"是否仅|待核实|可能仅|尚未确认|拟仅")
                else (
                    "核实单位是否仅存在有机溶剂作业场所，排查其他有害气体和粉尘等，"
                    "核对溶剂用途及质量占比"
                ),
            )
    for pattern, part in _METHODS.items():
        check(part, p.find(pattern), kind="method")
    for subject, lead in names.items():
        part = _MEASURE.get(subject)
        if part:
            check(
                part,
                lead,
                kind="method",
                target=subject + " 本部分适用于工作场所空气中 浓度的检测",
                key="_" + chemical_ids[subject],
            )
            p.items[-1]["analyte"] = subject
        else:
            p.missing.append(
                f"另查{subject}的专属空气检测方法，核实 GBZ/T 160、300 的适用范围及替代关系"
            )
    # A substance name by itself is not evidence of biological monitoring.
    for row in ROWS.values():
        if row["count"] != 1 or not row["group"].startswith("18.1.2"):
            continue
        match = re.fullmatch(r"职业接触(.+)的生物限值", row["name"])
        if match and match[1] in names and p.find("生物监测|生物限值|尿样|血样"):
            check(row["row"], names[match[1]], kind="method", target="生物限值 指标 采样时间")
