"""Bound each HTTP review without silently dropping later jobs."""

from collections import Counter

from occupational_health.api.schemas.evaluation import Finding


def batches(findings: list[Finding]):
    seen = set()
    batch = []
    refs = set()
    for finding in findings:
        key = (finding.item_id, finding.job_id)
        if key in seen:
            raise ValueError("同一事项和岗位不可重复提交")
        seen.add(key)
        current = {c.chunk_id for c in finding.citations}
        if len(batch) == 160 or len(refs | current) > 100:
            yield batch
            batch, refs = [], set()
        batch.append(finding.model_dump(mode="json"))
        refs.update(current)
    yield batch


def summarize(data):
    rows = data["items"]
    pending = [r for r in rows if r["state"] != "traceable"]
    data.update(
        counts=dict(Counter(r["state"] for r in rows)),
        outstanding_ids=list(dict.fromkeys(r["item_id"] for r in pending)),
        outstanding_jobs=[
            {"item_id": r["item_id"], "job_id": r["job_id"]} for r in pending if r["job_id"]
        ],
        stage="incomplete"
        if pending or data["unknown_ids"] or data["missing_inputs"] or data["standard_gaps"]
        else "ready_for_professional_review",
    )
    return data


def merge_page(first, page):
    """Only combine fresh backend responses for the same immutable input."""
    if first is None:
        return page
    for k in (
        "report_type",
        "as_of",
        "total",
        "standard_checks",
        "standard_gaps",
        "conditional_standards",
        "method_links",
        "project_issues",
        "missing_inputs",
    ):
        if first[k] != page[k]:
            raise ValueError("复核过程中标准或项目清单已变化，请重新提交")
    for i, (a, b) in enumerate(zip(first["items"], page["items"], strict=True)):
        if (a["item_id"], a["job_id"]) != (b["item_id"], b["job_id"]):
            raise ValueError("复核过程中分项或岗位清单已变化，请重新提交")
        if b["state"] != "missing":
            if a["state"] != "missing":
                raise ValueError("收到重复复核结果，请重新提交")
            first["items"][i] = b
    first["unknown_ids"] = sorted(set(first["unknown_ids"]) | set(page["unknown_ids"]))
    return summarize(first)
