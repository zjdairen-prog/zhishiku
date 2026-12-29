"""Stateless, fact-driven checks. A retrieved passage is never a compliance decision."""

from __future__ import annotations

import re

from occupational_health.api.schemas.evaluation import PrepareRequest, Project
from occupational_health.core.errors import ApiError
from occupational_health.services.extraction.table_html import TableCell, expand_rows
from occupational_health.services.reporting.assessment import assessment
from occupational_health.services.reporting.checked_limits import (
    AIR,
    APPROVED_WARNINGS,
    COMBINE,
    RECHECK,
    check_limit,
    checked_cells,
)
from occupational_health.services.reporting.checked_sections import (
    ETHANOL,
    ETHANOL_NOTE,
    REUSE,
    SCOPES,
    VENT,
    direct_section,
    section_hit,
)
from occupational_health.services.reporting.comparison import compute
from occupational_health.services.reporting.locators import evidence_clause
from occupational_health.services.reporting.planning import (
    ETHANOL_ALIAS,
    _chemical_pattern,
    build_plan,
)
from occupational_health.services.reporting.project_analysis import (
    attach_jobs,
    job_analysis,
    planning_text,
    scoped_item,
)
from occupational_health.services.reporting.project_graph import analyze_project
from occupational_health.services.reporting.requirements import bind
from occupational_health.services.retrieval.terms import STANDARD, standard_matches

WRITING_RULES = [
    "checked_row 仅核实表行，control_only 仅为控制依据，conditional_scope 要补适用条件。",
    "核对 standard_checks 的版次和 standard_gaps 的缺口。不得引用目录或制定中项目代替原文。",
    "先确认专项标准的行业、产品和报告阶段。适用条件未明时仅保留查证线索，不能直接套用。",
    "起草前先核对报告类型、行业、阶段、基准日和评价范围。根据实际工艺、岗位和工况补充遗漏的专项检查。",
    "叙述事实引用项目资料。选方法、列要求、引用数值、判定或提整改措施前，先查对应依据和适用条件。",
    "每个判断分别记录项目事实及出处、条款原文与定位、适用前提、逐项对照、结论及局限。",
    "区分拟建与实测、设施设置与防护效果、强制要求与建议。缺证时列补证任务，暂停受影响结论。",
    "逐项核对 referenced_standards 中的转引文件。将适用的要求加入 extra_checks 并查原件。",
    "按 next_offset 查完各项并核原文和修改单。交稿前调用 review_evaluation，再交专业人员审核。",
]

_ANALYSIS = {
    "scope": "交代项目边界、涉及的生产阶段与依托关系，逐一说明纳入或排除的依据。",
    "identification": "沿工艺逐段核对危害来源、传播路径、接触岗位与非正常工况，区分已知和待确认。",
    "limit": "核对物质、形态、工时、采样对象和统计口径，再按同一指标、同一单位对照限值。",
    "method": "先核适用前提及代表性，列出计算参数、单位、换算条件与数据来源。",
    "control": "分别分析设施设置、设计或实测参数与运行效果。仅见设备或领用记录不能证明防护有效。",
    "grading": "核对分级方法和所需参数，按岗位说明分级依据、过程及局限，不用单点测值代替班次接触。",
    "surveillance": "按危害因素和接触人群核对监护阶段、项目、周期和覆盖范围。",
    "emergency": "对照事故情景与影响范围核实应急设备位置、可用性和响应安排。",
    "management": "逐项对照制度要求和执行记录，说明问题、原因、整改依据与复查方法。",
}

_REPORT = re.compile(
    r"预评价|现状评价|控制效果评价|控评|现评|达标吗|合格吗|评价报告|写.{0,8}报告|职业病危害评价|"
    r"是否达标|是否符合|超标|合格吗|合规|判定|是否有效|是否充分|整改建议|"
    r"(?:车间|工序|工位|现场|岗位|工厂|作业|排风|防护|接触|噪声|粉尘|实测).{0,120}"
    r"(?:是否|符合|合格|有效|达标|评价|判断|整改)",
    re.S,
)


def project_plan(request: Project, service=None) -> dict:
    graph = analyze_project(request)
    plan = build_plan(planning_text(request, graph), request.report_type, request.as_of)
    for extra in request.extra_checks:
        plan["items"].append(
            {
                **extra.model_dump(),
                "kind": "additional",
                "timing": "起草该项目专项分析前",
                "required_facts": ["核对现场记录及项目适用条件"],
                "missing_facts": [],
            }
        )
    for item in plan["items"]:
        item["analysis_guide"] = _ANALYSIS.get(
            item["kind"], "核实该要求的适用条件，用项目资料逐项对照并说明理由和限制。"
        )
    attach_jobs(plan, request, graph)
    bind(plan, service)
    return plan


def ethanol_hint(query: str) -> dict | None:
    if not re.search(r"限值|浓度|达标|超标|PC[- ]?(TWA|STEL)|\bOELs?\b|\bMAC\b", query, re.I):
        return None
    if not re.search(_chemical_pattern("乙醇") + "|" + ETHANOL_ALIAS, query, re.I):
        return None
    return {
        "subject": "乙醇",
        "cas": "64-17-5",
        "numeric_match": False,
        "scope": "GBZ 2.1—2019 表1和第1、2号修改单",
        "note": "该范围未列乙醇独立限值行。勿将乙醇胺、氯乙醇或检测方法中的共存物当作乙醇限值。"
        "用 prepare_evaluation 按基准日回查第6.3.4条的控制原则及其他适用依据。",
    }


def writing_hint(query: str, as_of: str = "") -> dict | None:
    """Older clients calling search first should still see the unsearched checks."""
    if not _REPORT.search(query) and not re.search(
        r"(?:判断|评价|评估).{0,80}(?:噪声|粉尘|通风|接触|工艺|有害因素|防护)", query
    ):
        return None
    plan = build_plan(query, "", as_of)
    return {
        "report_type": plan["report_type"],
        "missing_inputs": plan["missing_inputs"],
        "next_action": "调用 prepare_evaluation 逐项查证。本次普通搜索不代表已核查下列事项。",
        "items": [
            {key: row[key] for key in ("id", "topic", "timing", "query", "standards")}
            for row in plan["items"]
        ],
    }


def page_range(hit: dict) -> str:
    start, end = hit.get("page_start"), hit.get("page_end")
    return f"{start}-{end}" if start and end and end != start else str(start or "")


def source_issues(item: dict, source: dict) -> list[str]:
    """The same version and applicability rules run at discovery and at review."""
    errors = []
    check = source.get("version_check") or {}
    if check.get("status") != "eligible":
        errors.extend(check.get("reasons") or ["基准日适用版本未经核实"])
    number = source.get("standard_no")
    if number == "GBZ 331-2024":
        start = source.get("page_start")
        end = source.get("page_end") or start
        if (
            not isinstance(start, int)
            or not isinstance(end, int)
            or start > end
            or any(start <= n <= end for n in (4, 14))
            or re.search(r"GB\s*5(?:0243|2043)", str(source.get("text") or ""))
        ):
            errors.append("GBZ 331 的工程验收引用编号存在版本差异，须先核对发布原件和勘误")
    if not number:
        errors.append("缺少可核实的标准编号")
    errors.extend(item.get("edition_conflicts", []))
    role = source.get("document_role", "main")
    if not (role == "amendment" and check.get("changes") and item.get("subject")):
        for expected, ids in item.get("edition_bindings", {}).items():
            if standard_matches(expected.rsplit("-", 1)[0], number) and (
                role != "main"
                or not standard_matches(expected, number)
                or str(source.get("document_id")) not in ids
            ):
                errors.append("原件、版次或文件角色与本次应查清单不符")
    if item.get("requirement") and (
        source.get("document_role", "main") != "main"
        or not standard_matches(item["requirement"], number)
    ):
        errors.append("尚未核实需求目录所列主件和版次")
    if item["standards"] and not any(
        standard_matches(expected, number) for expected in item["standards"]
    ):
        errors.append("来源与该项候选标准不一致，须另核适用性")
    if not item["standards"]:
        errors.append("尚未确定专项标准，须人工核对行业及适用范围")
    if not page_range(source):
        errors.append("缺少页码")
    if source.get("lifecycle_status") != "current":
        errors.append("文件未标为现行")
    if source.get("amendment_notice"):
        if not (item.get("subject") and check.get("changes") and check["status"] == "eligible"):
            errors.append(source["amendment_notice"])
    if source.get("document_role") == "amendment" and check.get("changes"):
        applicable = [c for c in item.get("amendments", []) if c["active"]]
        if not any(c["standard_no"] == number for c in applicable):
            errors.append("修改单与本项的物质、指标或基准日不符")
        else:
            errors.append("修改单须与主件对应条款合并核对")
    errors.extend(source.get("review_reasons") or [])
    return list(dict.fromkeys(errors))


def topic_issues(item: dict, text: str) -> list[str]:
    """Require subject and requested property together, not just the same standard."""
    key = item["id"]
    if item.get("requirement") and re.search(
        r"不适用|不包括|除外|不宜采用|不得用于|不用于", re.sub(r"\s+", "", text)
    ):
        return ["条文含排除或限制条件，须核对适用对象和例外"]
    if key == "auxiliary_rooms":
        # A list of winter temperatures names the rooms but does not tell the
        # evaluator which rooms are required at a particular workplace.
        body = re.sub(r"\s+", "", text)
        room = r"(?:辅助用室|更[/、]?存衣室|更衣室|存衣室|浴室|盥洗室|厕所)"
        if not re.search(room, body) or not re.search(
            r"卫生特征|最大班|按.{0,6}人数|每.{1,5}人|"
            rf"(?:设置|配备|应设|宜设|须设|可设)[^。；]{{0,8}}{room}|"
            rf"{room}(?:的设置|包括|可由|应分|宜分|应按|宜按)",
            body,
        ):
            return ["未定位辅助用室设置依据，须按车间卫生特征和人数另核"]
    if item.get("analyte") and re.search(r"共存物|干扰物|干扰.{0,6}测定", text):
        return ["目标物质可能仅作为共存物或干扰物出现，须核对方法适用范围"]
    if item.get("analyte") and not re.search(
        _chemical_pattern(re.escape(item["analyte"])), re.sub(r"\s+", "", text)
    ):
        return ["未核实该检测方法适用于目标物质"]
    if item.get("requirement") and not re.search(
        "适用|应当|应|不得|宜|测定|采样|评价|分级|要求|方法|防护", text
    ):
        return ["须核实专项标准的适用条文与分析对象"]
    subject = item.get("subject")
    if subject and not any(
        re.split(r"[（(]", cell.strip())[0] == subject
        for line in text.splitlines()
        for cell in line.split("|")
    ):
        return ["未核实该物质的独立表行"]
    anchors = {
        "chemical_identity": ("原辅材料|原辅料|原料|物料|化学品", "识别|种类|成分|分析|调查"),
        "emergency": ("应急|急性|事故", "救援|冲洗|设施|处置|措施|预案"),
        "reuse": ("利旧",),
        "scope": ("范围|评价单元|工程内容",),
        "hazard_identification": (
            "危害因素|有害因素",
            "识别|调查|辨识|确定|明确|产生环节|因素的?分布|分析.{0,12}(?:工艺|物料|因素)",
        ),
        "site_layout": ("总平面|总体布局|分区|风向|平面布置",),
        "building_hygiene": ("建筑|厂房|车间|采光|照明", "采光|照明|通风|间距|朝向"),
        "work_organization": ("劳动组织|工作制度|工作时间|定员|接触时间",),
        "occupational_management": (
            "职业卫生|用人单位|劳动者|职业病危害",
            "管理制度|管理机构|培训|告知|管理措施",
        ),
        "ppe": ("个体防护|防护用品|防护装备", "选择|选用|配备|维护|更换"),
        "chemical_method": ("采样|采集", "时间|对象|地点|采样点|时段"),
        "combined_exposure": ("混合接触|两种或两种以上", "相互作用|联合作用|毒理学|相加|协同"),
        "hearing_protection": ("听力保护|护听器|听力防护", "建立|评价|选择|实施|控制"),
        "extended_shift": ("工时制度|等效声级|工作时间超过|工作制|长时间工作",),
        "chemical_extended_shift": ("工时制度|工作时间超过|长时间工作",),
        "health_surveillance": ("健康监护|健康检查|职业禁忌",),
        "noise_method": ("噪声|声级|测量点", "测量|测定|调查"),
        "noise_limit": ("噪声|声级", "限值|dB"),
        "noise_grading": ("噪声|声级", "分级|级别"),
        "noise_surveillance": ("噪声|听力|听阈", "检查|周期"),
        "heat_limit": ("高温|WBGT|热应激", "限值|接触时间率"),
        "spray_ventilation": ("喷漆|喷涂|涂装", "送风|排风|通风|风速|气流"),
        "trial_operation": ("试运行|试生产",),
        "report_conclusion": ("结论|逐项评价",),
        "report_recommendations": ("措施|建议",),
    }
    if any(not re.search(term, text, re.I) for term in anchors.get(key, ())):
        return ["该片段未同时说明核查对象与所需要求"]
    return []


def _table_excerpt(
    table: dict, subject: str = "", biological: bool = False
) -> tuple[str, list[str]]:
    """Return only actual matched rows, never fill missing rows with neighbours."""
    # matched_row_indices refers to the expanded grid. Carry merged headers and
    # inherited conditions into the same column as the original table evidence.
    rows = expand_rows(
        [
            [TableCell(c.get("text") or "", c.get("rowspan", 1), c.get("colspan", 1)) for c in row]
            for row in table.get("rows") or []
        ]
    )
    depth = table.get("header_rows") or 1
    hits = [i for i in table.get("matched_row_indices", []) if depth <= i < len(rows)]
    if subject:
        hits = [
            i
            for i in (range(depth, len(rows)) if biological else hits)
            if any(re.split(r"[（(]", cell.strip())[0] == subject for cell in rows[i])
        ]

    def render(row: list[str]) -> str:
        return " | ".join(cell.replace("\n", "<br>") for cell in row)

    errors = list(table.get("review_reasons") or [])
    if biological:
        if not re.search("生物监测|生物限值", " ".join(render(row) for row in rows[:depth])):
            errors.append("未确认生物监测表头，不可套用空气限值")
    elif subject and not re.search(
        r"PC[- ]?(?:TWA|STEL)|\bMAC\b", " ".join(render(row) for row in rows[:depth]), re.I
    ):
        errors.append("表头未确认职业接触限值指标，不得混用生物监测或实测数据")
    if not hits:
        errors.append("未定位目标行")
    body = [render(rows[i]) for i in hits[:3]]
    if any("待核" in s for s in body):
        errors.append("目标行包含待核值，禁止据此计算或判定")
    if any("修改单" in s or "勘误" in s for s in body):
        errors.append("目标行须核对修改单或勘误")
    if len(hits) > 3:
        errors.append("需展开全部命中行逐条核对")
    if errors:
        return table.get("caption") or "需核对原始表格", errors
    return "\n".join([table.get("caption") or "", *map(render, rows[:depth]), *body]), []


def _candidate(item: dict, hit: dict) -> dict:
    issues = source_issues(item, hit)
    excerpt = hit["text"].strip()
    if (hit.get("version_check") or {}).get("status") == "excluded":
        excerpt = "该版本不得直接用于基准日判断，请另查适用版本。"
    elif hit.get("kind") == "table":
        excerpt, warnings = _table_excerpt(
            hit.get("table") or {}, item.get("subject", ""), item.get("medium") == "biological"
        )
        issues.extend(warnings)
        issues.append("需按原表核实目标行、列名、条件、单位与表注")
        for change in item.get("amendments", []):
            if not change["active"]:
                continue
            if hit.get("document_role") == "main" and change["action"] == "替换":
                issues.append(f"原行已被{change['standard_no']}替换，禁止引用旧值")
                excerpt = "原表仅用于定位，请查生效的修改单。"
    else:
        issues.extend(topic_issues(item, excerpt))
        if re.search(r"待核|目\s*次|参考文献|起草单位|前\s*言", excerpt) or len(excerpt) < 15:
            issues.append("可能仅有标题或非规范正文，请展开原文")
        if item.get("requirement") and not re.search(
            r"适用于|本(?:标准|文件|部分)规定|应当|应[当将在按有设采进行使对为建符]|不得|不宜|"
            r"宜[在设采将]|必须|可采用|包括|进行.{0,8}(?:检测|测定|采样)|"
            r"采集.{0,10}空气|测定范围|采样流量|解吸效率",
            re.sub(r"\s+", "", excerpt),
        ):
            issues.append("尚未定位到适用范围或具体要求，不能仅据题名或目录分析")
    if item["kind"] == "limit":
        issues.append("限值须对照原件确认适用前提、指标和单位")
    if len(excerpt) > 650:
        excerpt = excerpt[:650] + "…（已截断，请读取父块）"
        issues.append("原文截断")
    return {
        "chunk_id": hit["chunk_id"],
        "document": hit["document_name"],
        "standard_no": hit.get("standard_no"),
        "referenced_standards": list(
            dict.fromkeys(
                m[0]
                for m in STANDARD.finditer(excerpt)
                if not standard_matches(m[0], hit.get("standard_no"))
            )
        ),
        "pages": page_range(hit),
        "version_check": hit.get("version_check"),
        "correction": (hit.get("table") or {}).get("correction") or hit.get("correction"),
        "kind": hit.get("kind"),
        "excerpt": excerpt,
        "issues": list(dict.fromkeys(issues)),
        "related_documents": hit.get("related_documents") or [],
    }


def _native_candidate(item, retrieval, as_of, sources, filters):
    """Recover an exact published row when broad ranking has hidden it."""
    key = item["id"]
    lookup = getattr(type(retrieval), "verified_table", None)
    if (
        not lookup
        or key not in (*AIR, "noise_limit")
        or not as_of
        or item.get("medium") == "biological"
    ):
        return
    if any(
        s.get("kind") == "table"
        and not (set(s["issues"]) - APPROVED_WARNINGS - {COMBINE})
        and checked_cells(key, s["excerpt"])
        for s in sources
    ):
        return
    found = lookup(key, as_of)
    if (
        not found
        or found.get("block_type") != "table"
        or found.get("is_edited")
        or found.get("needs_review")
    ):
        return
    if filters.get("document_ids") and str(found.get("document_id")) not in {
        str(x) for x in filters["document_ids"]
    }:
        return
    issues = source_issues(item, found)
    if set(issues) - {COMBINE} or not checked_cells(key, found.get("text", "")):
        return
    hit = dict(found, chunk_id=str(found["id"]), kind="table")
    result = dict(
        chunk_id=hit["chunk_id"],
        document=hit["document_name"],
        standard_no=hit.get("standard_no"),
        referenced_standards=[],
        pages=page_range(hit),
        version_check=hit.get("version_check"),
        correction=None,
        kind="table",
        excerpt=hit["text"],
        issues=[*issues, *sorted(APPROVED_WARNINGS)],
        related_documents=hit.get("related_documents") or [],
        native_verification=True,
    )
    # Reopen through the normal independent digest, amendment and edition checks.
    # Never replace a failed verification or infer a limit from extracted text alone.
    if check_limit(item, result, as_of, getattr(type(retrieval), "checked_source", None)):
        sources[:] = [result, *[s for s in sources if str(s["chunk_id"]) != hit["chunk_id"]]]


def _research(item: dict, as_of: str, retrieval, principal) -> dict:
    if item.get("id") == "ppe":
        from occupational_health.services.standard_access import (
            DIGESTS,
            DUTY_URL,
            STANDARD_URL,
            UNKNOWN,
            authorized,
        )

        if not any(authorized(digest) for digest in DIGESTS):
            return {
                "state": "review",
                "sources": [],
                "issues": [UNKNOWN],
                "permission_required": True,
                "reference_only": {
                    "standard": "GB 39800.1-2020",
                    "catalog": STANDARD_URL,
                    "general_duty": "《工作场所职业卫生管理规定》第十六条",
                    "url": DUTY_URL,
                    "note": "可另核一般防护义务，不能据此代替岗位装备选型、配备及维护的标准核查。",
                },
            }
    if item.get("edition_conflicts"):
        return {"state": "review", "sources": [], "issues": item["edition_conflicts"]}
    filters = {"as_of": as_of}
    availability = item.get("availability", {})
    if availability.get("state") in {
        "missing",
        "edition_mismatch",
        "conflict",
        "excluded",
        "review",
        "historical",
    }:
        return {"state": "review", "sources": [], "issues": [availability["note"]]}
    if ids := availability.get("document_ids") or item.get("lookup_document_ids"):
        filters["document_ids"] = ids
    try:
        data = retrieval.search(principal, item["query"], "hybrid", 5, filters, False)
    except ApiError as exc:
        if exc.status_code not in {429, 503}:
            raise
        return {"state": "unavailable", "sources": [], "issues": [exc.message]}
    sources = [
        _candidate(item, hit)
        for hit in data["items"]
        if not item.get("requirement")
        or (
            standard_matches(item["requirement"], hit.get("standard_no"))
            and hit.get("document_role", "main") == "main"
        )
    ]
    changes = [c for c in item.get("amendments", []) if c["active"]]
    if item.get("subject"):
        # A nearby substance, an appendix of authors or a biological monitoring
        # row cannot substitute for a missing airborne limit (and vice versa).
        sources = [
            s
            for s in sources
            if s["kind"] == "table"
            and "未定位目标行" not in s["issues"]
            and not any("未确认" in issue for issue in s["issues"])
            and (s.get("version_check") or {}).get("status") != "excluded"
            and any(standard_matches(n, s["standard_no"]) for n in item["standards"])
            and (not changes or any(c["standard_no"] == s["standard_no"] for c in changes))
        ]
    if not (data["degraded"] or data.get("unmatched_queries") or data.get("deferred_queries")):
        _native_candidate(item, retrieval, as_of, sources, filters)
    # Keep a relevant but unresolved table before an unrelated, clean passage.
    sources.sort(
        key=lambda s: (
            (s.get("version_check") or {}).get("status") == "excluded",
            bool(item["standards"])
            and not any(standard_matches(n, s["standard_no"]) for n in item["standards"]),
            item["kind"] == "limit" and s["kind"] != "table",
            "未定位目标行" in s["issues"],
            item["id"] in (*AIR, "noise_limit")
            and not (
                s["kind"] == "table"
                and checked_cells(item["id"], s["excerpt"])
                and not (set(s["issues"]) - APPROVED_WARNINGS - {COMBINE})
            ),
            bool(changes) and not any(s["standard_no"] == c["standard_no"] for c in changes),
            bool(s["issues"]),
            item["id"] == "combined_exposure" and not s["excerpt"].startswith("A.3.2 "),
            bool(item.get("requirement") and item["missing_facts"]) and "适用" not in s["excerpt"],
            item["kind"] == "scope" and "适用" not in s["excerpt"],
            "extended_shift" in item["id"]
            and "GBZ 2.1" in item["standards"]
            and not re.search(r"A\s*\.\s*7\s*\.\s*3(?![.\d])", s["excerpt"]),
            item["id"] == "hearing_protection" and "建立听力保护计划" not in s["excerpt"],
            "extended_shift" in item["id"] and "调整" not in s["excerpt"],
        )
    )
    issues = []
    if item.get("requirement") and item["missing_facts"]:
        issues.append("行业或工艺适用条件未确认，只保留候选")
    for change in changes:
        if not any(
            s["standard_no"] == change["standard_no"]
            and s["kind"] == "table"
            and "未定位目标行" not in s["issues"]
            and (s.get("version_check") or {}).get("status") == "eligible"
            for s in sources
        ):
            issues.append(f"尚未核实{change['standard_no']}的{change['locator']}，不得套用原表")
    if data["degraded"]:
        issues.append("检索降级，需要重新查证")
    if data.get("unmatched_queries") or data.get("deferred_queries"):
        issues.append("仍有未查到或延后查询的子问题")
    if item.get("subject") and not sources:
        issues.append("未找到该物质的对应限值表行，不可推定无限值或直接套用其他物质")
    if not sources:
        issues.append("未检出依据，须换词或补充文件")
    elif (
        item["kind"] == "limit"
        and sources[0]["kind"] == "table"
        and all(s["issues"] for s in sources[:3])
    ):
        issues.append("已定位限值表，须核对具体行列、原件及适用工况")
    elif all(s["issues"] for s in sources[:3]):
        issues.append("未找到通过初筛的依据，请核对候选来源或另查")
    return {
        "state": "review" if issues else "candidate",
        "sources": sources[:3],
        "issues": issues,
        "unmatched_queries": data.get("unmatched_queries", []),
        "deferred_queries": data.get("deferred_queries", []),
    }


def _focused_evidence(item, ev, as_of, retrieval, report_type=None):
    """A table can be checked while the project's comparability remains unresolved."""
    if ev.get("permission_required"):
        return ev
    reader = getattr(type(retrieval), "checked_source", None)
    if not reader or not as_of or ev.get("state") == "unavailable" or item.get("edition_conflicts"):
        return ev
    if any("检索降级" in msg for msg in ev["issues"]) or ev.get("deferred_queries"):
        return ev
    key = item["id"]
    sources = ev["sources"]
    if key in AIR or key == "noise_limit":
        if not sources or set(ev["issues"]) - {RECHECK} or ev.get("unmatched_queries"):
            return ev
        result = check_limit(item, sources[0], as_of, reader)
        if not result:
            return dict(
                ev,
                state="review",
                issues=list(
                    dict.fromkeys(
                        ev["issues"] + ["原件、版本、单位或表行与已核记录不一致，暂停自动比较"]
                    )
                ),
            )
        checked, main = result
        # No other issue may be cleared by verifying the row. Keep project
        # conditions and table notes in checks for both the author and reviewer.
        top = dict(
            sources[0],
            issues=[],
            checked_limit=checked,
            locator=checked["locator"],
            pdf_page=checked["pdf_page"],
            reopened=True,
        )
        linked = []
        if main:
            if source_issues(item, main):
                return ev
            parent = _candidate(dict(item, kind="scope", id="chemical_table", subject=""), main)
            if parent["issues"]:
                return ev
            linked.append(dict(parent, locator="4.1", pdf_page=6, reopened=True, role="主件定位"))
        return dict(
            ev,
            state="candidate",
            issues=[],
            verification="checked_row",
            sources=[top, *linked, *sources[1:]][:3],
            checked_limit=checked,
        )

    spec = SCOPES.get(item.get("requirement"))
    action = "scope"
    if key == "ethanol_limit" and not sources and item.get("subject") == "乙醇":
        spec, action = ETHANOL, "control_only"
    elif key == "reuse" and any(
        standard_matches(number, REUSE.number) for number in item["standards"]
    ):
        spec, action = REUSE, "engineering_clause"
    elif (key == "spray_ventilation" and "WS 704" in item["standards"]) or (
        item.get("requirement") == "WS 704-2010" and item.get("spray_applicable")
    ):
        spec, action = VENT, "engineering_clause"
    elif approved := direct_section(item, report_type):
        spec, action = approved, "engineering_clause"
    if not spec:
        return ev
    hit = section_hit(spec, as_of, reader)
    if not hit or source_issues(item, hit):
        return ev
    if item.get("requirement") and hit["document_id"] not in item.get("availability", {}).get(
        "document_ids", []
    ):
        return ev
    query_item = (
        item
        if action != "control_only"
        else dict(item, id="unlisted_control", subject="", kind="control")
    )
    anchor = _candidate(query_item, hit)
    if action == "scope":
        # A scope exclusion is itself relevant evidence for checking scope.
        # It is never a reason to approve a project automatically.
        anchor["issues"] = [
            s for s in anchor["issues"] if s != "条文含排除或限制条件，须核对适用对象和例外"
        ]
    if anchor["issues"]:
        return ev
    anchor.update(locator=spec.locator, pdf_page=spec.page, scope_note=spec.note, reopened=True)
    if action == "control_only":
        # Preserve an unmatched numeric query even when the control clause is available.
        return dict(
            ev,
            state="review",
            sources=[anchor],
            verification=action,
            numeric_match=False,
            issues=[ETHANOL_NOTE],
            unmatched_queries=ev.get("unmatched_queries") or [item["query"]],
        )
    conditional = bool(item.get("missing_facts")) and action == "scope"
    issues = ["已查明标准范围，须由项目资料确认适用前提"] if conditional else []
    if ev.get("unmatched_queries"):
        issues.append("仍有未完成的子查询")
    related = [s for s in sources if s["chunk_id"] != anchor["chunk_id"]]
    return dict(
        ev,
        state="review" if issues else "candidate",
        sources=[anchor, *related[:2]],
        issues=issues,
        verification="conditional_scope" if conditional else action,
    )


def _confirm_conclusion(item, plan, project, retrieval):
    decision = item["assessment"]
    if decision["state"] not in {
        "single_indicator",
        "scope_required",
        "method_required",
        "control_gap",
    }:
        return
    # Search snippets can be shorter than the parent clause, or refer to an index
    # that just changed. Recheck the currently published source before using it.
    ref = decision["basis"]
    opener = getattr(type(retrieval), "reopen_evidence", None)
    try:
        original = opener(ref["chunk_id"], plan["as_of"]) if opener else None
    except ApiError as exc:
        if exc.status_code not in (404, 429, 503):
            raise
        original = None
    if (
        original
        and page_range(original) == ref["pages"]
        and original.get("standard_no") == ref["standard_no"]
        and not source_issues(item, original)
        and not original.get("needs_review")
    ):
        if decision["state"] == "single_indicator":
            current = compute(
                item,
                project,
                plan["report_type"],
                plan["as_of"],
                dict(
                    original,
                    kind="table",
                    issues=[],
                    pages=page_range(original),
                    excerpt=original["text"],
                ),
                record_source=item.get("measurement_source", ""),
            )
            if current and current == decision["measurement"]:
                ref["reopened"] = True
                return
        else:
            excerpt = next(
                s["excerpt"]
                for s in item["evidence"]["sources"]
                if s["chunk_id"] == ref["chunk_id"]
            )
            label = evidence_clause(original["text"], excerpt, original.get("leading_clause", ""))
            if label and (not ref["locator"] or ref["locator"] == label):
                ref["locator"] = label
                ref["reopened"] = True
                return
    decision.pop("measurement", None)
    decision.update(
        state="pending",
        comparison=item["analysis_guide"],
        conclusion="原件、完整条款或表行尚未回读确认，暂缓本项判断。",
    )
    decision["checks"].append("请重新核对当前片段与来源")


def check_item(item, plan, request, retrieval, principal, text, records):
    raw = _research(item, plan["as_of"], retrieval, principal)
    item["evidence"] = _focused_evidence(
        item, raw, plan["as_of"], retrieval, plan.get("report_type")
    )
    # A combined file dump is a source of leads, never a single measurement.
    project = "" if request.materials and item["kind"] == "limit" else text
    item["assessment"] = assessment(item, plan, project)
    _confirm_conclusion(item, plan, project, retrieval)
    if request.materials:
        graph = plan["project_analysis"]
        invalid = {d["name"] for d in graph["documents"] if d["warnings"]}
        mixed = any(p["code"] in {"multiple_projects", "mixed_simulation"} for p in graph["issues"])
        if item["assessment"]["state"] == "scope_required" and (
            mixed
            or any(d["name"] in invalid and d["kind"] == "feasibility" for d in graph["documents"])
        ):
            item["assessment"].update(
                state="pending",
                comparison=item["analysis_guide"],
                conclusion="项目来源、可研文件状态或适用日期待核，暂缓范围判断。",
            )
        item["job_assessments"] = []
        for job in graph["jobs"]:
            if job["id"] not in item["job_ids"]:
                continue
            local, quote = scoped_item(item, job, graph, records)
            local["assessment"] = assessment(local, plan, quote)
            if item["id"] == "spray_ventilation" and plan["report_type"] in {
                "现状评价",
                "控制效果评价",
            }:
                evidence = item["evidence"]
                basis = local["assessment"].get("basis") or {}
                if (
                    evidence["state"] == "candidate"
                    and not mixed
                    and basis.get("standard_no") == "WS/T 758-2016"
                    and basis.get("locator") == "7.1"
                    and "手动喷漆房通风设施应设净化装置"
                    in re.sub(r"\s+", "", evidence["sources"][0]["excerpt"])
                    and any(
                        records[r]["kind"] == "survey"
                        and records[r]["name"] not in invalid
                        and not re.search(
                            "是否|未经核实|可能|假设|不确定|未确认|预计|并非|不是|拟建|据称|如果",
                            records[r]["quote"],
                        )
                        and "手动喷漆房" in records[r]["quote"]
                        and "净化装置" in records[r]["fields"].get("absent_control", [])
                        and re.search(
                            "未安装净化装置|未设置净化装置|未设净化装置", records[r]["quote"]
                        )
                        for r in job["direct_ids"]
                    )
                ):
                    local["assessment"]["state"] = "control_gap"
            _confirm_conclusion(local, plan, quote, retrieval)
            item["job_assessments"].append(job_analysis(local, job, graph, local["assessment"]))
        if (
            item["job_assessments"]
            and item["kind"] == "limit"
            and item["assessment"]["state"] != "control_only"
        ):
            item["assessment"]["conclusion"] = "请逐岗查看 job_assessments，不跨岗位合并判定。"
        if graph["simulated"]:
            item["assessment"]["conclusion"] = "【模拟验证】" + item["assessment"]["conclusion"]
    item["next_action"] = (
        "仅陈述有出处的事实。补齐缺失资料并核实依据后再判断。"
        if item["missing_facts"] or item["evidence"]["state"] != "candidate"
        else "读取候选原文，核对适用性和项目证据，形成分项对照后送复核。"
    )
    if item["assessment"]["state"] == "scope_required":
        item["next_action"] = "先核适用范围原条款。利旧能力与改造后的运行效果另外取证。"
    if item["assessment"]["state"] == "single_indicator":
        item["next_action"] = "回读限值表和检测记录。仅核查所列单项结果，不外推整体结论。"
    elif item["evidence"].get("verification") == "control_only":
        item["next_action"] = (
            "补乙醇身份、接触调查、检测方法和单位内部依据，分别分析控制效果，不作国标数值判定。"
        )


def prepare(request: PrepareRequest, retrieval, principal) -> dict:
    plan = project_plan(request, retrieval)
    graph = plan["project_analysis"]
    text = planning_text(request, graph)
    records = {r["id"]: r for r in graph["records"]}
    items = plan["items"]
    if request.offset > len(items):
        raise ApiError(400, "INVALID_OFFSET", "项目清单已变化，请从首项重新查询")
    end = min(len(items), request.offset + request.batch_size)
    for item in items[request.offset : end]:
        check_item(item, plan, request, retrieval, principal, text, records)
    return {
        **plan,
        "rules": WRITING_RULES,
        "total": len(items),
        "searched_ids": [i["id"] for i in items[request.offset : end]],
        "plan_only": request.batch_size == 0,
        "next_offset": end if request.batch_size and end < len(items) else None,
        "notice": (
            "仅列计划。请将 batch_size 设为 1 到 5，从 offset=0 开始查证。"
            if not request.batch_size
            else "无证据字段的事项本页未查。候选来源须回到原条文复核，不能直接证明符合。"
        ),
    }
