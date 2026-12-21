"""技术文本里的数值：规范化、切分、比较。

设计要点（与题库约定一致）：

- 全角转半角，各种横线统一成 ``-``，各种波浪线统一成 ``~``；上标、下标保留，
  这样 ``1×10⁻³`` 能整体识别成科学计数，不会被拍扁成 ``1×10-3`` 之后产生歧义。
  数学减号 ``−``（U+2212）在切数值时单独保留：``34 − 30``、``106.4−104.1`` 是算式，不是范围。
- 比较符 ``≤ ≥ < > ≦ ≧ ＜ ＞`` 是数值的限定符，切进数值里：``≤70``、``≥ 85 dB``、``＞25 dBHL``。
  期望值带比较符就要求比较符一致；期望值不带比较符时只和不带比较符的数相等（严格）。
- 范围：``1.1m～1.3m``、``1.05～1.20``、``80～85 dB``、``75～＜80`` 切成一个范围，只和范围相等，
  端点不当单独的数；``10-20``（横线两侧无空格）也是范围/连写。
- “2 150”（千位空格）与“2150”是同一个数；“2~150”“2-150”是范围/连写，绝不和 2150 判等。
  表格拍平成文字时（“— 50 100 皮”这种一串数字/横线用单个空格隔开），不按千位合并。
- CAS 号（71-43-2）、标准号（GBZ 2.1-2019）、条款号（5.2.1、A.4）、日期、
  “表1/图2/第3号”里的编号都单独成类，不会被当成限值。
- 日期：“2025年5月1日”“2025 年 5 月 1 日”“2025-05-01”“2025.05.01”相等。
- 标准号：“GB 23466—2025”“GB 23466-2025”“GB23466”按（代号、编号、年份）比较。
- 多个小数点粘在一起的（0.050.03、10.70.5）和 ``--2015`` 这类单独记为“粘连”，
  只和完全相同的写法相等：既不会被当成正确值，也能被“误导值”精确抓到。
- 罗马数字等级不做 NFKC 归一：``ⅡI``（Ⅱ 后面跟一个拉丁字母 I）是坏值，
  不会被当成 Ⅲ；ASCII 的 ``III`` 与 ``Ⅲ`` 视为相同。
- 单位规范化后整体相等才算（mg/m3=mg/m³，°C=℃=° C，μ=µ=u 作前缀），不按前缀：
  “3 m”不等于“3mm”，“90 d”不等于“90 dB”。
- 上标丢失（``6×107``、``3.5×109/L``）仍按科学计数比较，但记号上标记 ``sup_lost``，单独统计。
- 不支持逗号千分位（“50,100”在中文标准里多半是两个数），逗号一律不当千分位。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

# ---------------------------------------------------------------------------
# 字符级规范化
# ---------------------------------------------------------------------------

_DASH_CHARS = (
    "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\u2e3a\u2e3b" "\ufe58\ufe63\uff0d\u2500\u2501\u30fc"
)
_TILDE_CHARS = "\uff5e\u301c\u223c\u02dc\u2053\u223d"
_SPACE_CHARS = "\u00a0\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000"
_ZERO_WIDTH = "\u200b\u200c\u200d\u2060\ufeff"
MINUS = "\u2212"


def _build_translate(*, keep_minus: bool) -> dict[int, str | None]:
    table: dict[int, str | None] = {}
    for code in range(0xFF01, 0xFF5F):  # 全角 ASCII → 半角
        table[code] = chr(code - 0xFEE0)
    for char in _DASH_CHARS:
        table[ord(char)] = "-"
    if keep_minus:
        table[ord(MINUS)] = MINUS
    for char in _TILDE_CHARS:
        table[ord(char)] = "~"
    for char in _SPACE_CHARS:
        table[ord(char)] = " "
    for char in _ZERO_WIDTH:
        table[ord(char)] = None
    table.update(
        {
            ord("\u00b5"): "\u03bc",  # µ（micro sign）→ μ
            ord("≦"): "≤",
            ord("≧"): "≥",
            ord("⩽"): "≤",
            ord("⩾"): "≥",
            ord("﹤"): "<",
            ord("﹥"): ">",
            ord("✕"): "×",
            ord("\t"): " ",
            ord("\r"): "\n",
        }
    )
    return table


_TRANSLATE = _build_translate(keep_minus=False)
_TRANSLATE_MINUS = _build_translate(keep_minus=True)
_SUPERSCRIPT_DIGITS = "⁰¹²³⁴⁵⁶⁷⁸⁹"
_SUBSCRIPT_DIGITS = "₀₁₂₃₄₅₆₇₈₉"
_SUPERSCRIPT_CHARS = _SUPERSCRIPT_DIGITS + "⁺⁻"
_FLATTEN = str.maketrans(
    _SUPERSCRIPT_DIGITS + _SUBSCRIPT_DIGITS + "⁺⁻₊₋",
    "0123456789" * 2 + "+-+-",
)
_HSPACE_RUN = re.compile(r"[ ]{2,}")
_WS = re.compile(r"\s+")
_DEGREE_SPACE = re.compile(r"°\s+(?=[CF](?![A-Za-z]))")

DASH_VALUES = {"-", "--", "---"}


def normalize_text(text: object, *, keep_minus: bool = False) -> str:
    """轻度规范化：全角→半角、横线/波浪线/空格统一、“° C”→“°C”；保留上下标与换行。

    keep_minus=True 时数学减号 − 不并入横线（切数值时用，区分算式与范围）。
    """
    if text is None:
        return ""
    value = str(text).translate(_TRANSLATE_MINUS if keep_minus else _TRANSLATE)
    value = _DEGREE_SPACE.sub("°", value)
    lines = [_HSPACE_RUN.sub(" ", line).strip() for line in value.split("\n")]
    return "\n".join(lines).strip()


def flatten_scripts(text: str) -> str:
    """上标、下标数字拍扁成普通数字（m³→m3、C₁→C1）。只用于比对名称和单位，不用于切数值。"""
    return (text or "").translate(_FLATTEN)


def match_form(text: object) -> str:
    """用于“是否包含”比对的紧凑形式：规范化、拍扁上下标、去掉所有空白、ASCII 小写。"""
    return _WS.sub("", flatten_scripts(normalize_text(text))).casefold()


def similarity_form(text: object) -> str:
    """用于字符串相似度（RAGAS）的形式：规范化、拍扁上下标、空白合一、竖线两侧统一。"""
    value = flatten_scripts(normalize_text(text))
    value = re.sub(r"\s*\|\s*", " | ", value)
    return _WS.sub(" ", value).strip().casefold()


# ---------------------------------------------------------------------------
# 单位
# ---------------------------------------------------------------------------

_UNIT_SYNONYMS = {
    "f/cm3": "f/mL",
    "f/ml": "f/mL",
    "根/cm3": "f/mL",
    "根/mL": "f/mL",
    "根/ml": "f/mL",
    "fibers/mL": "f/mL",
    "fiber/mL": "f/mL",
    "dBA": "dB(A)",
    "dB(a)": "dB(A)",
    "db(a)": "dB(A)",
    "db(A)": "dB(A)",
    "dBC": "dB(C)",
    "dB(c)": "dB(C)",
}
# 中文单位名 → 符号（表题“单位为米”、正文“400平方米”这类写法）
_CJK_UNITS = {
    "平方毫米": "mm2",
    "平方厘米": "cm2",
    "平方米": "m2",
    "立方厘米": "cm3",
    "立方米": "m3",
    "毫米": "mm",
    "厘米": "cm",
    "千米": "km",
    "公里": "km",
    "米": "m",
    "毫升": "mL",
    "升": "L",
    "微克": "μg",
    "毫克": "mg",
    "千克": "kg",
    "公斤": "kg",
    "克": "g",
    "分钟": "min",
    "小时": "h",
    "秒": "s",
    "天": "d",
    "分贝": "dB",
    "摄氏度": "°C",
    "千帕": "kPa",
    "帕": "Pa",
    "赫兹": "Hz",
    "兆赫": "MHz",
}
_CJK_UNIT_RE = re.compile("|".join(sorted(map(re.escape, _CJK_UNITS), key=len, reverse=True)))
# 数值后面紧跟这些中文量词/单位时，说明“后面是别的单位”（用于拒绝单位不一致）
_CJK_COUNTERS = (
    "个工作日",
    "工作日",
    "个月",
    "周岁",
    "个",
    "名",
    "人",
    "台",
    "次",
    "年",
    "月",
    "日",
    "周",
    "倍",
    "级",
    "层",
    "页",
    "行",
    "字",
    "项",
    "处",
    "份",
    "套",
    "件",
    "只",
    "根",
    "条",
    "张",
    "号",
    "岁",
    "度",
    "吨",
)
_CJK_UNIT_WORDS = tuple(sorted(set(_CJK_COUNTERS) | set(_CJK_UNITS), key=len, reverse=True))


def _unit_core(text: str, *, keep_spaces: bool = False) -> str:
    # NFKC：³→3、℃→°C、全角括号→半角；前后各做一次轻度规范化，处理 NFKC 产生的 − 等字符。
    value = normalize_text(unicodedata.normalize("NFKC", normalize_text(text)))
    if keep_spaces:
        # 正文/表头里保留空格当边界（“OELs mg/m3”不能变成“OELsmg/m3”），只去掉单位内部的空格。
        value = re.sub(r"\s*([/()·^])\s*", r"\1", _WS.sub(" ", value))
    else:
        value = _WS.sub("", value)
    value = value.replace("^", "")
    value = re.sub(r"[·.*]m-3(?![0-9])", "/m3", value)  # mg·m-3 → mg/m3
    value = re.sub(r"(?<![A-Za-zμ])u(?=(?:g|m|W|T|L|l|mol|s|Sv|Gy)(?![A-Za-z]))", "μ", value)
    value = re.sub(r"(?<![A-Za-z])ml(?![A-Za-z])", "mL", value)
    value = re.sub(r"/l(?![A-Za-z])", "/L", value)
    return value


def unit_key(unit: object) -> str:
    """单位的比较键：mg/m3 ≡ mg/m³ ≡ mg·m⁻³，μg ≡ µg ≡ ug，dB（A）≡ dBA，℃ ≡ °C ≡ ° C，
    根/cm³ ≡ f/mL，平方米 ≡ m²。"""
    if unit is None:
        return ""
    core = _unit_core(str(unit))
    core = _CJK_UNITS.get(core, core)
    return _UNIT_SYNONYMS.get(core, core)


def _unit_surfaces(key: str) -> list[str]:
    """一个单位键在正文里可能的写法（符号本身、同义写法、中文单位名），长的在前。"""
    forms = {key}
    forms.update(name for name, target in _UNIT_SYNONYMS.items() if target == key)
    forms.update(name for name, target in _CJK_UNITS.items() if target == key)
    return sorted((form for form in forms if form), key=len, reverse=True)


_SI_PREFIX = set("kmμunpcdMG")


def _unit_tail_ok(key: str, rest: str) -> bool:
    """单位后面的字符不能把它延长成另一个单位（m→mm/min/m3，d→dB，dB→dB(A)）。"""
    if not rest:
        return True
    last, nxt = key[-1], rest[0]
    if last.isascii() and last.isalpha() or last in "μΩ":
        if nxt.isascii() and nxt.isalnum():
            return False
        if nxt in "/·^²³⁻¹μΩ°":
            return False
        if re.match(r"\((?:A|C|a|c)\)", rest):
            return False
        return True
    if last.isdigit():
        return not nxt.isdigit()
    return True


def _occurs_unit(haystack: str, needle: str, *, short: bool) -> bool:
    start = 0
    while True:
        index = haystack.find(needle, start)
        if index < 0:
            return False
        before = haystack[index - 1] if index > 0 else ""
        rest = haystack[index + len(needle) :]
        bad_before = False
        if needle[0].isascii() and needle[0].isalpha() or needle[0] == "μ":
            if before in _SI_PREFIX or before == "μ":
                bad_before = True  # g/m3 不能落在 mg/m3 里
            elif short and before.isascii() and before.isalpha():
                bad_before = True
        if not bad_before and _unit_tail_ok(needle, rest):
            return True
        start = index + 1


def unit_in_text(unit: object, text: object) -> bool:
    """单位是否出现在一段文字里（表头、表题、单元格或句子），带边界：g/m³ 不算出现在 mg/m³ 里。"""
    key = unit_key(unit)
    if not key:
        return True
    raw = str(text or "")
    if any("\u4e00" <= char <= "\u9fff" for char in key):
        return key in normalize_text(raw)  # 中文量词（个、年、平方米之外的）按字面
    haystack = _unit_core(raw, keep_spaces=True)
    compact = haystack.replace(" ", "")
    short = len(key) < 3
    for form in _unit_surfaces(key):
        if any("\u4e00" <= char <= "\u9fff" for char in form):
            continue
        if _occurs_unit(haystack, form, short=short) or _occurs_unit(compact, form, short=short):
            return True
    normalized = normalize_text(raw)
    return any(_CJK_UNITS[match.group(0)] == key for match in _CJK_UNIT_RE.finditer(normalized))


def _skip_one_space(text: str) -> str:
    return text[1:] if text[:1] == " " else text


def _prefix_ignoring_spaces(text: str, prefix: str) -> int | None:
    """text 是否以 prefix 开头（text 里的空白忽略）；是则返回 text 中对应的结束位置。"""
    position = 0
    for char in prefix:
        while position < len(text) and text[position] == " ":
            position += 1
        if position >= len(text) or text[position] != char:
            return None
        position += 1
    return position


def unit_follows(unit: object, token_unit: str | None, following: str) -> str:
    """数值后面紧跟的单位与期望单位比较 → "match" | "other"（是别的单位）| "none"（后面没有单位）。

    following 是数值（含已切出的单位之前）后面的原文。
    """
    key = unit_key(unit)
    if not key:
        return "match"
    if token_unit and unit_key(token_unit) == key:
        return "match"
    window = _skip_one_space(_unit_core(following[:40], keep_spaces=True))
    for form in _unit_surfaces(key):
        end = _prefix_ignoring_spaces(window, form)
        if end is not None and _unit_tail_ok(form, window[end:]):
            return "match"
    if token_unit:
        return "other"
    if window.startswith(_CJK_UNIT_WORDS):
        return "other"
    return "none"


# 数值后面紧跟的“单位”必须以常见单位开头，避免把 PC-STEL、MAC 这类词当成单位。
_UNIT_STEM = re.compile(
    r"(?:dB\(A\)|dB\(C\)|dB|min|mol|ppm|ppb|Pa|Hz|Sv|Gy|Bq|lx|°C|℃|°|%|‰|cd|Ω)"
    r"|(?:[kmμunpcMGT]?(?:g|m|L|l|W|V|A|T|J|s|h|d|t|f|Pa|Hz|mol|Sv|Gy|Bq|lx))(?![A-Za-z])"
    r"|[kmμunpcMGT]?(?:g|m|L|l|W|V|A|T|J|f|mol|Sv)(?=[/·²³⁻¹0-9(])"
)


# ---------------------------------------------------------------------------
# 数值切分
# ---------------------------------------------------------------------------

VALUE_KINDS = {
    "number",
    "sci",
    "range",
    "roman",
    "roman_range",
    "roman_bad",
    "multidot",
    "glued",
}
# 这些类别从文字里切出来，但不是“数值”：不会和任何限值判等。
NON_VALUE_KINDS = {"cas", "standard", "clause", "date", "ref"}

_NUM = r"(?:\d{1,3}(?: \d{3})+(?!\d)|\d+)(?:\.\d+)?"
_SIGN = rf"(?:(?<![0-9)\]])[-+{MINUS}](?=\d))?"
_SNUM = _SIGN + _NUM
_SUP = _SUPERSCRIPT_DIGITS
_ROMAN_UNI = "\u2160-\u217f"
_STD_PREFIX = r"(?:GBZ|GB|WS|AQ|MT|DL|HJ|SL|GA|JGJ|CJJ|YY|NB|SY|HG|JB|LD|QB|SH)"
_EXP = (
    rf"(?:\s*\^\s*\{{?\s*[-+{MINUS}]?\d{{1,3}}\s*\}}?"
    rf"|\s*[-+⁻⁺{MINUS}]?[{_SUP}]+"
    rf"|[-+{MINUS}]\d{{1,3}}"
    r"|[1-9]\d?)"
)
_SCI = rf"{_SNUM}\s*[×xX*]\s*10\(?{_EXP}\)?"
_VAL = rf"(?:{_SCI}|{_SNUM})"
_UNIT_HEAD = "A-Za-zμΩ°℃%‰"
_UNIT_TAIL = rf"(?:[{_UNIT_HEAD}][A-Za-z0-9μΩ°℃%‰/·.()²³⁻¹⁰⁴⁵⁶⁷⁸⁹\-]*)"
_RANGE_UNIT = rf"(?:[{_UNIT_HEAD}][A-Za-z0-9μΩ°℃%‰/·²³⁻¹]*)"
_OP = r"(?:≤|≥|<=|>=|<|>)"

_TOKEN_RE = re.compile(
    "|".join(
        [
            # 标准号：GBZ 2.1-2019、GBZ/T 189.9-2025、GBT 50087-2013
            rf"(?P<standard>(?<![A-Za-z]){_STD_PREFIX}(?:\s*/\s*[TZ]|T)?\s*\d+(?:\.\d+)*"
            r"(?:\s*-\s*(?:19|20)\d{2}(?!\d))?)",
            # CAS 号
            r"(?P<cas>(?<![\d-])\d{2,7}-\d{2}-\d(?![\d-]))",
            # 日期：2025年5月1日、2025 年 5 月 1 日、2025-05-01、2025.05.01、2019 - 08 - 27
            r"(?P<date>(?<![\d.])(?:19|20)\d{2}(?:\s*年(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?)?"
            r"|\s*-\s*\d{1,2}\s*-\s*\d{1,2}(?![\d-])"
            r"|\.\d{1,2}\.\d{1,2}(?![\d.])"
            r"|/\d{1,2}/\d{1,2}(?![\d/])))",
            # 附录条款号/式号：A.4、B.2.1、G.12
            r"(?P<clause>(?<![A-Za-z0-9])[A-Z]\.\d+(?:\.\d+)*(?![\d]))",
            # 范围：10~50、1.1m~1.3m、75~<80、1×10⁴~1×10¹³
            rf"(?P<range>(?<![A-Za-z0-9_.]){_VAL}(?:\s?{_RANGE_UNIT})?\s*~\s*(?:{_OP}\s*)?{_VAL}"
            r"(?![\d.]))",
            # 科学计数：1×10⁻³、1.5×10^-3、2×106（上标丢失）、1E-3、10⁻⁶
            rf"(?P<sci>(?<![A-Za-z0-9_.]){_SCI}(?![\d.]))",
            r"(?P<enote>(?<![A-Za-z0-9_.])\d+(?:\.\d+)?[eE][-+]?\d{1,3}(?![\dA-Za-z]))",
            rf"(?P<pow>(?<![\d.])10(?:\^[-+{MINUS}]?\d{{1,3}}|[⁻⁺]?[{_SUP}]+)(?![\d]))",
            # 罗马数字范围与单个罗马数字（Ⅲ～Ⅳ、II~IV）
            rf"(?P<rrange>(?:[{_ROMAN_UNI}]+[IVXivx]*|(?<![A-Za-z])[IVX]{{1,4}}(?![A-Za-z]))"
            rf"\s*~\s*(?:[{_ROMAN_UNI}]+[IVXivx]*|(?<![A-Za-z])[IVX]{{1,4}}(?![A-Za-z])))",
            rf"(?P<roman>[{_ROMAN_UNI}]+[IVXivx]*|(?<![A-Za-z])[IVX]{{1,4}}(?![A-Za-z]))",
            # 粘连：--2015
            r"(?P<glued>-{2,}\d+(?:\.\d+)?)",
            # 多个小数点：0.050.03、10.70.5、5.2.1（条款号也落在这里，统一不当数值）
            r"(?P<multidot>(?<![A-Za-z0-9_.])\d+(?:\.\d+){2,}(?![\d]))",
            # 连写：10-20（横线两侧不能有空格；“34 - 30”是算式）
            rf"(?P<hyphen>(?<![A-Za-z0-9_.\-]){_NUM}-{_NUM}(?![\d.\-]))",
            # 普通数
            rf"(?P<number>(?<![A-Za-z0-9_.\u0370-\u03ff]){_SNUM}(?![\d]))",
        ]
    )
)
_UNIT_AFTER = re.compile(rf"\s?(?P<unit>{_UNIT_TAIL})")
_REF_BEFORE = re.compile(r"(?:表|图|式|第|附录|序号|条|款|项)\s*$")
_OP_BEFORE = re.compile(r"(≤|≥|<=|>=|<|>)\s*$")
_SPLIT_HYPHEN = re.compile(rf"\s*({_NUM})\s*-\s*({_NUM})\s*$")
_SCI_PARTS = re.compile(
    rf"\s*(?P<m>{_SNUM})\s*[×xX*]\s*10\(?\s*(?:\^\s*\{{?\s*)?(?P<e>[-+⁻⁺{MINUS}]?[0-9{_SUP}]+)"
)
_RANGE_SPLIT = re.compile(rf"\s*~\s*(?:(?P<op>{_OP})\s*)?")
_ENDPOINT = re.compile(rf"\s*(?:(?P<op>{_OP})\s*)?(?P<val>{_VAL})")
_STD_PARTS = re.compile(
    rf"(?P<family>{_STD_PREFIX})(?P<t>\s*/\s*[TZ]|T)?\s*(?P<num>\d+(?:\.\d+)*)"
    r"(?:\s*-\s*(?P<year>\d{4}))?"
)
_DATE_PARTS = re.compile(r"(\d{4})(?:\D+(\d{1,2}))?(?:\D+(\d{1,2}))?")
# 表格拍平成文字：前面是“数/横线 + 一个空格”或后面是“一个空格 + 数/横线”
_ROWLIKE_BEFORE = re.compile(r"(?:^|\s)(?:[-+]?\d[\d.]*%?|-{1,3})\s$")
_ROWLIKE_AFTER = re.compile(r"^\s(?:[-+]?\d|-{1,3}(?:\s|$))")

_ROMAN_VALUES = {
    "I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10,
    "XI": 11, "XII": 12,
}  # fmt: skip
_ROMAN_UNICODE = {chr(0x2160 + index): index + 1 for index in range(12)}
_ROMAN_UNICODE.update({chr(0x2170 + index): index + 1 for index in range(12)})


@dataclass(frozen=True)
class Token:
    kind: str
    value: object
    raw: str
    start: int
    end: int
    unit: str | None = None
    op: str | None = None  # 比较符 ≤ ≥ < >（范围的比较符在端点里）
    unit_end: int | None = None  # 数值后面紧跟的单位的结束位置
    sup_lost: bool = False  # 科学计数的指数没有上标/^（6×107、1×10-3）

    @property
    def is_value(self) -> bool:
        return self.kind in VALUE_KINDS

    @property
    def span_end(self) -> int:
        return self.unit_end if self.unit_end is not None else self.end


def _decimal(text: str) -> Decimal | None:
    cleaned = text.replace(" ", "").replace("+", "").replace(MINUS, "-")
    try:
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def _roman(raw: str) -> int | None:
    text = raw.strip()
    if len(text) == 1 and text in _ROMAN_UNICODE:
        return _ROMAN_UNICODE[text]
    if text.isascii():
        return _ROMAN_VALUES.get(text.upper())
    return None  # 混写（ⅡI）、连写（ⅢⅢ）都不是合法等级


def _exponent(raw: str) -> int | None:
    text = raw.strip().lstrip("^").strip("(){}").strip().translate(_FLATTEN).replace(MINUS, "-")
    try:
        return int(text)
    except ValueError:
        return None


def _sci_parts(raw: str) -> tuple[Decimal | None, bool]:
    """科学计数的值，以及指数是不是“上标丢失”的写法（10 后面直接跟普通数字）。"""
    match = _SCI_PARTS.match(raw)
    if not match:
        return None, False
    mantissa = _decimal(match.group("m"))
    exponent_raw = match.group("e")
    exponent = _exponent(exponent_raw)
    if mantissa is None or exponent is None:
        return None, False
    explicit = "^" in raw or any(char in _SUPERSCRIPT_CHARS for char in exponent_raw)
    return mantissa.scaleb(exponent), not explicit


def _canonical_op(op: str | None) -> str:
    return {"<=": "≤", ">=": "≥"}.get(op or "", op or "")


def _endpoint(text: str) -> tuple[str, Decimal | None, bool]:
    """范围端点 → (比较符, 值, 上标丢失)；端点后面的单位忽略。"""
    match = _ENDPOINT.match(text)
    if not match:
        return "", None, False
    value_text = match.group("val")
    if re.search(r"[×xX*]\s*10", value_text):
        value, lost = _sci_parts(value_text)
        return _canonical_op(match.group("op")), value, lost
    return _canonical_op(match.group("op")), _decimal(value_text), False


def _range_value(raw: str) -> tuple[tuple, bool]:
    parts = _RANGE_SPLIT.search(raw)
    if not parts:
        return (("", None), ("", None)), False
    op_l, value_l, lost_l = _endpoint(raw[: parts.start()])
    _, value_r, lost_r = _endpoint(raw[parts.end() :])
    return ((op_l, value_l), (_canonical_op(parts.group("op")), value_r)), lost_l or lost_r


def _std_value(raw: str) -> tuple[str, str, str, str | None] | None:
    match = _STD_PARTS.search(normalize_text(raw).upper())
    if not match:
        return None
    t_flag = re.sub(r"[\s/]", "", match.group("t") or "")
    return match.group("family"), t_flag, match.group("num"), match.group("year")


def _date_value(raw: str) -> tuple[int, int | None, int | None] | None:
    match = _DATE_PARTS.match(raw.strip())
    if not match:
        return None
    year = int(match.group(1))
    month = int(match.group(2)) if match.group(2) else None
    day = int(match.group(3)) if match.group(3) else None
    if month is not None and not 1 <= month <= 12:
        return None
    if day is not None and not 1 <= day <= 31:
        return None
    return year, month, day


def _clean_unit(unit: str | None) -> str | None:
    if not unit:
        return None
    value = unit.rstrip(".-·(")
    while value.endswith(")") and value.count(")") > value.count("("):
        value = value[:-1]
    if not value or not _UNIT_STEM.match(value):
        return None
    return value


def _thousands_rowlike(source: str, start: int, end: int, raw: str) -> bool:
    """“— 50 100 皮”这类拍平的表格行：千位空格写法前后紧挨着别的数/横线，不能合并。"""
    if " " not in raw:
        return False
    groups = raw.split(" ")
    if any(group.startswith("0") for group in groups[1:]):
        return False  # “1 000”的 000 不可能是一个单独的格
    before = source[max(0, start - 16) : start]
    after = source[end : end + 4]
    return bool(_ROWLIKE_BEFORE.search(before) or _ROWLIKE_AFTER.match(after))


def tokenize(text: object) -> list[Token]:
    """把一段文字切成数值记号（含不当数值用的 CAS 号、标准号、条款号等）。"""
    source = normalize_text(text, keep_minus=True)
    tokens: list[Token] = []
    position = 0
    while True:
        match = _TOKEN_RE.search(source, position)
        if not match:
            break
        kind = match.lastgroup or ""
        raw = match.group(0)
        start, end = match.span()
        position = end
        value: object = None
        sup_lost = False
        if kind in {"cas", "clause", "glued", "multidot"}:
            value = match_form(raw)
        elif kind == "standard":
            value = _std_value(raw)
        elif kind == "date":
            value = _date_value(raw)
            if value is None:
                kind, value = "multidot", match_form(raw)
        elif kind == "sci":
            value, sup_lost = _sci_parts(raw)
            if value is None:
                kind, value = "glued", match_form(raw)
        elif kind == "enote":
            kind, value = "sci", _decimal(raw.upper())
        elif kind == "pow":
            exponent = _exponent(raw[2:])
            kind = "sci"
            value = Decimal(1).scaleb(exponent) if exponent is not None else None
        elif kind == "rrange":
            left, right = re.split(r"\s*~\s*", raw, maxsplit=1)
            low, high = _roman(left), _roman(right)
            if low is None or high is None:
                kind, value = "roman_bad", match_form(raw)
            else:
                kind, value = "roman_range", (low, high)
        elif kind == "roman":
            number = _roman(raw)
            if number is None:
                kind, value = "roman_bad", match_form(raw)
            else:
                value = number
        elif kind == "range":
            value, sup_lost = _range_value(raw)
        elif kind == "hyphen":
            parts = _SPLIT_HYPHEN.match(raw)
            kind = "range"
            value = (
                (("", _decimal(parts.group(1))), ("", _decimal(parts.group(2))))
                if parts
                else (("", None), ("", None))
            )
        elif kind == "number":
            if _thousands_rowlike(source, start, end, raw):
                offset = start
                for group in raw.split(" "):
                    tokens.append(
                        Token("number", _decimal(group), group, offset, offset + len(group))
                    )
                    offset += len(group) + 1
                continue
            if _REF_BEFORE.search(source[max(0, start - 3) : start]):
                kind = "ref"
            value = _decimal(raw)
        op = None
        if kind in {"number", "sci", "roman"}:
            before = _OP_BEFORE.search(source[max(0, start - 4) : start])
            if before:
                op = {"<=": "≤", ">=": "≥"}.get(before.group(1), before.group(1))
                start = start - (len(before.group(0)))
                raw = source[start:end]
        unit = None
        unit_end = None
        if kind in {"number", "sci", "range"}:
            unit_match = _UNIT_AFTER.match(source, end)
            if unit_match:
                unit = _clean_unit(unit_match.group("unit"))
                if unit:
                    unit_end = unit_match.start("unit") + len(unit)
                    position = max(position, unit_end)
        tokens.append(Token(kind, value, raw, start, end, unit, op, unit_end, sup_lost))
    return tokens


def value_tokens(text: object) -> list[Token]:
    return [token for token in tokenize(text) if token.is_value]


def numbers_in(text: object) -> list[str]:
    """调试用：列出一段文字里被当成“数值”的记号原文。"""
    return [token.raw for token in value_tokens(text)]


def residue_after_tokens(text: object, tokens: list[Token]) -> str:
    """去掉这些记号（含比较符和紧跟的单位）之后剩下的文字（同一规范化下）。"""
    source = normalize_text(text, keep_minus=True)
    pieces = []
    cursor = 0
    for token in sorted(tokens, key=lambda item: item.start):
        if token.start < cursor:
            continue
        pieces.append(source[cursor : token.start])
        cursor = token.span_end
    pieces.append(source[cursor:])
    return "".join(pieces)


# ---------------------------------------------------------------------------
# 题库里的“值”
# ---------------------------------------------------------------------------

_IGNORABLE_RESIDUE = re.compile(r"^[\s级类等度倍档()（）,，。;；:：]*$")
_ROMAN_CANON_RE = re.compile(rf"[{_ROMAN_UNI}]+[IVXivx]*|(?<![A-Za-z])[IVXivx]{{1,4}}(?![A-Za-z])")


@dataclass(frozen=True)
class ValueSpec:
    """题库里一个期望值/误导值解析后的形式。"""

    raw: str
    kind: str  # number|sci|range|roman|roman_range|roman_bad|multidot|glued|dash|text|date…
    value: object
    unit: str | None = None
    op: str | None = None

    @property
    def is_dash(self) -> bool:
        return self.kind == "dash"


def is_dash_cell(text: object) -> bool:
    """单元格是不是“—”（表示未制定/无）。"""
    value = _WS.sub("", normalize_text(text))
    return bool(value) and set(value) <= {"-"} and len(value) <= 3


def roman_canonical(text: str) -> str:
    """把合法罗马数字换成统一记号（Ⅲ、III → ⟨r3⟩），坏写法（ⅡI）原样保留。用于文字比对。"""

    def replace(match: re.Match[str]) -> str:
        number = _roman(match.group(0))
        return f"⟨r{number}⟩" if number is not None else match.group(0)

    return _ROMAN_CANON_RE.sub(replace, text or "")


def parse_value(raw: object) -> ValueSpec:
    text = normalize_text(raw, keep_minus=True)
    if is_dash_cell(text):
        return ValueSpec(str(raw), "dash", None)
    tokens = tokenize(text)
    if len(tokens) == 1:
        token = tokens[0]
        residue = residue_after_tokens(text, tokens)
        if _IGNORABLE_RESIDUE.match(residue):
            kind = "number" if token.kind == "ref" else token.kind
            return ValueSpec(str(raw), kind, token.value, token.unit, token.op)
    return ValueSpec(str(raw), "text", roman_canonical(match_form(text)))


def _pair_equal(left: object, right: object) -> bool:
    if not (isinstance(left, tuple) and isinstance(right, tuple)) or len(left) != len(right):
        return False
    return all(a is not None and b is not None and a == b for a, b in zip(left, right, strict=True))


def standards_equal(spec: object, token: object, *, strict_series: bool = True) -> bool:
    """标准号比较：代号、编号相同；两边都写了年份时年份也要相同。

    strict_series=True（比数值时）还要求 GB 与 GB/T 一致；当 key 用时不区分 /T。
    """
    if not (isinstance(spec, tuple) and isinstance(token, tuple)):
        return False
    family, t_flag, number, year = spec
    other_family, other_t, other_number, other_year = token
    if family != other_family or number != other_number:
        return False
    if strict_series and t_flag != other_t:
        return False
    return not (year and other_year and year != other_year)


def tokens_equal(spec: ValueSpec, token: Token) -> bool:
    kind = spec.kind
    if kind in {"number", "sci"}:
        return (
            token.kind in {"number", "sci"}
            and spec.value is not None
            and token.value is not None
            and spec.value == token.value
            and (spec.op or None) == (token.op or None)
        )
    if kind == "range":
        if token.kind != "range" or not isinstance(token.value, tuple):
            return False
        return all(
            a[1] is not None and b[1] is not None and a[1] == b[1] and (a[0] or "") == (b[0] or "")
            for a, b in zip(spec.value, token.value, strict=True)  # type: ignore[arg-type]
        )
    if kind == "roman_range":
        return token.kind == "roman_range" and spec.value == token.value
    if kind == "roman":
        return (
            token.kind == "roman"
            and spec.value == token.value
            and (spec.op or None) == (token.op or None)
        )
    if kind == "standard":
        return token.kind == "standard" and standards_equal(spec.value, token.value)
    if kind == "date":
        return token.kind == "date" and spec.value is not None and spec.value == token.value
    if kind in {"multidot", "glued", "roman_bad", "cas", "clause"}:
        return token.kind == kind and spec.value == token.value
    return False


def text_contains(needle: str, haystack: str) -> bool:
    """文字包含（两边都应已是 match_form 形式）；首尾是字母数字时要求不粘在别的字母数字上。"""
    if not needle:
        return False
    start = 0
    while True:
        index = haystack.find(needle, start)
        if index < 0:
            return False
        before = haystack[index - 1] if index > 0 else ""
        end = index + len(needle)
        after = haystack[end] if end < len(haystack) else ""
        ascii_head = needle[0].isascii() and needle[0].isalnum()
        ascii_tail = needle[-1].isascii() and needle[-1].isalnum()
        bad_before = ascii_head and before.isascii() and (before.isalnum() or before == ".")
        bad_after = ascii_tail and after.isascii() and after.isalnum()
        if not bad_before and not bad_after:
            return True
        start = index + 1


def find_value(spec: ValueSpec, text: object) -> list[Token]:
    """在一段文字里找与期望值相等的记号；文字型的值返回一个占位记号。"""
    if spec.kind == "dash":
        return [Token("dash", None, str(text), 0, 0)] if is_dash_cell(text) else []
    if spec.kind == "text":
        haystack = roman_canonical(match_form(text))
        if text_contains(str(spec.value), haystack):
            return [Token("text", spec.value, str(spec.value), 0, 0)]
        return []
    return [token for token in tokenize(text) if tokens_equal(spec, token)]


def value_in_cell(spec: ValueSpec, cell: object) -> bool:
    """表格单元格里是否有这个值（单元格可能是多行子项，任一行命中即可）。"""
    return bool(find_value(spec, cell))


def value_matches(
    spec: ValueSpec,
    text: object,
    unit: str | None = None,
    *,
    contexts: tuple[object, ...] = (),
    check_unit: bool = True,
    lenient: bool = False,
) -> list[Token]:
    """text 里与期望值相等、且单位对得上的记号。

    单位：数值后面紧跟的单位规范化后必须整体相等；后面紧跟的是别的单位（15 mg 而不是 15 min，
    3mm 而不是 3 m）就不算；后面没有单位时，单位出现在 contexts（句子本身、列名、表题、表头）
    里也算。
    lenient=True（不看列名的诊断、没有表头的整行判定）：后面没有单位就算，只拒绝明确写了别的单位的。
    """
    matches = find_value(spec, text)
    if not matches or spec.kind in {"text", "dash"}:
        return matches
    expected = unit or spec.unit
    if not expected or not check_unit:
        return matches
    source = normalize_text(text, keep_minus=True)
    good = []
    for token in matches:
        status = unit_follows(expected, token.unit, source[token.end :])
        if status == "match":
            good.append(token)
        elif status == "none" and (
            lenient or any(unit_in_text(expected, ctx) for ctx in contexts or (text,))
        ):
            good.append(token)
    return good


def value_in_sentence(spec: ValueSpec, sentence: object, unit: str | None = None) -> bool:
    """句子里是否有这个值；给了单位时，数值后面紧跟的单位必须一致，或者句中出现该单位。"""
    return bool(value_matches(spec, sentence, unit))


# ---------------------------------------------------------------------------
# 公式记号
# ---------------------------------------------------------------------------

_SUP_TO_CARET = re.compile(rf"([⁺⁻]?[{_SUP}]+)")


def must_token_match(token: str, text: object) -> str | None:
    """公式检查用：must_token 是否出现 → "ok" | "sup_lost"（只在上标拍扁后出现）| None。

    - 单个字母的变量按记号边界找（W 不能落在 kW 里，C 不能落在 MAC 里），区分大小写；
      允许后面跟一个小写下标字母（Mx、Lp,A）。
    - 含上标的记号（²、H²）先找原样或 ^ 写法；只有拍扁后（H2、W/H2）才出现的记为上标丢失。
    - 其余按字面找（允许空白），带数字的写法要求数字边界。
    """
    needle = normalize_text(token).strip()
    if not needle:
        return "ok"
    haystack = normalize_text(text)
    if len(needle) == 1 and needle.isascii() and needle.isalpha():
        if needle.isupper():
            pattern = rf"(?<![A-Za-z]){needle}(?:(?![A-Za-z])|[a-z](?![A-Za-z]))"
        else:
            pattern = rf"(?<![A-Za-z]){needle}(?![A-Za-z])"
        return "ok" if re.search(pattern, haystack) else None
    if any(char in _SUPERSCRIPT_CHARS for char in needle):
        if _literal_search(needle, haystack, ignore_case=False):
            return "ok"
        caret = _SUP_TO_CARET.sub(lambda m: "^" + flatten_scripts(m.group(1)), needle)
        if _literal_search(caret, flatten_scripts(haystack), ignore_case=False):
            return "ok"
        flat = flatten_scripts(needle)
        if needle[0] in _SUPERSCRIPT_CHARS:
            # 单独的上标（²）：拍扁后要在“指数位置”（紧跟在字母或右括号后面）
            pattern = r"(?<=[A-Za-z)\]])" + re.escape(flat) + r"(?![0-9])"
            return "sup_lost" if re.search(pattern, flatten_scripts(haystack)) else None
        return "sup_lost" if _literal_search(flat, flatten_scripts(haystack)) else None
    flat_needle = flatten_scripts(needle)
    return "ok" if _literal_search(flat_needle, flatten_scripts(haystack)) else None


def _literal_search(needle: str, haystack: str, *, ignore_case: bool = True) -> bool:
    pattern = r"\s*".join(re.escape(char) for char in needle if not char.isspace())
    if not pattern:
        return True
    if needle[0] in "0123456789":
        pattern = r"(?<![0-9A-Za-z.])" + pattern
    if needle[-1] in "0123456789":
        pattern = pattern + r"(?![0-9]|\.[0-9])"
    return re.search(pattern, haystack, flags=re.IGNORECASE if ignore_case else 0) is not None


def must_token_present(token: str, text: object) -> bool:
    """公式检查用：符号是否出现（上标丢失也算出现，另行统计）。"""
    return must_token_match(token, text) is not None


def _literal_pattern(needle: str) -> str:
    pattern = r"\s*".join(re.escape(char) for char in needle if not char.isspace())
    if needle[:1] in tuple("0123456789"):
        pattern = r"(?<![0-9A-Za-z.])" + pattern
    if needle[-1:] in tuple("0123456789"):
        pattern = pattern + r"(?![0-9]|\.[0-9])"
    return pattern


def must_token_spans(token: str, text: object) -> list[tuple[int, int]]:
    """must_token_match 认可的所有出现位置（在 normalize_text(text) 里）；自检删记号用。"""
    needle = normalize_text(token).strip()
    haystack = normalize_text(text)
    if not needle:
        return []
    patterns: list[tuple[str, str, int]] = []  # (pattern, 在哪个形式上找, flags)
    if len(needle) == 1 and needle.isascii() and needle.isalpha():
        if needle.isupper():
            patterns.append((rf"(?<![A-Za-z]){needle}(?:(?![A-Za-z])|[a-z](?![A-Za-z]))", "raw", 0))
        else:
            patterns.append((rf"(?<![A-Za-z]){needle}(?![A-Za-z])", "raw", 0))
    elif any(char in _SUPERSCRIPT_CHARS for char in needle):
        patterns.append((_literal_pattern(needle), "raw", 0))
        caret = _SUP_TO_CARET.sub(lambda m: "^" + flatten_scripts(m.group(1)), needle)
        patterns.append((_literal_pattern(caret), "flat", 0))
        flat = flatten_scripts(needle)
        if needle[0] in _SUPERSCRIPT_CHARS:
            patterns.append((r"(?<=[A-Za-z)\]])" + re.escape(flat) + r"(?![0-9])", "flat", 0))
        else:
            patterns.append((_literal_pattern(flat), "flat", re.IGNORECASE))
    else:
        patterns.append((_literal_pattern(flatten_scripts(needle)), "flat", re.IGNORECASE))
    flat_haystack = flatten_scripts(haystack)  # 上下标拍扁是一对一替换，位置不变
    spans: list[tuple[int, int]] = []
    for pattern, form, flags in patterns:
        source = haystack if form == "raw" else flat_haystack
        spans.extend(match.span() for match in re.finditer(pattern, source, flags))
    return sorted(set(spans))
