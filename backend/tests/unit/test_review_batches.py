from uuid import uuid4

import pytest

from occupational_health.api.schemas.evaluation import Finding
from occupational_health.services.reporting.review import _located
from occupational_health.services.reporting.review_batches import batches, merge_page, summarize


@pytest.mark.parametrize("label", ["表1.2", "表8.2.10", "表B.1", "表1-2"])
def test_entire_table_identifier_required(label):
    body = f"{label} 模拟表\n| 对应的岗位和工况 |"
    assert _located("对应的岗位和工况", label, body, True)
    assert not _located("对应的岗位和工况", "表1", body, True)
    assert not _located("对应的岗位和工况", "表8.2", body, True)


def test_batch_limits_and_duplicates():
    findings = [
        Finding(
            item_id=str(i),
            citations=[
                dict(
                    chunk_id=uuid4(),
                    standard_no="TEST",
                    pages="1",
                    locator="1",
                    quote="用于测试的模拟条文",
                )
            ],
        )
        for i in range(101)
    ]
    assert [len(b) for b in batches(findings)] == [100, 1]
    with pytest.raises(ValueError):
        list(batches(findings + [findings[0]]))


def test_cannot_hide_changed_sources_or_repeated_items():
    data = dict(
        report_type="预评价",
        as_of="2026-12-25",
        total=1,
        standard_checks=[],
        standard_gaps=[],
        conditional_standards=[],
        method_links={},
        project_issues=[],
        missing_inputs=[],
        unknown_ids=[],
        items=[dict(item_id="scope", job_id="", state="traceable")],
    )
    first = summarize(data)
    assert first["stage"] == "ready_for_professional_review"
    for edits in [{}, {"as_of": "2026-11-11"}, {"standard_gaps": ["A"]}]:
        with pytest.raises(ValueError):
            merge_page(first, first | edits)
