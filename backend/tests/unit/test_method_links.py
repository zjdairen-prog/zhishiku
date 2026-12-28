import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from occupational_health.services.reporting import method_links as module
from occupational_health.services.reporting.method_links import method_links

DAY = "2026-12-25"


def test_every_reviewed_pair_has_sources_and_is_reversible():
    data = json.loads(Path(module.__file__).with_suffix(".json").read_text(encoding="utf8"))
    rows = data["links"]
    assert len({r["old"] for r in rows}) == 40
    assert len({r["new"] for r in rows if "new" in r}) == 52
    keys = {(r["old"], r.get("new"), r["analyte"]) for r in rows}
    assert len(keys) == len(rows)
    for old, new, analyte in keys:
        found = method_links(old, DAY, analyte)
        [link] = [item for item in found if item["new"] == (new or "")]
        assert len(link["old_sha256"]) == 64
        assert link["old_method"] and link["old_locator"]
        assert all(url.startswith("https://") for url in link["references"])
        if not new:
            assert link["status"] in ("review", "excluded")
            assert not link["effective_date"] and not link["new_method"]
            continue
        assert link in method_links(new, DAY, analyte)
        assert link["new_method"] and link["new_locator"]
        assert len(link["new_sha256"]) == 64
        start = date.fromisoformat(link["effective_date"])
        assert start > date.fromisoformat(link["old_from"])
        before = (start - timedelta(days=1)).isoformat()
        assert all(r["status"] == "before_new" for r in method_links(new, before, analyte))
        assert link in method_links(new, start.isoformat(), analyte)


@pytest.mark.parametrize("old,new", [(10, 15), (71, 140), (74, 146), (80, 159)])
def test_fully_replaced_parts_and_intersecting_methods(old, new):
    rows = method_links(f"GBZ/T 160.{old}", "2018-05-01")
    actual = [r for r in rows if r["relation"] == "replaced"]
    assert actual
    assert all(r["new"] == f"GBZ/T 300.{new}-2017" for r in actual)
    assert all(r["status"] == "replaced" for r in actual)


@pytest.mark.parametrize(
    "part,analyte,chapter,method",
    [(29, "氨", 4, "纳氏试剂"), (33, "硫化氢", 7, "硝酸银"), (37, "氯气", 3, "甲基橙")],
)
def test_unreplaced_chemicals_are_review_leads_only(part, analyte, chapter, method):
    [link] = method_links("", DAY, analyte)
    assert link["old"] == f"GBZ/T 160.{part}-2004"
    assert link["relation"] == "no_replacement" and link["status"] == "review"
    assert f"第{chapter}章" in link["old_locator"] and method in link["old_method"]
    assert not link["new"]


def test_partial_and_overlap_are_not_whole_part_decisions():
    [link] = method_links("ＧＢＺ／Ｔ １６０.３３—２００４", DAY, "二硫化碳")
    assert link["new"] == "GBZ/T 300.38-2017"
    assert link["relation"] == "partial" and link["status"] == "replaced"
    assert not method_links("GBZ/T 300.38-2017", DAY, "硫化氢")
    [ester] = method_links("GBZ/T 160.63", DAY, "醋酸乙酯")
    assert ester["new"] == "GBZ/T 300.59-2017"
    assert ester["relation"] == "overlap" and ester["status"] == "review"
    assert "27" in ester["new_method"] and "无泵" in ester["old_method"]
    [formate] = method_links("GBZ/T 160.63", DAY, "甲酸乙酯")
    assert formate["new"] == "GBZ/T 300.122-2017" and formate["status"] == "replaced"
    assert not method_links("GBZ/T 300.122", DAY, "乙酸乙酯")
    assert not method_links("GBZ/T 300.126", DAY, "乙酸乙酯")


def test_ethanol_is_an_interferent_check_and_not_a_target():
    [ethanol] = method_links("", DAY, "乙醇")
    assert ethanol["status"] == "excluded" and "4.7.3" in ethanol["old_locator"]
    assert "共存物" in ethanol["note"]
    [methanol] = method_links("GBZ/T 160.48", DAY, "甲醇")
    assert methanol["relation"] == "overlap" and "2004" in methanol["note"]
    [glycol] = method_links("GBZ/T 160.48", DAY, "乙二醇")
    assert glycol["status"] == "replaced" and "300.86" in glycol["new"]
    assert not method_links("GBZ/T 300.85", DAY, "异戊醇")


@pytest.mark.parametrize("bad", ["", "2026-02-29", "20261225", "2026-W05-2", "明年"])
def test_invalid_dates_never_default_to_today(bad):
    assert method_links("GBZ/T 160.33", bad, "二硫化碳")[0]["status"] == "unknown_date"
    assert method_links("GBZ/T 160.33", "2004-11-30", "硫化氢")[0]["status"] == "before_old"


def test_no_unscoped_expansion_or_mutable_results():
    for value in ("", "GBZ 160.33", "GBZ/T 160.33-2007", "160.33", "GBZ/T 160.33附录"):
        assert not method_links(value, DAY)
    for value in (" ", "乙酸乙脂", "苯、甲苯", "含苯", "二甲苯异构体"):
        assert not method_links("GBZ/T 160.42", DAY, value)
    rows = method_links("GBZ/T 160.42", DAY, "苯")
    assert {r["new"] for r in rows} == {"GBZ/T 300.59-2017", "GBZ/T 300.66-2017"}
    assert all(r["old_until"] == "2018-05-01" for r in rows)
    assert all(r["replaced_by"] == "GBZ/T 300.66-2017" for r in rows)
    rows[0]["references"].clear()
    assert method_links("GBZ/T 160.42", DAY, "苯")[0]["references"]
