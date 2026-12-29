"""Run unchanged project checks on incomplete installations without dropping failing cases.

Place alongside check_project_materials.py in the isolated fixture tree. Use the JSON
diagnostics for comparison even if the process returns a nonzero strict-check result.
"""

from copy import deepcopy
import json
import sys
import traceback
from pathlib import Path
from uuid import UUID

if not (Path(__file__).parent / "check_project_materials.py").is_file():
    sys.path.insert(
        0, str(Path(__file__).resolve().parents[3] / "backend/tests/performance")
    )

import check_project_materials as trial  # noqa: E402


def capture(n, payload, post, chunks, old):
    history = {}

    def memoized(arg):
        key = json.dumps(arg, sort_keys=True, ensure_ascii=False, default=str)
        if key not in history:
            history[key] = post(arg)
        # collect_pages replaces the first page in place. Each pass needs a clean view.
        return deepcopy(history[key])

    failure = None
    try:
        record = trial.check(n, payload, memoized, chunks, old)
    except (
        AssertionError,
        KeyError,
        TypeError,
        IndexError,
        StopIteration,
        ValueError,
    ) as exc:
        trace = traceback.extract_tb(exc.__traceback__)[-1]
        failure = {
            "error": type(exc).__name__,
            "line": trace.lineno,
            "function": trace.name,
        }
        record = {}
    plan = trial.collect_pages(payload, memoized)
    if failure:
        record = dict(
            case=n,
            report_type=plan["report_type"],
            as_of=plan["as_of"],
            graph=plan["project_analysis"],
            missing_inputs=plan["missing_inputs"],
            standard_gaps=plan["standard_gaps"],
            items=[],
        )
        for item in plan["items"]:
            ev = item["evidence"]
            refs = [
                {
                    k: v
                    for k, v in source.items()
                    if k
                    in (
                        "standard_no",
                        "pages",
                        "chunk_id",
                        "document",
                        "locator",
                        "pdf_page",
                        "reopened",
                        "role",
                    )
                }
                for source in ev["sources"]
            ]
            record["items"].append(
                dict(
                    id=item["id"],
                    topic=item["topic"],
                    timing=item["timing"],
                    state=ev["state"],
                    verification=ev.get("verification"),
                    numeric_match=ev.get("numeric_match"),
                    issues=ev["issues"],
                    sources=refs,
                    assessment=item["assessment"],
                    jobs=item.get("job_assessments", []),
                )
            )
    failures = []
    checked = 0
    all_sources = 0
    holds = {}
    by_id = {item["id"]: item["evidence"] for item in plan["items"]}
    for row in record["items"]:
        evidence = by_id[row["id"]]
        if evidence.get("permission_required"):
            holds[row["id"]] = evidence.get("reference_only")
            if row["sources"] or row["state"] != "review" or not holds[row["id"]]:
                failures.append(row["id"] + ":permission")
        if not row["sources"]:
            continue
        for pos, ref in enumerate(row["sources"]):
            orig = chunks.get_chunk(UUID(ref["chunk_id"]), payload["as_of"])
            if (orig["standard_no"], trial.page_range(orig)) != (
                ref["standard_no"],
                ref["pages"],
            ):
                failures.append(f"{row['id']}[{pos}]")
            all_sources += 1
        checked += 1
    # Keep the original strict failure intact. Also verify the real product
    # refuses conclusions when a user has not provided a reviewed source.
    ungrounded = None
    if old:
        challenge = old["challenge"]
        decision = trial.review(
            trial.ReviewRequest(**payload, findings=[dict(challenge, citations=[])]),
            chunks,
        )
        judged = next(
            x for x in decision["items"] if x["item_id"] == challenge["item_id"]
        )
        ungrounded = (
            judged["state"] == "review" and "缺少具体条款依据" in judged["issues"]
        )
        if not ungrounded:
            failures.append(challenge["item_id"] + ":unsupported")
    for row in record["items"]:
        if not row["sources"] and row["state"] == "candidate":
            failures.append(row["id"] + ":no-source")
    record.update(
        unsupported_claim_rejected=ungrounded,
        strict_error=failure,
        checked_citations=checked,
        checked_all_sources=all_sources,
        permission_holds=holds,
        inconsistent=failures,
        planned=plan["total"],
        searched_ids=plan["searched_ids"],
    )
    print(
        "case",
        n,
        "checked",
        checked,
        "all sources",
        all_sources,
        "mismatched",
        len(failures),
        "strict",
        failure or "ok",
        flush=True,
    )
    return record


def main():
    baseline = json.loads(trial.BASELINE.read_text("utf8"))
    expected = json.loads((trial.FIXTURES / "模拟预期.json").read_text("utf8"))
    settings = trial.get_settings()
    service = trial._default_retrieval(settings, trial.DocumentService(settings))
    service.audit = None
    chunks = trial.ChunkReviewService()

    def post(payload):
        return trial.prepare(trial.PrepareRequest(**payload), service, None)

    result = {"original": [], "simulations": []}
    out = Path(sys.argv[1])
    out.parent.mkdir(exist_ok=True, parents=True)
    if out.exists():
        raise FileExistsError(out)
    cases = [("original", n, old["project"], old) for n, old in enumerate(baseline, 1)]
    for n, case in enumerate(expected, 1):
        files = sorted((trial.FIXTURES / case["case"]).iterdir())
        mats = [
            trial.read_project_file(f, simulated=True) for f in files if f.is_file()
        ]
        cases.append(
            (
                "simulations",
                n,
                dict(
                    materials=mats, report_type=case["report_type"], as_of=case["as_of"]
                ),
                None,
            )
        )
    for group, n, project, old in cases:
        record = capture(n, project, post, chunks, old)
        result[group].append(record)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=1), "utf8")
    if any(
        c["strict_error"] or c["inconsistent"]
        for group in result.values()
        for c in group
    ):
        sys.exit(2)


if __name__ == "__main__":
    main()
