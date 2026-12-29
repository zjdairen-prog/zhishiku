"""Edition and applicability findings for the exact original files reviewed in the library."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

SOURCES = json.loads(Path(__file__).with_name("verified_sources.json").read_text(encoding="utf-8"))
ADDED = json.loads(Path(__file__).with_name("added_sources.json").read_text(encoding="utf-8"))
SOURCES.update(ADDED)
OFFICIAL_FILES = json.loads(Path(__file__).with_name("official_variants.json").read_bytes())
SOURCES.update(OFFICIAL_FILES)
CHECKED_ON = "2026-12-25"
# Only the editions rechecked for the focused source review get the later date.
FOCUSED_ON = "2026-12-28"
CHEMICAL = "GBZ 2.1-2019"
AMENDMENTS = {digest: item for digest, item in SOURCES.items() if item.get("changes")}
MAIN = next(digest for digest, item in SOURCES.items() if item["no"] == CHEMICAL)
FOCUSED = {MAIN, *AMENDMENTS} | {
    key
    for key, entry in SOURCES.items()
    if entry["no"]
    in {
        "WS 704-2010",
        "WS/T 758-2016",
        "WS/T 747-2015",
        "WS/T 748-2015",
        "WS/T 749-2015",
        "WS 717-2015",
    }
}


def change_rows(basis: str, *, subject: str = "", digest: str = "") -> list[dict]:
    """Keep all in-force changes, including additions, without applying future changes."""
    return [
        {
            **change,
            "standard_no": row["no"],
            "effective_date": row["effective"],
            "active": bool(basis and row["effective"] <= basis),
        }
        for sha, row in sorted(AMENDMENTS.items(), key=lambda pair: pair[1]["effective"])
        if not digest or digest == sha
        for change in row["changes"]
        if not subject or subject == change["subject"]
    ]


def _chemical_links(record: dict, basis: str, reasons: list[str]) -> list[dict]:
    digest = record["file_sha256"]
    main = digest == MAIN
    needed = set(AMENDMENTS) if main else {MAIN}
    for link in record.get("related_documents") or []:
        sha = link.get("file_sha256")
        target = SOURCES.get(sha)
        if (
            sha not in needed
            or link.get("relation_type") != "amends"
            or link.get("direction") != ("incoming" if main else "outgoing")
            or link.get("lifecycle_status") != "current"
            or link.get("status") != "searchable"
            or link.get("original_issue")
            or link.get("role") != target["role"]
            or link.get("standard_no") != target["no"]
            or (
                link.get("effective_date")
                and str(link["effective_date"])[:10] != target["effective"]
            )
        ):
            reasons.append("主件与修改单的版本、文件或关联关系有变化，须重新核对")
            continue
        needed.remove(sha)
    if needed:
        reasons.append("缺少已核实的配套原件或关联关系，暂停引用")
    return change_rows(basis, digest="" if main else digest)


# The installer presents these exact, reviewed originals with readable titles.
# Never infer equivalence from an arbitrary filename, year or standard number.
_RELEASE_TITLES = {
    "1fda5167317a55be7db01f98645bb50ae9c514127fcc3d95dbf90010264a0d02": "GBZ 2.1-2019 工作场所有害因素职业接触限值 第1部分 化学有害因素",
    "3446e89ec49faa862fcfad0e27ebdd983a1b2e8fc43b7cad2ebbff152312076c": "GBZ 2.1-2019 第1号修改单",
    "f1f0151530922fe8e57d22a270a9fd41642d84cd40a83144f918f218540125c2": "煤矿安全规程（应急管理部令第17号）",
}


def reviewed_version(record: dict, basis: date | None, reasons: list[str], excluded: bool) -> dict:
    digest = record["file_sha256"]
    entry = SOURCES[digest]
    day = basis.isoformat() if basis else ""
    start, transfer, end = entry["effective"], entry["from"], entry["to"]
    if (
        record.get("title") not in (entry["title"], _RELEASE_TITLES.get(digest, entry["title"]))
        or (record.get("standard_no") or "") not in (entry["catalog_no"], entry["no"])
        or record.get("document_role", "main") != entry["role"]
        or (record.get("edition_year") and str(record["edition_year"]) not in entry["no"])
    ):
        reasons.append("目录标识或文件角色与已核原件不一致")
    for field, expected in (("issue_date", entry["issued"]), ("effective_date", start)):
        value = record.get(field)
        if value and str(value)[:10] != expected:
            reasons.append("目录日期与核实记录不一致，须复核")
    checked = (
        "2026-12-29"
        if digest in OFFICIAL_FILES
        else FOCUSED_ON
        if digest in FOCUSED
        else CHECKED_ON
    )
    if day > checked:
        reasons.append("评价基准日晚于版本核查日，请补查后续公告")
    if day and start and day < start:
        reasons.append("评价基准日尚未实施")
        excluded = True
    elif day and transfer and day < transfer:
        reasons.append("尚未到可核实的新编号或版本启用日，需另查当时适用文本")
        excluded = True
    if end and day >= end:
        reasons.append(f"自 {end} 起停止适用，须另查后续文本")
        excluded = True
    if entry["status"] == "incomplete" or (entry["status"] == "obsolete" and not end):
        excluded = True
        reasons.append(entry["note"])
    elif entry["status"] != "verified":
        reasons.append(entry["note"] or "效力或版本仍需复核")
    if not entry["urls"] or not start or not entry["scope"]:
        reasons.append("尚缺实施时间、适用范围或权威出处")
    changes = []
    if digest == MAIN or digest in AMENDMENTS:
        changes = _chemical_links(record, day, reasons)
    return {
        "status": "excluded" if excluded else "review" if reasons else "eligible",
        "reasons": list(dict.fromkeys(reasons)),
        "standard_no": entry["no"],
        "printed_no": entry["printed"],
        "date_source": "verified_source",
        "verified_on": checked,
        "effective_date": start,
        "applicable_from": transfer if entry["status"] == "verified" else "",
        "applicable_until_exclusive": end,
        "scope": entry["scope"],
        "scope_page": entry["page"],
        "verification_note": entry["note"],
        "sources": entry["urls"],
        **(
            {
                "restricted_pages": [4, 14],
                "restriction": "GBZ 331 所引通风与空调工程验收规范编号有差异，须核实原件和勘误",
            }
            if entry["no"] == "GBZ 331-2024"
            else {}
        ),
        **(
            {
                "requirement_row": entry["requirement_row"],
                "ocr_pages": entry["ocr_pages"],
                "check_original": True,
            }
            if digest in ADDED
            else {}
        ),
        "lifecycle_status": record.get("lifecycle_status"),
        **({"changes": changes, "combine_with": CHEMICAL} if changes else {}),
    }
