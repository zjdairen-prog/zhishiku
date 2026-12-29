"""Re-open the published evidence. Never trust caller-supplied check results."""

from __future__ import annotations

import re
from functools import lru_cache

from occupational_health.api.schemas.evaluation import Citation, Finding, ReviewRequest
from occupational_health.core.errors import ApiError
from occupational_health.services.reporting.locators import HEADING
from occupational_health.services.reporting.project_analysis import scoped_item
from occupational_health.services.reporting.reasoning import reasoning_checks
from occupational_health.services.reporting.review_batches import summarize
from occupational_health.services.reporting.workflow import (
    page_range,
    project_plan,
    source_issues,
    topic_issues,
)
from occupational_health.services.retrieval.terms import STANDARD, standard_matches, standard_parts


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value)


def _same_standard(requested: str, actual: str) -> bool:
    # Compare the entire identifier, including edition, part and any amendment suffix.
    a, b = STANDARD.match(requested), STANDARD.match(actual)
    return bool(
        a
        and b
        and standard_parts(a[0]) == standard_parts(b[0])
        and _compact(requested[a.end() :]) == _compact(actual[b.end() :])
    )


def _verbatim(fragment: str, text: str) -> bool:
    """Do not accept an excerpt cut immediately after a negation, sign or partial number."""
    if not fragment:
        return False
    for match in re.finditer(re.escape(fragment), text):
        prefix, tail = text[: match.start()], text[match.end() :]
        if re.search(
            r"(不|不能|不应|不得|未|未见|未能|并非|无|没有|禁止|严禁|避免|"
            r"不可|不宜|无需|缺少|未提供)$",
            prefix,
        ):
            continue
        if fragment[0].isdigit() and re.search(r"[\d.<>≤≥≠±+\-]$", prefix):
            continue
        if fragment[-1].isdigit() and re.match(r"\d|\.\d", tail):
            continue
        return True
    return False


def _located(quote: str, locator: str, body: str, table: bool) -> bool:
    if table:
        return bool(
            re.fullmatch(r"表(?:[A-Z]\.)?\d+(?:[.-]\d+)*", locator)
            and re.search(r"(?<!\w)" + re.escape(locator) + r"(?!\d|[.-]\d)", _compact(body[:100]))
            and any(_verbatim(quote, _compact(line)) for line in body.splitlines() if "|" in line)
        )
    matches = list(HEADING.finditer(body))
    for index, heading in enumerate(matches):
        if heading["loc"] == locator:
            end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
            if _verbatim(quote, _compact(body[heading.start() : end])):
                return True
    return False


def _quote_issues(item: dict, ref: Citation, source: dict) -> list[str]:
    issues = source_issues(item, source)
    if (source.get("version_check") or {}).get("check_original"):
        issues.append("补录文件须回到原件核对版面、数字和文字识别结果")
    if not _same_standard(ref.standard_no, source.get("standard_no") or ""):
        issues.append("标准号、版次或修改单与原件不一致")
    if page_range(source) != ref.pages:
        issues.append("PDF 页序或页码范围与原件不一致")
    quote = _compact(ref.quote)
    body = source.get("text") or ""
    table = source.get("block_type") == "table"
    if len(quote) < 6 or "待核" in quote or not _verbatim(quote, _compact(body)):
        issues.append("摘录过短、含待核值或与已发布原文不一致")
    else:
        if not table and source.get("leading_clause"):
            body = source["leading_clause"] + " " + body
        if not _located(quote, _compact(ref.locator), body, table):
            issues.append("未能在指定条款或表行内核实摘录，需核对上下页")
    if table:
        issues.append("表格列位、单位、条件与表注需对照原件复核")
        if source.get("needs_review"):
            issues.append("表格存在待核内容，不能直接引用数值")
    topic_text = quote
    if table and item["id"] == "noise_limit" and _located(quote, _compact(ref.locator), body, True):
        # The time-band row does not repeat the heading, hazard or unit.
        topic_text = body.split("|", 1)[0][:100] + "\n" + quote
    # A scope or control clause cannot supply a chemical value or replace an amendment row.
    context_clause = (
        not table
        and source.get("standard_no") == "GBZ 2.1-2019"
        and (
            (item["id"] == "ethanol_limit" and ref.locator == "6.3.4" and "尚未制定" in quote)
            or (item["id"] == "benzene_limit" and ref.locator == "4.1" and "表1" in quote)
        )
    )
    if not context_clause:
        issues.extend(topic_issues(item, topic_text))
    if item["id"] == "ethanol_limit":
        issues.append("乙醇未定位独立限值，控制条款不能证明数值符合性")
    if item["kind"] == "limit":
        issues.append("数值及适用条件须对照原件复核")
    return list(dict.fromkeys(issues))


def _fact_issues(finding: Finding, project: str) -> list[str]:
    errors = []
    if len(_compact(finding.fact)) < 2 or not _verbatim(_compact(finding.fact), project):
        errors.append("项目事实须逐字摘自所提供的项目材料")
    if len(finding.fact_source) < 2 or not _verbatim(_compact(finding.fact_source), project):
        errors.append("请在项目材料中注明对应出处，并原样填写 fact_source")
    if len(finding.comparison) < 6:
        errors.append("请说明适用条件与逐项对照理由")
    if not finding.conclusion:
        errors.append("缺少该项判断或排除理由")
    return errors


def _project_checks(finding, item, graph, records, job, definitive):
    """Bind each project citation to one source before considering a standard."""
    errors = []
    if graph["simulated"]:
        errors.append("含模拟或示例资料，不能用于正式评价")
    authorized = set(job["record_ids"]) if job else set(records)
    if not finding.record_ids or not set(finding.record_ids) <= authorized:
        return errors + ["项目记录缺失、已变化或跨岗位，请重新核对 record_ids"]
    cited = [records[k] for k in finding.record_ids]
    matching = [
        r
        for r in cited
        if r["source"] == finding.fact_source
        and _verbatim(_compact(finding.fact), _compact(r["quote"]))
    ]
    if not matching:
        errors.append("事实和出处没有对应同一条原记录，禁止跨文件或跨页取证")
    if job:
        errors.extend(w["message"] for w in job["conflicts"])
        if item.get("schedule_id") and item["schedule_id"] not in finding.record_ids:
            errors.append("须同时引用同一样品的工时调查记录")
        written = _compact(finding.comparison + "。" + finding.conclusion)
        if any(
            j["location"]
            and j["location"] not in job["location"]
            and _compact(j["location"]) in written
            for j in graph["jobs"]
        ):
            errors.append("分析或结论引用了其他场所，须按车间分别对照")
        if not set(finding.record_ids).intersection(job["direct_ids"]):
            errors.append("还须引用岗位直接记录，不能仅凭 SDS 等间接资料判断")
        if any(
            j["job"] != job["job"]
            and j["job"] + "岗位" in written
            and j["job"] + "岗位" not in job["job"] + "岗位"
            for j in graph["jobs"]
        ):
            errors.append("结论提到了其他岗位，请分别对照，避免错用岗位资料")
    if definitive:
        if any(
            d["warnings"] and any(r["name"] == d["name"] for r in matching)
            for d in graph["documents"]
        ):
            errors.append("项目文件状态或日期待核，禁止作确定判断")
        if not any(r["kind"] in ("survey", "measurement") for r in matching):
            errors.append("设计、清单、SDS 或项目概述不能独立证明实际运行情况")
        if any(r["warnings"] for r in matching):
            errors.append("所用项目记录含否定、识别或适用条件疑点，须先核实原文")
        if item["kind"] == "limit" and item.get("measurement_id") not in {
            r["id"] for r in matching
        }:
            errors.append("限值判断须绑定本岗位本因素的检测报告原始记录")
        if item["kind"] == "control" and not job:
            errors.append("须将防护效果与具体工况和对应岗位的验证记录绑定")
    return errors


def review(request: ReviewRequest, chunks) -> dict:
    plan = project_plan(request, chunks)
    facts = _compact(request.project_facts)
    graph = plan["project_analysis"]
    records = {r["id"]: r for r in graph["records"]}
    jobs = {j["id"]: j for j in graph["jobs"]}
    submitted = {(f.item_id, f.job_id): f for f in request.findings}
    results = []

    # Cache only within this authorized request. Never reuse a previously verified version.
    @lru_cache(maxsize=100)
    def read(chunk_id):
        try:
            return chunks.get_chunk(chunk_id, plan["as_of"])
        except ApiError as exc:
            if exc.status_code == 404:
                return None
            raise

    work = [(it, jid) for it in plan["items"] for jid in it.get("job_ids") or [""]]
    for item, jid in work:
        finding = submitted.pop((item["id"], jid), None)
        job = jobs.get(jid)
        analysis_request = request
        if job:
            item, quote = scoped_item(item, job, graph, records)
            analysis_request = request.model_copy(update={"project_facts": quote})
        errors, citations = [], []
        reasoning = None
        if not finding:
            state = "missing"
            errors.append("未提交该项对照，须查证或说明排除理由")
        elif finding.status == "pending":
            state = "pending"
            errors.append("待补证，暂缓该项结论")
            if finding.conclusion:
                errors.append("待核事项请勿提交确定性结论")
        else:
            reasoning = reasoning_checks(
                item, finding, analysis_request, plan, [read(c.chunk_id) for c in finding.citations]
            )
            errors.extend(reasoning["issues"])
            if request.materials:
                errors.extend(
                    _project_checks(
                        finding, item, graph, records, job, reasoning["definitive_claim"]
                    )
                )
                if (
                    len(_compact(finding.fact)) < 2
                    or len(finding.comparison) < 6
                    or not finding.conclusion
                ):
                    errors.append("须提交原文事实、具体对照理由和判断")
            else:
                errors.extend(_fact_issues(finding, facts))
            errors.extend(item.get("edition_conflicts", []))
            if item.get("availability", {}).get("state") not in {None, "eligible"}:
                errors.append("专项要求未核实可用原件，暂缓结论")
            if finding.status == "not_applicable":
                errors.append("排除该事项的理由须经专业人员复核")
            if item["missing_facts"]:
                errors.append("项目资料仍待核实，暂缓判断")
            if not finding.citations:
                errors.append("缺少具体条款依据")
            for change in item.get("amendments", []):
                if change["active"] and not any(
                    _same_standard(ref.standard_no, change["standard_no"])
                    and _compact(ref.locator) == change["locator"].split()[1]
                    for ref in finding.citations
                ):
                    errors.append(f"须核对并引用{change['standard_no']}的{change['locator']}")
                if change["active"] and not any(
                    _same_standard(ref.standard_no, "GBZ 2.1-2019") for ref in finding.citations
                ):
                    errors.append("须同时注明主件对应条款和修改单")
            for ref in finding.citations:
                source = read(ref.chunk_id)
                problems = (
                    _quote_issues(item, ref, source)
                    if source
                    else ["片段不存在、已过期或不再可见，请重新检索"]
                )
                citations.append({"chunk_id": str(ref.chunk_id), "issues": problems})
                errors.extend(problems)
            # Do not allow an unsupported numerical assertion to pass a text-only check.
            evidence = finding.fact + " " + " ".join(c.quote for c in finding.citations)
            if reasoning.get("measurement") and not reasoning["issues"]:
                # Only the re-read row and its checked column header can supply
                # the unit omitted from a literal cell. Never trust a typed limit.
                checked = reasoning["measurement"]
                evidence += " " + checked["limit"] + checked["unit"]
            body = finding.comparison + " " + finding.conclusion
            for code in STANDARD.finditer(body):
                if not any(standard_matches(code[0], c.standard_no) for c in finding.citations):
                    errors.append("分析或结论提及未绑定的标准")
            numeric = r"(?:[<>≤≥=≠]+)?\d+(?:\.\d+)?(?:mg/m[³3]|dB(?:\(A\))?|m/s|%|小时|年|次|天|h)?"
            numbers = set(re.findall(numeric, _compact(evidence)))
            if set(re.findall(numeric, _compact(STANDARD.sub("", body)))) - numbers:
                errors.append("分析含未在事实或摘录中找到的数值、条件或单位，需复核计算或补证")
            state = "review" if errors else "traceable"
        results.append(
            {
                "item_id": item["id"],
                "job_id": jid,
                "job": job["label"] if job else "",
                "topic": item["topic"],
                "state": state,
                "missing_facts": item["missing_facts"],
                "query": item["query"],
                "issues": list(dict.fromkeys(errors)),
                "citations": citations,
                "reasoning": reasoning,
            }
        )
    return summarize(
        {
            "report_type": plan["report_type"],
            "as_of": plan["as_of"],
            "missing_inputs": plan["missing_inputs"],
            "standard_checks": plan["standard_checks"],
            "standard_gaps": plan["standard_gaps"],
            "method_links": plan["method_links"],
            "conditional_standards": plan["conditional_standards"],
            "unknown_ids": sorted(k + ("@" + j if j else "") for k, j in submitted),
            "project_issues": graph["issues"],
            "total": len(results),
            "items": results,
            "notice": (
                "仅核对已提交的分项记录与库内原文。仍需人工核对项目资料、适用性、"
                "数值、未识别事项及最终正文。"
            ),
        }
    )
