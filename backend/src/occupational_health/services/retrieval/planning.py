"""Bounded, local decomposition of occupational hygiene questions.

Only query terms and domain synonyms are used here. The planner has no access to
document ids, evidence labels or search results. The original query always runs.
"""

from __future__ import annotations

import re

from occupational_health.services.retrieval.engineering import engineering_tasks
from occupational_health.services.retrieval.methods import non_chemical
from occupational_health.services.retrieval.ranking import compact
from occupational_health.services.retrieval.terms import CAS, LIMIT, STANDARD, cas_numbers

# The number of *displayed passages* must not determine which questions are asked.
MAX_TOPICS = 24

# Split the action from its object before interpreting a list. For example,
# "苯和甲苯在空气中的采样" and "空气中苯和甲苯的采样" share the same two subjects.
_NAME = re.compile(r"[\u4e00-\u9fff]{1,12}")
_METHOD = re.compile(
    r"采样(?!对象|点|器|时段|时间|计划|频率)|采集|测定(?!路线|点|位置|断面)|色谱|检测方法|检测原理|"
    r"分析方法|(?:怎么|如何|怎样)测"
)
_BOUNDARY = re.compile(
    r"空气[中里](?:的)?|工作场所|工作中|岗位|工位|车间|检修班|作业的|要列|包括|报告中|"
    r"(?<!职业)(?<!时间)接触(?:到)?(?!限值|浓度)|暴露于|涉及|物质|"
    r"请查|还要查|另(?:需|外)?查|核对|对照|补充|要补|检修用|清洗用(?:的)?|使用|"
    r"需要检测|要检测|检测(?!方法|原理)|[：:]"
)
_SPLIT = re.compile(r"同时|另外|还要|以及|和(?!物)|与|、|及(?!其|时)")
_REJECT_NAME = re.compile(
    r"报告|检测|方法|采样|标准|危害|用品|设计|设施|保护|职业|焊接|装置|设备|措施|"
    r"测量|测定|评价|通风|车间|岗位|容器|限值|分级|周期|检查|色谱|二氧化硅|分析|"
    r"分时|噪声|粉尘|总尘|呼尘|样品|尘样|原理|如何|怎样|怎么|人员|工人|班组|工$|"
    r"三者|两者|空气|工艺|作业|项目|采集|检修|材料|介质|仪器|防护|接触|工种|清洗|"
    r"班前|班中|班后|班末|生物|血液|尿液|班次|时段|时间|点位|地点|日期|区域|"
    r"确定|选择|超标|超过|计算|复核|其它|上述|其中|原始|记录|哪些|什么|制订"
)
_CLAUSES = re.compile(r"[，,；;。？?！!]")
_INTENT = re.compile(r"如何|怎么|怎样|分别|哪|应|请|查|各|用什么|是多少|需要|依据|[?？]")


def _object(text: str) -> str:
    # Ignore instructions *after* a column name before looking for the last
    # exposure verb. Otherwise “对照” in the question becomes a new boundary.
    field = LIMIT.search(text)
    if field and field.start() and re.search(r"对照|核对|请查|补充", text[field.end() :]):
        text = text[: field.start()]
    name = re.sub(r"^(?:的|分别|使用|请|同时查|查|测(?!定|量))+", "", _BOUNDARY.split(text)[-1])
    name = re.split(
        r"及其|分别|的|怎么|如何|怎样|应|采用|采样|采集|测定|分析|检测|需要|用|浓度|查(?=pc|mac|限值)|"
        r"(?:要|该|需|必须|可以)(?=分别|如何|怎么|怎样|采样|采集|测定|检测)|"
        r"时间加权|短时间|最高容许|职业接触|接触限值|容许|限值|修改单|勘误|pc[-_]?|mac",
        name,
        maxsplit=1,
    )[0]
    if _NAME.fullmatch(name) and not _REJECT_NAME.search(name) and not non_chemical(name):
        return name
    return ""


def _resolve_pair(text: str) -> str:
    """Resolve only a nearby two-member list, respecting new subjects and ambiguity."""
    if not re.search("前者|后者", text):
        return text
    pair = None
    parts = re.split(r"([，,；;。？?！!])", text)
    for i in range(0, len(parts), 2):
        part = parts[i]
        if not part:
            continue
        ref = re.match(r"^(?:而|其中|再|那|对|请问)?(前者|后者)", part)
        if ref:
            if pair:
                parts[i] = pair[ref[1] == "后者"] + part[ref.end() :]
            continue
        pair = None
        # Coordination before a context verb belongs to the workplace, not the list.
        head = re.split(r"接触(?:到)?|暴露于|涉及|使用|空气中|含有", part)[-1]
        names = re.split(r"以及|和(?!物)|与|、|及(?!其|时)", head)
        if len(names) == 2:
            a, b = map(_object, names)
            if (
                a
                and b
                and a != b
                and not any(re.search("怎么|如何|检测|采样|测定", n) for n in names)
            ):
                pair = (a, b)
    return "".join(parts)


def _limit_lookup(name: str, part: str) -> str:
    field = re.search(r"时间加权平均容许浓度|短时间接触容许浓度|pc[-_]?(?:stel|twa)|mac", part)
    request = "修改单 " if "修改单" in part else ""
    return f"{name} {request}{field[0] if field else '职业接触限值'}"


def _chemicals(text: str) -> list[str]:
    """Carry one action backwards over a list, but never over a separate request."""
    if "采样器" in text:
        return []
    # Keep an introductory 空气中. Remove the same context *after* the analytes.
    text = re.sub(r"(?<=[\u4e00-\u9fff])在(?:工作场所)?空气[中里]", "", text)
    text = re.sub(
        r"[,，](?=(?:两者|三者|二者|各自|分别)?的?(?:空气中?)?(?:采样|采集|分析方法|测定方法))",
        "的",
        text,
    )
    result = []
    methods = []
    active = []
    families = set()
    for part in _CLAUSES.split(text):
        # A leading verb can govern the whole list ("分别测定空气中的甲和乙").
        part = re.sub(
            r"^(?:请|怎么|如何|怎样|分别|各自)*(?:测定|采集|检测|测)"
            r"((?:工作场所)?空气[中里](?:的)?[^？?]+)$",
            r"\1的测定方法",
            part,
        )
        pending = []
        if not re.match(r"^(?:两者|三者|上述物质|各自)", part):
            active = []
        for piece in _SPLIT.split(part):
            if not piece:
                continue
            name = _object(piece)
            limit = bool(LIMIT.search(piece) or "修改单" in piece)
            method = bool(_METHOD.search(piece))
            if name and "及其化合物" in piece:
                families.add(name)
            if "噪声" in piece:
                # Noise has a separate limits table, but may share the verb.
                if limit:
                    result.extend(_limit_lookup(n, piece) for n in pending)
                    pending.clear()
                active = []
                continue
            reuse = (
                active
                and not name
                and re.match(
                    r"^(?:两者|三者|上述物质|各自|职业接触|时间加权|限值|pc-|检测方法|测定方法)",
                    piece,
                )
            )
            if not name and not reuse:
                pending.clear()
                continue
            if not (limit or method):
                if (
                    name
                    and piece.removesuffix("及其化合物").endswith(name)
                    and not re.search("怎么|如何|什么|防护|容器", piece)
                ):
                    pending.append(name)
                else:
                    pending.clear()
                continue
            # A standard title listing several analytes is normally a document lookup.
            if pending and method and not _INTENT.search(text):
                pending.clear()
                continue
            subjects = active if reuse else [*pending, name]
            for subject in subjects:
                if limit:
                    result.append(_limit_lookup(subject, piece))
                if method:
                    compound = "及其化合物" if subject in families else ""
                    procedure = "气相色谱" if "气相色谱" in piece else ""
                    methods.append(subject)
                    result.append(f"空气中{subject}{compound}的{procedure}测定原理 采集")
            active = subjects
            pending.clear()
    if "清洗" in text and re.search(r"防护|容器|防毒|压壶", text):
        # A cleaning control may have its own subject and no measurement verb.
        containers = re.findall(
            r"(?:用的?|使用|[，,。？?]|^)([\u4e00-\u9fff]{1,8}?)的?(?:清洗)?(?:容器|压壶)", text
        )
        subjects = [n for n in map(_object, containers) if n]
        if not subjects and len(set(methods)) == 1:
            subjects = methods[:1]
        for subject in subjects:
            result.append(f"{subject} 清洗 容器 防护要求")
    return result


def _workplace_tasks(text: str) -> list[str]:
    """Independent field, sampling and report tasks may share the same job context."""
    requests = []
    machine = re.search(r"采煤机|掘进机", text)
    if machine and "喷雾" in text and re.search("压力|水压", text):
        requests.append(f"{machine[0]} 内外喷雾 工作压力")
    if "采样对象" in text and re.search("呼吸性粉尘|个体粉尘|粉尘个体", text):
        site = "矿山" if re.search("矿山|煤矿|井下|采煤", text) else ""
        dust = "呼吸性粉尘" if "呼吸性粉尘" in text else "粉尘"
        requests.append(f"{site} 个体{dust} 采样对象选择")
    if re.search("运煤|输煤|运料|转运", text) and re.search("导料槽|落料|诱导风", text):
        control = "导料槽 密封 防尘" if "导料槽" in text else "落料 诱导风 防尘"
        industry = "火力发电厂" if re.search("电厂|火电|火力发电", text) else ""
        requests.append(f"{industry} 输送及转运 {control}")
    power = bool(re.search("火电|火力发电|电厂", text))
    if "水处理" in text and re.search("检测项目|检测内容|检测表|检测点|检测哪些", text):
        requests.append(("火力发电企业 " if power else "") + "水处理 职业卫生检测内容")
    if "报告" in text and "附件" in text and ("附录" in text or (power and "编制" in text)):
        requests.append(("火力发电企业 " if power else "") + "评价报告编制 资料性附件编制 附录")
    if "试运行" in text and re.search("报告|资料|简述|控评|控制效果", text):
        requests.append("控制效果评价 试运行情况 资料")
    if "主报告" in text and re.search("章节|组成|内容结构", text):
        if "预评价" in text:
            requests.append("建设项目职业病危害预评价 主报告 章节与内容")
        if re.search("控评|控制效果评价", text):
            requests.append("建设项目职业病危害控制效果评价 主报告 章节与内容")
    if "评价范围" in text and re.search("可研|可行性研究", text):
        requests.append("职业病危害预评价 评价范围 可行性研究报告")
    if re.search("类比法|类比企业|相似企业|类比对象", text):
        requests.append("职业病危害评价 类比法 选择相似企业")
    if "个人防护用品" in text and re.search("配备|选用|数量|维护", text):
        requests.append("现状评价 个人防护用品 选用 配备数量 维护")
    if "超标" in text and re.search("原因|整改", text):
        requests.append("职业病危害因素检测报告 超标原因 整改措施建议")
    if "报告" in text and re.search("签字|签署", text) and not re.search("模板|格式|样表", text):
        if "检测报告" in text and "原始记录" not in text:
            requests.append("检测报告 审核与签发 编写人 签名")
        requests.append("职业卫生技术服务 项目参与人员 报告审核人 报告 原始记录 签字")
    return requests


def _separate_questions(query: str) -> list[str]:
    """Fall back to independent sentences, never split an isolated background statement."""
    result = []
    for sentence in re.split(r"[。；;！？!?]+", query):
        part = re.sub(r"^(?:另(?:需|外)?|同时|还要|请|查(?:询)?)+", "", sentence.strip())
        if len(part) < 5 or not re.search(
            r"谁|怎么|怎样|如何|什么|在哪|哪里|哪些|要求|依据|多少|限值|方法|周期|"
            r"PC[-_ ]?(?:TWA|STEL)",
            part,
            re.I,
        ):
            continue
        if re.match(r"^(?:它|这项|上述|前者|后者|该项|这两|是否一样)", part):
            continue
        # A verb can precede the object. Keep the substance, including qualifiers.
        part = re.sub(r"^(?:怎么|怎样|如何)测(?:定)?(空气中.+)$", r"\1的测定方法", part)
        if "报告" in part and re.search("签字|签署", part):
            part += " 职业卫生技术服务 参与人员 报告审核人"
        result.append(part)
    return list(dict.fromkeys(result))


def _intents(text: str) -> list[str]:
    lookups = []
    if "噪声" in text or "听力保护" in text:
        if re.search(r"分时|分段|非稳态|不稳定", text) and re.search("测量|测定|检测", text):
            lookups.append("非稳态噪声 按时间段测量 声级变化")
        elif re.search(r"噪声.{0,5}(?:测量|测定|检测方法)", text):
            lookups.append("工作场所 噪声 测量方法")
        if LIMIT.search(text) and re.search(
            r"噪声[^，。？、]{0,10}限值|\d+h.{0,6}限值|(?:和|与|、)(?:接触)?限值", text
        ):
            duration = re.search(r"\d+h", text)
            lookups.append(f"噪声 {duration[0] if duration else ''} 职业接触限值")
        if "分级" in text and ("粉尘" not in text or re.search("噪声.{0,8}分级", text)):
            lookups.append("噪声作业 分级依据 接触时间 接触噪声水平")
        if "听力保护" in text:
            lookups.append("噪声风险管理 听力保护计划 制定与落实")
        if re.search(r"体检|健康检查|健康监护", text) and re.search("周期|多久|频率", text):
            lookups.append("噪声作业岗位 健康检查周期 噪声暴露")
    dusts = set(re.findall("总粉尘|呼吸性粉尘", text))
    if re.search(r"计算|怎么算|公式", text):
        for dust in sorted(dusts, key=text.index):
            lookups.append(f"{dust} 浓度计算公式")
    if "游离二氧化硅" in text:
        if "焦磷酸" in text or any(
            "游离二氧化硅" in part and _METHOD.search(part) for part in _CLAUSES.split(text)
        ):
            method = "焦磷酸法" if "焦磷酸" in text else ""
            lookups.append(f"游离二氧化硅测定 {method}原理")
        if re.search("权重|粉尘.{0,8}分级", text) or ("分级" in text and "噪声" not in text):
            lookups.append("生产性粉尘 游离二氧化硅含量 权重数")
    processes = engineering_tasks(text)
    lookups.extend(task.focus for task in processes)
    lookups.extend(_chemicals(text))
    lookups.extend(_workplace_tasks(text))
    welding = any("焊接" in task.focus or "切割" in task.focus for task in processes)
    if (
        (not welding or "自动焊" in text)
        and re.search("焊接|自动焊|电焊", text)
        and re.search("通风|排烟|抽烟", text)
    ):
        process = "半自动焊" if "半自动焊" in text else "自动焊" if "自动焊" in text else "焊接"
        lookups.append(f"焊接工艺 {process} 局部通风 排烟")
    if "电镀" in text and re.search("通风|排风|防护", text):
        lookups.append("电镀槽边 局部排风设施 设置")
    if "控制面" in text and "罩" in text:
        hood = re.search(r"密闭罩|外部罩|接受罩", text)
        lookups.append(f"{hood[0] if hood else '排风罩'} 控制面 选取")
    if "提前告知" in text and re.search("作业场所|检查", text):
        lookups.append("作业场所 职业卫生检查 提前告知")
    if "检查" in text:
        if re.search("文书|证件|文件准备", text):
            lookups.append("职业卫生监管人员 现场检查 文件准备 文书准备 证件准备")
    if "设计专篇" in text:
        if re.search("章节|目录|结构|提纲", text):
            lookups.append("职业病防护设施设计专篇 主要章节和内容")
        if re.search("焊条|焊接工艺|焊接方法", text):
            industry = "汽车制造 车身制造" if re.search(r"汽车|车身", text) else ""
            lookups.append(f"{industry} 设计专篇 焊接工艺 焊条类型")
    return lookups


def _shared_limits(query: str) -> list[str]:
    """Parse an explicit list governed by a shared field, including mixed hazards."""
    if not LIMIT.search(query) or re.search(
        "采样|测定|测量|分级|管理|体检|检测方法|修改单|防护|容器|噪声作业|控制措施|不含|不涉及|排除|未接触",
        query,
    ):
        return []
    identifiers = STANDARD.findall(query)
    if len(identifiers) > 1:
        return []
    cas = cas_numbers(query)
    if cas:
        if len(cas) < 2 or re.search("[苯醇酮酸烷尘]", query):
            return []
        return [_limit_lookup(code, query.casefold()) for code in dict.fromkeys(cas)]
    text = compact(STANDARD.sub("", query))
    if len(LIMIT.findall(text)) != 1:
        return []
    names = re.split(r"、|，|,|以及|和(?!物)|与|及(?!其)|[;；/]", text)
    names = [part for part in names if part]
    if len(names) < 2:
        return []
    result = []
    for part in names:
        part = re.sub(
            r"^(?:请问|请|查询|查|按照|依据|根据|核对|分别|同时|给出|列出|各自|各|对|的|[:：])+",
            "",
            part,
        )
        part = re.sub(
            r"(?:的|分别|各自|各|对应|是多少|为多少|请给出|给出|职业接触|接触|工作场所|容许浓度|限值|pc[-_]?twa|pc[-_]?stel|mac|oels?|[?？。])+\Z",
            "",
            part,
        )
        if not part:
            continue
        name = _object(part)
        physical = re.fullmatch(
            r"(?:工作场所|作业|岗位)?(噪声|噪音|高温(?:作业)?|紫外辐射|微波辐射|激光辐射|[\u4e00-\u9fff]{0,6}粉尘|矽尘|木尘|煤尘|电焊烟尘|石棉尘)",
            part,
        )
        if physical:
            name = physical[1].replace("噪音", "噪声").replace("高温作业", "高温")
        elif not name or name in {"苯系物", "危害因素", "有害因素"}:
            return []
        focus = _limit_lookup(name, text)
        if identifiers:
            focus = identifiers[0] + " " + focus
        result.append(focus)
    return list(dict.fromkeys(result))


def requested_topics(query: str) -> list[str]:
    """Identify all independent questions before applying the per-call work budget."""
    shared = _shared_limits(query)
    if len(shared) > 1:
        return shared
    if STANDARD.search(query) or CAS.search(query):
        return []
    text = _resolve_pair(compact(query))
    if not re.search(r"分别|各|与|及(?!其)|和|、|[，,；;。?？].+|同时|还要|并且", text):
        return []
    lookups = _intents(text)
    sentences = _separate_questions(query)
    if len(sentences) > 1:
        processes = engineering_tasks(text)
        # Preserve independent questions outside the known vocabulary even
        # when another sentence already produced multiple recognised tasks.
        for part in sentences:
            intents = _intents(_resolve_pair(compact(part)))
            if not intents:
                # A follow-up can omit the shared process name. Do not
                # spend a second slot on a property already in the plan.
                if not any(task.asks_for_property(compact(part)) for task in processes):
                    lookups.append(part)
            # Keep the original column spelling in a standalone lookup.
            elif len(intents) == 1 and re.fullmatch(
                r"[\u4e00-\u9fff]{1,12}的?PC[-_ ]?(?:TWA|STEL)", part, re.I
            ):
                lookups = [part if q == intents[0] else q for q in lookups]
    unique = list(dict.fromkeys(" ".join(q.split()) for q in lookups))
    if len(unique) < 2:
        unique = sentences
    return unique if len(unique) > 1 else []


def subqueries(query: str, top_k: int) -> list[str]:
    """One focus per available slot. The service also reports deferred topics."""
    return requested_topics(query)[:top_k] if top_k >= 2 else []
