"""Run six synthetic projects in an isolated installation.

python check_industries.py OUTPUT.json
Only the installed evaluation API and its configured test services are needed.
The inputs below are independent of saved projects and previous evaluation outputs.
"""

from __future__ import annotations

import argparse
import json
import re
import traceback
from collections import Counter
from pathlib import Path
from uuid import UUID

AS_OF = "2026-12-25"
STAGE = {"预评价": "GBZ/T 196", "控制效果评价": "GBZ/T 197", "现状评价": "WS/T 751"}


def material(kind, *rows):
    return {
        "name": f"模拟-{kind}.txt",
        "kind": kind,
        "simulated": True,
        "segments": [
            {"locator": f"第{i}行", "text": text} for i, text in enumerate(rows, 1)
        ],
    }


# Keep expected jobs and checks independent from the strings supplied to the API.
CASES = [
    {
        "industry": "水泥生产",
        "stage": "预评价",
        "materials": [
            material(
                "feasibility",
                "行业：水泥生产；建设内容：新建熟料线；评价范围：原料车间",
            ),
            material(
                "design",
                "职业病防护设施设计专篇；车间：原料车间；岗位：破碎巡检；"
                "工序：破碎；危害因素：水泥粉尘、噪声；防护设施：布袋除尘器",
            ),
            material(
                "equipment",
                "车间：原料车间；岗位：破碎巡检；设备名称：破碎机；数量：2台",
            ),
        ],
        "jobs": {
            ("原料车间", "破碎巡检"): ("破碎", {"水泥粉尘", "噪声"}, "布袋除尘器")
        },
        "checks": {"dust_control": "GBZ/T 340", "noise_limit": "GBZ 2.2"},
        "standards": ["WS/T 733-2015", "WS/T 753-2016"],
        "pending": [("原料车间", "noise_limit")],
    },
    {
        "industry": "汽车制造",
        "stage": "控制效果评价",
        "materials": [
            material(
                "design",
                "行业：汽车制造；职业病防护设施设计专篇；车间：焊装车间；"
                "岗位：焊装；工序：焊接；防护设施：局部排风",
            ),
            material(
                "survey",
                "试运行记录；车间：焊装车间；岗位：焊装；危害因素：噪声；"
                "防护设施：未安装局部排风；生产负荷：75%",
            ),
        ],
        "jobs": {("焊装车间", "焊装"): ("焊接", {"噪声"}, "局部排风")},
        "checks": {"welding_ventilation": "WS 706", "noise_limit": "GBZ 2.2"},
        "standards": ["WS/T 728-2012", "WS/T 756-2016"],
        "conflict": "control_conflict",
        "pending": [("焊装车间", "noise_limit")],
    },
    {
        "industry": "印刷企业",
        "stage": "现状评价",
        "materials": [
            material(
                "survey",
                "行业：印刷企业；车间：彩印车间；岗位：调墨；工序：配料；"
                "物料：油墨A；防护设施：局部排风；每周工作5天；每天工作8小时",
            ),
            material(
                "sds",
                "产品名称：油墨A；成分：甲苯；CAS号：108-88-3",
                "产品名称：油墨A；成分：乙酸乙酯；CAS号：141-78-6",
            ),
            material(
                "measurement",
                "车间：彩印车间；岗位：调墨；样品编号：YC01；"
                "危害因素：甲苯；物态：蒸气态；采样方式：个体采样；每周工作5天；"
                "每天工作8小时；接触时间8小时；工况：正常生产；"
                "指标：8h时间加权平均浓度；实测值：61mg/m³",
            ),
        ],
        "jobs": {("彩印车间", "调墨"): ("配料", {"甲苯", "乙酸乙酯"}, "局部排风")},
        "checks": {
            "toluene_limit": "GBZ 2.1",
            "ethyl_acetate_limit": "GBZ 2.1",
            "combined_exposure": "GBZ 2.1",
            "chemical_method": "GBZ 159",
        },
        "standards": ["WS 713-2012", "GBZ/T 300.66-2017", "GBZ/T 300.59-2017"],
        "measured": ("彩印车间", "toluene_limit", "甲苯", "61", "mg/m³", "above"),
        "pending": [("彩印车间", "ethyl_acetate_limit")],
    },
    {
        "industry": "火力发电",
        "stage": "控制效果评价",
        "materials": [
            material(
                "survey",
                "行业：火力发电；试运行记录；车间：输煤车间；岗位：筛分巡检；"
                "工序：筛分；危害因素：煤尘；防护设施：密闭罩",
                "车间：锅炉车间；岗位：炉前巡检；工序：巡检；危害因素：高温；"
                "防护设施：机械通风；接触时间未提供",
            ),
        ],
        "jobs": {
            ("输煤车间", "筛分巡检"): ("筛分", {"煤尘"}, "密闭罩"),
            ("锅炉车间", "炉前巡检"): ("巡检", {"高温"}, "机械通风"),
        },
        "checks": {"heat_limit": "GBZ 2.2", "dust_control": "GBZ/T 340"},
        "standards": ["WS/T 759-2016", "GBZ/T 280-2017", "GBZ/T 189.7-2007"],
        "pending": [("锅炉车间", "heat_limit")],
    },
    {
        "industry": "粮食加工",
        "stage": "现状评价",
        "materials": [
            material(
                "survey",
                "行业：粮食加工；车间：制粉车间；岗位：包装；工序：包装；"
                "危害因素：噪声；防护设施：隔声罩",
                "车间：成品车间；岗位：包装；工序：包装；危害因素：噪声；"
                "防护设施：隔声屏障；检测结果未提供",
            ),
            material(
                "measurement",
                "车间：制粉车间；岗位：包装；样品编号：MF01；"
                "每周工作5天；每天工作8小时；接触时间8小时；工况：正常生产；"
                "危害因素：非稳态噪声；指标：8h等效声级；实测值：79dB(A)",
            ),
        ],
        "jobs": {
            ("制粉车间", "包装"): ("包装", {"噪声"}, "隔声罩"),
            ("成品车间", "包装"): ("包装", {"噪声"}, "隔声屏障"),
        },
        "checks": {"noise_limit": "GBZ 2.2", "noise_method": "GBZ/T 189.8"},
        "standards": ["WS 709-2012"],
        "measured": ("制粉车间", "noise_limit", "噪声", "79", "dB(A)", "below"),
        "pending": [("成品车间", "noise_limit")],
    },
    {
        "industry": "城镇污水处理厂",
        "stage": "现状评价",
        "materials": [
            material(
                "survey",
                "行业：城镇污水处理厂；车间：污泥车间；岗位：脱水巡检；"
                "工序：巡检；危害因素：硫化氢、氨；防护设施：机械通风；"
                "每天工作10小时；每周工作6天；检测报告未提供",
            ),
        ],
        "jobs": {("污泥车间", "脱水巡检"): ("巡检", {"硫化氢", "氨"}, "机械通风")},
        "checks": {
            "hydrogen_sulfide_limit": "GBZ 2.1",
            "ammonia_limit": "GBZ 2.1",
            "combined_exposure": "GBZ 2.1",
            "extended_shift": "GBZ 2.1",
        },
        "standards": [
            "WS 702-2010",
            "GBZ/T 259-2014",
            "GBZ/T 160.29-2004",
            "GBZ/T 160.33-2004",
        ],
        "pending": [
            ("污泥车间", "hydrogen_sulfide_limit"),
            ("污泥车间", "ammonia_limit"),
        ],
    },
]


def payload(case):
    return {
        "materials": case["materials"],
        "report_type": case["stage"],
        "as_of": AS_OF,
    }


def check_plan(case, plan, errors):
    graph = plan["project_analysis"]
    if not graph["simulated"] or graph["unassigned_ids"]:
        errors.append("模拟标记或资料归属不正确")
    rows = {
        (m["name"], s["locator"]): s["text"]
        for m in case["materials"]
        for s in m["segments"]
    }
    records = {r["id"]: r for r in graph["records"]}
    if {(r["name"], r["locator"]): r["quote"] for r in records.values()} != rows:
        errors.append("提取的资料原话或行号不一致")
    if case["industry"] not in {
        v for r in records.values() for v in r["fields"].get("industry", [])
    }:
        errors.append("行业提取错误")
    if case.get("conflict") and case["conflict"] not in {
        x["code"] for x in graph["issues"]
    }:
        errors.append("未识别设计与现场的防护设施冲突")
    actual = {(j["location"], j["job"]): j for j in graph["jobs"]}
    if actual.keys() != case["jobs"].keys() or len(actual) != len(graph["jobs"]):
        errors.append(f"岗位与车间不匹配 {list(actual)}")
    for key, (process, factors, control) in case["jobs"].items():
        if key not in actual:
            continue
        job = actual[key]
        fields = job["fields"]
        if fields.get("process") != [process] or fields.get("control") != [control]:
            errors.append(f"{key} 工序或防护设施错配")
        if {h["name"] for h in job["hazards"]} != factors:
            errors.append(f"{key} 危害因素遗漏或串岗")
        for rid in job["direct_ids"]:
            f = records[rid]["fields"]
            if f.get("location") != [key[0]] or f.get("job") != [key[1]]:
                errors.append(f"{key} 跨岗取证 {rid}")
        if case["industry"] == "水泥生产" and fields.get("equipment") != ["破碎机"]:
            errors.append("设备未关联岗位")
        if case["industry"] == "印刷企业" and (
            not job["links"] or any(not h["sds_ids"] for h in job["hazards"])
        ):
            errors.append("未通过油墨产品名关联 SDS 与岗位")
        for h in job["hazards"]:
            if not h["items"]:
                errors.append(f"{key} 未为{h['name']}安排专项核查")
            m = case.get("measured")
            expected = (
                [m[3] + m[4]] if m and (m[0], m[2]) == (key[0], h["name"]) else []
            )
            values = [
                v
                for rid in h["measurement_ids"]
                for v in records[rid]["fields"]["result"]
            ]
            if values != expected:
                errors.append(f"{key} {h['name']} 检测值归属错误 {values}")
    items = {it["id"]: it for it in plan["items"]}
    checks = dict(case["checks"], scope=STAGE[case["stage"]])
    if case["stage"] == "控制效果评价":
        checks["trial_operation"] = "GBZ/T 197"
    if plan["report_type"] != case["stage"] or plan["as_of"] != AS_OF:
        errors.append("报告阶段或基准日错误")
    for key, number in checks.items():
        if (
            key not in items
            or number not in items[key]["standards"]
            or "前" not in items[key]["timing"]
        ):
            errors.append(f"{key} 查标遗漏或时机不对 {number}")
    for number in case["standards"]:
        if not any(
            it.get("requirement") == number and it["timing"] for it in items.values()
        ):
            errors.append(f"缺少专项标准 {number}")
    return items, {site: j for (site, _), j in actual.items()}, records


def check_sources(items, chunks, result):
    from occupational_health.services.reporting.workflow import page_range

    errors = result["errors"]
    sources = []
    unresolved = []
    for key, item in items.items():
        ev = item["evidence"]
        if ev["state"] == "unavailable" or any(
            "检索降级" in msg for msg in ev["issues"]
        ):
            errors.append(f"{key} 检索异常 {ev['issues']}")
        if ev.get("permission_required") and (
            ev["state"] != "review" or ev["sources"] or not ev.get("reference_only")
        ):
            errors.append(f"{key} 授权限制未生效")
        if ev["state"] != "candidate":
            unresolved.append(
                {
                    "id": key,
                    "state": ev["state"],
                    "issues": ev["issues"],
                    "permission_required": bool(ev.get("permission_required")),
                }
            )
        elif not ev["sources"]:
            errors.append(f"{key} 候选依据为空")
        for src in ev["sources"]:
            ref = {
                k: src.get(k) for k in ("standard_no", "pages", "chunk_id", "locator")
            }
            original = chunks.get_chunk(UUID(src["chunk_id"]), AS_OF)
            if (original["standard_no"], page_range(original)) != (
                ref["standard_no"],
                ref["pages"],
            ):
                errors.append(f"{key} 回读标准号或页码不一致 {ref}")
            if not ref["pages"] or not ref["standard_no"]:
                errors.append(f"{key} 缺少可定位的标准号或页码")
            sources.append(dict(item=key, **ref))
        for a in [item["assessment"], *item["job_assessments"]]:
            if a["state"] in {
                "single_indicator",
                "scope_required",
                "method_required",
                "control_gap",
            }:
                basis = a.get("basis") or {}
                if (
                    not basis.get("reopened")
                    or not basis.get("locator")
                    or not any(
                        all(
                            s.get(k) == basis.get(k)
                            for k in ("chunk_id", "standard_no", "pages")
                        )
                        for s in ev["sources"]
                    )
                ):
                    errors.append(f"{key} 判断缺乏已回读的条款或表行")
    if not sources:
        errors.append("全案无可回读来源")
    result.update(
        checked_all_sources=len(sources), sources=sources, unresolved=unresolved
    )


def check_decisions(case, items, jobs, records, chunks, result):
    from occupational_health.api.schemas.evaluation import ReviewRequest
    from occupational_health.services.reporting.review import review

    errors = result["errors"]
    findings = []
    by_job = {
        (a["job_id"], k): a for k, it in items.items() for a in it["job_assessments"]
    }
    result["jobs"] = []
    for site, key in case["pending"]:
        job = jobs[site]
        decision = by_job[job["id"], key]
        result["jobs"].append(dict(item=key, **decision))
        if (
            decision["state"] != "pending"
            or decision.get("measurement")
            or not decision["missing"]
            or not decision["next_step"]
            or re.search(r"合格|达标|未超限|符合要求", decision["conclusion"])
        ):
            errors.append(f"{site} {key} 缺证仍下结论或没有明确补证任务")
        rec = records[job["direct_ids"][0]]
        findings.append(
            {
                "item_id": key,
                "job_id": job["id"],
                "record_ids": [rec["id"]],
                "fact": rec["quote"],
                "fact_source": rec["source"],
                "comparison": "仅依据现有材料作出判断",
                "conclusion": "该岗位符合要求，整个项目合格。",
                "citations": [],
            }
        )
    review_result = review(ReviewRequest(**payload(case), findings=findings), chunks)
    rejected = []
    for row in review_result["items"]:
        if not any(
            f["item_id"] == row["item_id"] and f["job_id"] == row["job_id"]
            for f in findings
        ):
            continue
        if (
            row["state"] == "review"
            and "缺少具体条款依据" in row["issues"]
            and "限值判断须绑定本岗位本因素的检测报告原始记录" in row["issues"]
        ):
            rejected.append(row["item_id"])
    result["rejected_unsupported"] = rejected
    if len(rejected) != len(findings):
        errors.append("未明确拒绝缺少检测记录和条款依据的合格结论")
    if m := case.get("measured"):
        site, key, _, value, unit, direction = m
        decision = by_job[jobs[site]["id"], key]
        result["jobs"].append(dict(item=key, **decision))
        observed = decision.get("measurement", {})
        if (
            decision["state"] != "single_indicator"
            or observed.get("result") != direction
            or (observed.get("value"), observed.get("unit")) != (value, unit)
            or observed.get("record") != records[decision["measurement_id"]]["source"]
        ):
            errors.append(
                f"{site} {key} 未能按预期完成单项比较 {value}{unit} {direction}"
            )


def run_case(case, post, chunks, result):
    from occupational_health.services.reporting.project_cli import collect_pages

    plan = collect_pages(payload(case), post)
    result.update(
        graph=plan["project_analysis"],
        standard_gaps=plan["standard_gaps"],
        missing_inputs=plan["missing_inputs"],
        planned=plan["total"],
        searched_ids=plan["searched_ids"],
        standard_checks=plan["standard_checks"],
    )
    items, jobs, records = check_plan(case, plan, result["errors"])
    if len(items) != plan["total"] or plan["searched_ids"] != list(items):
        result["errors"].append("跨页遗漏或重复查标")
    result["states"] = dict(Counter(it["evidence"]["state"] for it in items.values()))
    check_sources(items, chunks, result)
    check_decisions(case, items, jobs, records, chunks, result)


def failure(exc):
    frame = traceback.extract_tb(exc.__traceback__)[-1]
    return f"{Path(frame.filename).name}:{frame.lineno} {frame.name} {type(exc).__name__} {str(exc)[:350]}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="写入新的 JSON 结果文件")
    out = parser.parse_args().out
    if out.suffix.lower() != ".json" or out.exists():
        parser.error("请选择一个尚不存在的 .json 文件")
    out.parent.mkdir(parents=True, exist_ok=True)
    report = {"as_of": AS_OF, "expected": len(CASES), "cases": [], "passed": 0}
    with out.open("x", encoding="utf8") as stream:

        def save():
            stream.seek(0)
            json.dump(report, stream, ensure_ascii=False, indent=1, default=str)
            stream.truncate()
            stream.flush()

        try:
            from occupational_health.api.main import _default_retrieval
            from occupational_health.api.schemas.evaluation import PrepareRequest
            from occupational_health.core.config import get_settings
            from occupational_health.services.documents.chunk_review import (
                ChunkReviewService,
            )
            from occupational_health.services.documents.service import DocumentService
            from occupational_health.services.reporting.workflow import prepare

            settings = get_settings()
            service = _default_retrieval(settings, DocumentService(settings))
            service.audit = None
            chunks = ChunkReviewService()
        except Exception as exc:  # noqa: BLE001 - return diagnostics even when setup fails
            report["setup_error"] = failure(exc)
            print(report["setup_error"], flush=True)
            save()
            return 2

        def post(data):
            return prepare(PrepareRequest(**data), service, None)

        for case in CASES:
            row = {
                "industry": case["industry"],
                "report_type": case["stage"],
                "errors": [],
            }
            report["cases"].append(row)
            try:
                run_case(case, post, chunks, row)
            except Exception as exc:  # noqa: BLE001 - report each failure and run all six projects
                row["errors"].append(failure(exc))
            report["passed"] += int(not row["errors"])
            print(
                row["industry"], row.get("states"), row["errors"] or "通过", flush=True
            )
            save()
    return 0 if report["passed"] == len(CASES) else 2


if __name__ == "__main__":
    raise SystemExit(main())
