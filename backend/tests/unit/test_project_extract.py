"""Tests for traceable project records. All values here are fabricated fixtures."""

import pytest

from occupational_health.services.reporting.project_extract import classify, extract


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("技术改造可研.pdf", "附检测报告", "feasibility"),
        ("施工图设计.docx", "参考可研", "design"),
        ("资料.txt", "职业病危害因素检测报告\n现场踏勘", "measurement"),
        ("进口清洗液MSDS.pdf", "危险性类别", "sds"),
        ("资料摘录.tsv", "成分：异丙醇；CAS号：67-63-0", "sds"),
        ("清单.xlsx", "设备名称：砂光机；数量：1台", "equipment"),
        ("现场调查记录.docx", "甲苯SDS未提供", "survey"),
        ("项目材料", "未提供检测报告和可研", "unknown"),
        ("资料.pdf", "附件包括设备清单和可研", "unknown"),
    ],
)
def test_classify_prefers_file_over_mentions(name, text, expected):
    assert classify(name, text) == expected


def one(text, kind="survey"):
    (record,) = extract(text, kind)
    assert record["quote"] == text
    return record["fields"]


def test_feasibility_design_and_equipment_are_not_site_verification():
    text = "江苏省南京市家具厂技术改造项目沿用老厂喷漆房和排风管道，新增打磨工序。"
    row = one(text, "feasibility")
    assert row["industry"] == ["家具"]
    assert row["scope"] == ["技术改造", "沿用", "新增"]
    assert row["process"] == ["喷漆", "打磨"]
    assert row["control"] == ["排风管道"]
    design = one("喷漆岗位拟设置净化装置，设计风量12000m³/h。", "design")
    assert design["parameter"] == ["风量12000m³/h"]
    assert design["status"] and "result" not in design
    row = one("车间：木工车间；岗位：打磨；设备名称：砂光机；数量：2台；状态：拟新增", "equipment")
    assert row["location"] == ["木工车间"]
    assert row["job"] == ["打磨"]
    assert row["equipment"] == ["砂光机"]
    assert row["quantity"] == ["2台"]


def test_structured_sds_is_not_an_exposure_record():
    row = one("产品名称：稀释剂A；成分：二甲苯；CAS号：1330-20-7；含量：22%；危险性：易燃", "sds")
    assert row == {
        "material": ["稀释剂A"],
        "ingredient": ["二甲苯"],
        "hazard": ["二甲苯"],
        "cas": ["1330-20-7"],
        "content": ["22%"],
        "property": ["易燃"],
    }


def test_unlisted_sds_ingredient_is_preserved_and_flagged():
    (record,) = extract("产品名：清洗液；组分：异丙醇；CAS：67-63-0", "sds")
    fields = record["fields"]
    assert fields["ingredient"] == fields["hazard"] == ["异丙醇"]
    assert fields["cas"] == ["67-63-0"] and record["warnings"]
    assert "hazard" not in one("接触限值：甲苯50 mg/m³", "sds")


def test_keep_product_codes_and_do_not_bind_dates_as_cas():
    row = one("现场清洗岗位使用清洗剂A和B型稀释剂，记录日期2026-12-5。")
    assert row["job"] == ["清洗"]
    assert row["material"] == ["清洗剂A", "B型稀释剂"]
    assert row["date"] == ["2026-12-5"] and "cas" not in row
    row = one("产品名称：清洗剂A；成分：甲苯（CAS 108-88-3）含量30%", "sds")
    assert row["material"] == ["清洗剂A"] and row["hazard"] == ["甲苯"]
    assert row["content"] == ["30%"] and row["cas"] == ["108-88-3"]


def test_hazards_do_not_match_inside_other_chemicals():
    distinct = "涂料含苯、甲苯、二甲苯、丙酮、乙醇、甲醇。"
    assert one(distinct)["hazard"] == ["苯", "甲苯", "二甲苯", "丙酮", "乙醇", "甲醇"]
    unsupported = "乙醇胺、甲苯二异氰酸酯、硝基苯、异丙苯、氯乙醇、邻苯二甲酸酯、对二氯苯"
    assert "hazard" not in one(unsupported)
    assert one("成分：甲苯二异氰酸酯", "sds")["hazard"] == ["甲苯二异氰酸酯"]


def test_do_not_confuse_missing_negated_and_installed():
    assert "job" not in one("本项目未设置打磨岗位。")
    row = one("喷漆岗位使用含甲苯和二甲苯的稀释剂，现场有排风机，未提供风速和检测报告。")
    assert row["material"] == ["稀释剂"] and row["hazard"] == ["甲苯", "二甲苯"]
    assert row["control"] == ["排风机"] and "absent_control" not in row
    assert row["status"] == ["未提供"] and "result" not in row
    row = one("喷漆岗位已安装排风机，未安装净化装置，不含苯，未配备防毒面具。")
    assert row["control"] == ["排风机"] and row["absent_control"] == ["净化装置"]
    assert row["absent_hazard"] == ["苯"] and "hazard" not in row
    assert row["absent_ppe"] == ["防毒面具"] and "ppe" not in row


def test_shift_duration_is_not_exposure_and_no_numbers_are_invented():
    row = one("检修岗位噪声明显，工人每天工作10小时，已配耳塞。")
    assert row["job"] == ["检修"] and row["ppe"] == ["耳塞"]
    assert row["shift"] == ["10小时"] and "exposure" not in row
    row = one(
        "电子制造企业清洗工在固定岗位用清洗剂清洗工件，每周6 d工作制，每班工作时间8 h，"
        "清洗剂SDS和定性检测指向甲苯，另有15 min和整班个体检测结果。"
    )
    assert row["job"] == ["清洗工"] and row["week"] == ["6 d"] and row["shift"] == ["8 h"]
    assert "result" not in row and "exposure" not in row


def test_readable_same_job_paragraph_keeps_raw_values_and_separates_limit():
    row = one(
        "噪声检测报告编号ZS-03，机修岗位，每周工作5天，每天工作8小时，每日接触噪声8小时。"
        "正常生产，非稳态噪声，实测8h等效声级为87 dB(A)。限值为85dB(A)。",
        "measurement",
    )
    assert row["job"] == ["机修"] and row["exposure"] == ["8小时"]
    assert row["condition"] == ["正常生产"] and row["noise_type"] == ["非稳态噪声"]
    assert row["metric"] == ["8h等效声级"]
    assert row["result"] == ["87 dB(A)"] and row["reference"] == ["85dB(A)"]


def test_separates_jobs_and_rows_without_inheriting_the_last_location():
    paragraph = (
        "喷涂车间喷漆岗位接触甲苯，实测值45mg/m³；打磨岗位接触噪声，实测值88dB(A)。"
        "\n车间：装配车间；岗位：机修岗位；测点：J01；危害因素：噪声；"
        "指标：8h等效声级；实测值：83dB(A)"
    )
    records = extract(paragraph, "measurement")
    assert all(r["quote"] in paragraph for r in records)
    assert [r["fields"]["job"] for r in records] == [["喷漆"], ["打磨"], ["机修"]]
    assert [r["fields"]["result"] for r in records] == [["45mg/m³"], ["88dB(A)"], ["83dB(A)"]]
    assert [r["fields"].get("location") for r in records] == [["喷涂车间"], None, ["装配车间"]]
    assert records[2]["fields"]["point"] == ["J01"]


def test_job_group_is_not_split_into_individual_exposures():
    text = "纺织厂三班倒，噪声为主要危害因素，车间有织布挡车、细纱挡车、上料、机修岗位。"
    (r,) = extract(text, "survey")
    assert r["fields"]["job"] == ["织布挡车", "细纱挡车", "上料", "机修"]
    assert r["warnings"]


def test_unnamed_other_station_cannot_supply_a_result():
    text = "喷漆岗位，甲苯实测值：45 mg/m³；另一个岗位实测：30 mg/m³"
    first, other = extract(text, "measurement")
    assert first["fields"]["result"] == ["45 mg/m³"]
    assert "job" not in other["fields"] and "result" not in other["fields"]
    assert other["warnings"]


@pytest.mark.parametrize(
    "quote",
    [
        "甲岗位和乙岗位，噪声实测85dB(A)",
        "喷涂岗位；甲苯和二甲苯；实测值：45 mg/m³",
        "机修岗位，实测值：85 - 90 dB(A)",
        "机修岗位，模拟实测88dB(A)",
        "机修岗位，实测值（dB(A)）：87",
        "机修岗位，停机后实测噪声78dB(A)",
        "喷漆岗位，实测值：<0.5 mg/m³",
        "喷漆岗位，实测值：约20 mg/m³",
        "喷漆岗位，甲苯低于检出限，未检出",
    ],
)
def test_ambiguous_and_qualified_values_withheld(quote):
    for record in extract(quote, "measurement"):
        assert "result" not in record["fields"] and record["warnings"]


@pytest.mark.parametrize("kind", ["sds", "design", "feasibility", "equipment"])
def test_non_measurement_sources_do_not_create_measured_results(kind):
    assert "result" not in one("喷漆岗位实测甲苯45mg/m³", kind)
