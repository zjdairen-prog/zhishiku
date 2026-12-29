"""Trace GBZ/T 160 and 300 by analyte. No result grants permission to cite."""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date
from pathlib import Path

_DATA = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf8"))
_SOURCES = _DATA["sources"]
_ALIASES = {
    "氯": "氯气",
    "氨气": "氨",
    "醋酸乙酯": "乙酸乙酯",
    "氧化乐果": "氧乐果",
    "三氯硝基甲烷": "氯化苦",
    "2-氯乙醇": "氯乙醇",
    "甲基丙烯酸环氧丙酯": "甲基丙烯酸缩水甘油酯",
    "2-丁酮": "丁酮",
    "TDI": "甲苯二异氰酸酯",
    "MDI": "二苯基甲烷二异氰酸酯",
    "IPDI": "异佛尔酮二异氰酸酯",
    "PMPPI": "多次甲基多苯基二异氰酸酯",
}
_NOTICE = {
    "before_old": "基准日早于旧分册实施日，须查当时版本。",
    "before_new": "新分册在基准日尚未实施，须按当时有效的方法复核。",
    "unknown_date": "基准日缺失或格式错误，不能判断当时的方法。",
    "excluded": "不是该分册的测定对象。",
    "replaced": "新分册已实施，仅就所列目标物核实替代方法和适用条件。",
    "no_replacement": "本次核查未发现对应替代，仍须核验物质、原文方法和日期。",
    "overlap": "存在交叉，未确认代替该旧法，须核对物质形态、方法及实验室记录。",
}


def _normalized(text: str) -> str:
    text = unicodedata.normalize("NFKC", text.strip())
    return re.sub("[—–‑‐−]", "-", text)


def _number(text: str) -> str:
    return re.sub(r"\s+", "", _normalized(text).upper())


_EDITIONS = {_number(n): n for n in _SOURCES}
_BASES = {}
for _key, _edition in _EDITIONS.items():
    # Yearless input is safe only if the mapping contains a single edition.
    _base = _key.rsplit("-", 1)[0]
    _BASES[_base] = "" if _base in _BASES else _edition

# A separate, overlapping technique cannot revive a superseded method.
_TRANSITIONS = {
    (row["old"], row["analyte"]): row["new"]
    for row in _DATA["links"]
    if row["relation"] in {"partial", "replaced"}
}


def _status(relation: str, as_of: str, old_from: str, effective_date: str) -> str:
    if relation == "excluded":
        return "excluded"
    if not as_of:
        return "unknown_date"
    if as_of < old_from:
        return "before_old"
    if effective_date and as_of < effective_date:
        return "before_new"
    if relation in {"replaced", "partial"} and effective_date:
        return "replaced"
    return "review"


def method_links(number: str, as_of: str, analyte: str = "") -> list[dict]:
    """Return both directions of a reviewed relation, including future transitions.

    An empty number requires an exact analyte. An empty analyte lists the
    specified part's reviewed rows only. Unknown numbers, years or compounds
    return no leads. A replacement status applies to the old analyte alone.
    """
    if not isinstance(number, str) or not isinstance(analyte, str):
        return []
    key = _number(number)
    edition = _EDITIONS.get(key) or _BASES.get(key)
    name = _normalized(analyte)
    if (number and not edition) or (not key and not name) or (analyte and not name):
        return []
    name = _ALIASES.get(name, name)
    try:
        day = date.fromisoformat(as_of).isoformat()
        if day != as_of:
            day = ""
    except (ValueError, TypeError):
        day = ""

    results = []
    for row in _DATA["links"]:
        old, new = row["old"], row.get("new", "")
        if edition and edition not in (old, new):
            continue
        if name and name != _normalized(row["analyte"]):
            continue
        previous = _SOURCES[old]
        current = _SOURCES.get(new, {})
        start = current.get("from", "")
        relation = row["relation"]
        status = _status(relation, day, previous["from"], start)
        notice = _NOTICE[relation if status == "review" else status]
        references = [previous["url"], current["url"] if new else _DATA["directory"]]
        successor = _TRANSITIONS.get((old, row["analyte"]), "")
        until = _SOURCES.get(successor, {}).get("from", "")
        if successor and successor != new:
            references.append(_SOURCES[successor]["url"])
            notice += f"本目标物另有明确替代分册 {successor}，实施日为 {until}。"
        results.append(
            {
                **row,
                "new": new,
                "new_method": row.get("new_method", ""),
                "new_locator": row.get("new_locator", ""),
                "old_from": previous["from"],
                "old_until": until,
                "replaced_by": successor,
                "effective_date": start,
                "old_sha256": previous["sha256"],
                "new_sha256": current.get("sha256", ""),
                "status": status,
                "note": notice + row.get("note", ""),
                "references": [*references, _DATA["policy"]],
            }
        )
    return results
