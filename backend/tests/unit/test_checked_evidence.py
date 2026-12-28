"""Do not turn a vetted citation into a verdict or move a limit to another substance."""

import pytest

from occupational_health.services.reporting.assessment import assessment
from occupational_health.services.reporting.checked_limits import (
    AIR,
    APPROVED_WARNINGS,
    NOISE_GRID,
    check_limit,
    checked_cells,
)
from occupational_health.services.reporting.checked_sections import (
    CHEMICAL_TABLE,
    ETHANOL_NOTE,
    section_hit,
)
from occupational_health.services.reporting.planning import build_plan
from occupational_health.services.reporting.project_extract import extract
from occupational_health.services.reporting.workflow import _focused_evidence, ethanol_hint

DAY = "2026-12-25"
HEAD = (
    "表1 （续）\n序号|中文名|英文名|化学文摘号CAS号|"
    "OELs mg/m³|OELs mg/m³|OELs mg/m³|临界不良健康效应|备注\n"
    "序号|中文名|英文名|化学文摘号CAS号|MAC|PC-TWA|PC-STEL|临界不良健康效应|备注\n"
)
ROW = "136|甲苯|Toluene|108-88-3|-|50|100|麻醉作用|皮"
NOISE = "表9 工作场所噪声职业接触限值\n" + "\n".join("|".join(r) for r in NOISE_GRID)


def plan(t):
    return {r["id"]: r for r in build_plan(t, "现状评价", DAY)["items"]}


@pytest.mark.parametrize(
    "token",
    [
        "苯乙醇",
        "苯乙醇酸",
        "乙醇胺",
        "二乙醇胺",
        "乙醇钠",
        "氯乙醇",
        "乙醇乙酸酯",
        "乙二醇",
        "甲醇",
        "ethanolamine",
        "酒精灯",
        "164-17-5",
    ],
)
def test_neighbours(token):
    assert "ethanol_limit" not in plan("原料含" + token)
    assert not ethanol_hint(token + "职业接触限值")


@pytest.mark.parametrize(
    "token", ["乙醇", "医用酒精", "Ethanol", "Ethyl alcohol", "EtOH", "64-17-5"]
)
def test_ethanol_alias_is_only_a_lead(token):
    assert plan("原料含" + token)["ethanol_limit"]["subject"] == "乙醇"
    assert ethanol_hint(token + "限值")["numeric_match"] is False


def test_alias_linkage_requires_consistent_sds():
    ok = extract("产品名称：清洗液；成分：Ethanol；CAS号：64-17-5", "sds")[0]
    assert ok["fields"]["hazard"] == ["乙醇"]
    conflict = extract("成分：甲醇；CAS号：64-17-5", "sds")[0]
    assert "乙醇" not in conflict["fields"]["hazard"] and conflict["warnings"]


@pytest.mark.parametrize(
    "key,serial,twa,stel,pg",
    [
        ("toluene_limit", "136", "50", "100", 15),
        ("xylene_limit", "69", "50", "100", 11),
        ("acetone_limit", "21", "300", "450", 8),
        ("methanol_limit", "138", "25", "50", 16),
        ("benzene_limit", "12", "3", "6", 1),
    ],
)
def test_cell_positions(key, serial, twa, stel, pg):
    row = AIR[key]
    sample = HEAD + f"{serial}|{row.name}|Name|{row.cas}|—|{twa}|{stel}|效应|{row.remark}"
    checked = checked_cells(key, sample)
    assert checked["pdf_page"] == pg and checked["unit"] == "mg/m³" and checked["mac"] is None
    assert not checked_cells(
        key, sample.replace("|" + twa + "|" + stel + "|", "|" + stel + "|" + twa + "|")
    )


@pytest.mark.parametrize(
    "old,new",
    [
        ("PC-STEL", "PC-TWA"),
        ("mg/m³", "μg/m³"),
        ("108-88-3", "108-88-4"),
        ("136|", "135|"),
        ("皮", "-"),
        ("表1", "表1.2"),
        ("50|100", "50|10"),
        ("麻醉", "待核"),
        ("甲苯", "二甲苯"),
    ],
)
def test_wrong_row_or_note(old, new):
    assert checked_cells("toluene_limit", HEAD + ROW)
    assert not checked_cells("toluene_limit", (HEAD + ROW).replace(old, new))


def test_no_partial_mismatched_or_repeated_rows():
    assert not checked_cells("toluene_limit", HEAD + ROW + "\n" + ROW)
    assert checked_cells("noise_limit", NOISE)
    for value in ["≠5d/w", "40h", "dB(A)", "85", "非稳态"]:
        assert not checked_cells("noise_limit", NOISE.replace(value, ""))


def reader_with(text):
    def read(digest, page, as_of, **kwargs):
        yield dict(
            page_start=15, page_end=16, standard_no="GBZ 2.1-2019", block_type="table", text=text
        )

    return read


def test_reread_and_time_gate():
    s = dict(
        chunk_id="test",
        pages="15-16",
        standard_no="GBZ 2.1-2019",
        kind="table",
        version_check={"status": "eligible"},
        issues=list(APPROVED_WARNINGS),
        excerpt=HEAD + ROW,
    )
    item = plan("清洗剂含甲苯")["toluene_limit"]
    good = reader_with(HEAD + ROW)
    assert check_limit(item, s, DAY, good)
    assert not check_limit(item, s, "2099-01-01", good)
    assert not check_limit(item, s, DAY, reader_with(HEAD + ROW.replace("50|100", "50|10")))
    assert not check_limit(item, s, DAY, lambda *a, **k: [])
    assert not check_limit(item, dict(s, issues=["版本冲突"]), DAY, good)
    assert not check_limit(item, dict(s, version_check={"status": "excluded"}), DAY, good)


def test_unchanged_main_required_and_no_early_amendment():
    item = plan("喷涂使用苯")["benzene_limit"]
    src = dict(
        chunk_id="x",
        standard_no="GBZ 2.1-2019 第1号修改单",
        kind="table",
        issues=[],
        version_check={"status": "eligible"},
        excerpt=HEAD + "12|苯|Benzene|71-43-2|-|3|6|效应|皮,G1",
    )
    assert not check_limit(item, src, DAY, lambda *a, **k: [])
    assert not check_limit(item, src, "2022-11-07", lambda *a, **k: pytest.fail("提前取修改单"))

    def read(*args):
        yield dict(
            standard_no=CHEMICAL_TABLE.number,
            document_role="main",
            text="4.1 工作场所空气中化学有害因素的职业接触限值见表1，但原文已被更改。",
        )

    assert not section_hit(CHEMICAL_TABLE, DAY, read)


def test_no_classification_from_control_or_generic_material():
    it = plan("喷涂岗位含乙醇")["ethanol_limit"]
    it.update(
        analysis_guide="",
        evidence=dict(
            state="review",
            verification="control_only",
            sources=[
                dict(
                    chunk_id="x",
                    pages="39-40",
                    standard_no="GBZ 2.1-2019",
                    excerpt="6.3.4 控制",
                    issues=[],
                )
            ],
            issues=[ETHANOL_NOTE],
        ),
    )
    a = assessment(it, dict(report_type="现状评价", as_of=DAY), "乙醇浓度50mg/m³")
    assert a["state"] == "control_only" and "measurement" not in a
    assert "超限" in a["conclusion"]
    assert plan("清洗剂含甲苯")["req_gbz_t_195_2007"]["missing_facts"]
    assert "req_ws_717_2015" not in plan("石棉纺织企业，接触粉尘")
    assert not plan("本单位仅存在有机溶剂作业场所，使用甲苯清洗剂")["req_gbz_t_195_2007"][
        "missing_facts"
    ]
    assert plan("本单位仅存在有机溶剂作业场所，使用甲苯清洗剂，还有打磨工序")["req_gbz_t_195_2007"][
        "missing_facts"
    ]


def test_no_promotion_when_degraded():
    it = plan("喷涂岗位含乙醇")["ethanol_limit"]
    ev = dict(issues=["检索降级，需要重新查证"], sources=[], state="review")

    class Reader:
        @staticmethod
        def checked_source(*args):
            pytest.fail("不应绕过降级状态")

    assert _focused_evidence(it, ev, DAY, Reader()) == ev
