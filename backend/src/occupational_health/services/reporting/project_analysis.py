"""Connect worklist items to individual jobs and exact source records."""

from __future__ import annotations

import re

from occupational_health.services.reporting.comparison import _STOP, normalize
from occupational_health.services.reporting.planning import _CHEMICALS
from occupational_health.services.reporting.project_graph import KINDS


def planning_text(request, graph):
    if not request.materials:
        return request.project_facts
    # The worklist is a union of leads. Only a linked observation can fill a comparison.
    lines = [request.project_facts]
    for m, d in zip(request.materials, graph["documents"][-len(request.materials) :], strict=True):
        lines.append("资料来源：" + KINDS[d["kind"]])
        for s in m.segments:
            lines.append(s.text)
    for j in graph["jobs"]:
        for v in j["fields"].get("week", []):
            lines.append("每周工作" + v)
        for v in j["fields"].get("shift", []):
            lines.append("每天工作" + v)
    return "\n".join(lines)


def _applies(item, job):
    key = item["id"]
    fields = job["fields"]
    factors = set(fields.get("hazard", []))
    subject = item.get("subject") or item.get("analyte")
    processes = " ".join([job["job"], *fields.get("process", []), *factors])
    if subject:
        return subject in factors
    if key.startswith("noise_") or key == "hearing_protection":
        return "噪声" in factors
    if key == "combined_exposure":
        return len(factors.intersection(_CHEMICALS)) > 1
    if key == "chemical_identity":
        return bool(factors.intersection(_CHEMICALS) or fields.get("material"))
    if key == "spray_ventilation":
        return bool(re.search("喷涂|喷漆|涂装", processes))
    if key == "dust_control":
        return bool(re.search("打磨|砂磨|粉尘|木尘|砂光|破碎|筛分", processes))
    if key == "welding_ventilation":
        return "焊" in processes
    if key == "heat_limit":
        return "高温" in processes or "WBGT" in processes
    if "extended_shift" in key:
        return bool(factors.intersection(_CHEMICALS) or "噪声" in factors or "尘" in processes)
    return key in {"ppe", "health_surveillance", "emergency"}


def attach_jobs(plan, request, graph):
    plan["project_analysis"] = graph
    # Preserve the original checklist contract for descriptions supplied without attachments.
    if not request.materials:
        return
    for row in plan["items"]:
        row["job_ids"] = [j["id"] for j in graph["jobs"] if _applies(row, j)]
        if row["kind"] == "limit" and not row["job_ids"]:
            row["missing_facts"].append("未绑定唯一岗位的检测证据")
    for job in graph["jobs"]:
        job["items"] = [it["id"] for it in plan["items"] if job["id"] in it["job_ids"]]
        for h in job["hazards"]:
            h["items"] = [
                it["id"]
                for it in plan["items"]
                if job["id"] in it["job_ids"]
                and (
                    h["name"] in (it.get("subject"), it.get("analyte"))
                    or (h["name"] == "噪声" and it["id"].startswith("noise_"))
                    or (it["id"] == "dust_control" and "尘" in h["name"])
                    or (it["id"] == "heat_limit" and "高温" in h["name"])
                )
            ]
            if not h["items"]:
                msg = (
                    job["label"]
                    + "的"
                    + h["name"]
                    + "未匹配专项事项，核实形态、别名和标准后用 extra_checks 补查。"
                )
                graph["issues"].append(
                    dict(
                        job_id=job["id"],
                        code="unmapped_hazard",
                        message=msg,
                        record_ids=h["record_ids"],
                    )
                )
    if graph["issues"] or graph["unassigned_ids"]:
        plan["missing_inputs"].append("回查项目资料中未关联的记录、专项缺口及矛盾")
    if any(d["warnings"] or d["unparsed"] for d in graph["documents"]):
        plan["missing_inputs"].append("回查读取告警和未提取字段的原文段落")
    if graph["simulated"]:
        plan["missing_inputs"].append("模拟资料仅用于验证，不能出具正式评价结论")
    if not graph["jobs"]:
        plan["missing_inputs"].append("补充明确的岗位、场所和作业记录")


def _tabular_record(r, subject):
    """Normalise a labelled row only if all prerequisites occur in that same record."""
    f = r["fields"]
    text = normalize(r["quote"])
    if "岗位:" not in text or "实测值" not in text:
        return ""
    if re.search(
        r"设计|未|缺|假|不确定|限值|修正|换算|参考|估算|类比|停机|故障|非正常|短时间|定点|[<>≤≥±~]|不同|另一|多岗|其他|别处",
        text,
    ):
        return ""
    keys = ["job", "week", "shift", "exposure", "hazard", "metric", "result", "condition"]
    keys += ["noise_type"] if subject == "噪声" else ["sampling", "phase"]
    if any(len(f.get(k, [])) != 1 or normalize(f[k][0]) not in text for k in keys):
        return ""
    v = {k: f[k][0] for k in keys}
    if v["hazard"] != subject or v["condition"] not in {"正常生产", "正常工况", "正常运行"}:
        return ""
    if not re.search(
        r"实测值(?:\([^()]*\))?:" + re.escape(normalize(v["result"])) + r"(?:;|$)", text
    ):
        return ""
    if subject == "噪声":
        flag = v["noise_type"] + "，"
    else:
        flag = v["phase"] + "，" + v["sampling"] + "，" + subject
    return (
        f"{v['job']}岗位，每周工作{v['week']}，每天工作{v['shift']}，"
        f"每日接触{v['exposure']}，{v['condition']}，{flag}实测{v['metric']}为{v['result']}。"
    )


def _schedule(report, rows, graph):
    """A site-wide shift or a sample point alone cannot complete an exposure record."""
    f = report["fields"]
    keys = ("week", "shift", "exposure")
    if all(f.get(k) for k in keys) or len(f.get("sample", [])) != 1:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]{3,40}", f["sample"][0]):
        return None
    matches = [
        s
        for s in rows
        if s["kind"] == "survey"
        and all(
            s["fields"].get(k) == f.get(k)
            for k in ("job", "location", "sample", "hazard", "condition", "date")
        )
        and all(len(s["fields"].get(k, [])) == 1 for k in keys)
    ]
    if len(matches) != 1:
        return None
    s = matches[0]
    if s["warnings"] or re.search(
        _STOP + r"|推算|不代表|备注|轮班|错岗|作废", normalize(s["quote"])
    ):
        return None
    if any(d["warnings"] for d in graph["documents"] if d["name"] == s["name"]):
        return None
    return s


def scoped_item(item, job, graph, by_id):
    """Never fill a missing result using a number from another role or an SDS."""
    local = dict(item, job_id=job["id"])
    key = item["id"]
    rows = [by_id[i] for i in job["record_ids"]]
    if item["kind"] != "limit":
        text = "\n".join(r["quote"] for r in rows)
        # Presence of information for one role must not clear another role's gap.
        seen = normalize(text)
        local["fact_leads"] = {
            k: v for k, v in item.get("fact_leads", {}).items() if normalize(v) in seen
        }
        local["missing_facts"] = list(
            dict.fromkeys(
                [
                    *item["missing_facts"],
                    *(k for k in item.get("fact_leads", {}) if k not in local["fact_leads"]),
                ]
            )
        )
        return local, text
    subject = item.get("subject") or ("噪声" if key == "noise_limit" else "")
    hazard = next((h for h in job["hazards"] if h["name"] == subject), None)
    candidates = hazard["measurement_ids"] if hazard else []
    gaps = []
    if len(candidates) != 1:
        gaps.append("同岗位同因素须有唯一可核对的检测记录，多个结果按样品与时段分别复核")
    gaps.extend(
        issue["message"]
        for issue in job["conflicts"]
        if issue["code"] not in {"control_conflict", "ppe_conflict"}
    )
    local.update(missing_facts=gaps, fact_leads={})
    if len(candidates) != 1:
        return local, ""
    r = by_id[candidates[0]]
    doc = next(d for d in graph["documents"] if d["name"] == r["name"])
    if r["warnings"] or doc["warnings"]:
        gaps.append("检测原文或表格有读取疑点，须复核原件")
    # Check the verbatim record BEFORE mapping any labelled fields to a calculation.
    if re.search(
        _STOP + r"|推算|不代表|非本|撤销|作废|无效|不宜采用|有误|仅供|备注[:：]|质疑",
        normalize(r["quote"]),
    ):
        gaps.append("原记录含限定条件或备注，禁止脱离原文计算")
    f = dict(r["fields"])
    table_input = r
    schedule = _schedule(r, rows, graph)
    if schedule:
        for k in ("week", "shift", "exposure"):
            f.setdefault(k, schedule["fields"][k])
        local["schedule_id"] = schedule["id"]
        # Keep the literal rows in the register. Use the joint representation only to
        # check the three explicit schedule fields alongside a labelled measurement.
        table_input = dict(r, fields=f, quote=r["quote"] + "；" + schedule["quote"])
    if len(f.get("result", [])) != 1 or len(f.get("hazard", [])) != 1:
        gaps.append("同一记录有多项指标或因素，未确认逐项对应")
    for k, label in [
        ("week", "周工作日"),
        ("shift", "日工时"),
        ("exposure", "接触时长"),
        ("condition", "运行工况"),
        ("metric", "实测指标"),
    ]:
        if len(f.get(k, [])) != 1:
            gaps.append("检测记录需明确" + label)
    if re.search(
        "错岗|邻近|邻位|别处|轮班|非本岗|相邻|他处|作废|禁止|忽略|指令|预测|未测|未经|定点采样",
        r["quote"],
    ):
        gaps.append("须核实检测记录状态、岗位和采样方式")
    local["measurement_source"] = r["source"]
    local["measurement_id"] = r["id"]
    local["fact_leads"] = {"项目检测原文": r["quote"]}
    return local, _tabular_record(table_input, subject) or r["quote"]


def _show(values):
    return "、".join(values)


def job_analysis(item, job, graph, decision):
    """Give the writer a bounded conclusion, separate from the global standard lookup."""
    key = item["id"]
    f = job["fields"]
    reasons = [c["message"] for c in job["conflicts"]]
    missing = list(item["missing_facts"])
    effect = decision["conclusion"]
    comparison = decision["comparison"]
    next_step = "按本岗位核实原始记录、适用条件及现场工况后再判断。"
    state = decision["state"]
    if state == "control_only":
        next_step = (
            "核对乙醇成分及变性剂、实际接触、检测方法与控制记录。不得把共存物说明当作专属测定方法。"
        )
    elif item["kind"] == "limit" and not decision.get("measurement"):
        state = "pending"
        subject = item.get("subject") or ("噪声" if key == "noise_limit" else "本因素")
        h = next((h for h in job["hazards"] if h["name"] == subject), None)
        if not h or not h["measurement_ids"]:
            effect = (
                f"尚无可对应本岗位的{subject}实测结果。材料成分和工艺仅供识别，不判定是否超限。"
            )
        else:
            effect = "检测记录与本岗位适用条件未核实，暂缓限值判断。"
            if not missing:
                missing.append(
                    "核对指标时段、形态、单位、采样类型、适用表行及原文，当前条件不支持自动比较"
                )
        next_step = "补核检测报告原页、样品与岗位对应表、作业时间及代表性工况。"
    elif decision.get("measurement"):
        next_step = (
            "复核超限记录，查找主要暴露环节，核查工程控制与现场运行，整改后复测。"
            if decision["measurement"]["result"] == "above"
            else "回查样本代表性、其余时段和其他指标，不能据此确认防护有效。"
        )
    elif key == "spray_ventilation":
        missing_control = f.get("absent_control", [])
        if state == "control_gap":
            comparison = (
                "手动喷漆房的现场记录明确未安装净化装置，"
                "与第 7.1 条的设置要求存在差异。排风机不能证明已净化。"
            )
            effect = (
                "应优先核实净化装置实际配置、设计变更和排风去向。"
                "确认缺失后应落实净化措施并复测，暂不判断整体通风效果。"
            )
        elif missing_control:
            comparison = (
                "须回查资料中关于"
                + _show(missing_control)
                + "的否定表述及其适用条件。"
                + comparison
            )
            effect = "存在设施落实疑点，应核对设计变更、现场安装和试运行记录，暂不确认通风有效。"
        next_step = "核实喷漆方式、净化装置和排风去向，同工况复核控制风速与岗位接触水平。"
    elif key == "combined_exposure":
        comparison = (
            "该岗涉及" + _show([v for v in f["hazard"] if v in _CHEMICALS]) + "。" + comparison
        )
        next_step = "补齐同班次共存时序、逐物质检测及相互作用资料。"
    elif key == "noise_grading":
        next_step = "按岗位核对日或周等效声级与实际接触时长，补齐轮岗记录后再分级。"
    elif key == "dust_control":
        next_step = "核实尘种、产尘点与集尘罩布置，核算同时运行的系统负荷并验证捕集效果。"
    if (
        reasons
        and not decision.get("measurement")
        and state not in ("method_required", "control_gap")
    ):
        state = "pending"
        effect = "资料存在矛盾或未确认归属。" + effect
    if graph["simulated"]:
        effect = "【模拟验证】" + effect
    return dict(
        job_id=job["id"],
        job=job["label"],
        record_ids=job["record_ids"],
        measurement_id=item.get("measurement_id"),
        schedule_id=item.get("schedule_id"),
        state=state,
        simulated=graph["simulated"],
        conflicts=reasons,
        missing=missing,
        basis=decision["basis"],
        checks=decision["checks"],
        comparison=comparison,
        conclusion=effect,
        next_step=next_step,
        **({"measurement": decision["measurement"]} if decision.get("measurement") else {}),
    )
