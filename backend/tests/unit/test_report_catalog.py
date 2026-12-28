from copy import deepcopy
from datetime import UTC, date, datetime
from hashlib import sha256
from unittest.mock import Mock
from uuid import uuid4

import pytest

from occupational_health.services.reporting.catalog import (
    _original_issue,
    assess_version,
    audit_catalog,
    load_catalog,
)

BASE = {
    "title": "GBZ-T196-2025_预评价.pdf",
    "standard_no": "GBZ/T 196-2025",
    "lifecycle_status": "current",
    "cover": ("GBZ / T\n196—2025\n代替 GBZ/T 196—2007\n2025 - 08 - 20 发布\n2026 - 02 - 01 实施"),
}
AS_OF = "2026-02-01"


def test_missing_or_mismatched_original_blocks_review(tmp_path):
    data = b"demo"
    digest = sha256(data).hexdigest()
    root = tmp_path.resolve()
    missing = _original_issue(root, "no.pdf", len(data), digest, True)
    assert assess_version(dict(BASE, original_issue=missing), AS_OF)["status"] == "review"
    assert _original_issue(root, "../elsewhere.pdf", len(data), digest, True)
    (root / "demo.pdf").write_bytes(data)
    assert not _original_issue(root, "demo.pdf", len(data), digest, True)
    (root / "demo.pdf").write_bytes(b"fake")
    assert "内容" in _original_issue(root, "demo.pdf", len(data), digest, True)
    assert "大小" in _original_issue(root, "demo.pdf", len(data) + 1, digest, False)


def test_first_day_of_implementation_and_provenance():
    check = assess_version(BASE, AS_OF)
    assert check["status"] == "eligible"
    assert check["date_source"] == "cover"
    assert check["effective_date"] == AS_OF
    assert check["standard_no"] == BASE["standard_no"]
    assert not check["reasons"]
    assert assess_version(BASE, "2026-01-31")["status"] == "excluded"
    assert assess_version(BASE)["status"] == "review"
    assert assess_version(BASE, "2026-02-30")["status"] == "review"


def test_manual_cover_is_bound_to_one_file_and_cannot_override_conflicts():
    doc = {
        "file_sha256": "83d7899361586aeb1c7a0af1c9b3ad4da690caaca8178534eb5603d128701da9",
        "title": "GBZ 2.2.pdf",
        "lifecycle_status": "current",
        "cover_status": "low_quality",
        "cover": "GBZ 2.2—2007 代替 GBZ 2—2002 2007-04-12 发布 2007-11-01 实施",
    }
    result = assess_version(doc, AS_OF)
    assert result["standard_no"] == "GBZ 2.2-2007"
    assert result["status"] == "eligible" and result["date_source"] == "checked_cover"
    assert assess_version(doc, "2007-10-31")["status"] == "excluded"
    for change in (
        {"file_sha256": "b" * 64},
        {"title": "GBZ 2.1.pdf"},
        {"effective_date": "2008-01-01"},
        {"cover": "GBZ 2.2—2007 2009-11-01 实施"},
        {"standard_no": "GBZ 2.2-2006"},
        {"document_role": "amendment"},
    ):
        assert assess_version({**doc, **change}, AS_OF)["status"] == "review"


def test_transfer_notice_does_not_establish_currency():
    title = "噪声职业病危害风险管理指南"
    doc = dict(
        BASE,
        title=f"WS/T 754—2016 {title}",
        standard_no="WS/T 754-2016",
        cover=f"AQ/T 4276—2016 {title} 2017-03-01 实施",
    )
    result = assess_version(doc, AS_OF)
    assert result["status"] == "review" and not result["effective_date"]
    assert "应急〔2020〕25号" in result["reasons"][0]


@pytest.mark.parametrize("value", [AS_OF, date(2026, 2, 1), datetime(2026, 2, 1, tzinfo=UTC)])
def test_registered_date_is_preferred_and_checked(value):
    record = dict(BASE, effective_date=value, issue_date="2025-08-20T00:00:00Z")
    result = assess_version(record, AS_OF)
    assert result["status"] == "eligible"
    assert result["date_source"] == "metadata"
    assert result["effective_date"] == AS_OF
    record["effective_date"] = "2026-01-01"
    failed = assess_version(record, AS_OF)
    assert failed["status"] == "review"
    assert any("冲突" in r for r in failed["reasons"])


@pytest.mark.parametrize(
    "updates",
    [
        {"lifecycle_status": "pending"},
        {"lifecycle_status": None},
        {"status": "needs_review"},
        {"edition_year": 2007},
        {"title": "GBZ/T 196—2007"},
        {"title": "标准征求意见稿"},
        {"cover": "GBZ/T 196—2025 2025年8月20日发布"},
        {"cover": "GBZ/T 196—2025 2026-02-30实施"},
        {"cover": "GBZ/T 196—2025 2026-02-01实施，2025-12-01实施"},
        {"cover": "GBZ/T 196—2025 2026-02-01发布，2025-12-01实施"},
        {"effective_date": "无效"},
        {"issue_date": "2026-03-01"},
    ],
)
def test_missing_or_conflicting_metadata_blocks_automatic_use(updates):
    assert assess_version({**BASE, **updates}, AS_OF)["status"] == "review"


@pytest.mark.parametrize("status", ["replaced", "abolished", "superseded"])
def test_inactive_material_never_passes_based_on_cover_date(status):
    assert assess_version(dict(BASE, lifecycle_status=status), AS_OF)["status"] == "excluded"


@pytest.mark.parametrize(
    "updates",
    [
        {"cover_status": "low_quality"},
        {"cover": "GBZ 196—2025 2025-09-01实施"},
        {"cover": "GBZ/T 196—2007 2025-09-01实施"},
        {"cover": "GBZ/T 196—2025 GBZ/T 197—2025 2025-09-01实施"},
        {"cover": "前言：引用 GBZ/T 196—2025 2025-09-01实施"},
        {"cover": "参见 GBZ/T 196—2025 2026-02-01实施"},
        {"cover": "代替 GBZ/T 196—2025 2025-09-01实施"},
        {"cover": "GBZ/T 196—2025 第 1 号 修 改 单 2025-09-01实施"},
        {"title": "GBZ/T 196—2007"},
        {"edition_year": 2007},
        {"title": "GBZ/T 196—2025（报 批 稿）"},
        {"standard_no": "", "title": "GBZ/T 196.pdf"},
        {"standard_no": "", "title": "报告.pdf"},
    ],
)
def test_no_cover_date_inference_without_trustworthy_identity(updates):
    check = assess_version({**BASE, **updates}, AS_OF)
    assert check["status"] == "review"
    assert not check["effective_date"] and not check["date_source"]


def test_title_and_cover_agree_on_edition_when_catalog_field_absent():
    record = dict(BASE, standard_no="", cover="ＧＢＺ／Ｔ １９６—２０２５ 实施日期：2026年2月1日")
    check = assess_version(record, AS_OF)
    assert check["status"] == "eligible" and check["standard_no"] == "GBZ/T 196-2025"
    assert check["effective_date"] == AS_OF


def test_renumbering_cannot_borrow_an_earlier_cover_date():
    record = {
        "title": "WS/T 751-2015 用人单位职业病危害现状评价技术导则",
        "standard_no": "WS/T 751",
        "lifecycle_status": "current",
        "cover": "AQ/T 4270—2015 2015-03-09 发布 2015-09-01 实施",
    }
    check = assess_version(record, AS_OF)
    assert check["status"] == "review"
    assert any("转号" in reason for reason in check["reasons"])
    assert check["standard_no"] == record["standard_no"]
    assert check["effective_date"] == ""


def test_amendment_does_not_inherit_base_date_or_silently_change_it():
    amendment = dict(BASE, document_role="amendment", title="第1号修改单", relation_type="amends")
    check = assess_version(amendment, AS_OF)
    assert check["status"] == "review"
    assert check["effective_date"] == ""
    later = dict(amendment, title="第2号修改单", effective_date="2026-10-01")
    result = assess_version(dict(BASE, related_documents=[amendment, later]), AS_OF)
    assert result["status"] == "review" and result["effective_date"] == AS_OF
    assert any("第1号修改单" in r and "日期待核实" in r for r in result["reasons"])
    assert any("第2号修改单" in r and "尚未实施" in r for r in result["reasons"])


def test_catalog_audit_detects_duplicates_preserves_records_and_omits_page_text():
    docs = [dict(BASE, document_id="1"), dict(BASE, standard_no=None, document_id="2")]
    docs += [dict(BASE, document_id="3", document_role="amendment")]
    before = deepcopy(docs)
    report = audit_catalog(iter(docs), AS_OF)
    assert docs == before
    assert report["counts"] == {"eligible": 2, "excluded": 0, "review": 1}
    assert report["catalog_gaps"]["standard_no"] == 1
    assert report["inferred_from_cover"] == 2
    assert report["duplicate_editions"] == {"GBZ/T196-2025": ["1", "2"]}
    assert all("cover" not in item for item in report["items"])


def test_load_catalog_restricts_to_requested_ids_and_merges_both_related_records():
    conn = Mock()
    assert load_catalog(conn, set()) == []
    conn.execute.assert_not_called()
    doc = uuid4()
    rows = [
        dict(
            BASE,
            document_id=doc,
            related_id=key,
            related_title=f"修改单 {i}",
            related_no=None,
            related_date=None,
            related_state="current",
            relation_type="amends",
            source_document_id=key,
        )
        for i, key in enumerate((uuid4(), uuid4()), start=1)
    ]
    conn.execute.return_value.mappings.return_value = rows
    docs = load_catalog(conn, {str(doc)})
    assert conn.execute.call_args.args[1] == {"all_ids": False, "ids": [doc]}
    assert len(docs) == 1 and docs[0]["document_id"] == doc
    assert [r["title"] for r in docs[0]["related_documents"]] == ["修改单 1", "修改单 2"]
