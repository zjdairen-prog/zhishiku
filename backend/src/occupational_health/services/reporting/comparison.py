"""Bounded comparisons of reported, already-normalized measurements with checked rows."""

import re
import unicodedata
from decimal import Decimal

from occupational_health.services.reporting.planning import _CHEMICAL_NAME
from occupational_health.services.reporting.verified import FOCUSED_ON

_NUMBER = r"(?:0|[1-9]\d{0,4})(?:\.\d{1,4})?"
_REPORT = (
    r"(?:噪声|职业病危害因素|职业卫生|现场)?(?:检测|测量)(?:报告|记录)(?:第\d+页|编号[A-Za-z0-9-]+)"
)
# Report qualifiers may be present in a caption rather than in the result row.
# Issuing earplugs alone says nothing about whether attenuation was subtracted.
_ATTENUATED = (
    r"(?<!未)(?<!不)(?:佩戴|戴上|使用)(?:了)?(?:个[人体])?"
    r"(?:防护用品|防护装备|听力保护用品|护耳器|耳塞|耳罩)(?:之)?后|"
    r"(?<!未)(?<!不)(?:扣除|扣减|减去|减掉)(?:了)?[^。；，,;]{0,10}"
    r"(?:衰减|降噪|隔声|防护值|SNR|NRR)|"
    r"(?:衰减量|耳塞|耳罩|护耳器)(?:校正|修正|折算|衰减)后"
)
_RESTRICTED_REPORT = (
    r"仅作举例|仅供说明|仅作参考|"
    r"(?:预测|类比)(?:企业|单位|项目|数据|结果|报告|检测|样本|实测|浓度|值)|"
    r"(?:本报告|本页|本表|数据|样本|结果)(?:为|是|来自|取自|属于|仅为)(?:预测|类比)|"
    r"(?:报告|数据|结果)(?:已)?(?:被替换|被取代|禁止使用|未经审核)|"
    r"(?:初稿|草稿|未审核版|待审核版|未经审核|禁止使用本报告)|"
    r"(?:不得|禁止|不可|不能|不)(?:用于|作为)(?:正式)?(?:结果判定|达标判定|合规依据|评价依据)"
)
_STOP = (
    _ATTENUATED + "|" + _RESTRICTED_REPORT + "|"
    r"预[计测]|拟建|设计|类比|假设|示例|样例|举例|模拟|推算|估计|理论|练习|参考值|"
    r"未|无效|缺失|待补|不确定|不代表|异常|非正常|停机|试算|修正前|佩戴后|"
    r"降噪后|耳塞后|估算|换算前|可能|疑似|分别|加班|不足|约为|假定|外推|"
    r"工位|测点|旁站|另一|他人|他岗|邻岗|对照组|换班|不同班|其他班|夜班|"
    r"不属于|并非|没有|不是|未测|非实测|无实测|无个体|非个体|[<>≤≥±~～]"
)
_UNITS = r"(?i:dB(?:\(A\))?|(?:m|μ|u)?g/m3|ppm)"


def normalize(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))


def _one(pattern: str, record: str):
    entries = re.findall(pattern, record)
    return entries[0] if len(entries) == 1 else ""


def _verified_page(item, source, as_of):
    """Reopen an importer-created row, even when no signed review was supplied."""
    from uuid import UUID

    from occupational_health.services.reporting.checked_limits import check_limit, native_location
    from occupational_health.services.reporting.checked_sections import read_published

    if (
        not as_of
        or as_of > FOCUSED_ON
        or source.get("is_edited")
        or source.get("needs_review")
        or source.get("review_reasons")
    ):
        return False
    key = item["id"]
    digest, page, tid = native_location(key)
    if source.get("pages") != str(page) or not source.get("excerpt"):
        return False
    try:
        cid = str(UUID(str(source.get("chunk_id") or source.get("id"))))
    except ValueError:
        return False

    def reader(h, p, day, *, chunk_id):
        if (h, p, day, chunk_id) == (digest, page, as_of, cid):
            yield from read_published(h, p, day, chunk_id=cid, native_id=tid)

    return bool(check_limit(item, dict(source, chunk_id=cid), as_of, reader))


def compute(
    item: dict, project: str, stage: str, as_of: str, source: dict, *, record_source: str = ""
) -> dict | None:
    """Never compute a new exposure metric or use a single figure as an overall grade."""
    if (
        stage != "现状评价"
        or not as_of
        or item["id"] not in {"noise_limit", "toluene_limit", "methanol_limit"}
    ):
        return None
    if source.get("kind") != "table" or item.get("missing_facts"):
        return None
    native = not source.get("correction")
    if native and not _verified_page(item, source, as_of):
        return None
    if (source.get("version_check") or {}).get("status") != "eligible" or any(
        issue
        not in {
            "需按原表核实目标行、列名、条件、单位与表注",
            "限值须对照原件确认适用前提、指标和单位",
        }
        for issue in source["issues"]
    ):
        return None
    # One job, one sourced result, one operating condition. Free text spanning
    # multiple records must be split before attempting a comparison.
    record = normalize(project)
    ref = record_source or _one(_REPORT, record)
    if (
        not ref
        or len(record) > 450
        or as_of > FOCUSED_ON
        or re.search(_STOP, record)
        or not re.search("正常生产|正常运行|正常工况", record)
        or len(re.findall("岗", record)) != 1
        or not re.search(r"[\u4e00-\u9fffA-Za-z0-9]岗位", record)
        or len(re.findall("实测", record)) != 1
        or len(re.findall(_UNITS, record)) != 1
        or len(re.findall("报告|记录|第[0-9]+页", record)) > 2
        or "、" in record
        or re.search(
            "其他班次|另有|岗位.{0,12}和.{0,6}工人|换岗|轮岗|另一个|另一|隔壁|临时|应急|检修|混合",
            record,
        )
    ):
        return None
    daily = _one(r"(?:每天|每日|每班)(?:工作|工作时间)?([0-9]+(?:\.[0-9]+)?)(?:小时|h)", record)
    weekly = _one(r"每周(?:工作)?([1-7])(?:天|日|d)", record)
    exposure = _one(r"(?:接触|暴露)(?:时间|时长)?(?:为)?([0-9]+(?:\.[0-9]+)?)(?:小时|h)", record)
    if not daily or not weekly or not exposure or not 0 < Decimal(exposure) <= Decimal(daily) <= 24:
        return None
    lines = [
        normalize(line).strip("|").split("|")
        for line in source.get("excerpt", "").splitlines()
        if "|" in line and not re.fullmatch(r"[\s|:-]+", line)
    ]
    if not lines or any("待核" in "".join(line) for line in lines):
        return None
    if item["id"] == "noise_limit":
        if (
            source["standard_no"] != "GBZ 2.2-2007"
            or source["pages"] != "8"
            or "表9工作场所噪声职业接触限值" not in normalize(source["excerpt"])
        ):
            return None
        if (
            "脉冲" in record
            or "峰值" in record
            or "非稳态噪声" not in record
            or ("噪声" not in ref and not record_source)
            or lines[0] != ["接触时间", "接触限值[dB(A)]", "备注"]
        ):
            return None
        period = "40" if weekly != "5" else "8"
        metric_pattern = rf"(?<![\d.]){period}(?:小时|h)等效(?:连续)?(?:A计权|A)?声级"
        value = _one(
            rf"(?:实测{metric_pattern}|{metric_pattern}实测值?)(?:为|:|=)?({_NUMBER})dB\(A\)(?![/\w])",
            record,
        )
        condition = (
            "≠5d/w" if weekly != "5" else ("5d/w,=8h/d" if Decimal(daily) == 8 else "5d/w,≠8h/d")
        )
        targets = [
            r
            for r in lines[1:]
            if len(r) == 3 and r[0] == condition and period + "h等效声级" in r[2]
        ]
        if not value or len(targets) != 1 or targets[0][1] != "85" or not 0 < Decimal(value) < 200:
            return None
        metric = period + " h 等效声级"
        unit = "dB(A)"
        limit = targets[0][1]
        locator = "表9"
        row_key = condition
    else:
        subject = item["subject"]
        if (
            source["standard_no"] != "GBZ 2.1-2019"
            or (not native and source["pages"] != "15-16")
            or not normalize(source["excerpt"]).startswith("表1(")
        ):
            return None
        if (
            weekly != "5"
            or Decimal(daily) != 8
            or Decimal(exposure) != 8
            or "个体采样" not in record
            or "蒸气态" not in record
            or "实测" not in record
            or "短时间" in record
            or "15min" in record
        ):
            return None
        if set(re.findall(_CHEMICAL_NAME, record)) != {subject} or any(
            c.get("active") for c in item.get("amendments", [])
        ):
            return None
        num, cas, expected = {"甲苯": ("136", "108-88-3", "50"), "甲醇": ("138", "67-56-1", "25")}[
            subject
        ]
        rows = [r for r in lines if len(r) == 9 and r[0] == num and r[1] == subject and r[3] == cas]
        if (
            len(lines) < 3
            or len(rows) != 1
            or len(lines[0]) != 9
            or lines[0][5] != "OELsmg/m3"
            or lines[1][4:7] != ["MAC", "PC-TWA", "PC-STEL"]
            or rows[0][5] != expected
        ):
            return None
        metric_pattern = r"(?:8h时间加权平均浓度|8hTWA|C-TWA|CTWA)"
        value = _one(
            rf"{subject}(?:实测{metric_pattern}|{metric_pattern}实测值?)"
            rf"(?:为|:|=)?({_NUMBER})mg/m3(?![/\w])",
            record,
        )
        if not value or Decimal(value) <= 0:
            return None
        limit = rows[0][5]
        metric = subject + " 8 h 时间加权平均浓度与 PC-TWA"
        unit = "mg/m³"
        locator = "表1"
        row_key = num + "|" + subject
    delta = Decimal(value) - Decimal(limit)
    direction = "高于" if delta > 0 else "等于" if delta == 0 else "低于"
    return dict(
        result="above" if delta > 0 else "equal" if delta == 0 else "below",
        indicator=metric,
        record=ref,
        locator=locator,
        row_key=row_key,
        unit=unit,
        value=value,
        limit=limit,
        difference=str(delta),
        comparison=f"对照{metric}，报告值 {value} {unit} {direction}表列限值 {limit} {unit}。",
        scope="仅比较本岗位该指标。复核检测代表性、测量条件、表注和原件，不据此判定其他指标、防护效果或整岗合格。",
    )
