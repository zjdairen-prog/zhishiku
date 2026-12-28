"""Report-specific negative controls and positive, single-indicator comparisons."""

from types import SimpleNamespace

import pytest

from occupational_health.services.reporting.assessment import assessment
from occupational_health.services.reporting.comparison import compute
from occupational_health.services.reporting.locators import evidence_clause
from occupational_health.services.reporting.planning import build_plan
from occupational_health.services.reporting.reasoning import reasoning_checks
from occupational_health.services.reporting.requirements import browse
from occupational_health.services.reporting.succession import (
    REPLACEMENTS,
    TRANSFERS,
    check_cutover,
    relations,
)

DAY = "2026-12-25"


def test_excerpt_inside_parent_is_assigned_to_its_own_clause():
    body = "前一项内容。\nA.3 混合接触\nA.3.2 对每一种因素先分别评估。\nA.3.2.1 其他内容"
    assert evidence_clause(body, "A.3.2 对每一种因素先分别评估。", "A.2.6") == "A.3.2"
    assert evidence_clause(body, "前一项内容。", "A.2.6") == "A.2.6"
    assert not evidence_clause(body, "前一项内容。A.3 混合接触", "A.2.6")


NOISE = (
    "噪声检测报告第3页。车床岗位，每周工作5天，每天工作8小时，每日接触8小"
    "时。正常生产，非稳态噪声，实测8h等效声级为87dB(A)。"
)
CHEM = (
    "检测报告第3页。清洗岗位，每周工作5天，每天工作8小时，甲苯接触时间8小"
    "时。正常生产，蒸气态，个体采样，甲苯实测8h时间加权平均浓度为45mg/"
    "m³。"
)
HEAD = "表9 工作场所噪声职业接触限值\n接触时间 | 接触限值[dB(A)] | 备注\n"
TABLE = HEAD + "5d/w，=8h/d | 85 | 非稳态噪声计算8h等效声级\n≠5d/w | 85 | 计算40h等效声级"
AIR = (
    "表1（续）\n序号|中文名|英文名|CAS|OELs mg/m³|OELs"
    " mg/m³|OELs mg/m³|健康影响|备注\n序号|中文名|英文名"
    "|CAS|MAC|PC-TWA|PC-STEL|健康影响|备注\n136|"
    "甲苯|Toluene|108-88-3|-|50|100|影响|皮"
)


def source(air=False):
    return dict(
        standard_no="GBZ 2.1-2019" if air else "GBZ 2.2-2007",
        version_check={"status": "eligible"},
        correction={"note": "已核"},
        kind="table",
        pages="15-16" if air else "8",
        issues=[],
        excerpt=AIR if air else TABLE,
        chunk_id="test",
    )


def compare(project, air=False, hit=None):
    plan = build_plan(project, "现状评价", DAY)
    key = "toluene_limit" if air else "noise_limit"
    item = next(x for x in plan["items"] if x["id"] == key)
    return compute(item, project, plan["report_type"], DAY, hit or source(air))


@pytest.mark.parametrize("value,expected", [("84.9", "below"), ("85", "equal"), ("87", "above")])
def test_reported_single_noise_indicator(value, expected):
    result = compare(NOISE.replace("87", value))
    assert result["result"] == expected and result["limit"] == "85"


@pytest.mark.parametrize(
    "before,after",
    [
        ("8h等效", "18h等效"),
        ("实测", "样例"),
        ("实测", "乙工位实测"),
        ("正常生产", "非正常生产"),
        ("实测", "模拟实测"),
        ("噪声检测报告第3页", "噪声检测报告"),
        ("非稳态", "脉冲"),
        ("每周工作5天", "每周工作6天"),
        ("8h等效", "40h等效"),
        ("dB(A)", "dB"),
        ("噪声检测报告", "预测的噪声检测报告"),
        ("87", "<87"),
        ("接触8", "接触9"),
        ("车床岗位", "甲岗位和乙岗位"),
        ("实测", "实测值来自邻岗，实测"),
    ],
)
def test_mismatches_do_not_produce_grade(before, after):
    assert compare(NOISE.replace(before, after)) is None


def test_weekly_comparison_requires_weekly_result_and_checked_table():
    report = NOISE.replace("5天", "6天").replace("8h等效", "40h等效")
    assert compare(report)["indicator"].startswith("40 h")
    assert compare(report, hit={**source(), "issues": ["原件不符"]}) is None
    assert compare(report, hit={**source(), "correction": None}) is None
    assert compare(report, hit={**source(), "excerpt": TABLE.replace("85", "86")}) is None


def test_air_row_identity_phase_shift_and_statistic():
    assert compare(CHEM, True)["result"] == "below"
    for project in [
        CHEM.replace("5天", "6天"),
        CHEM.replace("个体", "定点"),
        CHEM.replace("8h时间加权平均", "短时间"),
        CHEM.replace("实测", "实测工时，模拟结果，甲苯"),
        CHEM.replace("蒸气态", "液态"),
        CHEM + "同时接触二甲苯。",
    ]:
        assert compare(project, True) is None
    for field in ["108-88-3", "PC-TWA", "50", "mg/m³"]:
        assert compare(CHEM, True, {**source(True), "excerpt": AIR.replace(field, "?")}) is None


def test_degraded_evidence_does_not_allow_comparison():
    plan = build_plan(NOISE, "现状评价", DAY)
    item = next(i for i in plan["items"] if i["id"] == "noise_limit")
    item.update(
        analysis_guide="分析",
        evidence=dict(state="review", issues=["未找到通过初筛的依据"], sources=[source()]),
    )
    assert assessment(item, plan, NOISE)["state"] == "pending"


def test_transition_is_exclusive_and_does_not_mix_mandatory_and_recommended():
    assert len(TRANSFERS) == 71 and len(REPLACEMENTS) == 14
    for old, new, day in [
        ("GBZ 188-2014", "GBZ 188-2025", "2026-08-01"),
        ("GBZ/T 196-2007", "GBZ/T 196-2025", "2026-02-01"),
    ]:
        assert relations(new, "2026-01-31")[0]["lookup"] == old
        assert relations(old, day)[0]["lookup"] == new
        result = dict(status="eligible", standard_no=old, reasons=[])
        check_cutover(result, day)
        assert result["status"] == "excluded"
        assert browse(None, old, day, 0, 10)["items"][0]["number"] == new
    assert relations("WS/T 764-2012", DAY)[0]["state"] == "number_conflict"
    assert len(relations("GBZ/T 338-2025", DAY)) == 2
    assert not relations("GBZ/T 229.4-2012", DAY)
    assert browse(None, "乙醇", DAY, 0, 10)["method_links"][0]["status"] == "excluded"


def test_record_binding_and_qualification():
    facts = "检测报告第3页，无记录。调查报告第3页，已发耳塞。"
    finding = SimpleNamespace(
        fact="已发耳塞",
        fact_source="检测报告第3页",
        comparison="依据发放情况",
        conclusion="所有岗位均符合，但仍需复核。",
        citations=[],
    )
    result = reasoning_checks(
        dict(id="ppe", kind="control"),
        finding,
        SimpleNamespace(project_facts=facts),
        dict(report_type="现状评价"),
        [],
    )
    assert result["definitive_claim"]
    assert any("同一记录" in e for e in result["issues"])
    assert any("适配" in e for e in result["issues"])


@pytest.mark.parametrize("claim,should_fail", [("未达标", False), ("全部合格", True)])
def test_recompute_comparison_and_reject_wrong_time_row(claim, should_fail):
    plan = build_plan(NOISE, "现状评价", DAY)
    task = next(i for i in plan["items"] if i["id"] == "noise_limit")
    ref = SimpleNamespace(
        standard_no="GBZ 2.2-2007", pages="8", locator="表9", quote=TABLE.splitlines()[2]
    )
    finding = SimpleNamespace(
        fact=NOISE,
        fact_source="噪声检测报告第3页",
        comparison="依据原表比较",
        conclusion=claim,
        citations=[ref],
    )
    original = dict(source(), block_type="table", text=TABLE, page_start=8, page_end=8)

    def check():
        return reasoning_checks(
            task, finding, SimpleNamespace(project_facts=NOISE), plan, [original]
        )

    assert bool(check()["issues"]) == should_fail
    ref.quote = TABLE.splitlines()[3]
    assert not check()["measurement"] and any("表行" in err for err in check()["issues"])


def test_reuse_example_is_not_a_site_fact():
    facts = "样例为技改沿用老设备，实际为新建项目。已提供利旧清单、职业卫生管理台账。"
    plan = build_plan(facts, "预评价", DAY)
    item = next(i for i in plan["items"] if i["id"] == "reuse")
    lead = dict(
        source(),
        standard_no="GBZ/T 196-2025",
        kind="chunk",
        excerpt="评价范围还应包括建设项目利旧及职业卫生管理情况。",
    )
    item.update(
        analysis_guide="核查范围", evidence=dict(state="candidate", issues=[], sources=[lead])
    )
    assert assessment(item, plan, facts)["state"] != "scope_required"
