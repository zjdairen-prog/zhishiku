"""Make the reasoning step explicit between retrieval and the writer's conclusion."""

import re

from occupational_health.services.reporting.checked_sections import ETHANOL_NOTE
from occupational_health.services.reporting.comparison import compute, normalize


def _reference(source):
    text = source["excerpt"]
    match = re.match(
        r"(?:[A-Z]\.)?\d+(?:\.\d+){1,5}(?=\s|[\u4e00-\u9fff])|表\s*(?:[A-Z]\.)?\d+(?:[.-]\d+)*",
        text,
    )
    return {
        "standard_no": source["standard_no"],
        "pages": source["pages"],
        "chunk_id": source["chunk_id"],
        "locator": source.get("locator") or (match[0] if match else ""),
        **{
            k: source[k]
            for k in ("reopened", "pdf_page", "checked_limit", "scope_note")
            if k in source
        },
        "checks": source["issues"],
    }


def _interpret(item, stage):
    key = item["id"]
    if key == "spray_ventilation":
        position = (
            "按 WS 704 第7.13条检查独立密闭、上送下排和操作人员工作位置风速（不小于0.8 m/s），"
            "再查水帘、流水排毒和冲洗设施，不拿控制面平均风速替代人员位置测值。"
            if item["evidence"].get("verification") == "engineering_clause"
            else "核查家具制造业通用要求和手动喷漆房专项测定条件，两种测量位置分开记录。"
            if "WS/T 758" in item["standards"]
            else ""
        )
        return position + (
            (
                "设备清单只能说明配置情况。按岗位核对送排风方向、控制风速、运行负荷和同一工况的接触结果。"
                "没有实测证据时，不能由安装排风机推定控制有效。"
            )
            if stage != "预评价"
            else (
                "核实喷漆方式、拟利用风管和新工序同时运行时的排风能力。对设计参数与预计负荷作比较，投产后再实测验证。"
            )
        )
    if key == "noise_limit":
        return (
            "将班次时长、实际噪声接触时间和每周工作日分开。核实噪声类型后确定日或周等效声级口径。"
            "脉冲噪声另核峰值与脉冲次数。耳塞发放情况不能代替暴露测量。"
        )
    if key == "noise_grading":
        return (
            "按岗位分别核实接触水平和实际接触时长。"
            "轮班、巡检及机修须核实作业时段与测量代表性，不能用车间平均或班次长度直接定级。"
        )
    if key == "hearing_protection":
        return (
            "区分配发、选型、有效衰减和实际佩戴。"
            "结合岗位暴露与听力保护计划核实，不能将标称衰减量直接从测量结果中扣除。"
        )
    if key == "combined_exposure":
        return (
            "逐岗位确认物质是否在同一时段共存，"
            "再核对靶器官、作用机制和各自的评价指标。配方含多种物质不能单独证明需要相加计算。"
        )
    if key in ("extended_shift", "chemical_extended_shift") and "GBZ 2.1" in item["standards"]:
        return (
            "核实每日和每周实际工时与恢复时间。整班和短时间结果分开评价，"
            "先核对 PC-TWA 的调整前提及例外，不得把同一调整系数套用于所有指标。"
        )
    if key == "trial_operation":
        return (
            "先比较试运行和设计负荷，核实防护设施是否同步运行。"
            "工况无法对应时不将一次检测结果外推至整个生产周期。"
        )
    if key == "dust_control":
        return (
            "先核尘种、产尘点和逸散路径，再核实密闭、捕集和除尘设施的对应关系。"
            "打磨工序本身不能证明粉尘成分。"
        )
    if item.get("subject") and item.get("medium") != "biological":
        name = item["subject"]
        if not item["evidence"]["sources"]:
            return (
                f"未定位{name}的独立限值表行。"
                "核对名称、CAS 号、形态与适用文件，不能套用其他物质或推定没有限值。"
            )
        amended = (
            "修改单与主件按相应表行合并使用，不能引用被替换的旧值。"
            if any(c["active"] for c in item.get("amendments", []))
            else ""
        )
        return (
            f"单列{name}的接触岗位、采样时段和统计指标，按相同单位逐列核对。"
            + amended
            + (
                "拟建工况只能用经核实的预测或类比证据。"
                if stage == "预评价"
                else "成分说明或只有检测结果的描述不能代替实测数值。"
            )
        )
    if item.get("analyte"):
        return (
            f"核对{item['analyte']}是否为该方法的测定对象，"
            "逐项核实形态、采样、分析及检出能力。题名、共存物或干扰物条目不能证明适用。"
        )
    return item["analysis_guide"]


def assessment(item: dict, plan: dict, project: str) -> dict:
    ev = item["evidence"]
    source = next((s for s in ev["sources"] if not s["issues"]), None)
    if not source and ev["sources"]:
        source = ev["sources"][0]
    facts = normalize(project)
    stage = plan["report_type"]
    gaps = list(item["missing_facts"])
    basis = _reference(source) if source else None
    notes = list(ev["issues"])
    if source:
        notes += source["issues"]
        if (source.get("version_check") or {}).get("check_original"):
            notes.append("补录原件须核对版面及识别文字")
    observed = [
        x
        for x in dict.fromkeys([item["trigger"], *item.get("fact_leads", {}).values()])
        if len(x) >= 2 and normalize(x) in facts and x not in (stage, plan["as_of"])
    ]
    data = {
        "fact_leads": observed[:6],
        "basis": basis,
        "missing": gaps,
        "comparison": _interpret(item, stage),
        "checks": list(dict.fromkeys(notes)),
        "state": "pending",
        "conclusion": "本项依据或事实仍需核实，暂缓判断。",
    }
    if not source or not plan["as_of"] or stage == "待确认":
        if not source:
            data["conclusion"] = "未定位可用条文，须补查后再判断。"
        return data
    key = item["id"]
    if ev.get("verification") == "control_only":
        data.update(
            state="control_only",
            comparison=ETHANOL_NOTE,
            conclusion=(
                "仅按第6.3.4条核查控制原则。查证单位是否参考权威资料制定内部卫生标准，"
                "核对来源、时段与适用条件，另评实际接触和控制措施。无法按该表判定乙醇是否超限。"
            ),
        )
        return data
    if ev.get("checked_limit"):
        row = ev["checked_limit"]
        data["checks"].extend([row["conditions"], row["use"]])
        if row.get("serial"):
            data["comparison"] = (
                f"表1序号{row['serial']}，{row['name']}的 PC-TWA 为"
                f"{row['pc_twa']} mg/m³，PC-STEL 为{row['pc_stel']} mg/m³。"
                + row["conditions"]
                + data["comparison"]
            )
        else:
            data["comparison"] = row["conditions"] + data["comparison"]
        data["conclusion"] = "限值表行已核实，尚须核对本岗位的实际接触和可比条件。"
    if source.get("scope_note") and item.get("requirement"):
        data["comparison"] = source["scope_note"] + data["comparison"]
    if item.get("requirement") and gaps:
        data["state"] = "conditional"
        data["conclusion"] = "先确认适用条件，暂不将该行业或专项文件列为判定依据。" + "、".join(
            gaps
        )
        return data
    if ev["state"] == "candidate" and not source["issues"]:
        body = normalize(source["excerpt"])
        if (
            key == "combined_exposure"
            and source["standard_no"] == "GBZ 2.1-2019"
            and body.startswith("A.3.2对所有类型的混合接触")
            and "毒理学资料" in body
        ):
            data.update(
                state="method_required",
                conclusion=(
                    "应先逐物质评价，再根据接触时序和相互作用判断联合评价方法。"
                    "未证实相加条件前，暂不合并计算或判断整体达标。"
                ),
            )
            return data
        if (
            key == "reuse"
            and stage == "预评价"
            and source["standard_no"] == "GBZ/T 196-2025"
            and "评价范围还应包括建设项目利旧" in body
            and "职业卫生管理" in body
            and re.search("沿用|利旧|依托|保留原有|继续使用", item["trigger"])
            and re.search("技改|技术改造|改扩建|扩建|改建", facts)
            and not re.search(
                "不涉及|未沿用|取消|不再使用|不利旧|无利旧|不沿用|未确定|未明确|"
                "是否|不确定|待定|待核|待确认|示例|样例|假设|模拟|新建项目|参考案例",
                facts,
            )
            and (
                ("新建、改造与利旧清单" not in gaps and "原有职业卫生管理资料" not in gaps)
                or any(
                    r["kind"] == "feasibility"
                    and normalize(item["trigger"]) in normalize(r["quote"])
                    and not r["warnings"]
                    for r in plan.get("project_analysis", {}).get("records", [])
                )
            )
            and normalize(item["trigger"]) in facts
        ):
            data.update(
                state="scope_required",
                comparison="技改依托现有设施，新增工序可能改变共用系统负荷。应把利旧设施、接口及原有职业卫生管理情况纳入评价范围。",
                conclusion="利旧部分须纳入本次预评价。其能力是否满足改造后需要，仍须核实负荷和设计资料。",
            )
            return data
        if not gaps and not ev.get("checked_limit"):
            data.update(
                state="verify_clause",
                conclusion="已定位待核条文，核实适用条件和项目原始记录后再作判断。",
            )
    if key == "noise_limit" and "耳塞" in facts and gaps:
        data["conclusion"] = "现有资料不足以判断该岗位噪声暴露及听力防护是否符合要求。"
    if key == "spray_ventilation" and gaps:
        data["conclusion"] = "尚无充分证据评价喷涂通风的控制效果。"
    if (
        item["kind"] == "limit"
        and not ev.get("unmatched_queries")
        and not ev.get("deferred_queries")
        and ev["state"] in ("review", "candidate")
        and not set(ev["issues"]) - {"已定位限值表，须核对具体行列、原件及适用工况"}
    ):
        result = compute(
            item,
            project,
            stage,
            plan["as_of"],
            source,
            record_source=item.get("measurement_source", ""),
        )
        if result:
            data["basis"]["locator"] = result["locator"]
            data.update(
                state="single_indicator",
                measurement=result,
                comparison=result["comparison"],
                conclusion=(
                    "本次所报单项结果超过对应限值，应优先复核暴露来源和控制措施。"
                    if result["result"] == "above"
                    else "本次所报单项结果未超过对应限值。"
                )
                + result["scope"],
            )
    return data
