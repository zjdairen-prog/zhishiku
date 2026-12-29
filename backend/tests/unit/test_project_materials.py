"""Separate simulated source bundles from the six original project descriptions."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from occupational_health.api.schemas.evaluation import PrepareRequest, ReviewRequest
from occupational_health.services.reporting.comparison import compute
from occupational_health.services.reporting.project_analysis import scoped_item
from occupational_health.services.reporting.project_cli import collect_pages, main
from occupational_health.services.reporting.project_files import read_project_file
from occupational_health.services.reporting.review import review
from occupational_health.services.reporting.workflow import prepare, project_plan
from tests.unit.test_evidence_analysis import source

ROOT = Path(__file__).parents[1] / "fixtures/project_materials"
CASES = json.loads((ROOT / "模拟预期.json").read_text("utf8"))
BASE = {"report_type": "现状评价", "as_of": "2026-12-25"}


def bundle(n):
    case = CASES[n - 1]
    return {
        **BASE,
        "report_type": case["report_type"],
        "materials": [read_project_file(p) for p in sorted((ROOT / case["case"]).iterdir())],
    }


def material(name, *lines):
    return dict(
        name=name, segments=[dict(locator=f"第{i}页", text=t) for i, t in enumerate(lines, 1)]
    )


def role(plan, label):
    g = plan["project_analysis"]
    return next(j for j in g["jobs"] if j["label"] == label)


def value(plan, j, air=False):
    g = plan["project_analysis"]
    it = next(i for i in plan["items"] if i["id"] == ("toluene_limit" if air else "noise_limit"))
    local, quote = scoped_item(it, j, g, {r["id"]: r for r in g["records"]})
    return compute(
        local,
        quote,
        plan["report_type"],
        plan["as_of"],
        source(air),
        record_source=local.get("measurement_source", ""),
    )


@pytest.mark.parametrize("n", range(1, 7))
def test_simulated_files(n):
    case = CASES[n - 1]
    payload = bundle(n)
    plan = prepare(PrepareRequest(**payload, batch_size=0), None, None)
    g = plan["project_analysis"]
    assert g["simulated"]
    assert sorted(d["kind"] for d in g["documents"]) == sorted(case["kinds"])
    assert len(g["jobs"]) == len(case["jobs"])
    records = {r["id"]: r for r in g["records"]}
    by_source = {
        (m["name"], s["locator"]): s["text"] for m in payload["materials"] for s in m["segments"]
    }
    for r in g["records"]:
        assert r["quote"] in by_source[r["name"], r["locator"]]
    for wanted in case["jobs"]:
        j = role(plan, " · ".join(filter(None, [wanted.get("location"), wanted["job"]])))
        if "hazards" in wanted:
            assert set(wanted["hazards"]) == {h["name"] for h in j["hazards"]}
        for field in ("control", "equipment"):
            assert set(wanted.get(field, [])) <= set(j["fields"].get(field, []))
        if "value" in wanted:
            assert any(
                wanted["value"] in records[k]["fields"].get("result", []) for k in j["record_ids"]
            )
        if "point" in wanted:
            assert j["fields"]["point"] == [wanted["point"]]
    if n == 1:
        assert "parameter" in role(plan, "木工车间 · 打磨")["by_kind"]["design"]["fields"]
        assert not any(r["fields"].get("result") for r in records.values())
    if n == 2:
        j = role(plan, "喷漆")
        assert j["by_kind"]["survey"]["fields"]["control"] == ["排风机"]
        assert j["by_kind"]["survey"]["fields"]["absent_control"] == ["净化装置"]
        assert j["conflicts"][0]["code"] == "control_conflict"
        assert len(j["links"][0]["sds"]) == 2
    if n == 3:
        assert value(plan, role(plan, "机修"))["result"] == "above"
    if n == 4:
        assert not value(plan, role(plan, "涂装车间 · 喷涂"), True)
        assert all("包装车间" not in row["label"] or not row["links"] for row in g["jobs"])
        assert len([i for i in plan["items"] if i.get("subject") and i["kind"] == "limit"]) == 6
    if n == 5:
        assert any("84dB(A)" in records[i]["quote"] for i in g["unassigned_ids"])
        assert not any(set(g["unassigned_ids"]) & set(j["record_ids"]) for j in g["jobs"])
        assert not any(value(plan, j) for j in g["jobs"])
    if n == 6:
        assert value(plan, role(plan, "清洗"), True)["result"] == "below"
        assert not value(plan, role(plan, "擦拭"), True)
        assert any(c["code"] == "week_conflict" for c in role(plan, "擦拭")["conflicts"])


def test_sds_header_and_ambiguous_versions():
    usage = material("现场调查.txt", "清洗岗位使用清洗剂。")
    sds = material("产品SDS.txt", "产品名称：清洗剂", "成分：甲苯；CAS号：108-88-3")
    for more in ([], [dict(sds, name="另一供应商SDS.txt")]):
        plan = project_plan(PrepareRequest(**BASE, materials=[usage, sds, *more]))
        job = role(plan, "清洗")
        if more:
            assert not job["hazards"] and job["conflicts"][0]["code"] == "sds_conflict"
        else:
            assert job["hazards"][0]["name"] == "甲苯"
            assert len(job["links"][0]["sds"]) == 2


def test_complete_labeled_measurement_checks_and_guard():
    raw = (
        "岗位：机修；每周工作天数：5天；每天工作时间：8小时；接触时间：8小时；工况：正常生产；"
        "危害因素：噪声；噪声类型：非稳态噪声；指标：8h等效声级；实测值：87dB(A)"
    )
    for content, allowed in [
        (raw, True),
        (raw.replace("8h等效", "18h等效"), False),
        (raw.replace("正常生产", "停机"), False),
        (raw.replace("实测值", "限值"), False),
    ]:
        p = project_plan(PrepareRequest(**BASE, materials=[material("检测报告.txt", content)]))
        assert bool(value(p, role(p, "机修"))) == allowed


def test_review_rejects_wrong_source_job_and_stale_values():
    payload = bundle(6)
    plan = project_plan(PrepareRequest(**payload))
    g = plan["project_analysis"]
    cleaning = role(plan, "清洗")
    wiping = role(plan, "擦拭")
    record = next(r for r in g["records"] if "HX-06" in r["quote"])
    finding = dict(
        item_id="toluene_limit",
        job_id=cleaning["id"],
        record_ids=[record["id"]],
        fact=record["quote"],
        fact_source=record["source"],
        comparison="根据该岗位工况作出对照",
        conclusion="实测结果达标",
    )
    for edits, error in [
        ({"fact_source": "其他页"}, "同一条原记录"),
        ({"job_id": wiping["id"]}, "跨岗位"),
        ({"record_ids": ["Rstale"]}, "已变化"),
    ]:
        response = review(ReviewRequest(**payload, findings=[finding | edits]), None)
        it = next(
            r
            for r in response["items"]
            if r["item_id"] == "toluene_limit" and r["state"] == "review"
        )
        assert any(error in issue for issue in it["issues"])
        assert sum(r["item_id"] == "toluene_limit" for r in response["outstanding_jobs"]) == 2
        assert response["stage"] == "incomplete"


def test_unattached_measurement_cannot_fill_other_job():
    inputs = bundle(3)
    inputs["materials"].append(material("现场调查.txt", "岗位：装配；危害因素：噪声。"))
    plan = project_plan(PrepareRequest(**inputs))
    assert not value(plan, role(plan, "装配"))
    assert not value(plan, role(plan, "机修"))  # mixed simulated and non-simulated


def test_duplicate_locators_and_names_fail():
    f = material("设备清单.tsv", "岗位：清洗", "岗位：喷漆")
    with pytest.raises(ValidationError):
        PrepareRequest(materials=[f, f])
    f["segments"][1]["locator"] = "第1页"
    with pytest.raises(ValidationError):
        PrepareRequest(materials=[f])
    with pytest.raises(ValidationError):
        PrepareRequest()


def test_cli_and_paging(tmp_path):
    output = tmp_path / "data.json"
    main(
        [
            "--report-type",
            "现状评价",
            "--as-of",
            BASE["as_of"],
            "--out",
            str(output),
            *map(str, (ROOT / "case02").iterdir()),
        ]
    )
    data = json.loads(output.read_text("utf8"))
    assert data["analysis"]["plan_only"] and len(data["input"]["materials"]) == 3

    def skip(_):
        return {"items": [{"id": "a"}], "searched_ids": [], "next_offset": None}

    with pytest.raises(ValueError):
        collect_pages({}, skip)


@pytest.mark.parametrize(
    "warning",
    [
        "备注：样品无效",
        "结果推算",
        "备注：结果不代表正常生产",
        "本报告仅为类比值，已作废",
        "检测日期：2027年1月1日",
        "本报告已被替换，禁止使用",
        "本页为类比企业实测数据",
        "本页为预测数据",
        "本报告为初稿，未经审核",
        "原始数据不得用于结果判定",
        "职工佩戴防护用品后的噪声值",
        "扣除耳塞标称衰减量",
    ],
)
def test_measurement_qualifications_on_or_off_row(warning):
    sample = bundle(3)["materials"]
    m = next(x for x in sample if "噪声检测报告" in x["name"])
    raw = m["segments"][0]["text"]
    for lines in [[raw + "；" + warning], [warning, raw]]:
        p = project_plan(PrepareRequest(**BASE, materials=[material("噪声检测报告.txt", *lines)]))
        assert not value(p, role(p, "机修"))


def test_issuing_hearing_protection_is_not_an_attenuation_adjustment():
    sample = next(m for m in bundle(3)["materials"] if "噪声检测报告" in m["name"])
    report = material("噪声检测报告.txt", "作业人员已配发耳塞", sample["segments"][0]["text"])
    study = material("可研.txt", "对新增工程另行提供噪声预测数据。")
    plan = project_plan(PrepareRequest(**BASE, materials=[study, report]))
    assert not any(d["warnings"] for d in plan["project_analysis"]["documents"])
    assert value(plan, role(plan, "机修"))["result"] == "above"


@pytest.mark.parametrize(
    ("label", "same_file", "conflict"),
    [("样品编号", True, True), ("样品编号", False, False), ("检测点", True, False)],
)
def test_sample_identity_is_report_scoped_not_point_scoped(label, same_file, conflict):
    raw = (
        f"{label}：DZ-001；岗位：机修；每周工作天数：5天；每天工作时间：8小时；"
        "接触时间：8小时；工况：正常生产；危害因素：噪声；噪声类型：非稳态噪声；"
        "指标：8h等效声级；实测值：87dB(A)"
    )
    other = raw.replace("机修", "打磨").replace("87dB", "77dB")
    docs = (
        [material("检测报告.txt", raw, other)]
        if same_file
        else [material("检测报告1.txt", raw), material("检测报告2.txt", other)]
    )
    plan = project_plan(PrepareRequest(**BASE, materials=docs))
    for name in ("机修", "打磨"):
        job = role(plan, name)
        blocked = [issue for issue in job["conflicts"] if issue["code"] == "sample_conflict"]
        assert bool(blocked) == conflict
        if conflict:
            assert len(blocked[0]["record_ids"]) == 2
            assert not value(plan, job)
        elif label == "样品编号":
            assert value(plan, job)
        else:
            # A point code is not a sample. Its representativeness still needs review.
            assert job["fields"]["point"] == ["DZ-001"]


@pytest.mark.parametrize("identifier", ["A-05", "A-07", ""])
def test_cross_file_hours_require_exact_sample_and_same_role(identifier):
    head = "岗位：机修；危害因素：噪声；工况：正常生产；"
    report = head + "样品编号：A-05；噪声类型：非稳态噪声；指标：8h等效声级；实测值：87dB(A)"
    survey = (
        head + f"样品编号：{identifier}；每周工作天数：5天；每天工作时间：8小时；接触时间：8小时"
    )
    p = project_plan(
        PrepareRequest(
            **BASE,
            materials=[material("噪声检测报告.tsv", report), material("现场调查.tsv", survey)],
        )
    )
    assert bool(value(p, role(p, "机修"))) == (identifier == "A-05")


def test_same_job_wrong_workshop_in_comparison():
    payload = bundle(5)
    plan = project_plan(PrepareRequest(**payload))
    job = role(plan, "织布车间 · 上料")
    r = next(r for r in plan["project_analysis"]["records"] if "ZA-05" in r["quote"])
    finding = dict(
        item_id="noise_limit",
        job_id=job["id"],
        record_ids=[r["id"]],
        fact=r["quote"],
        fact_source=r["source"],
        comparison="依据纺纱车间上料岗位实测数据",
        conclusion="符合要求",
    )
    result = review(ReviewRequest(**payload, findings=[finding]), None)
    assert any("其他场所" in e for it in result["items"] for e in it["issues"])


def test_scan_page_keeps_warning_and_cannot_compare(tmp_path, monkeypatch):
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.lib.utils import ImageReader
    from PIL import Image

    from occupational_health.services.reporting import project_files

    doc = tmp_path / "噪声检测报告.pdf"
    pdf=Canvas(str(doc),pagesize=(595,842))
    pdf.drawImage(ImageReader(Image.new("RGB",(20,20),"white")),0,0,595,842)
    pdf.save()
    raw = next(m for m in bundle(3)["materials"] if "检测报告" in m["name"])
    monkeypatch.setattr(
        project_files, "_scan", lambda page, engine: (engine, raw["segments"][0]["text"])
    )
    parsed = read_project_file(doc, ocr=True)
    assert "OCR" in parsed["segments"][0]["locator"] and parsed["warnings"]
    p = project_plan(PrepareRequest(**BASE, materials=[parsed]))
    assert not value(p, role(p, "机修"))
