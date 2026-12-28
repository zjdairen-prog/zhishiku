"""The supplied sector list is a search lead, never a normative citation."""

from collections import Counter

import pytest

from occupational_health.api.schemas.evaluation import PrepareRequest, ReviewRequest
from occupational_health.services.reporting.catalog import EXCEPTIONS, assess_version
from occupational_health.services.reporting.planning import build_plan
from occupational_health.services.reporting.requirements import (
    CATALOG,
    PARTS,
    ROWS,
    STANDARDS,
    browse,
    edition,
)
from occupational_health.services.reporting.review import review
from occupational_health.services.reporting.workflow import (
    _research,
    prepare,
    source_issues,
    topic_issues,
)

DAY = "2026-12-25"


def test_mixed_hazards_unknown_measurements_and_industry_wording():
    plan = build_plan(
        "实木家具车间手动喷漆，噪声、高温、焊接，甲苯检测报告未提供。", "现状评价", DAY
    )
    items = {row["id"]: row for row in plan["items"]}
    assert {
        "toluene_limit",
        "noise_surveillance",
        "health_surveillance",
        "heat_limit",
    } <= items.keys()
    assert items["spray_ventilation"]["standards"] == ["WS/T 758"]
    assert not items["req_ws_t_748_2015"]["missing_facts"]
    assert "WS/T 241-2004" in leads("仅使用苯乙烯，每年进行生物监测")
    assert "GBZ/T 300.68-2017" in leads("仅使用苯乙烯，每年进行生物监测")
    assert leads("家具厂手工喷涂")["WS/T 758-2016"]["missing_facts"]


def test_control_effect_identification_excludes_exceedance_investigation():
    plan = build_plan("家具厂喷涂作业接触丙酮", "控评", DAY)
    lookup = {i["id"]: i for i in plan["items"]}
    task = lookup["hazard_identification"]
    assert "调查" in task["query"]
    assert topic_issues(task, "职业病危害因素的浓度超标时，应分析超标原因。")
    assert not topic_issues(task, "明确建设项目产生的职业病危害因素。")
    method = lookup["req_gbz_t_300_103_2017_acetone"]
    assert "适用于" in method["query"] and "丙酮" in method["query"]
    assert not topic_issues(method, "本部分适用于工作场所空气中蒸气态丙酮浓度的检测。")


def test_no_analyte_or_edition_substitution():
    item = leads("电子制造企业清洗工接触甲苯")["GBZ/T 300.66-2017"]
    assert topic_issues(item, "该方法不适用于甲苯，甲苯会干扰其他物质的测定。")
    assert topic_issues(item, "本部分规定了二甲苯的测定方法。")
    good = dict(
        standard_no="GBZ 1-2010",
        lifecycle_status="current",
        document_id="new",
        document_role="main",
        version_check={"status": "eligible"},
        page_start=4,
    )
    item = {"standards": ["GBZ 1"], "edition_bindings": {"GBZ 1-2010": ["new"]}}
    assert not source_issues(item, good)
    assert source_issues(item, {**good, "document_id": "other"})
    assert source_issues(item, {**good, "standard_no": "GBZ 1-2002"})
    assert source_issues(item, {**good, "document_role": "supplement"})
    for name in ["WS/T 265-2006", "WS/T 267-2006"]:
        meta = dict(
            standard_no=name,
            lifecycle_status="current",
            effective_date="2007-07-01",
            file_sha256=EXCEPTIONS["held"][name]["original_sha256"],
        )
        assert assess_version(meta, DAY)["status"] == "review"


def leads(text, report="现状评价"):
    items = build_plan(text, report, DAY)["items"]
    assert len({i["id"] for i in items}) == len(items)
    return {i["requirement"]: i for i in items if i.get("requirement")}


def test_source_inventory_and_series_are_reproducible():
    assert len(CATALOG["sha256"]) == 64
    assert len(ROWS) == 363
    assert Counter(r["status"] for r in ROWS.values()) == {"已发布": 349, "制定中": 14}
    assert sum(r["count"] for r in ROWS.values()) == 537
    assert len(STANDARDS) == 536
    assert Counter(r["row"] for r in PARTS.values()) == {32: 147, 33: 6, 37: 11, 38: 28}
    assert len({r["index"] for r in PARTS.values()}) == 192
    assert {r["number"] for r in ROWS.values() if r["row"] in {3, 249}} == {"GBZ 1-2010"}
    assert [n for n in STANDARDS if edition(n) != n] == []
    assert edition(" GBZ / T 300.66—2017 ") == "GBZ/T 300.66-2017"
    assert not edition("GBZ/T 300.66-2007")
    assert not edition("WS 747-2015")
    assert not edition("已立项")
    assert all(r["section"].startswith("18.3") for i, r in ROWS.items() if i >= 241)


@pytest.mark.parametrize(
    ("report", "expected"), [("预评价", 747), ("现状评价", 748), ("控评", 749)]
)
def test_furniture_phase_and_uncertain_material(report, expected):
    for product, conditional in [("家具厂", True), ("木制家具制造企业", False)]:
        items = leads(product + "采用手动喷漆房，打磨木粉尘。", report)
        target = f"WS/T {expected}-2015"
        assert {n for n in items if n.startswith("WS/T 74")} == {target}
        assert bool(items[target]["missing_facts"]) == conditional
        assert "WS 704-2010" in items
        assert "WS 722-2015" not in items
    assert not any(n.startswith("WS/T 74") for n in leads("金属家具厂的焊接工序", report))
    assert not any(n.startswith("WS/T 74") for n in leads("木制家具制造企业", ""))


def test_industry_process_hazard_and_medium_are_distinct():
    items = leads("电子制造企业清洗工用含甲苯的溶剂，装有局部排风，未使用正己烷")
    assert {"WS 701-2008", "WS/T 757-2016", "GBZ/T 300.66-2017", "GBZ/T 195-2007"} <= items.keys()
    assert "WS/T 110-1999" not in items and "GBZ/T 284-2016" not in items
    assert "WS/T 110-1999" in leads("甲苯接触，核对生物监测和尿样采集。")
    assert "WS 722-2015" not in leads("汽车制造企业使用涂料喷涂。")
    assert "WS 722-2015" in leads("涂料生产企业。")
    assert "GBZ/T 212-2008" not in leads("纺织厂噪声。没有印染车间。")
    assert "GBZ/T 212-2008" in leads("纺织印染厂。")
    assert "WS/T 741-2015" in leads("石棉矿山破碎作业", "预评价")
    assert "WS/T 744-2015" in leads("石棉制品厂", "控评")
    assert "WS/T 759-2016" not in leads("火力发电企业", "现状评价")
    assert "WS/T 759-2016" in leads("火电厂", "控评")
    assert "WS/T 756-2016" not in leads("汽车制造企业", "预评价")
    assert "WS/T 756-2016" in leads("汽车制造企业防护设施设计专篇", "预评价")


def test_air_methods_repeat_by_analyte_and_flag_unresolved():
    plan = build_plan("苯、甲苯、二甲苯、丙酮、乙醇、甲醇、乙酸乙酯", "控评", DAY)
    methods = {i["analyte"]: i["requirement"] for i in plan["items"] if "analyte" in i}
    assert len(methods) == 6
    assert {methods[n] for n in ("苯", "甲苯", "二甲苯")} == {"GBZ/T 300.66-2017"}
    assert methods["乙酸乙酯"] == "GBZ/T 300.59-2017"
    assert "乙醇" not in methods and any("乙醇" in x for x in plan["missing_inputs"])


class Catalog:
    def requirement_status(self, numbers, as_of):
        return {n: {"state": "missing", "note": "缺少原件", "document_ids": []} for n in numbers}

    def search(self, *args):
        raise AssertionError("缺失的专项标准不得用全库相似段落冒充")


def test_drafts_series_and_gaps_are_visible_before_search_and_at_review():
    service = Catalog()
    assert browse(service, "GBZ/T 300.66", DAY, 0, 10)["items"][0]["row"] == 32
    assert browse(service, "吹吸式通风", DAY, 0, 10)["items"][0]["state"] == "draft"
    assert browse(service, "家具", DAY, 0, 2)["next_offset"] == 2
    payload = dict(project_facts="木制家具制造业手动喷漆", report_type="控评", as_of=DAY)
    plan = prepare(PrepareRequest(**payload, batch_size=0), service, None)
    assert "WS/T 749-2015" in plan["standard_gaps"]
    index = next(i for i, s in enumerate(plan["items"]) if s.get("requirement") == "WS/T 749-2015")
    page = prepare(PrepareRequest(**payload, offset=index, batch_size=1), service, None)
    ev = page["items"][index]["evidence"]
    assert ev["state"] == "review" and not ev["sources"] and ev["issues"] == ["缺少原件"]
    report = review(ReviewRequest(**payload), service)
    assert report["standard_gaps"] == plan["standard_gaps"]
    assert report["items"][index]["item_id"] in report["outstanding_ids"]


def test_targeted_search_excludes_lookalikes_and_cannot_clear_a_preface():
    class Library:
        def search(self, principal, query, mode, k, filters, raw):
            assert filters == {"document_ids": ["file"], "as_of": DAY}
            base = dict(
                kind="text",
                lifecycle_status="current",
                document_role="main",
                version_check={"status": "eligible"},
                page_start=1,
                chunk_id="id",
                document_name="测试",
                text="前 言 本标准的防护措施适用于有关行业和生产过程。",
            )
            return dict(
                items=[
                    dict(base, standard_no=n)
                    for n in ("WS/T 704-2010", "WS 704-2008", "WS 704-2010")
                ],
                degraded=False,
            )

    item = leads("家具厂打磨作业")["WS 704-2010"]
    item["availability"] = {"state": "eligible", "document_ids": ["file"]}
    result = _research(item, DAY, Library(), None)
    assert [s["standard_no"] for s in result["sources"]] == ["WS 704-2010"]
    assert result["state"] == "review"
