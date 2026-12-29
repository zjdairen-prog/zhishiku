"""Extract attributed project leads, never decide exposure or compliance here.

Work on source substrings, without normalising the quotation or inventing
units. Lists are observations in one excerpt, not a Cartesian join. Downstream
code must resolve the identity, provenance and scope of each observation.
"""

from __future__ import annotations

import re

from occupational_health.services.reporting.planning import (
    _CHEMICAL_NAME,
    _CHEMICALS,
    _INDUSTRY,
    _PROCESS,
    ETHANOL_ALIAS,
)

_KINDS = {
    "feasibility": r"可行性研究|可研",
    "design": r"(?:初步|施工图|工程|通风|职业病防护设施)?设计(?:方案|文件|图|说明|书)?",
    "measurement": r"(?:检测|测量|监测)(?:报告|记录|结果表)",
    "sds": r"(?<![a-z])m?sds(?![a-z])|安全技术说明书|安全数据表",
    "equipment": r"设备(?:明细|清单|一览|台账|表)|设备设施清单",
    "survey": r"现场(?:调查|记录|勘查|检查|踏勘|核查)|职业卫生调查",
}


def classify(name: str, text: str) -> str:
    """Prefer a specific file name/title over mentions of other documents."""
    for title in (re.split(r"[/\\]", name)[-1], text.strip().split("\n", 1)[0][:90]):
        if re.search(r"未提供|缺少|未取得|待补|资料来源|根据|参考", title):
            continue
        matches = [key for key, pat in _KINDS.items() if re.search(pat, title, re.I)]
        if len(matches) == 1:
            return matches[0]
    sample = text[:2500]
    signals = {
        "equipment": (r"设备名称", r"数量|台数|规格型号"),
        "measurement": (r"实测值|检测结果|测量结果", r"采样|检测点|测点|检测项目"),
        "sds": (r"CAS\s*(?:号|No\.?)?", r"含量|组分|成分|危险性"),
    }
    hits = [k for k, pair in signals.items() if all(re.search(p, sample, re.I) for p in pair)]
    return hits[0] if len(hits) == 1 else "unknown"


# Structured tables and prose share the same record. Only a *new* named job
# or a new row breaks the record, so a result in a following sentence keeps
# the context of the preceding shift and operating conditions.
_JOB_LABEL = r"(?:接触岗位|作业岗位|岗位(?:名称)?|工种|岗位工种)"
_WORD = r"[\u4e00-\u9fffA-Za-z0-9_-]"
_NEW_JOB = re.compile(
    rf"(?<=[;；。！？,，])(?=\s*(?:{_JOB_LABEL}\s*[:：]|{_WORD}{{1,16}}岗位(?!名称)))"
)
_EXPLICIT_JOB = re.compile(rf"({_WORD}{{1,24}}(?:、{_WORD}{{1,12}}){{0,12}})岗位(?!名称|清单|说明)")
_WORKER = re.compile(
    r"(?:喷漆|喷涂|清洗|电焊|焊接|打磨|机修|装卸|上料|投料|包装|车床|磨床|检测|配料)"
    r"工(?!序|艺|作|况|位|时|程|业|种|厂)"
)
_GENERIC_JOBS = set(
    "各 各个 全部 所有 两个 不同 其他 部分 同一 另一 相邻 固定 流动 该 本 接触 作业 "
    "所在 检测 调查 评价 多 邻近 另一个 另一处 相同 目标 上述 工作 固定工作 生产工作".split()
)
_LABELS = {
    "job": _JOB_LABEL,
    "location": r"车间|区域|安装位置|位置|地点|所在车间|生产车间|作业场所|项目所在地|厂址",
    "process": r"工艺(?:流程|名称)?|生产工艺|工序(?:名称)?|作业内容",
    "industry": r"(?:所属)?行业(?:类别)?",
    "project_name": r"(?:建设)?项目名称|工程名称",
    "scope": r"项目范围|建设内容|建设性质|评价范围|项目性质|利旧内容",
    "scale": r"建设规模|生产规模|年产量|设计产能|产能",
    "material": r"(?:主要)?(?:原辅材料|原材料|原料|物料|辅料|产品|化学品|商品|材料)(?:名称|名)?",
    "equipment": r"(?:主要|生产)?设备(?:名称|名)?|设施设备",
    "quantity": r"数量|设备数量|台数",
    "model": r"型号|规格型号|设备型号",
    "control": r"(?:职业病|工程)?防护(?:设施|措施|设备)|通风设施|除尘设施",
    "ppe": r"个[人体]防护(?:用品|装备)?|劳保用品|PPE",
    "hazard": r"(?:职业病)?危害因素(?:名称)?|检测项目|检测因素|测定项目|因素名称",
    "ingredient": r"组分|(?:主要|化学)?成分(?:名称)?|组分名称|物质名称|化学名称",
    "content": r"(?:质量)?含量|百分含量|质量分数",
    "property": r"危险性(?:概述|类别)?|危害特性|危险特性|健康危害",
    "point": r"(?:采样|检测|测量)点(?:位|编号|名称)?|测点(?:编号|名称)?|点位",
    "sample": r"样品编号|样品号|样本编号|采样编号|样品编码",
    "sampling": r"采样(?:方式|类型|方法)",
    "condition": r"(?:生产|作业|运行|检测|采样)?工况|生产负荷|负荷率",
    "operation": r"操作方式|作业方式|运行方式|操作内容",
    "status": r"运行状态|设施状态|使用状态|现场情况|状态",
    "metric": r"(?:评价|检测|测量)?指标(?:名称)?",
    "phase": r"物态|物理状态|存在形态|形态",
    "unit": r"计量单位|结果单位|单位",
    "parameter": r"(?:设备|设计|运行|技术)?参数",
}
_LABEL = re.compile(
    r"^(?:" + "|".join(f"(?P<{k}>{v})" for k, v in _LABELS.items()) + r")\s*[:：=]\s*",
    re.I,
)
# Only match additional terms in columns in which they have meaning.
_SUBFIELDS = {
    "equipment": ("control", "ppe"),
    "scope": ("industry", "equipment", "control", "process"),
    "ingredient": ("cas",),
    "project_name": ("industry", "scope"),
    "hazard": ("noise_type",),
    "status": ("scope",),
    "operation": ("process",),
}
_LIST_FIELDS = {"job", "control", "ppe", "equipment", "hazard", "ingredient", "material"}
_MISSING = re.compile(
    r"未(?:提供|列明|明确|检测|测量|说明|核实|查明|知|记载|填写|记录|报告|取得|给出)|"
    r"不(?:详|明|确定|清楚)|待(?:查|测|核|补|定|确认)|暂缺|尚缺|缺(?:少|失|乏)|无资料|暂无数据"
)
_ABSENT = re.compile(
    r"没有|不存在|不含|未含|未检出|不涉及|不使用|不接触|不产生|已拆除|已取消|"
    r"未(?:安装|设(?:置)?|配(?:备|置)?|使用|接触|发现|见|佩戴|采用|启用|含有)|"
    r"无(?!机|纺|缝|线|关|法|效|资料)|取消|不再"
)
_PROPOSED = re.compile(r"拟(?:建|设|用|采|装|增|配|安|改|投|沿)|计划|预计|设计|预测|类比|建议|应设")
_SIMULATION = re.compile(r"假设|示例|模拟|样例|演示|试算|假定|举例")
_ADVERSE = re.compile(
    r"非正常(?:生产|运行|工况)?|异常|停机|停运|停产|损坏|失效|未运行|未开启|未开机"
)
_MULTI = "同一记录涉及多个岗位，须分别核对岗位、工况和结果"
_HAZARD = (
    rf"(?<![邻对间联苯烷酰酯醛醇醚硅磷]){_CHEMICAL_NAME}"
    r"(?![一二三四五六]?(?:甲酸|酯|醚|醇|酰|磺酸|磷酸|丙烯|氯化物|胺|醛|酮))"
    r"|噪声|高温|高频电磁场|手传振动|全身振动|紫外辐射|"
    r"(?:其他|生产性|木|矽|煤|金属|水泥|石棉|棉|可吸入|呼吸性)?粉尘|"
    r"木尘|矽尘|煤尘|棉尘|电焊烟尘|砂轮磨尘"
)
_TIME = (
    r"(?:[0-9]{1,3}(?:\.[0-9]{1,6})?|十[一二三四五六]?|[一二三四五六七八九])"
    r"\s*(?:小时|分钟|h|min)"
)
_UNITS = (
    r"(?:dB\s*[（(]\s*A\s*[）)]|dB|(?:[μµum]?g)\s*[/／]\s*m\s*(?:³|\^?3)|"
    r"mg·m(?:⁻³|-3)|ppm|mg/L|mm/s|m/s(?:²|2)?|℃|°C|lx)"
)
_VALUE = re.compile(
    rf"(?<![\d.+-])(?:[<>≤≥≈]\s*)?\d{{1,6}}(?:\.\d+)?\s*{_UNITS}(?![A-Za-z0-9/])", re.I
)
_OBS = re.compile(r"实测|检测值|测量值|测得|检测结果|测量结果|测定结果|检测浓度|检测数据")
_LIMIT = re.compile(r"限值|标准值|参考值|允许值|目标值|检出限|定量限|要求值|设计值")
_QUALIFIED = re.compile(
    r"[<>≤≥≈±~～至]|未检出|约|范围|均值以下|低于|高于|大于|小于|超过|接近|"
    r"\d\s*[-—+－～]\s*\d|[-+]\s*\d+(?:[.]\d+)?\s*(?:dB|[μµum]?g)"
)
_METRIC = (
    r"(?:\d{1,2}\s*(?:h|小时|min|分钟)\s*)?(?:等效(?:连续)?(?:A计权|A)?声级|"
    r"时间加权平均(?:浓度|值)?|短时间接触浓度|TWA)|"
    r"PC[-－]?(?:TWA|STEL)|C[-－]?(?:TWA|STEL)|L(?:EX|Aeq)(?:[，,]\s*\d+\s*h)?|MAC"
)
_SPECS = {
    "industry": _INDUSTRY,
    "scope": r"技术改造|改扩建|技改|改建|扩建|新建|迁建|利旧|沿用|依托|新增",
    "scale": r"年产(?:量|能)?(?:为|约)?\s*[\d.]+(?:万|千)?(?:套|件|台|吨|平方米|t|m²)",
    "process": _PROCESS + r"|织布|纺纱|上料|配料|调漆|烘干|检修|机修|抛丸|车削|装配|包装",
    "material": (
        r"(?:[A-Za-z0-9-]{1,20}[型号])?"
        r"(?:稀释剂|清洗剂|固化剂|油漆|涂料|底漆|面漆|胶黏剂|胶粘剂|溶剂|焊条|焊丝)"
        r"(?:(?!(?i:m?sds))[A-Za-z0-9-]{1,20}[型号]?|[（(][A-Za-z0-9-]{1,20}[型号]?[）)])?"
    ),
    "equipment": r"喷漆房|喷漆柜|喷枪|打磨机|砂光机|切割机|清洗机|焊机|车床|空压机|织布机",
    "control": (
        r"局部排风(?:系统|装置)?|全面通风|机械通风|自然通风|排风(?:管道|机|罩|系统|装置)|"
        r"通风(?:系统|设施|柜|机)|吸风罩|集气罩|集尘罩|除尘(?:器|系统|装置|设施)|"
        r"布袋除尘器|净化装置|隔声(?:罩|屏障|间)|消声器|密闭(?:装置|罩)|水帘柜|减振垫"
    ),
    "ppe": r"防毒面具|防毒口罩|防尘口罩|呼吸器|防护口罩|防护眼镜|防护服|防护手套|耳塞|耳罩",
    "hazard": _HAZARD,
    "noise_type": r"非稳态噪声|稳态噪声|脉冲噪声",
    "phase": r"蒸气态|气态|气溶胶|液态|固态",
    "cas": r"(?<![\d-])\d{2,7}-\d{2}-\d(?![\d-])",
    "property": r"易燃(?:液体|气体|固体)?|易爆|腐蚀性|刺激性|急性毒性|吸入有害|致敏|皮肤刺激",
    "point": r"(?:采样点|检测点|测点|点位)(?:编号)?\s*[:：=为]?\s*([A-Za-z0-9_-]+)",
    "sample": r"(?:样品|样本|采样)(?:编号|号)\s*[:：=为]?\s*([A-Za-z0-9_-]+)",
    "sampling": r"个体采样|定点采样|个体检测|个体测量|定点检测|整班采样|短时采样",
    "condition": (
        r"正常(?:生产|运行|工况)|试运行|满负荷|"
        r"(?:生产)?负荷(?:为|率|约|[:：])?\s*\d+(?:\.\d+)?\s*[%％]"
    ),
    "operation": r"手动|手工|自动化?|半自动|人工|连续作业|间歇作业|巡检|轮岗|三班倒|两班倒|倒班",
    "metric": _METRIC,
    "week": (
        r"(?:每周|一周|周工作|周工作天数|每周工作天数)\s*(?:工作|出勤|上班)?"
        r"\s*[:：为]?\s*([一二三四五六七1-7]\s*[天日d])"
    ),
    "shift": (
        r"(?:每天|每日|每班|班次|日工作|班次时长|工作时间|工时)\s*(?:工作|上班|作业)?"
        rf"(?:时长|时间)?\s*[:：为]?\s*({_TIME})"
    ),
    "exposure": rf"(?:接触|暴露)(?:{_HAZARD})?(?:时间|时长)?\s*[:：为]?\s*({_TIME})",
    "date": r"(?<!\d)(?:19|20)\d{2}[-./年]\d{1,2}[-./月]\d{1,2}日?(?!\d)",
    "parameter": (
        r"(?:风速|风量|功率|压力|转速|温度|处理能力|换气次数|净化效率|排风量|生产能力)"
        r"\s*[:：为约=]?\s*\d+(?:\.\d+)?\s*(?:m[³3]/h|m/s|米/秒|kW|MPa|Pa|r/min|℃|°C|%|次/h|t/h)"
    ),
    "quantity": r"(?<!\d)\d{1,9}\s*(?:台|套|组|座)(?!班)",
}
_PATTERNS = {k: re.compile(v, re.I) for k, v in _SPECS.items()}


def _records(text: str):
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        start = 0
        for boundary in _NEW_JOB.finditer(line):
            previous = line[start : boundary.start()]
            if _EXPLICIT_JOB.search(previous) or re.search(rf"{_JOB_LABEL}\s*[:：=]", previous):
                yield previous.strip()
                start = boundary.start()
        yield line[start:].strip()


def _natural_jobs(part: str) -> list[str]:
    jobs = []
    names = re.sub(r"岗位[和与及、](?=.{1,16}岗位)", "、", part)
    for match in _EXPLICIT_JOB.finditer(names):
        if _ABSENT.search(match[1]) or _MISSING.search(match[1]):
            continue
        head = re.split(
            r"(?:车间|工段|工序|企业|公司|现场调查|现场|发现|项目|工厂|厂|岗位|"
            r"来自|其中|涉及|设有|在|为|对)",
            match[1],
        )[-1]
        head = head.removeprefix("有").removeprefix("的")
        for name in re.split("[、和与及]", head):
            if name and name not in _GENERIC_JOBS and not name.endswith("固定"):
                jobs.append(name)
    if not jobs:
        for m in _WORKER.finditer(part):
            before = part[max(0, m.start() - 12) : m.start()]
            if not _ABSENT.search(before) and not _MISSING.search(before):
                jobs.append(m[0])
    return jobs


# A limit or reference value can share a row with a real result. Require its
# own local measurement label and never bind a unit from a neighbouring column.
def _numbers(part: str, kind: str, add, warnings: list[str]) -> None:
    if _QUALIFIED.search(part) and (_OBS.search(part) or _VALUE.search(part)):
        warnings.append("结果含限定符或区间，不作单值比较")
        return
    for m in _VALUE.finditer(part):
        before = part[max(m.start() - 60, 0) : m.start()]
        if _LIMIT.search(before):
            add("reference", m[0])
        elif _OBS.search(before) or (
            kind == "measurement"
            and _METRIC_IN_TEXT.search(before)
            and not re.search(r"PC[-－]?(?:TWA|STEL)|MAC", before, re.I)
        ):
            if _OBS.search(before) or not re.search(r"标准|要求|应当|应为", before):
                add("result", m[0])
    if _OBS.search(part) and re.search(r"[:：=为]\s*[\d.]+\s*$", part) and not _VALUE.search(part):
        warnings.append("实测值与单位分离或未标单位，须对照原表头核实")


_METRIC_IN_TEXT = re.compile(_METRIC, re.I)


def _extract_record(quote: str, kind: str) -> dict:
    fields: dict[str, list[str]] = {}
    warnings: list[str] = []

    def add(key, value):
        value = value.strip()
        if key == "hazard" and re.fullmatch(r"ethanol|etoh|ethyl\s+alcohol", value, re.I):
            value = "乙醇"
        if value and value not in fields.setdefault(key, []):
            fields[key].append(value)

    clauses = re.split(r"[，,。；;！？|]|但(?:是)?|而是|实际改用", quote)
    for clause in clauses:
        part = clause.strip()
        if not part:
            continue
        label = _LABEL.match(part)
        key = label.lastgroup if label else ""
        value = part[label.end() :].strip() if label else part
        if not key:
            for job in _natural_jobs(part):
                add("job", job)
        missing = _MISSING.search(value)
        if missing or value in {"", "-", "—", "无数据", "/", "不适用"}:
            add("status", missing[0] if missing else value)
            warnings.append("原文有未提供、未确认或不适用信息，须查明资料缺口")
            continue
        absent = _ABSENT.search(value)
        if absent:
            add("status", absent[0])
            warnings.append("含明确否定或未检出表述，须核实否定对象和适用工况")
        if adverse := _ADVERSE.search(value):
            add("status", adverse[0])
            warnings.append("发现异常工况或停用记录，须核对时段及影响")
        if key and not absent:
            for name in re.split(r"[、和]", value) if key in _LIST_FIELDS else [value]:
                name = name.strip()
                if key == "job":
                    name = name.removesuffix("岗位")
                    if name in _GENERIC_JOBS:
                        continue
                if key == "hazard" and _PATTERNS["noise_type"].fullmatch(name):
                    name = "噪声"
                add(key, name)
                if key == "ingredient":
                    # Keep the whole name. A known substance mentioned inside
                    # a different chemical name is not a separate ingredient.
                    substance = re.split(r"[（(]\s*(?i:CAS)|\s+|含量", name, maxsplit=1)[0]
                    if re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9-]{1,40}", substance):
                        add("hazard", substance)
                    if substance not in _CHEMICALS:
                        warnings.append("成分名称须与 CAS 号和原文核实，另查适用标准")
        elif key and absent and key in _LIST_FIELDS:
            name = value[absent.end() :].strip()
            if name:
                add("absent_" + key, name)
        # Do not infer an operating process, chemical or control merely from
        # the title of an equipment entry, product, place or station.
        if not key and (location := re.search(r"([\u4e00-\u9fffA-Za-z0-9_-]{1,10}车间)", part)):
            site = re.split("在|于|来自|企业|厂|原", location[1])[-1]
            if site != "车间":
                add("location", site)
        for field in _SUBFIELDS.get(key, ()) if key else _PATTERNS:
            for m in _PATTERNS[field].finditer(value):
                if (
                    field == "cas"
                    and _PATTERNS["date"].fullmatch(m[0])
                    and not re.search("CAS", part, re.I)
                ):
                    continue
                if field == "date" and re.search("CAS", part, re.I):
                    continue
                if absent and m.start() >= absent.start():
                    if field in _LIST_FIELDS:
                        add("absent_" + field, m[0])
                    continue
                if field == "hazard" and kind == "sds" and _LIMIT.search(part):
                    continue
                if field == "condition" and _ADVERSE.search(part):
                    continue
                if (
                    field == "hazard"
                    and m[0] in {"苯", "甲苯", "甲醇", "乙醇"}
                    and re.search(
                        r"(?:聚|异丙|叔丁|二甲|氨基|羟基|乙二|丙二)$",
                        value[max(0, m.start() - 3) : m.start()],
                    )
                ):
                    continue
                add(field, m[1] if m.lastindex else m[0])
        if key in {"", "ingredient"} and kind == "sds":
            if pct := re.search(
                r"(?<![\d.])\d{1,3}(?:\.\d+)?(?:\s*[-~～至]\s*\d{1,3}(?:\.\d+)?)?\s*[%％]", part
            ):
                add("content", pct[0])
        if not key and not absent:
            _numbers(part, kind, add, warnings)
    if kind == "sds" and not fields.get("absent_hazard") and not _LIMIT.search(quote):
        if "64-17-5" in fields.get("cas", []):
            if fields.get("hazard") and "乙醇" not in fields["hazard"]:
                warnings.append("CAS 64-17-5 与物质名称有差异，回查 SDS 原文后再关联")
            else:
                add("hazard", "乙醇")
        elif not fields.get("hazard") and re.search(ETHANOL_ALIAS, quote, re.I):
            warnings.append("酒精或英文别名仅作查询线索，请核对产品身份、CAS 号和变性剂")
    if len(fields.get("job", [])) > 1:
        warnings.append(_MULTI)
    if len(fields.get("cas", [])) > 1 or ("cas" in fields and len(fields.get("hazard", [])) > 1):
        warnings.append("多个物质或 CAS 号共用一条记录，须根据原表逐行配对")
    proposed = _PROPOSED.search(quote)
    if proposed:
        add("status", proposed[0])
    simulated = _SIMULATION.search(quote)
    if simulated:
        add("status", simulated[0])
        warnings.append("含模拟或示例文字，不作现场实测依据")
    if "result" in fields:
        reasons = []
        if kind in {"design", "feasibility", "sds", "equipment"} or proposed or simulated:
            reasons.append("设计、计划、示例或产品说明中的数值不能作为现场实测结果")
        if any(len(fields.get(k, [])) > 1 for k in ("job", "hazard", "point", "sample", "result")):
            reasons.append("实测值对应关系不唯一，须按岗位、因素和检测点拆分")
        if _ADVERSE.search(quote) or "absent_hazard" in fields:
            reasons.append("工况或被测因素需确认，暂不采用实测值")
        if _MISSING.search(quote) or re.search("未检出|邻近岗位|另[一个]|其他岗位", quote):
            reasons.append("记录存在缺失、未检出或其他岗位信息，暂不采用实测值")
        if reasons:
            fields.pop("result")
            warnings.extend(reasons)
    return {"quote": quote, "fields": fields, "warnings": list(dict.fromkeys(warnings))}


def extract(text: str, kind: str) -> list[dict]:
    """Preserve unrecognised rows too, so the caller can flag them for review."""
    return [_extract_record(record, kind) for record in _records(text)]
