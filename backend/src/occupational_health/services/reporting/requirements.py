"""Industry checklist. Keep scope leads, published files and citations distinct."""

from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

from occupational_health.services.reporting.catalog import EXCEPTIONS, assess_version, load_catalog
from occupational_health.services.reporting.method_links import method_links
from occupational_health.services.reporting.succession import relations
from occupational_health.services.retrieval.terms import standard_parts

CATALOG = json.loads(Path(__file__).with_name("requirements.json").read_text(encoding="utf-8"))
ROWS = {r["row"]: r for r in CATALOG["rows"]}
PARTS = {r["number"]: r for r in CATALOG["parts"]}
STANDARDS = {r["number"]: r for r in ROWS.values() if r["count"] == 1} | PARTS
BY_BASE = {standard_parts(n)[0]: n for n in STANDARDS}
# 应急〔2020〕25号 lists WS, the supplied checklist uses WS/T. Never alias the two.
CONFLICTS = {12, 13, 35, 105, 106}


def edition(number: str) -> str:
    base, year = standard_parts(number)
    target = BY_BASE.get(base, "")
    return target if target and (not year or year == standard_parts(target)[1]) else ""


def _compact(s: str) -> str:
    text = unicodedata.normalize("NFKC", s)
    return re.sub(r"\s", "", re.sub("[—–‑−]", "-", text)).upper()


def library_status(numbers: list[str], as_of: str) -> dict:
    """Check the current published edition, file integrity and dates at request time."""
    from sqlalchemy import text

    from occupational_health.db.session import engine
    from occupational_health.services.reporting.catalog import _CHECKED, _identifier
    from occupational_health.services.reporting.verified import SOURCES

    if not numbers:
        return {}
    wanted = {standard_parts(n)[0] for n in numbers}
    found = defaultdict(list)
    with engine.connect() as conn:
        # Narrow before reading covers and hashing originals. Include unnumbered
        # legacy uploads so their checked cover can supply the identifier.
        docs = conn.execute(
            text("""
            SELECT d.id, d.standard_no, v.content_sha256
            FROM documents d JOIN document_versions v ON v.id = d.current_version_id
               AND v.document_id = d.id
            WHERE d.status='searchable' AND d.deleted_at IS NULL AND d.document_role='main'
        """)
        )
        ids = set()
        for doc in docs:
            digest = doc.content_sha256
            number = (
                SOURCES.get(digest, {}).get("no")
                or _CHECKED.get(digest, {}).get("standard_no")
                or doc.standard_no
            )
            if not number or _identifier(number)[0] in wanted:
                ids.add(doc.id)
        for row in load_catalog(conn, ids):
            if row["status"] != "searchable" or row["document_role"] != "main":
                continue
            status = assess_version(row, as_of)
            number = status.get("standard_no") or ""
            base, year = _identifier(number)
            if base in wanted:
                found[base].append((year, str(row["document_id"]), status))
    result = {}
    for n in numbers:
        base, year = standard_parts(n)
        matches = [r for r in found[base] if r[0] == year]
        context = {}
        held = EXCEPTIONS["held"].get(n)
        method = EXCEPTIONS["methods"].get(n)
        if STANDARDS[n]["row"] in CONFLICTS:
            state, note = "conflict", "需求表与转号公告的 WS/T、WS 有差异，须核实标准性质及编号"
            context["transfer_notice"] = (
                "https://www.mem.gov.cn/gk/tzgg/yjglbgg/202004/P020200701015152527256.pdf#page=21"
            )
        elif not matches and held:
            state, note = held["state"], held["note"]
        elif not matches:
            state = "edition_mismatch" if found[base] else "missing"
            note = (
                "未匹配目录版次，请补查适用版本" if found[base] else "未找到对应可检索原件，须补查"
            )
        else:
            best = min(
                matches, key=lambda m: {"eligible": 0, "review": 1, "excluded": 2}[m[2]["status"]]
            )
            state = best[2]["status"]
            note = "。".join(best[2]["reasons"])[:280]
            context = {
                key: best[2][key]
                for key in ("effective_date", "applicable_from", "scope", "scope_page")
                if best[2].get(key)
            }
        result[n] = {
            "state": state,
            "note": note,
            "succession": relations(n, as_of),
            **context,
            **({"reference": held["reference"]} if held and not matches else {}),
            **(
                {"check_against": method["check_against"], "policy": method["policy"]}
                if method
                else {}
            ),
            "document_ids": [
                i for _, i, s in matches if s["status"] == "eligible" and state == "eligible"
            ],
        }
    return result


def _lookup(service, numbers: list[str], as_of: str) -> dict:
    check = getattr(service, "requirement_status", None)
    if check:
        return check(numbers, as_of)
    return {
        n: {"state": "unchecked", "note": "目录状态未核实", "document_ids": []} for n in numbers
    }


def bind(plan: dict, service) -> None:
    """A checklist match doesn't establish applicability. Resolve again at review."""
    refs = defaultdict(list)
    # A list of coexisting methods is not permission to apply all of them.
    plan["method_links"] = {}
    for item in plan["items"]:
        analyte = item.get("analyte") or item.get("subject")
        if analyte and analyte not in plan["method_links"]:
            plan["method_links"][analyte] = method_links("", plan["as_of"], analyte)
        if item.get("analyte"):
            target = item["requirement"]
            links = plan["method_links"][analyte]
            item["method_checks"] = [i for i in links if target in (i["old"], i["new"])]
            for link in item["method_checks"]:
                if (link["old"] == target and link["status"] in {"replaced", "excluded"}) or (
                    link["new"] == target and link["status"] == "before_new"
                ):
                    item.setdefault("edition_conflicts", []).append(link["note"])
        for n in dict.fromkeys(item["standards"] + item.get("lookup_standards", [])):
            target = edition(n)
            if not target:
                base, _ = standard_parts(n)
                target = BY_BASE.get(base)
                links = relations(n, plan["as_of"])
                if links:
                    target = target or edition(links[0]["new"])
                    item.setdefault("requested_relations", []).extend(links)
                if not target and re.fullmatch("WS76[0-4]", base):
                    target = BY_BASE.get(base.replace("WS", "WS/T"))
                if target:
                    item.setdefault("edition_conflicts", []).append(
                        f"指定编号 {n} 与需求目录 {target} 有差异，须核实项目基准日和适用版本"
                    )
            if target:
                refs[target].append(item["id"])
    checks = _lookup(service, list(refs), plan["as_of"])
    plan["standard_checks"] = [
        {
            "number": n,
            "name": STANDARDS[n]["name"],
            "row": STANDARDS[n]["row"],
            "items": keys,
            **checks[n],
        }
        for n, keys in refs.items()
    ]
    plan["standard_gaps"] = [
        c["number"] for c in plan["standard_checks"] if c["state"] != "eligible"
    ]
    plan["conditional_standards"] = [
        {"number": i["requirement"], "item_id": i["id"], "confirm": i["missing_facts"]}
        for i in plan["items"]
        if i.get("requirement") and i["missing_facts"]
    ]
    for item in plan["items"]:
        item["edition_bindings"] = {
            n: checks[n]["document_ids"]
            for n, ids in refs.items()
            if item["id"] in ids and checks[n]["state"] != "unchecked"
        }
        if item.get("requirement"):
            item["availability"] = checks[item["requirement"]]
        elif not item.get("subject") and item["kind"] != "additional":
            # Don't let industry-specific documents displace the stage guide.
            # Keep the parent and amendments discoverable for numerical limits.
            selected = item.get("lookup_standards", item["standards"])
            matches = [checks.get(edition(n)) for n in selected]
            if matches and all(matches):
                ids = [key for m in matches for key in m["document_ids"]]
                if ids:
                    item["lookup_document_ids"] = ids


def browse(service, query: str, as_of: str, offset: int, limit: int) -> dict:
    terms = [_compact(t) for t in query.split()]
    crosswalk = relations(query.strip(), as_of)
    direct_methods = method_links(query.strip(), as_of)
    methods = direct_methods or method_links("", as_of, query.strip())
    linked = {link["new"] for link in crosswalk}
    if methods and not direct_methods:
        linked.update(n for m in methods for n in (m["old"], m["new"]) if n)
    linked.update(n.replace("WS ", "WS/T ") for n in list(linked) if n.startswith("WS 76"))
    hits = []
    for r in [*ROWS.values(), *PARTS.values()]:
        parent = ROWS[r["row"]]
        text = _compact(
            " ".join(
                [r["name"], r["number"], parent["section"], parent["group"], parent["subgroup"]]
            )
        )
        if r["number"] in linked or all(t in text for t in terms):
            hits.append(r)
    page = hits[offset : offset + limit]
    checks = _lookup(service, [r["number"] for r in page if r.get("count", 1) == 1], as_of)
    return {
        "source": CATALOG["source"],
        "succession": crosswalk,
        "method_links": methods,
        "series_source": CATALOG["series_source"],
        "notice": "保留跨类重复行、系列汇总和分册。制定中项目不得引用。目录只供定位。",
        "total": len(hits),
        "unique_numbered": len(STANDARDS),
        "next_offset": offset + limit if offset + limit < len(hits) else None,
        "items": [
            {
                **r,
                **(
                    checks[r["number"]]
                    if r.get("count", 1) == 1
                    else {"state": "series" if r["count"] else "draft"}
                ),
            }
            for r in page
        ],
    }
