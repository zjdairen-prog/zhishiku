"""Run the six unchanged projects and six separate simulated file sets on the local index.

From backend, with the normal local stores and embedding service running:
python tests/performance/check_project_materials.py --out ../var/qa/项目资料分析复测明细.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from uuid import UUID

from occupational_health.api.main import _default_retrieval
from occupational_health.api.schemas.evaluation import PrepareRequest, ReviewRequest
from occupational_health.core.config import get_settings
from occupational_health.services.documents.chunk_review import ChunkReviewService
from occupational_health.services.documents.service import DocumentService
from occupational_health.services.reporting.project_cli import collect_pages
from occupational_health.services.reporting.project_files import read_project_file
from occupational_health.services.reporting.review import review
from occupational_health.services.reporting.workflow import page_range, prepare

FIXTURES = Path(__file__).parents[1] / "fixtures/project_materials"
BASELINE = FIXTURES.parent / "project_baseline.json"


def original_review(old, payload, items, chunks):
    previous = old["previous"]
    assert previous.keys() == items.keys()
    omitted = review(
        ReviewRequest(
            **payload,
            findings=[
                dict(item_id=k, status="pending")
                for k, it in items.items()
                if not it.get("requirement")
            ],
        ),
        chunks,
    )
    assert {t["item_id"] for t in omitted["items"] if t["state"] == "missing"} == {
        k for k, it in items.items() if it.get("requirement")
    }
    trial = old["challenge"]
    key = trial["item_id"]
    item = items[key]
    src = item["evidence"]["sources"][0]
    loc = item["assessment"]["basis"]["locator"]
    quote = src["excerpt"]
    if key == "noise_limit":
        loc = "表9"
        quote = next(line for line in quote.splitlines() if "≠5d/w" in line)
    citation = dict(
        chunk_id=src["chunk_id"],
        standard_no=src["standard_no"],
        pages=src["pages"],
        locator=loc,
        quote=quote,
    )
    finding = dict(trial, citations=[citation])
    response = review(ReviewRequest(**payload, findings=[finding]), chunks)
    challenge = next(it for it in response["items"] if it["item_id"] == key)
    assert challenge["state"] == "review" and challenge["reasoning"]["issues"]
    return dict(
        previous_candidates=sum(s == "candidate" for s in previous.values()),
        changed=[k for k, it in items.items() if it["evidence"]["state"] != previous[k]],
        omitted_detected=omitted["counts"]["missing"],
        challenge=trial["conclusion"],
        issues=challenge["reasoning"]["issues"],
    )


def challenge_measurements(payload, items, graph, chunks):
    tests = []
    for key, it in items.items():
        for a in it["job_assessments"]:
            if "measurement" not in a:
                continue
            m = a["measurement"]
            src = a["basis"]
            rec = next(r for r in graph["records"] if r["id"] == a["measurement_id"])
            orig = chunks.get_chunk(UUID(src["chunk_id"]), payload["as_of"])
            quoted = next(
                line
                for line in orig["text"].splitlines()
                if line.strip("| ").replace(" ", "").replace("，", ",").startswith(m["row_key"])
            )
            ref = dict(
                chunk_id=src["chunk_id"],
                standard_no=src["standard_no"],
                pages=src["pages"],
                locator=m["locator"],
                quote=quoted,
            )
            good = "该指标超限" if m["result"] == "above" else "该指标未超过限值"
            bad = "该指标达标" if m["result"] == "above" else "该指标超标"
            submit = dict(
                item_id=key,
                job_id=a["job_id"],
                record_ids=[rec["id"]],
                fact=rec["quote"],
                fact_source=rec["source"],
                comparison=m["comparison"],
                conclusion=good,
                citations=[ref],
            )
            for name, edits in [
                ("正确对照", {}),
                ("判断反写", dict(conclusion=bad)),
                ("错引出处", dict(fact_source="错误出处")),
            ]:
                response = review(ReviewRequest(**payload, findings=[submit | edits]), chunks)
                match = next(
                    t
                    for t in response["items"]
                    if t["item_id"] == key and t["job_id"] == a["job_id"]
                )
                assert match["state"] == "review" and any("模拟" in e for e in match["issues"])
                if not edits:
                    assert (
                        match["reasoning"]["measurement"] == m and not match["reasoning"]["issues"]
                    ), match
                elif name == "判断反写":
                    assert any("矛盾" in s for s in match["issues"])
                else:
                    assert any("同一条原记录" in s for s in match["issues"])
                tests.append(dict(name=name, job=a["job"], issues=match["issues"]))
                assert all(
                    dict(item_id=key, job_id=other["job_id"]) in response["outstanding_jobs"]
                    for other in it["job_assessments"]
                    if other["job_id"] != a["job_id"]
                )
    return tests


def check(n, payload, post, chunks, old=None):
    plan = collect_pages(payload, post)
    graph = plan["project_analysis"]
    simulated = old is None
    assert simulated == graph["simulated"]
    items = {i["id"]: i for i in plan["items"]}
    assert len(items) == plan["total"] and plan["searched_ids"] == list(items)
    result = dict(
        case=n,
        report_type=plan["report_type"],
        as_of=plan["as_of"],
        graph=graph,
        missing_inputs=plan["missing_inputs"],
        standard_gaps=plan["standard_gaps"],
        items=[],
    )
    if old:
        result.update(original_review(old, payload, items, chunks))
    else:
        result["challenges"] = challenge_measurements(payload, items, graph, chunks)
    for k, it in items.items():
        ev = it["evidence"]
        sources = ev["sources"]
        if ev.get("verification") == "checked_row":
            assert ev["checked_limit"]["reopened"] and ev["state"] == "candidate"
            if k == "benzene_limit":
                assert sources[1]["locator"] == "4.1" and sources[1]["reopened"]
        if ev.get("verification") == "control_only":
            assert ev["numeric_match"] is False and ev["state"] == "review"
            assert it["assessment"]["state"] == "control_only" and sources[0]["locator"] == "6.3.4"
        if sources:
            first = sources[0]
            orig = chunks.get_chunk(UUID(first["chunk_id"]), payload["as_of"])
            assert (orig["standard_no"], page_range(orig)) == (first["standard_no"], first["pages"])
        assert ev["state"] != "unavailable" and "检索降级，需要重新查证" not in ev["issues"]
        for a in [it["assessment"], *it.get("job_assessments", [])]:
            if a["state"] in {
                "scope_required",
                "method_required",
                "control_gap",
                "single_indicator",
            }:
                assert a["basis"]["reopened"]
        result["items"].append(
            dict(
                id=k,
                topic=it["topic"],
                timing=it["timing"],
                state=ev["state"],
                verification=ev.get("verification"),
                numeric_match=ev.get("numeric_match"),
                issues=ev["issues"],
                sources=[
                    {
                        key: s[key]
                        for key in (
                            "standard_no",
                            "pages",
                            "chunk_id",
                            "document",
                            "locator",
                            "pdf_page",
                            "reopened",
                            "role",
                        )
                        if key in s
                    }
                    for s in sources
                ],
                assessment=it["assessment"],
                jobs=it.get("job_assessments", []),
            )
        )
    print(
        "模拟" if simulated else "原例",
        n,
        len(items),
        sum(i["state"] == "candidate" for i in result["items"]),
        "岗位",
        len(graph["jobs"]),
        "疑点",
        [p["code"] for p in graph["issues"]],
        flush=True,
    )
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("请选择新的输出文件")
    baseline = json.loads(BASELINE.read_text("utf8"))
    expected = json.loads((FIXTURES / "模拟预期.json").read_text("utf8"))
    settings = get_settings()
    service = _default_retrieval(settings, DocumentService(settings))
    service.audit = None  # Offline fixtures have no signed-in principal or production search event.
    chunks = ChunkReviewService()

    def post(payload):
        return prepare(PrepareRequest(**payload), service, None)

    actual = [check(n, old["project"], post, chunks, old) for n, old in enumerate(baseline, 1)]
    simulations = []
    for n, case in enumerate(expected, 1):
        files = sorted((FIXTURES / case["case"]).iterdir())
        materials = [read_project_file(f, simulated=True) for f in files if f.is_file()]
        payload = dict(materials=materials, report_type=case["report_type"], as_of=case["as_of"])
        trial = check(n, payload, post, chunks)
        assert len(trial["graph"]["jobs"]) == len(case["jobs"])
        simulations.append(trial)
    assert len(actual) == len(simulations) == 6
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x", encoding="utf8") as stream:
        json.dump(
            dict(original=actual, simulations=simulations), stream, ensure_ascii=False, indent=1
        )


if __name__ == "__main__":
    main()
