"""Independent checks on statements submitted by a writer."""

import re

from occupational_health.services.reporting.comparison import compute, normalize
from occupational_health.services.reporting.method_links import method_links
from occupational_health.services.reporting.planning import _chemical_pattern
from occupational_health.services.retrieval.terms import standard_parts

_VERDICT = re.compile(
    r"符合|达标|合格|超标|超限|超过|高于|低于|等于|未超|不超|不合规|有效|安全|可接受|满足要求|无需整改|无需采取"
)
_UNKNOWN = re.compile(r"无法|不能|不足以|尚不能|仍需|须核|待核|有待|未能|不能确定|暂缓|尚缺")
_SOURCE = re.compile(r"(?:报告|记录|台账|清单|可研|附件|图纸)第\d+页")


def _separate_record(project, finding):
    fact = normalize(finding.fact)
    source = normalize(finding.fact_source)
    if not fact or not source:
        return False
    parts = list(_SOURCE.finditer(project))
    if len(parts) < 2:
        return False
    for j, ref in enumerate(parts):
        piece = project[ref.start() : parts[j + 1].start() if j + 1 < len(parts) else len(project)]
        if project[: ref.end()].endswith(source) and fact in piece:
            return False
    return True


def reasoning_checks(item, finding, request, plan, sources):
    """Traceability cannot turn a site observation into a performance test."""
    errors = []
    fact = normalize(finding.fact)
    conclusion = normalize(finding.conclusion)
    project = normalize(request.project_facts)
    body = normalize(finding.comparison) + "。" + conclusion
    if item["id"] == "ethanol_limit" and (
        re.search(r"\d+(?:\.\d+)?(?:mg/m3|μg/m3|ppm|g/m3)", body, re.I)
        or re.search(r"无限值|无危害|无风险|不需评价|无需评价|可忽略|不必控制|不用控制", body)
    ):
        errors.append("未定位乙醇独立国标限值，须分开检测结果和参考值，不能据此免评或宣告达标")
    verdict = any(
        _VERDICT.search(sentence) and not _UNKNOWN.search(sentence)
        for sentence in re.split(r"[。,;！!]|但是|然而|仍然认定", body)
    )
    if not getattr(request, "materials", None) and _separate_record(project, finding):
        errors.append("项目事实与所填出处未定位到同一记录，请按记录分别核对")
    if (
        item["id"] == "combined_exposure"
        and re.search(r"直接相加|一律相加|直接合并|统一相加|全部相加|无需分别评价", body)
        and not re.search(r"不能|禁止|不可|不得|不宜", body)
    ):
        errors.append("混合接触须先逐物质评价并查明相互作用，不能由配方直接推定相加")
    if (
        item["id"] == "noise_grading"
        and re.search(r"统一分级|均为.{0,5}级|全部.{0,4}级|定为.{0,4}级", body)
        and item.get("missing_facts")
    ):
        errors.append("尚缺岗位噪声接触水平或接触时间，不能用班次长度直接分级")
    if (
        "extended_shift" in item["id"]
        and "GBZ 2.1" in item["standards"]
        and re.search(r"一律调整|统一折算|同一系数|统一调整|无需考虑工时|不必考虑工时", body)
        and not re.search(r"不能|禁止|不可|不得|不宜", body)
    ):
        errors.append("长工时须分别核实指标类型与例外，不得统一套用调整系数")
    if item.get("subject") and not re.search(_chemical_pattern(re.escape(item["subject"])), fact):
        errors.append("项目事实没有指明本项物质，不能跨物质采用结果")
    if item["id"] == "reuse" and re.search(
        r"不纳入|无需纳入|不必纳入|不在.{0,6}范围|予以排除|排除利旧", body
    ):
        if any("还应包括建设项目利旧" in normalize(c.quote) for c in finding.citations):
            errors.append("排除利旧与所引范围要求冲突")
    if verdict:
        if plan["report_type"] == "预评价" and re.search(
            "现场已|实测达标|投产后必然|运行效果合格|已符合|效果有效|防护有效|通风有效|已达标", body
        ):
            errors.append("预评价的预测或设计资料不能证明投产后的实际符合性")
        if re.search("整个项目|全厂|所有岗位|所有防护|整岗|全部达标|均符合|完全合格", conclusion):
            errors.append("单项证据不足以覆盖全部岗位、评价单元或指标")
        if re.search("未提供|未检测|缺少|不详|未测|待补|尚未|未开展|未进行|无记录|没有记录", fact):
            errors.append("缺失记录不能证明不存在危害、未设设施或已经符合")
        if item["id"] == "spray_ventilation" and not re.search(
            r"风速.{0,8}\d+(?:\.\d+)?(?:m/s|米/秒)", fact
        ):
            errors.append("未将同工况的通风参数绑定到项目事实，不能仅凭设备存在判定效果")
        if item["id"] in ("hearing_protection", "ppe") and not re.search(
            "适合性|衰减|选型|佩戴检查|密合性", fact
        ):
            errors.append("只有配置证据，未核实选型、适配与实际使用效果")
        if item["kind"] == "limit" and not re.search(r"\d(?:mg/m3|dB\(A\)|μg/m3|°C)", fact, re.I):
            errors.append("缺少本项带单位的岗位实测结果")
        if not re.search(
            "对照|依据|根据|要求|由于|因此|高于|低于|等于|超过|不足|相比|对应|但|而|[<>=≤≥]",
            finding.comparison,
        ):
            errors.append("请说明项目条件与所引要求的对应关系及差异，不能只填写结论")
    result = None
    for citation, source in zip(finding.citations, sources, strict=True):
        if not source:
            continue
        number = source.get("standard_no") or ""
        if standard_parts(number)[0].startswith(("GBZ/T160.", "GBZ/T300.")):
            subjects = (
                [item["analyte"]]
                if item.get("analyte")
                else [
                    n
                    for n in plan["method_links"]
                    if re.search(_chemical_pattern(re.escape(n)), fact)
                ]
            )
            for name in subjects:
                for link in method_links(number, plan["as_of"], name):
                    if link["status"] == "excluded":
                        errors.append(f"{name}在该文件中不是测定对象，不能作为专属方法")
                    elif standard_parts(number) == standard_parts(link["old"]):
                        if link["old_until"] and plan["as_of"] >= link["old_until"]:
                            errors.append(f"{name}应另核{link['replaced_by']}，不得沿用该旧方法")
                        elif link["status"] == "review":
                            errors.append(f"{name}的旧方法适用性尚待复核")
        if (
            source.get("block_type") != "table"
            or source.get("needs_review")
            or source.get("review_reasons")
            or source.get("standard_no") != citation.standard_no
            or source.get("page_start") != int(citation.pages.split("-")[0])
            or source.get("page_end") != int(citation.pages.split("-")[-1])
        ):
            continue
        basis = dict(
            source, kind="table", issues=[], pages=citation.pages, excerpt=source.get("text", "")
        )
        measure = compute(
            item,
            request.project_facts,
            plan["report_type"],
            plan["as_of"],
            basis,
            record_source=item.get("measurement_source", ""),
        )
        if not measure:
            continue
        quoted = normalize(citation.quote).strip("|")
        if (
            normalize(citation.locator) != measure["locator"]
            or not quoted.startswith(measure["row_key"] + "|")
            or not any(
                quoted == normalize(s).strip("|") for s in source["text"].splitlines() if "|" in s
            )
        ):
            errors.append("引用表行与本岗位工时或物质条件不一致，请摘录完整对应行")
            continue
        result = measure
        if not re.search(
            r"(?<![\d.])" + re.escape(measure["value"] + normalize(measure["unit"])), fact
        ) or normalize(measure["record"]) not in normalize(finding.fact_source):
            errors.append("分项事实或出处与单项计算采用的检测记录不一致")
        if not re.search(
            r"(?<![\d.])" + re.escape(measure["limit"]) + r"(?![\d.])", normalize(citation.quote)
        ):
            errors.append("请引用包含目标限值的完整对应表行")
        high = measure["result"] == "above"
        low = measure["result"] == "below"
        if (
            (high and re.search(r"低于|未超|不超|(?<![不未])(?:达标|合格|符合)", body))
            or (not high and re.search(r"(?<!未)(?<!不)(?:超过|超标|超限)|(?<!不)高于", body))
            or (not low and "低于" in body)
            or ((low or high) and re.search("(?<![不小大])等于", body))
        ):
            errors.append("所写大小关系与已核表行及项目实测值矛盾")
    if verdict and item["kind"] == "limit" and not result:
        errors.append("尚未建立同岗位、同指标、同工时及同单位的可比关系")
    return {
        "issues": list(dict.fromkeys(errors)),
        "measurement": result,
        "definitive_claim": verdict,
    }
