"""File identities, restricted clauses and one-to-one accounting for official variants."""

import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "deploy/release"))
import release_library as lib
from occupational_health.services.retrieval.table_updates import (
    binding_digest,
    logical_digest,
    page_variants,
    expected,
)
from occupational_health.services.retrieval.local_reviews import bindings, registry
from occupational_health.services.reporting.workflow import source_issues
from occupational_health.services.reporting.checked_sections import direct_section


def inventory():
    return lib.validate(json.loads((ROOT / "deploy/release/catalog.json").read_bytes()))


def test_pairs_keep_original_and_do_not_double_count():
    data = inventory()
    for i in (49, 487):
        row = data["documents"][i - 1]
        h = row["sha256"]
        old = row["legacy"]["sha256"]
        assert h != old
        assert lib.fingerprints(row) == {h, old}
        for present, exact, variants in [
            ([old], 1, []),
            ([h], 0, [i]),
            ([h, old], 1, []),
        ]:
            state = {
                "searchable": present,
                "stored": present,
                "numbers": [],
                "reviews": 0,
                "points": 2,
            }
            report = lib.report(data, state)
            assert report["stored"] == report["searchable"] == 1
            assert report["exact"] == exact and report["variants"] == variants
        assert (
            lib.inventory_probe(data, legacy=True)["documents"][i - 1]["sha256"] == old
        )
        assert not lib.inventory_probe(data)["documents"][i - 1].get("url")


def test_unknown_file_pair_and_redirect_held(tmp_path):
    c = inventory()
    target = c["documents"][48]
    h = target["sha256"]
    with pytest.raises(ValueError):
        lib.materialize(tmp_path, c, {h: 1, target["legacy"]["sha256"]: 1})
    with pytest.raises(ValueError):
        bad = copy.deepcopy(c)
        bad["documents"][48]["legacy"]["sha256"] = "0" * 64
        lib.validate(bad)
    with pytest.raises(ValueError):
        c["documents"][284]["referrer"] = "https://outside.example/x"
        lib.validate(c)


def test_no_replacement_on_repeat(tmp_path):
    data = inventory()
    item = data["documents"][48]
    home = tmp_path / "home"
    home.mkdir()
    for digest in lib.fingerprints(item):
        assert lib.stage(
            tmp_path, home, data, None, {digest}, ids={49}, online=True
        ) == ({}, {})
    assert len(page_variants()) == 8 and len(registry()) == 124
    assert len(list(bindings())) == 132
    for tid, v in page_variants().items():
        assert v["pages"] == registry()[tid]["pages"]
        assert 4 not in v["pages"] and 14 not in v["pages"]
        assert expected()[tid] != binding_digest(tid, v["sha256"])
        assert logical_digest(v["key"], v["checksum"]) == expected()[tid]
        assert logical_digest("bad-key", v["checksum"]) != expected()[tid]


def test_report_scope_is_stage_and_standard_specific():
    item = {"id": "report_conclusion", "standards": ["GBZ 331"]}
    assert direct_section(item, "现状评价").locator == "6.2.9.2.5"
    assert direct_section(item, "预评价") is None
    assert (
        direct_section(dict(id="spray_ventilation", standards=["WS 704"]), "现状评价")
        is None
    )
    assert (
        direct_section(
            dict(id="spray_ventilation", standards=["WS/T 758"]), "现状评价"
        ).page
        == 7
    )
    assert (
        direct_section(dict(id="ppe", standards=["GB 39800.1"]), "控制效果评价").page
        == 5
    )


def test_disputed_engineering_reference_cannot_be_promoted():
    item = {"id": "report_conclusion", "kind": "management", "standards": ["GBZ 331"]}
    rec = {
        "standard_no": "GBZ 331-2024",
        "version_check": {"status": "eligible"},
        "lifecycle_status": "current",
    }
    for a, b in ((4, 4), (13, 14), (12, 15)):
        issues = source_issues(item, dict(rec, page_start=a, page_end=b))
        assert any("编号存在版本差异" in s for s in issues)
    assert not source_issues(item, dict(rec, page_start=16, page_end=16))
    assert source_issues(item, dict(rec, page_start=16, page_end=16, text="GB 52043"))


def test_os_license_inventory_distinguishes_both_image_families():
    from audit_components import system_packages

    alpine = "C:sample\nP:app\nV:1.2.3\nL:MIT\n\nP:driver\nV:2.3\nL:BSD-3-Clause\n"
    assert [(d["name"], d["license"]) for d in system_packages(alpine)] == [
        ("app", "MIT"),
        ("driver", "BSD-3-Clause"),
    ]
    debian = list(system_packages("alpha|1.2.3\nlibexample:amd64|2.4\n"))
    assert len(debian) == 2
    assert debian[-1]["license"].endswith("/libexample/copyright")


def test_case_counts_are_paired_not_inferred_from_totals():
    from compare_profiles import compare

    def inputs(*states):
        basic = dict(
            case=1,
            as_of="2026-12-25",
            graph={"jobs": []},
            strict_error=None,
            inconsistent=[],
        )
        items = [
            dict(
                id=str(i), topic="sample", timing="test", state=s, sources=[], issues=[]
            )
            for i, s in enumerate(states)
        ]
        return {"original": [dict(basic, items=items)], "simulations": []}

    a = inputs("candidate", "review")
    b = inputs("review", "review")
    c = inputs("review", "candidate")
    result = compare(a, b, c)
    assert (
        result["counts"]["regressions"] == 1
        and result["counts"].get("recovered", 0) == 0
    )
    c["original"][0]["as_of"] = "2025-12-25"
    with pytest.raises(ValueError):
        compare(a, b, c)


def test_focus_has_the_actual_project_stage_without_global_state():
    from occupational_health.services.reporting.workflow import _focused_evidence
    from occupational_health.services.reporting.checked_sections import DIRECT_SECTIONS

    seen = []

    class Probe:
        @staticmethod
        def checked_source(h, page, as_of):
            seen.append((h, page, as_of))
            return []

    row = {"id": "report_recommendations", "standards": ["GBZ 331"]}
    ev = {"state": "review", "sources": [], "issues": []}
    assert (
        _focused_evidence(row, ev, "2026-12-25", Probe(), "预评价") == ev and not seen
    )
    assert _focused_evidence(row, ev, "2026-12-25", Probe(), "现状评价") == ev
    assert seen == [
        (DIRECT_SECTIONS["report_recommendations"].digest, 16, "2026-12-25")
    ]


def test_secondary_ocr_layout_is_conditional_and_contains_no_cell_text():
    ids = {k for k, r in registry().items() if "ocr_layouts" in r}
    assert ids == {
        "5ead8c84-31a7-5af3-878c-04e4864e1e00",
        "c3d269fb-7359-5e6e-bf60-4a8965d6c657",
        "ca029db4-0ba0-5c37-a707-fa8114eb8221",
        "e5da0c59-1be6-5e4f-b669-08b96f0d9676",
    }
    for tid in ids:
        r = registry()[tid]
        assert r["mode"] == "scan"
        for key, layout in r["ocr_layouts"].items():
            assert len(key) == 64 and set(layout) == {"cells"}
            assert "rows" not in layout and "text" not in layout
            for line in layout["cells"]:
                for cell in line:
                    assert all(
                        not isinstance(t, str) or not any(c.isalnum() for c in t)
                        for t in cell[0]
                    )
