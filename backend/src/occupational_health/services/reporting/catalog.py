"""Read-only bibliographic checks for reports. Never infer legal currency from a year.

Run from backend with a JSONL export or the configured database, for example
python -m occupational_health.services.reporting.catalog --database --as-of 2026-12-25
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

from occupational_health.services.reporting.succession import check_cutover
from occupational_health.services.reporting.verified import (
    AMENDMENTS,
    MAIN,
    SOURCES,
    reviewed_version,
)
from occupational_health.services.retrieval.terms import STANDARD, standard_parts

_DASH = str.maketrans("‐‑‒–—−－", "-------")
_DATE = r"(?<!\d)(\d{4}(?:[-./]\d{1,2}[-./]\d{1,2}|年\d{1,2}月\d{1,2}日))(?!\d)"
_RETIRED = {"replaced", "abolished", "superseded"}
_CHANGE = {"amends": "修改单", "corrects": "勘误", "supplements": "补充文件"}
_CHECKED = json.loads(Path(__file__).with_name("checked_covers.json").read_text(encoding="utf-8"))
EXCEPTIONS = json.loads(
    Path(__file__).with_name("requirement_exceptions.json").read_text(encoding="utf-8")
)
_METHODS = {standard_parts(n): v for n, v in EXCEPTIONS["methods"].items()}
_HELD_FILES = {
    v["original_sha256"]: v for v in EXCEPTIONS["held"].values() if v.get("original_sha256")
}
# Notice 应急〔2020〕25号, appendix entries 51, 54 and 58. This mapping
# identifies a transfer only. It cannot establish the effective date of the new number.
_TRANSFERS = {
    ("AQ/T4270", "2015"): ("WS/T751", "用人单位职业病危害现状评价技术导则"),
    ("AQ/T4276", "2016"): ("WS/T754", "噪声职业病危害风险管理指南"),
    ("AQ/T4275", "2016"): ("WS/T758", "家具制造业手动喷漆房通风设施技术规程"),
}


def _date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.fromisoformat(str(value).strip()).date()
    except ValueError:
        return None


def _original_issue(root: Path, key: str, size: int, digest: str, verify: bool) -> str:
    """No database paths in diagnostics. Audit every file, rehash checked covers at use."""
    if not key or not digest:
        return "原件与当前版本的存储记录缺失或不一致"
    try:
        path = (root / key).resolve()
        if root not in path.parents or not path.is_file():
            return "当前存储位置未找到原件，须恢复或核实挂载位置"
        if path.stat().st_size != size:
            return "原件大小与入库记录不一致"
        if verify or digest in _CHECKED or digest in SOURCES:
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    return "原件内容与入库记录不一致"
    except (OSError, ValueError, RuntimeError):
        return "原件无法读取，须核对存储位置与权限"
    return ""


def _normalize(value: str) -> str:
    return unicodedata.normalize("NFKC", value or "").translate(_DASH)


def _identifier(value: str) -> tuple[str, str]:
    # Exclude the superseded standard and old edition printed under the heading.
    heading = re.split(
        r"代\s*替|替\s*代|取\s*代|前\s*言|本文件由|根据|标准号变更为|引用|参见|依据",
        _normalize(value),
        maxsplit=1,
    )[0]
    heading = " ".join(heading.split())
    # OCR can render one edition separator as multiple dashes. Do not
    # correct digits, resolve ambiguous editions, or infer missing dates.
    heading = re.sub(r"(?<=\d)(?:-{2,3}|一)(?=(?:19|20)\d{2}(?!\d))", "-", heading)
    heading = re.sub(r"(?<=[a-zA-Z])[-+_](?=\d)", " ", heading)
    ids = {standard_parts(match[0]) for match in STANDARD.finditer(heading)}
    return next(iter(ids)) if len(ids) == 1 else ("", "")


_REVIEWED_TITLES = {entry["title"] for entry in SOURCES.values()}
_REVIEWED_VERSIONS = {(*_identifier(entry["no"]), entry["role"]) for entry in SOURCES.values()}


def _cover_dates(cover: str, label: str) -> set[date | None]:
    # Keep the boundary between an edition year and a following calendar date.
    spaced = " ".join(_normalize(cover).split())
    compact = re.sub(r"(?<!\d) | (?!\d)", "", spaced)
    # 2018-01-01 发布 2019-01-01 实施. A bare 发布 is never a prefix.
    values = re.findall(_DATE + rf"起?(?:{label})", compact)
    values += re.findall(rf"(?:{label})(?:日期|时间):?" + _DATE, compact)
    dates = set()
    for value in values:
        try:
            dates.add(date(*map(int, re.findall(r"\d+", value))))
        except ValueError:
            dates.add(None)
    return dates


def _relations(metadata: dict, basis: date | None) -> list[str]:
    """The parent and its amendments may have different dates and affected clauses."""
    reasons = []
    role = metadata.get("document_role") or "main"
    if role in {"amendment", "corrigendum", "supplement"}:
        reasons.append("修改单、勘误或补充文件须与对应主件及具体条款合并核对")
    elif role != "main":
        reasons.append("文件角色待核实")
    for link in metadata.get("related_documents") or []:
        kind = link.get("relation_type")
        if kind == "replaces":
            if link.get("direction") != "outgoing":
                reasons.append("存在替代关系，须核对替代方向和实施日期")
            continue
        if kind not in _CHANGE or role != "main":
            continue
        name = link.get("title") or link.get("standard_no") or "未命名文件"
        start = _date(link.get("effective_date"))
        if link.get("lifecycle_status") != "current":
            note = "状态待核实"
        elif not start:
            note = "实施日期待核实"
        elif basis and start > basis:
            note = f"{start} 实施，基准日尚未实施"
        else:
            note = f"{start} 实施，须核对修改范围及原条文"
        reasons.append(f"关联{_CHANGE[kind]}《{name}》{note}")
    return reasons


def assess_version(metadata: dict, as_of: str = "") -> dict:
    """Evaluate one candidate against an explicit date. Apply current access rights independently of the project date."""
    from occupational_health.services.standard_access import UNKNOWN, allowed

    result = _check_file(metadata, as_of)
    if not allowed(metadata.get("file_sha256"), result.get("standard_no"), metadata.get("title")):
        result["status"] = "excluded"
        result["reasons"].append(UNKNOWN)
        result["permission_required"] = True
    check_cutover(result, as_of)
    held = _HELD_FILES.get(metadata.get("file_sha256"))
    if held:
        result["reasons"].append(held["note"])
        if result["status"] == "eligible":
            result["status"] = "review"
    method = _METHODS.get(_identifier(result.get("standard_no") or ""))
    if not method:
        return result
    result["method_check"] = {
        k: method[k] for k in ("status", "check_against", "policy", "links", "replaced_by", "note")
    }
    # GBZ/T 160 -> 300 is substance- and method-specific, even when the
    # earlier volume still appears in the sector list.
    issues = result["reasons"]
    if method["until"] and as_of and as_of >= method["until"]:
        issues.append(f"该方法分册已由 {method['replaced_by']} 代替")
        result["status"] = "excluded"
    elif method["status"] != "candidate":
        issues.append(method["note"])
    if metadata.get("file_sha256") != method["from_file"]:
        issues.append("方法分册原件与核查记录不一致")
    if issues and result["status"] == "eligible":
        result["status"] = "review"
    return result


def _check_file(metadata: dict, as_of: str) -> dict:
    basis = _date(as_of)
    state = str(metadata.get("lifecycle_status") or "")
    reasons: list[str] = []
    excluded = state in _RETIRED
    if not basis:
        reasons.append("评价基准日缺失或无效")
    if excluded:
        reasons.append("目录标注为已替代或废止，历史适用性须另行查证")
    elif state != "current":
        reasons.append("文件有效状态缺失或待确认")
    if metadata.get("status", "searchable") != "searchable":
        reasons.append("文件未完成入库或需复核")
    if metadata.get("original_issue"):
        reasons.append(metadata["original_issue"])
    digest = metadata.get("file_sha256")
    if digest in SOURCES:
        if digest != MAIN and digest not in AMENDMENTS:
            reasons.extend(_relations(metadata, basis))
        return reviewed_version(metadata, basis, reasons, excluded)

    title = metadata.get("title") or ""
    number = (metadata.get("standard_no") or "").strip()
    cover = metadata.get("cover") or ""
    code, recorded_year = _identifier(number)
    year = recorded_year
    named, named_year = _identifier(title)
    if (
        digest
        and digest not in _CHECKED
        and (
            title in _REVIEWED_TITLES
            or (
                code
                and year
                and (code, year, metadata.get("document_role", "main")) in _REVIEWED_VERSIONS
            )
        )
    ):
        reasons.append("同题名或版次的原件摘要与核实记录不同，请重新核对原件")
    # A recognizer can join 2.2 and the year on this scanned cover. Preserve
    # the stored OCR. Apply the inspected separator only on this exact PDF,
    # with both independently checked dates and the printed replacement line.
    if (
        digest == "83d7899361586aeb1c7a0af1c9b3ad4da690caaca8178534eb5603d128701da9"
        and not metadata.get("original_issue")
        and re.search(r"(?m)^GBZ[ ]*2\.22007[ ]*\n代替[ ]*GBZ[ ]*2[-—]2002", cover)
        and _cover_dates(cover, "发布") == {date(2007, 4, 12)}
        and _cover_dates(cover, "实施|施行|生效") == {date(2007, 11, 1)}
    ):
        cover = re.sub(r"(?m)^GBZ[ ]*2\.22007(?=[ ]*\n代替)", "GBZ 2.2-2007", cover, count=1)
    printed, printed_year = _identifier(cover[:600])
    # A manually read PDF cover is bound to a single byte-identical version.
    # A renamed, replaced or reprocessed file with conflicting data must not inherit it.
    verified = None if metadata.get("original_issue") else _CHECKED.get(metadata.get("file_sha256"))
    if verified and (
        metadata.get("document_role", "main") != "main"
        or (printed, printed_year) != _identifier(verified["standard_no"])
        or named != printed
        or (named_year and named_year != printed_year)
    ):
        verified = None
    if verified and not number:
        number = verified["standard_no"]
        code, year = _identifier(number)
    identity_issues = []
    if number and not code:
        identity_issues.append("目录标准号无法唯一识别")
    if code and named and (code != named or (year and named_year and year != named_year)):
        identity_issues.append("目录标准号或年代号与标题冲突")
    if not code:
        code, year = named, named_year
    elif not year and code == named:
        year = named_year
    if not code or not year:
        identity_issues.append("缺少可核实的标准号或年代号")
    if metadata.get("edition_year") and str(metadata["edition_year"]) != year:
        identity_issues.append("版本年份与标准号冲突")
    same_edition = bool(code and year and (code, year) == (printed, printed_year))
    if printed and code and (code != printed or (year and year != printed_year)):
        transfer = _TRANSFERS.get((printed, printed_year))
        if (
            transfer
            and transfer[0] == code
            and year == printed_year
            and all(transfer[1] in "".join(s.split()) for s in (title, cover))
        ):
            identity_issues.append(
                f"应急〔2020〕25号列明转号 {printed}-{printed_year} → {code}-{year}，"
                "须核实基准日适用性，不能沿用旧号实施日期作判断"
            )
        elif code.startswith(("WS", "KA")) and printed.startswith(("AQ", "MT")):
            identity_issues.append("目录与封面编号不同，须核对转号公告及适用日期")
        else:
            identity_issues.append("封面标准号或年代号与目录不一致")
    if not recorded_year and not same_edition:
        identity_issues.append("目录标准号不完整，标题与封面无法交叉核实")
    if not number or (not recorded_year and same_edition):
        number = re.sub(r"(?<=[A-Z])(?=\d)", " ", code, count=1)
        if year:
            number = f"{number}-{year}"
    heading = re.sub(r"\s+", "", title + cover[:250])
    if (
        re.search("修改单|勘误", number + heading)
        and metadata.get("document_role", "main") == "main"
    ):
        identity_issues.append("文件标题或封面含修改单或勘误，须核对文件角色")
    if re.search("征求意见稿|送审稿|报批稿|草案", heading):
        identity_issues.append("文件疑似草案，须核对正式原件")
    reasons.extend(identity_issues)

    start = _date(metadata.get("effective_date"))
    issue = _date(metadata.get("issue_date"))
    source = "metadata" if start else ""
    if metadata.get("effective_date") and not start:
        reasons.append("目录实施日期无效")
    if metadata.get("issue_date") and not issue:
        reasons.append("目录发布日期无效")
    if same_edition:
        starts = _cover_dates(cover, "实施|施行|生效")
        issues = _cover_dates(cover, "发布")
        if verified and not identity_issues:
            checked_start = date.fromisoformat(verified["effective_date"])
            checked_issue = date.fromisoformat(verified["issue_date"])
            starts.add(checked_start)
            issues.add(checked_issue)
            if not metadata.get("effective_date") and starts == {checked_start}:
                start, source = checked_start, "checked_cover"
        if None in starts or len(starts) > 1 or (start and starts and start not in starts):
            reasons.append("封面实施日期无效或冲突")
        elif starts and not metadata.get("effective_date") and not start:
            if metadata.get("cover_status", "completed") != "completed":
                reasons.append("封面解析质量待复核，未采用识别日期")
            elif not identity_issues and metadata.get("document_role", "main") == "main":
                start, source = next(iter(starts)), "cover"
        if None in issues or len(issues) > 1 or (issue and issues and issue not in issues):
            reasons.append("封面发布日期无效或冲突")
        elif issues and not issue:
            issue = next(iter(issues))
    if not start:
        reasons.append("实施日期缺失，不能以发布日期或年代号代替")
    elif issue and start < issue:
        reasons.append("实施日期早于发布日期")
    elif basis and start > basis:
        excluded = True
        reasons.append("评价基准日尚未实施")
    reasons.extend(_relations(metadata, basis))
    return {
        "status": "excluded" if excluded else "review" if reasons else "eligible",
        "reasons": reasons,
        "standard_no": number,
        "effective_date": start.isoformat() if start else "",
        "date_source": source,
        **({"cover_checked_on": verified["checked_on"]} if source == "checked_cover" else {}),
        "lifecycle_status": state,
    }


def load_catalog(conn, document_ids: set | None = None) -> list[dict]:
    """Read the current masked first page and direct relations in one bounded query."""
    from sqlalchemy import text

    from occupational_health.core.config import get_settings

    if document_ids is not None and not document_ids:
        return []
    ids = [uuid.UUID(str(value)) for value in document_ids or ()]
    root = get_settings().storage_root.resolve()
    query = text("""
        SELECT d.id AS document_id, d.title, d.status, d.standard_no, d.edition_year,
               d.document_role, d.lifecycle_status, d.issue_date, d.effective_date,
               left(p.masked_text, 1500) AS cover, p.status AS cover_status,
               f.sha256 AS file_sha256, f.storage_key, f.size_bytes,
               r.relation_type, r.source_document_id, other.id AS related_id,
               other.title AS related_title, other.lifecycle_status AS related_state,
               other.effective_date AS related_date, other.standard_no AS related_no,
               other.status AS related_status, other.document_role AS related_role,
               rf.sha256 AS related_sha256, rf.storage_key AS related_key,
               rf.size_bytes AS related_size
        FROM documents d
        LEFT JOIN document_versions v ON v.id = d.current_version_id AND v.document_id = d.id
        LEFT JOIN stored_files f ON f.id = v.file_id AND f.sha256 = v.content_sha256
        LEFT JOIN pages p ON p.version_id = d.current_version_id AND p.page_number = 1
            AND p.pipeline_revision = d.active_pipeline_revision
        LEFT JOIN document_relations r ON d.id IN (r.source_document_id, r.target_document_id)
        LEFT JOIN documents other ON other.id = CASE WHEN r.source_document_id = d.id
            THEN r.target_document_id ELSE r.source_document_id END
            AND other.deleted_at IS NULL AND other.status <> 'deleted'
        LEFT JOIN document_versions rv ON rv.id=other.current_version_id AND rv.document_id=other.id
        LEFT JOIN stored_files rf ON rf.id=rv.file_id AND rf.sha256=rv.content_sha256
        WHERE d.deleted_at IS NULL AND d.status <> 'deleted'
              AND (:all_ids OR d.id = ANY(CAST(:ids AS uuid[])))
        ORDER BY d.title, d.id, related_title
    """)
    catalog = {}
    for row in conn.execute(query, {"all_ids": document_ids is None, "ids": ids}).mappings():
        key = row["document_id"]
        if key not in catalog:
            catalog[key] = {
                name: value
                for name, value in row.items()
                if not name.startswith("related_")
                and name not in ("relation_type", "source_document_id")
            }
            catalog[key]["related_documents"] = []
            entry = catalog[key]
            entry["original_issue"] = _original_issue(
                root,
                entry.pop("storage_key", None),
                entry.pop("size_bytes", None),
                entry.get("file_sha256"),
                verify=document_ids is None,
            )
        if row["related_id"]:
            catalog[key]["related_documents"].append(
                {
                    "document_id": row["related_id"],
                    "title": row["related_title"],
                    "relation_type": row["relation_type"],
                    "direction": "outgoing" if key == row["source_document_id"] else "incoming",
                    "standard_no": row["related_no"],
                    "lifecycle_status": row["related_state"],
                    "effective_date": row["related_date"],
                    "status": row.get("related_status"),
                    "role": row.get("related_role"),
                    "file_sha256": row.get("related_sha256"),
                    "original_issue": _original_issue(
                        root,
                        row.get("related_key"),
                        row.get("related_size"),
                        row.get("related_sha256"),
                        verify=False,
                    )
                    if row.get("related_sha256") in SOURCES
                    else "",
                }
            )
    return list(catalog.values())


def audit_catalog(records: Iterable[dict], as_of: str = "") -> dict:
    """Report gaps and duplicate editions without disclosing cover text or changing metadata."""
    items = []
    missing = Counter()
    editions: dict[str, list[str]] = defaultdict(list)
    for record in records:
        result = assess_version(record, as_of)
        gaps = [
            k for k in ("standard_no", "issue_date", "effective_date", "cover") if not record.get(k)
        ]
        if record.get("cover_status") == "low_quality":
            gaps.append("low_quality_cover")
        missing.update(gaps)
        title = record.get("title", "")
        key = str(record.get("document_id") or title)
        code, year = _identifier(result["standard_no"])
        if code and year and record.get("document_role", "main") == "main":
            editions[f"{code}-{year}"].append(key)
        items.append({"document_id": key, "title": title, "catalog_gaps": gaps, **result})
    statuses = Counter(i["status"] for i in items)
    return {
        "as_of": as_of,
        "total": len(items),
        "counts": {s: statuses[s] for s in ("eligible", "review", "excluded")},
        "catalog_gaps": dict(missing),
        "inferred_from_cover": sum(i["date_source"] == "cover" for i in items),
        "checked_covers": sum(i["date_source"] == "checked_cover" for i in items),
        "verified_sources": sum(i["date_source"] == "verified_source" for i in items),
        "duplicate_editions": {k: v for k, v in editions.items() if len(v) > 1},
        "items": items,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="只读核对目录版本与实施日期，输出 JSON")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("jsonl", type=Path, nargs="?")
    source.add_argument("--database", action="store_true")
    parser.add_argument("--as-of", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    if args.database:
        from occupational_health.db.session import engine

        with engine.connect() as conn:
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            records = load_catalog(conn)
    else:
        with args.jsonl.open(encoding="utf-8-sig") as rows:
            records = [json.loads(line) for line in rows if line.strip()]
    report = audit_catalog(records, args.as_of.isoformat())
    sys.stdout.buffer.write(json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8"))


if __name__ == "__main__":
    main()
