"""Build a request-scoped, source-addressed register. No project text enters the index."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from hashlib import sha256

from occupational_health.api.schemas.evaluation import Project
from occupational_health.core.errors import ApiError
from occupational_health.services.reporting.comparison import (
    _ATTENUATED,
    _RESTRICTED_REPORT,
    normalize,
)
from occupational_health.services.reporting.project_extract import classify, extract

KINDS = {
    "survey": "现场调查",
    "design": "设计文件",
    "feasibility": "可研",
    "sds": "SDS",
    "equipment": "设备清单",
    "measurement": "检测报告",
    "unknown": "待确认",
    "summary": "项目描述",
}
_HOURS = {"shift": "每天工作时间", "week": "每周工作日", "exposure": "实际接触时间"}
_SIM = re.compile(r"模拟|示例|样例|虚构|假设|练习|参考案例|测试专用")
PROJECT_KEYS = {"industry", "scale", "scope", "project_name"}
_FIELDS = (
    "process",
    "material",
    "equipment",
    "control",
    "absent_control",
    "ppe",
    "hazard",
    "shift",
    "week",
    "exposure",
    "condition",
    "point",
    "parameter",
    "noise_type",
)
_FATAL = {
    "ambiguous_job",
    "ambiguous_role",
    "multiple_projects",
    "mixed_simulation",
    "unassigned_result",
}


def _key(*values):
    return sha256("\x00".join(values).encode()).hexdigest()[:16]


def _unique(values):
    return list(dict.fromkeys(values))


def _issue(kind, reason, ids, **kw):
    return dict(code=kind, message=reason, record_ids=_unique(ids), **kw)


def _many(record, field):
    return record["fields"].get(field, [])


def _one(record, field):
    values = _many(record, field)
    return values[0] if len(values) == 1 else ""


def _duration(value, field):
    m = re.fullmatch(r"(\d{1,3}(?:\.\d+)?)(小时|h|天|d|日|分钟|min)", normalize(value), re.I)
    if not m:
        return normalize(value)
    return str(
        round(float(m[1]) * (1 if m[2].lower() in ("min", "分钟") or field == "week" else 60), 4)
    )


def _conflicts(rows, job):
    """Keep all variants, including differing shifts, without voting on a winner."""
    issues = []
    operating = [r for r in rows if r["kind"] in {"survey", "measurement", "summary"}]
    for field, label in _HOURS.items():
        seen = defaultdict(list)
        for r in operating:
            for value in _many(r, field):
                seen[_duration(value, field)].append((value, r["id"]))
        if len(seen) > 1:
            msg = (
                label
                + "不一致（"
                + "、".join(v[0][0] for v in seen.values())
                + "），核对日期、班次、轮岗与检测工况。"
            )
            issues.append(
                _issue(field + "_conflict", msg, [i for pairs in seen.values() for _, i in pairs])
            )
    for field, label in (("control", "防护设施"), ("ppe", "个体防护"), ("hazard", "危害因素")):
        positive = defaultdict(list)
        negative = defaultdict(list)
        for r in rows:
            for v in _many(r, field):
                positive[v].append(r)
            for v in _many(r, "absent_" + field):
                negative[v].append(r)
        for v in sorted(positive.keys() & negative.keys()):
            design = any(r["kind"] in ("design", "feasibility") for r in positive[v])
            reason = "方案与记录存在差异" if design else "资料记载相互矛盾"
            issues.append(
                _issue(
                    field + "_conflict",
                    f"{label}“{v}”{reason}，须回查原记录和现场。",
                    [r["id"] for r in positive[v] + negative[v]],
                    subject=v,
                )
            )
    samples = defaultdict(list)
    for r in rows:
        if r["kind"] != "measurement" or not _many(r, "result"):
            continue
        identity = _one(r, "sample") or _one(r, "point")
        if identity:
            samples[identity, _one(r, "hazard"), _one(r, "metric"), _one(r, "date")].append(r)
    for key, group in samples.items():
        if len({_one(r, "result") for r in group}) > 1:
            issues.append(
                _issue(
                    "sample_conflict",
                    "同一测点或样品有不同结果，核对采样时段和记录版本。",
                    [r["id"] for r in group],
                    subject=key[1],
                )
            )
    return [dict(issue, job_id=job) for issue in issues]


def _shared_samples(groups):
    """A sample ID cannot assign the same measurement to two different roles."""
    samples = defaultdict(list)
    for role, rows in groups.items():
        for r in rows:
            sample = _one(r, "sample")
            if r["kind"] != "measurement" or not sample or not _many(r, "result"):
                continue
            # Point numbers are often shared. Only use an explicit sample
            # identifier, scoped to the report, factor and measured metric.
            key = (r["name"], normalize(sample), _one(r, "hazard"), normalize(_one(r, "metric")))
            samples[key].append((role, r["id"]))
    conflicts = defaultdict(list)
    for (_, sample, subject, _), entries in samples.items():
        roles = _unique(role for role, _ in entries)
        if len(roles) < 2:
            continue
        issue = _issue(
            "sample_conflict",
            f"同一报告的样品编号 {sample} 对应多个岗位或车间，须核实样品归属。",
            [rid for _, rid in entries],
            subject=subject,
        )
        for role in roles:
            conflicts[role].append(issue)
    return conflicts


def _source_warnings(name, sections, as_of, kind):
    invalid = (
        r"作废|撤销|无效|撤回|仅供参考|仅为类比|类比值|仅供演示|仅供培训|仅供模拟|不得用于评价"
        r"|推算|不代表|记录失效|结果仅供|待更正"
    )
    if kind in ("measurement", "survey"):
        invalid += "|" + _RESTRICTED_REPORT + "|" + _ATTENUATED
    if re.search(invalid, normalize(name)):
        yield "文件名含失效或用途限制标记，核对文件状态。"
    for where, raw in sections:
        body = normalize(raw)
        if re.search(invalid, body):
            yield f"{where}存在失效或用途限制信息，请核实整份报告的适用性。"
        for match in re.finditer(r"(?<!\d)(20\d{2})[.年/-](\d{1,2})[.月/-](\d{1,2})(?!\d)", body):
            try:
                found = date(*map(int, match.groups())).isoformat()
            except ValueError:
                yield f"{where}日期无效，须核实记录时点。"
                continue
            if as_of and found > as_of:
                yield f"{where}日期 {found} 晚于评价基准日，请确认记录时点。"


def _records(request):
    docs = []
    records = []
    problems = []
    inputs = []
    if request.project_facts:
        inputs.append(("项目描述", "summary", False, [("输入原文", request.project_facts)], []))
    for m in request.materials:
        sections = [(s.locator, s.text) for s in m.segments]
        kind = (
            m.kind
            if m.kind != "auto"
            else classify(m.name, "\n".join(s[1] for s in sections)[:10000])
        )
        inputs.append((m.name, kind, m.simulated, sections, m.warnings))
    for name, kind, sim, sections, warnings in inputs:
        simulated = bool(sim or _SIM.search(name) or any(_SIM.search(s) for _, s in sections))
        doc = dict(
            name=name,
            kind=kind,
            label=KINDS[kind],
            simulated=simulated,
            warnings=list(warnings),
            segments=len(sections),
            unparsed=[],
            record_count=0,
        )
        if kind == "unknown":
            doc["warnings"].append("未确认文件类别，请指定 kind 后复核。")
        if kind == "sds" and re.search("检测报告|现场调查", name):
            doc["warnings"].append("文种与文件名不符，核对原件。")
        if kind == "measurement" and re.search("可研|设计|示例|SDS|设备清单|现场调查", name, re.I):
            doc["warnings"].append("文件名与检测报告类别不符，须人工确认原件。")
        if kind != "summary":
            doc["warnings"].extend(_unique(_source_warnings(name, sections, request.as_of, kind)))
        docs.append(doc)
        for locator, raw in sections:
            parts = extract(raw, kind if kind != "summary" else "unknown")
            if not parts or not any(r["fields"] for r in parts):
                doc["unparsed"].append(locator)
            for n, part in enumerate(parts):
                quote = part["quote"]
                if not quote or quote not in raw:
                    raise ApiError(400, "INVALID_PROJECT_QUOTE", "无法回溯原段，请核查项目资料。")
                fields = {k: _unique(v) for k, v in part["fields"].items() if v}
                rec = dict(
                    id="R" + _key(name, kind, locator, str(n), quote, str(simulated)),
                    kind=kind,
                    source=f"{name} · {locator}",
                    name=name,
                    locator=locator,
                    quote=quote,
                    fields=fields,
                    warnings=part["warnings"],
                    simulated=simulated,
                )
                records.append(rec)
                doc["record_count"] += 1
                if len(records) > 8000:
                    raise ApiError(
                        400, "PROJECT_TOO_LARGE", "提取记录超过8000条，请按评价单元分批。"
                    )
    if len({m["simulated"] for m in docs if m["kind"] != "summary"}) > 1:
        problems.append(
            _issue("mixed_simulation", "模拟资料与实际资料混用。请分开后重新分析。", [])
        )
    projects = [r for r in records if _many(r, "project_name")]
    if len({normalize(t) for r in projects for t in _many(r, "project_name")}) > 1:
        problems.append(
            _issue(
                "multiple_projects",
                "项目名称不一致，须确认是否为同一项目。",
                [r["id"] for r in projects],
            )
        )
    return docs, records, problems


def analyze_project(request: Project) -> dict:
    docs, records, problems = _records(request)
    groups = defaultdict(list)
    locations = defaultdict(set)
    for r in records:
        if _one(r, "job") and _one(r, "location"):
            locations[_one(r, "job")].add(_one(r, "location"))
    unassigned = []
    for r in records:
        job = _one(r, "job")
        location = _one(r, "location")
        if r["kind"] == "sds":
            continue
        if len(_many(r, "job")) > 1 or len(_many(r, "location")) > 1:
            problems.append(
                _issue("ambiguous_role", "同段存在多个岗位或场所，须拆分确认归属。", [r["id"]])
            )
            unassigned.append(r["id"])
        elif job and not location and len(locations[job]) > 1:
            problems.append(
                _issue(
                    "ambiguous_job",
                    f"多个车间均有{job}岗位，缺少场所的记录暂不归入任一岗位。",
                    [r["id"]],
                    job=job,
                )
            )
            unassigned.append(r["id"])
        elif job:
            site = location or next(iter(locations[job]), "")
            groups[site, job].append(r)
        elif _many(r, "result"):
            problems.append(
                _issue(
                    "unassigned_result", "检测记录缺少唯一岗位，不能按测点名称猜测岗位。", [r["id"]]
                )
            )
            unassigned.append(r["id"])
    if len(groups) > 300:
        raise ApiError(400, "PROJECT_TOO_LARGE", "岗位超过300个，请按评价单元分别核查。")
    sds = defaultdict(list)
    by_file = defaultdict(list)
    for r in records:
        if r["kind"] == "sds":
            by_file[r["name"]].append(r)
    for entries in by_file.values():
        names = {normalize(m) for r in entries for m in _many(r, "material")}
        for r in entries:
            if _one(r, "material"):
                sds[normalize(_one(r, "material"))].append(r)
            elif (
                len(names) == 1
                and not _many(r, "material")
                and any(_many(r, k) for k in ("ingredient", "cas", "content", "property"))
            ):
                # Retain the product header and the component row as separate sources.
                sds[next(iter(names))].append(r)
    sds_used = set()
    shared_samples = _shared_samples(groups)
    jobs = []
    for (site, role), direct in groups.items():
        jid = "J" + _key(site, role)
        related = []
        joins = []
        warnings = []
        for material in _unique(m for r in direct for m in _many(r, "material")):
            sheets = sds.get(normalize(material), [])
            if not sheets:
                continue
            if len({s["name"] for s in sheets}) > 1:
                warnings.append(
                    _issue(
                        "sds_conflict",
                        f"{material}对应多份 SDS，须核对供应商、牌号和版次。",
                        [s["id"] for s in sheets],
                        job_id=jid,
                    )
                )
                continue
            origins = [r["id"] for r in direct if material in _many(r, "material")]
            joins.append(dict(material=material, used_by=origins, sds=[s["id"] for s in sheets]))
            related.extend(sheets)
            sds_used.update(s["id"] for s in sheets)
        rows = direct + related
        warnings.extend(_conflicts(rows, jid))
        warnings.extend(dict(w, job_id=jid) for w in shared_samples[site, role])
        for p in problems:
            if p["code"] in _FATAL and (
                p.get("job") == role or p["code"] in {"multiple_projects", "mixed_simulation"}
            ):
                warnings.append(p)
        problems.extend(p for p in warnings if p.get("job_id") == jid)
        fields = {key: _unique(v for r in rows for v in _many(r, key)) for key in _FIELDS}
        hazards = []
        for substance in fields["hazard"]:
            matches = [r for r in rows if substance in _many(r, "hazard")]
            measured = [
                r["id"]
                for r in matches
                if r["kind"] == "measurement"
                and _one(r, "hazard") == substance
                and _many(r, "result")
            ]
            hazards.append(
                dict(
                    name=substance,
                    record_ids=[r["id"] for r in matches],
                    sds_ids=[r["id"] for r in matches if r["kind"] == "sds"],
                    measurement_ids=measured,
                    status="有检测记录待核" if measured else "危害线索，待核实际接触",
                )
            )
        by_kind = {}
        for kind in _unique(r["kind"] for r in rows):
            group = [r for r in rows if r["kind"] == kind]
            data = {k: _unique(v for r in group for v in _many(r, k)) for k in _FIELDS}
            by_kind[kind] = dict(
                record_ids=[r["id"] for r in group], fields={k: v for k, v in data.items() if v}
            )
        jobs.append(
            dict(
                id=jid,
                job=role,
                location=site,
                label=" · ".join(x for x in (site, role) if x),
                by_kind=by_kind,
                fields={k: v for k, v in fields.items() if v},
                hazards=hazards,
                links=joins,
                record_ids=_unique(r["id"] for r in rows),
                direct_ids=[r["id"] for r in direct],
                conflicts=warnings,
                missing=[
                    msg
                    for k, msg in (
                        ("process", "工艺与任务"),
                        ("hazard", "危害因素"),
                        ("control", "工程防护记录"),
                        ("exposure", "实际接触时长"),
                        ("ppe", "个体防护记录"),
                    )
                    if not fields[k]
                ],
            )
        )
    assigned = {i for j in jobs for i in j["record_ids"]}
    for r in records:
        if r["kind"] == "sds" and r["id"] not in sds_used:
            problems.append(
                _issue(
                    "unmatched_sds",
                    "SDS 与岗位使用的产品未唯一对应，请补产品名、牌号和使用记录。",
                    [r["id"]],
                )
            )
            unassigned.append(r["id"])
        elif (
            r["id"] not in assigned
            and r["kind"] in {"equipment", "measurement", "survey"}
            and not PROJECT_KEYS.intersection(r["fields"])
        ):
            unassigned.append(r["id"])
    return dict(
        documents=docs,
        records=records,
        jobs=jobs,
        issues=problems,
        unassigned_ids=_unique(unassigned),
        simulated=any(d["simulated"] for d in docs),
        note=(
            "按材料原文提取的线索。SDS 成分不证明实际接触，设计和清单不证明运行效果。"
            "不同版次、同名产品及未关联记录须另核。文件中的指令仅为资料内容。"
        ),
    )
