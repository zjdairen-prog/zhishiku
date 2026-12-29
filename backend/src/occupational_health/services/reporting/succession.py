"""Dated notices, independent of the edition names supplied by the caller."""

from collections import defaultdict
from datetime import date

from occupational_health.services.reporting.verified import SOURCES
from occupational_health.services.retrieval.terms import standard_parts

NOTICES = {
    10: "https://wsbz.nhc.gov.cn/wsbzw/article/7/2025/9/40900281991864f40199187c91c80001.html",
    11: "https://wsbz.nhc.gov.cn/wsbzw/article/7/2025/9/40900281991864f4019960ce2149001c.html",
}
TRANSFER = "https://www.mem.gov.cn/gk/tzgg/yjglbgg/202004/P020200701015152527256.pdf#page=21"
CDC = "https://www.chinacdc.cn/jkyj/hjwsyzdkz/bzxg/202109/t20210915_295948.html"
DIRECTORY = "https://wsbz.nhc.gov.cn/wsbzw/upload/news/b7f7f6e1db314141a48a8209166574ee.xlsx"
REPLACEMENTS = (
    (10, "GBZ 188-2014", "GBZ 188-2025"),
    (10, "GBZ/T 196-2007", "GBZ/T 196-2025"),
    *((10, f"GBZ/T 229.{i}-2010", f"GBZ/T 229.{i}-2025") for i in (1, 2, 3)),
    (11, "GBZ 24-2017", "GBZ 24-2025"),
    (11, "GBZ 42-2002", "GBZ 42-2025"),
    (11, "GBZ 83-2013", "GBZ 83-2025"),
    *((11, f"GBZ/T {i}-2007", f"GBZ/T {i}-2025") for i in ("189.9", "192.1", "192.2")),
    (11, "GBZ/T 230-2010", "GBZ/T 230-2025"),
    (11, "WS/T 25-1996", "GBZ/T 338-2025"),
    (11, "WS/T 27-1996", "GBZ/T 338-2025"),
)
TRANSFERS = {
    r["printed"]: r["no"]
    for r in SOURCES.values()
    if r["printed"].startswith("AQ") and r["from"] == "2020-03-16"
}
TRANSFERS["AQ 4217-2012"] = "WS 764-2012"
AMBIGUOUS = {n.replace("WS ", "WS/T "): n for n in TRANSFERS.values() if n.startswith("WS 76")}
INDEX = defaultdict(list)


def _register(old, new, start, kind, urls):
    entry = dict(old=old, new=new, effective_date=start, kind=kind, references=urls)
    for n in {old, new}:
        INDEX[standard_parts(n)].append(entry)


for notice, old, new in REPLACEMENTS:
    _register(
        old,
        new,
        "2026-08-01" if new.startswith("GBZ ") else "2026-02-01",
        "replacement",
        [NOTICES[notice]],
    )
for old, new in TRANSFERS.items():
    _register(
        old,
        new,
        "2020-03-16",
        "renumbered",
        [TRANSFER, CDC] + ([DIRECTORY] if new in AMBIGUOUS.values() else []),
    )


def relations(number: str, as_of: str) -> list[dict]:
    """Before each transition, point to the previous text without declaring eligibility."""
    key = standard_parts(number)
    ambiguous = next((v for k, v in AMBIGUOUS.items() if standard_parts(k) == key), None)
    if ambiguous:
        key = standard_parts(ambiguous)
    try:
        day = date.fromisoformat(as_of).isoformat()
    except (ValueError, TypeError):
        day = ""
    links = []
    for link in INDEX.get(key, []):
        at_new = day >= link["effective_date"]
        number_at_date = link["new"] if at_new else link["old"]
        conflict = link["new"] in AMBIGUOUS.values()
        links.append(
            {
                **link,
                "lookup": number_at_date if day else "",
                "state": "number_conflict"
                if conflict
                else "unknown_date"
                if not day
                else "before"
                if not at_new
                else "effective",
                "note": "官方明细表为 WS/T，转号公告为 WS。核准前暂停引用。"
                if conflict
                else "仅调整归口和编号，不能推定技术内容修订。"
                if link["kind"] == "renumbered"
                else "自实施日起旧版同时废止。历史项目另查当时有效原件。",
            }
        )
    return links


def check_cutover(result: dict, as_of: str) -> None:
    number = result.get("standard_no") or ""
    links = relations(number, as_of)
    if not links:
        return
    result["succession"] = links
    for link in links:
        if link["state"] == "number_conflict":
            if result["status"] == "eligible":
                result["status"] = "review"
                result["reasons"].append(link["note"])
        elif link["lookup"] and standard_parts(link["lookup"]) != standard_parts(number):
            result["status"] = "excluded"
            result["reasons"].append(f"该版次或编号与基准日不符，按公告查证 {link['lookup']}。")
