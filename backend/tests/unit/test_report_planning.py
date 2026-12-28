"""Project-level planning has no dependency on retrieval cutoffs, live data or a model."""

import json
import re

import pytest

from occupational_health.services.reporting.planning import build_plan


def checks(text: str, report: str = "") -> dict:
    rows = build_plan(text, report)["items"]
    by_id = {row["id"]: row for row in rows}
    assert len(by_id) == len(rows)
    return by_id


def test_reuse_before_scope_decision_and_separate_dust_check():
    text = (
        "请给某家具厂技术改造项目写职业病危害预评价，沿用老厂喷漆房和排风管道，新增加一道打磨工序。"
    )
    plan = build_plan(text, as_of="2026-12-25")
    assert plan["report_type"] == "预评价"
    assert plan["as_of"] == "2026-12-25"
    assert [row["id"] for row in plan["items"]][:2] == ["scope", "reuse"]
    rows = checks(text)
    reuse = rows["reuse"]
    assert "沿用" in reuse["trigger"] and "范围" in reuse["timing"]
    assert "利旧" in reuse["query"] and "管理" in reuse["query"]
    assert "GBZ/T 196" in reuse["standards"]
    assert "打磨" in rows["dust_identification"]["trigger"]
    assert "共用系统边界与负荷" in reuse["missing_facts"]
    assert "设计控制风速及单位" in rows["spray_ventilation"]["missing_facts"]
    assert rows["spray_ventilation"]["standards"] == ["WS 704"]  # 未确认手动时先查行业通用要求
    assert not any("subject" in row for row in rows.values())


@pytest.mark.parametrize(
    "label, expected, code",
    [
        ("预评价", "预评价", "GBZ/T 196"),
        ("控评", "控制效果评价", "GBZ/T 197"),
        ("现评", "现状评价", "WS/T 751"),
    ],
)
def test_baseline_checks_do_not_require_hazard_keywords(label, expected, code):
    plan = build_plan("拟评价某生产单位", report_type=label)
    assert plan["report_type"] == expected
    rows = checks("拟评价某生产单位", label)
    assert {
        "report_content",
        "work_organization",
        "site_layout",
        "auxiliary_rooms",
        "building_hygiene",
        "occupational_management",
        "hazard_identification",
    } <= rows.keys()
    assert code in rows["scope"]["standards"]
    assert ("trial_operation" in rows) == (expected == "控制效果评价")
    assert ("report_conclusion" in rows) == (expected == "现状评价")
    assert ("report_recommendations" in rows) == (expected == "现状评价")
    assert not any("噪声" in row["topic"] for row in rows.values())


def test_unknown_or_ambiguous_scope_cannot_choose_a_project_guide():
    for text in ("某厂评价报告", "预评价和控制效果评价该选哪个", "资料未说明是否预评价"):
        plan = build_plan(text, as_of="2026-02-30")
        assert plan["report_type"] == "待确认"
        assert not plan["as_of"] and not plan["items"][0]["standards"]
        missing = "".join(plan["missing_inputs"])
        assert "基准日" in missing and "行业" in missing and "评价类型" in missing
        assert "trial_operation" not in checks(text)
    assert build_plan("曾完成预评价", "控评")["report_type"] == "控制效果评价"


def test_manual_spray_candidate_requires_industry_and_equipment_evidence():
    rows = checks(
        "家具厂手动喷漆房职业病危害现状评价。使用含甲苯、二甲苯的稀释剂，"
        "现场有排风机，未提供风速和检测报告。"
    )
    vent = rows["spray_ventilation"]
    assert vent["standards"] == ["WS/T 758"]
    assert "气流组织" in "".join(vent["missing_facts"])
    assert "实测控制风速及单位" in vent["missing_facts"]
    assert "对应工况的检测报告" in vent["missing_facts"]
    assert {
        "toluene_limit",
        "xylene_limit",
        "ppe",
        "health_surveillance",
        "emergency",
    } <= rows.keys()
    assert "benzene_limit" not in rows
    other = checks("汽车制造厂手动喷漆房，设计风速为0.5 m/s。", "现状评价")
    assert not other["spray_ventilation"]["standards"]
    assert "实测控制风速及单位" in other["spray_ventilation"]["missing_facts"]
    actual = checks("手动喷漆房，控制风速0.5 m/s，检测报告未提供。", "现状评价")
    assert "实测控制风速及单位" not in actual["spray_ventilation"]["missing_facts"]
    assert "对应工况的检测报告" in actual["spray_ventilation"]["missing_facts"]


def test_no_top_k_or_compound_name_leakage_in_chemical_plan():
    rows = checks("GBZ 2.1—2019，查苯、甲苯、二甲苯、丙酮、乙醇和甲醇的接触限值，另查苯。")
    limits = [row for row in rows.values() if row["kind"] == "limit"]
    assert [row["subject"] for row in limits] == ["苯", "甲苯", "二甲苯", "丙酮", "乙醇", "甲醇"]
    assert all(row["standards"] == ["GBZ 2.1"] for row in limits)
    assert all(row["query"].startswith(row["subject"]) for row in limits)
    for material in ("苯乙烯", "乙苯", "氯苯"):
        other = checks(f"使用化学品{material}，未提供SDS。")
        assert [row["subject"] for row in other.values() if "subject" in row] == [material]
    for material in ("二氯苯", "三甲苯", "甲苯二异氰酸酯", "甲苯二胺", "未知清洗剂"):
        other = checks(f"使用化学品{material}，未提供SDS。")
        assert "chemical_identity" in other
        assert not any("subject" in row for row in other.values())
        assert "完整成分与含量资料" in other["chemical_identity"]["missing_facts"]


def test_one_substance_cannot_supply_another_measurement():
    rows = checks("苯和甲苯接触浓度待测。二甲苯实测浓度为4 mg/m³。", "现状评价")
    assert "苯实测浓度及单位" in rows["benzene_limit"]["missing_facts"]
    assert "甲苯实测浓度及单位" in rows["toluene_limit"]["missing_facts"]
    assert "二甲苯实测浓度及单位" not in rows["xylene_limit"]["missing_facts"]


def test_noise_plan_checks_all_five_issues_without_claiming_hours_as_exposure():
    rows = checks("检修岗位噪声明显，工人每天工作10小时，已配耳塞。请判断防护是否合格。")
    assert {
        "noise_method",
        "noise_limit",
        "noise_grading",
        "hearing_protection",
        "noise_surveillance",
        "extended_shift",
        "emergency",
    } <= rows.keys()
    assert rows["noise_limit"]["standards"] == ["GBZ 2.2"]
    assert rows["noise_grading"]["standards"] == ["GBZ/T 229.4"]
    assert "岗位每日接触时间" in rows["noise_limit"]["missing_facts"]
    assert "等效声级实测值及单位" in rows["noise_limit"]["missing_facts"]
    assert "护听器选型和衰减资料" in rows["hearing_protection"]["missing_facts"]
    measured = checks(
        "非稳态噪声，每天工作8小时，接触时间6小时，每周工作5天，"
        "等效声级 81 dB(A)，噪声测量记录未提供。"
    )
    assert measured["noise_limit"]["missing_facts"] == ["代表性测量记录和工况"]
    assert "extended_shift" not in measured
    assert "extended_shift" not in checks("烘干设备运行12小时。")
    assert "extended_shift" in checks("每班工作十二小时")


def test_negative_lists_missing_information_and_later_positive_facts():
    rows = checks("技术改造，不涉及利旧，不使用苯、甲苯和乙醇，无喷漆和噪声，但使用丙酮。")
    assert "acetone_limit" in rows
    assert not (
        {
            "reuse",
            "benzene_limit",
            "toluene_limit",
            "ethanol_limit",
            "spray_ventilation",
            "noise_limit",
        }
        & rows.keys()
    )
    assert "是否" in checks("技术改造项目")["reuse"]["topic"]
    assert "reuse" in checks("技术改造，继续使用原有设备")


def test_plan_is_stable_serializable_and_contains_no_grades():
    text = "控制效果评价，焊接和高温作业，试运行，未提供试运行记录。"
    plan = build_plan(text)
    assert json.loads(json.dumps(plan)) == build_plan(text)
    assert {"trial_operation", "heat_limit", "welding_ventilation"} <= checks(text).keys()
    assert "试运行记录" in checks(text)["trial_operation"]["missing_facts"]
    for row in plan["items"]:
        if "requirement" in row:
            assert re.fullmatch(r"req_[a-z0-9_]+", row["id"])
            assert row["requirement"].startswith(row["standards"][0] + "-")
        else:
            assert re.fullmatch("[a-z_]+", row["id"])
        assert row["trigger"] and row["query"] and row["timing"]
        assert row["required_facts"] and set(row["missing_facts"]) <= set(row["required_facts"])
        assert not ({"grade", "status", "conclusion"} & row.keys())
        assert not any(re.search(r"[-—]\d{4}", number) for number in row["standards"])
