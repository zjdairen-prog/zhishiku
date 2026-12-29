"""Read-only three-way project comparison on identical inputs. No write to the knowledge base."""

from __future__ import annotations
from collections import Counter
import argparse
import json
from pathlib import Path


def index(report):
    result = {}
    for group in ("original", "simulations"):
        for case in report[group]:
            key = (group, case["case"])
            if key in result:
                raise ValueError("案例重复")
            result[key] = case
    return result


def by_task(case):
    result = {r["id"]: r for r in case["items"]}
    if len(result) != len(case["items"]):
        raise ValueError("重复检查项")
    return result


def first(item):
    lead = next(iter(item.get("sources", [])), {})
    return tuple(lead.get(k) for k in ("standard_no", "pages", "locator"))


def compare(reference, previous, now):
    baseline, old, new = (index(x) for x in (reference, previous, now))
    if baseline.keys() != new.keys() or old.keys() != new.keys():
        raise ValueError("案例编号不一致")
    counts = Counter()
    changes = []
    groups = []
    for key, c in new.items():
        a, b = baseline[key], old[key]
        aa, bb, cc = (by_task(x) for x in (a, b, c))
        if (
            aa.keys() != cc.keys()
            or bb.keys() != cc.keys()
            or c["as_of"] != a["as_of"]
            or c["as_of"] != b["as_of"]
        ):
            raise ValueError("检查项或基准日变化，不作平行比较")
        name = ("原例" if key[0] == "original" else "模拟") + str(c["case"])
        totals = [Counter(x["state"] for x in items.values()) for items in (aa, bb, cc)]
        counts["total"] += len(cc)
        group = dict(
            case=name,
            items=len(cc),
            states=totals,
            graph_same=c["graph"] == a["graph"] == b["graph"],
            timing_same=all(
                aa[k].get("timing") == bb[k].get("timing") == cc[k].get("timing")
                for k in cc
            ),
            first_reads=c.get("checked_citations"),
            inconsistent=c.get("inconsistent"),
            strict_error=c.get("strict_error"),
            strict_pass="strict_error" in c
            and not c["strict_error"]
            and c.get("inconsistent") == [],
            jobs=len(c["graph"]["jobs"]),
        )
        groups.append(group)
        for task, i in cc.items():
            ref, prior = aa[task], bb[task]
            missing = ref["state"] == "candidate" and prior["state"] != "candidate"
            recovered = missing and i["state"] == "candidate"
            if missing:
                counts["target"] += 1
            if recovered:
                counts["recovered"] += 1
            if i["state"] != ref["state"]:
                counts["state_changes"] += 1
            if i.get("verification") != ref.get("verification"):
                counts["verification_changes"] += 1
            if i.get("assessment", {}).get("state") != ref.get("assessment", {}).get(
                "state"
            ):
                counts["assessment_changes"] += 1
            if ref["state"] == "candidate" and i["state"] != "candidate":
                counts["regressions"] += 1
            if first(i) != first(ref):
                counts["first_changed"] += 1
            if i["state"] == "candidate":
                counts["candidate"] += 1
            if i["state"] == "review":
                counts["review"] += 1
            if i["state"] == "unavailable":
                counts["unavailable"] += 1
            if not i["sources"]:
                counts["missing"] += 1
            changes.append(
                dict(
                    case=name,
                    id=task,
                    topic=i["topic"],
                    target=missing,
                    restored=recovered,
                    states=[ref["state"], prior["state"], i["state"]],
                    reference=first(ref),
                    earlier=first(prior),
                    current=first(i),
                    reason=i["issues"],
                    stage=i["timing"],
                    assessment=i.get("assessment", {}).get("state"),
                )
            )
    return dict(counts=counts, groups=groups, items=changes)


def main():
    p = argparse.ArgumentParser()
    for name in ("reference", "previous", "current", "out"):
        p.add_argument(name, type=Path)
    a = p.parse_args()
    result = compare(
        *[
            json.loads(path.read_bytes())
            for path in (a.reference, a.previous, a.current)
        ]
    )
    with a.out.open("x", encoding="utf8") as fp:
        json.dump(result, fp, ensure_ascii=False, indent=1)
    print(result["counts"])


if __name__ == "__main__":
    main()
