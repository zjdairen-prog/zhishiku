"""A reviewed edition and a target row are independent checks."""

from collections import Counter
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from occupational_health.services.reporting.catalog import assess_version
from occupational_health.services.reporting.planning import build_plan
from occupational_health.services.reporting.verified import (
    ADDED,
    AMENDMENTS,
    CHECKED_ON,
    MAIN,
    OFFICIAL_FILES,
    SOURCES,
    change_rows,
)
from occupational_health.services.retrieval.aggregation import combine
from occupational_health.services.retrieval.planning import requested_topics
from occupational_health.services.retrieval.service import RetrievalService


def record(i):
    sha, doc = next((key, r) for key, r in SOURCES.items() if r.get("i") == i)
    result = dict(
        title=doc["title"],
        file_sha256=sha,
        standard_no=doc["catalog_no"],
        document_role=doc["role"],
        lifecycle_status="current",
        status="searchable",
    )
    related = AMENDMENTS if sha == MAIN else {MAIN: SOURCES[MAIN]} if sha in AMENDMENTS else {}
    result["related_documents"] = [
        dict(
            relation_type="amends",
            direction="incoming" if sha == MAIN else "outgoing",
            file_sha256=k,
            title=v["title"],
            standard_no=v["no"],
            status="searchable",
            lifecycle_status="current",
            role=v["role"],
        )
        for k, v in related.items()
    ]
    return result


def test_complete_register_and_exact_binding(monkeypatch):
    # This test isolates edition verification. Exercise default denial separately.
    from occupational_health.services import standard_access

    monkeypatch.setattr(
        standard_access, "authorized", lambda digest, root=None: digest in standard_access.DIGESTS
    )
    baseline = {
        key: value
        for key, value in SOURCES.items()
        if key not in ADDED and key not in OFFICIAL_FILES
    }
    assert {entry["no"] for entry in OFFICIAL_FILES.values()} == {"GBZ 331-2024", "GB 39800.1-2020"}
    assert {entry["i"] for entry in baseline.values()} == set(range(1, 73))
    counts = Counter()
    for sha, entry in SOURCES.items():
        assert len(sha) == 64 and entry["scope"] and entry["note"] and entry["page"] >= 1
        assert entry["urls"] and all(u.startswith(("http://", "https://")) for u in entry["urls"])
        for field in ("issued", "effective", "from", "to"):
            if entry[field]:
                date.fromisoformat(entry[field])
        if sha in OFFICIAL_FILES:
            meta = dict(
                title=entry["title"],
                file_sha256=sha,
                standard_no=entry["no"],
                document_role="main",
                lifecycle_status="current",
                status="searchable",
            )
        else:
            meta = record(entry["i"])
        check = assess_version(meta, CHECKED_ON)
        if sha in baseline:
            counts[check["status"]] += 1
        elif sha in OFFICIAL_FILES:
            assert check["status"] == "eligible"
            assert check["sources"] == entry["urls"]
            assert assess_version(meta, "2019-01-01")["status"] == "excluded"
            assert (
                assess_version(dict(meta, file_sha256="a" * 64), CHECKED_ON)["status"] != "eligible"
            )
        else:
            assert check["status"] == "eligible" and check["check_original"]
        assert check["scope"] == entry["scope"]
        assert (
            assess_version(dict(meta, original_issue="原件异常"), CHECKED_ON)["status"]
            != "eligible"
        )
        assert assess_version(dict(meta, title="其他文档"), CHECKED_ON)["status"] != "eligible"
    # 160.11 overlaps the lithium method in 300.33 table 1. A complete
    # original is still insufficient to select the older method automatically.
    assert counts == {"eligible": 59, "review": 9, "excluded": 4}
    lithium = assess_version(record(1), CHECKED_ON)
    assert lithium["status"] == "review"
    assert "GBZ/T 300.33-2017" in lithium["method_check"]["check_against"]


def test_unknown_new_scan_and_unreviewed_replacement_cannot_bypass_checks():
    meta = record(48)
    assert assess_version(meta, "2020-03-15")["status"] == "excluded"
    assert assess_version(meta, "2020-03-16")["status"] == "eligible"
    other = dict(meta, file_sha256="b" * 64, cover="WS/T 758-2016 2017-03-01 实施")
    assert assess_version(other, CHECKED_ON)["status"] == "review"
    meta["related_documents"] = [dict(relation_type="replaces", direction="incoming")]
    assert assess_version(meta, CHECKED_ON)["status"] == "review"
    assert assess_version(record(16), "2021-06-30")["status"] == "excluded"
    assert assess_version(record(16), "2021-07-01")["status"] == "eligible"
    assert assess_version(record(25), "2026-04-20")["status"] == "excluded"
    assert assess_version(record(25), "2026-04-21")["status"] == "eligible"
    assert assess_version(record(71), "2018-12-28")["status"] == "excluded"


@pytest.mark.parametrize(
    "day,applies",
    [
        ("2022-11-07", []),
        ("2022-11-08", ["苯", "三甲基氯化锡"]),
        ("2025-04-30", ["苯", "三甲基氯化锡"]),
        ("2025-05-01", ["苯", "三甲基氯化锡", "乙草胺"]),
    ],
)
def test_amendments_apply_to_their_own_rows_only(day, applies):
    check = assess_version(record(22), day)
    assert check["status"] == "eligible"
    assert [c["subject"] for c in check["changes"] if c["active"]] == applies
    assert not change_rows(day, subject="甲苯")
    assert not change_rows(day, subject="二甲苯")
    assert (assess_version(record(21), day)["status"] == "eligible") == ("苯" in applies)
    assert (assess_version(record(18), day)["status"] == "eligible") == ("乙草胺" in applies)
    broken = record(22)
    broken["related_documents"][0]["file_sha256"] = "f" * 64
    assert assess_version(broken, day)["status"] == "review"


def test_biological_values_and_airborne_values_have_separate_tasks():
    plan = build_plan(
        "检修每天工作10小时，有噪声、高温、苯和三甲基氯化锡。", "现状评价", CHECKED_ON
    )
    items = {row["id"]: row for row in plan["items"]}
    assert items["benzene_limit"]["amendments"][0]["medium"] == "空气"
    assert not items["trimethyltin_chloride_limit"]["amendments"]
    assert items["trimethyltin_chloride_biological"]["amendments"][0]["locator"] == "4.4 表4 序号29"
    assert {
        "noise_limit",
        "heat_limit",
        "chemical_extended_shift",
        "extended_shift",
    } <= items.keys()


def test_shared_action_and_hidden_hits_are_accounted_for():
    names = "苯，甲苯，二甲苯，丙酮，乙醇，甲醇"
    question = f"查{names}的职业接触限值"
    parts = requested_topics(question)
    assert parts == [n + " 职业接触限值" for n in names.split("，")]
    assert parts == requested_topics(question.replace("，", "、"))
    assert len(requested_topics("请查苯、甲苯、二甲苯、噪声、高温、粉尘的职业接触限值")) == 6
    assert len(requested_topics("GBZ 2.1—2019 苯、甲苯和二甲苯的PC-TWA")) == 3
    assert len(requested_topics("71-43-2、108-88-3、1330-20-7 的限值")) == 3
    svc = RetrievalService(SimpleNamespace(max_query_characters=512, max_top_k=5, rrf_k=60))

    def fake(query, *args):
        if query not in parts:
            return [], []
        return [
            dict(
                chunk_id=query,
                document_id=query,
                text=query,
                table={
                    "rows": [[{"text": "PC-TWA"}], [{"text": query.split()[0]}]],
                    "matched_row_indices": [1],
                },
            )
        ], []

    svc._search_one = Mock(side_effect=fake)
    data = svc.search(None, question, "hybrid", 1, {}, False)
    assert data["total"] == 1 and len(data["topic_results"]) == 6
    assert not data["deferred_queries"] and not data["unmatched_queries"]
    assert all(x.get("chunk_id") for x in data["topic_results"])
    assert sum(x["displayed"] for x in data["topic_results"]) == 1


def test_wrong_medium_and_expired_original_are_not_limit_candidates():
    hit = dict(
        chunk_id="g",
        document_id="d",
        document_role="main",
        text="苯",
        table={"rows": [[{"text": "PC-TWA"}], [{"text": "苯"}]], "matched_row_indices": [1]},
        version_check=assess_version(record(22), CHECKED_ON),
    )
    assert not combine([], [("苯 职业接触限值", [hit])], 5)
    hit["version_check"] = assess_version(record(22), "2022-11-07")
    assert combine([], [("苯 职业接触限值", [hit])], 5)
    hit["table"]["rows"][0][0]["text"] = "生物限值"
    assert not combine([], [("苯 职业接触限值", [hit])], 5)
