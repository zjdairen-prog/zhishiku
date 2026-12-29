"""Compare an exact retrieved row with its reviewed PDF, including column positions."""

import re
from dataclasses import dataclass

from occupational_health.services.reporting.checked_sections import CHEMICAL_TABLE, section_hit
from occupational_health.services.reporting.comparison import normalize
from occupational_health.services.reporting.verified import FOCUSED_ON, MAIN, change_rows

NOISE = "83d7899361586aeb1c7a0af1c9b3ad4da690caaca8178534eb5603d128701da9"
FIRST = "3446e89ec49faa862fcfad0e27ebdd983a1b2e8fc43b7cad2ebbff152312076c"
APPROVED_WARNINGS = {
    "需按原表核实目标行、列名、条件、单位与表注",
    "限值须对照原件确认适用前提、指标和单位",
}
COMBINE = "修改单须与主件对应条款合并核对"
RECHECK = "已定位限值表，须核对具体行列、原件及适用工况"


@dataclass(frozen=True)
class Limit:
    page: int
    serial: str
    name: str
    cas: str
    twa: str
    stel: str
    remark: str


AIR = {
    "benzene_limit": Limit(1, "12", "苯", "71-43-2", "3", "6", "皮,G1"),
    "acetone_limit": Limit(8, "21", "丙酮", "67-64-1", "300", "450", "-"),
    "xylene_limit": Limit(
        11, "69", "二甲苯(全部异构体)", "1330-20-7;95-47-6;108-38-3", "50", "100", "-"
    ),
    "toluene_limit": Limit(15, "136", "甲苯", "108-88-3", "50", "100", "皮"),
    "methanol_limit": Limit(16, "138", "甲醇", "67-56-1", "25", "50", "皮"),
}
NOISE_GRID = [
    ["接触时间", "接触限值[dB(A)]", "备注"],
    ["5d/w,=8h/d", "85", "非稳态噪声计算8h等效声级"],
    ["5d/w,≠8h/d", "85", "计算8h等效声级"],
    ["≠5d/w", "85", "计算40h等效声级"],
]
NATIVE_VERSION = "pdf-evidence-v1"


def native_table_id(digest, page, identifier):
    from uuid import NAMESPACE_URL, uuid5

    return str(uuid5(NAMESPACE_URL, f"{digest}/{page}/{identifier}"))


def native_location(key):
    """Stable identifier bound to the exact physical edition, page and printed locator."""
    if key == "noise_limit":
        digest, page, identifier = NOISE, 8, "表9"
    elif key in AIR:
        row = AIR[key]
        digest, page, identifier = (FIRST if key == "benzene_limit" else MAIN), row.page, row.serial
    else:
        return None
    return digest, page, native_table_id(digest, page, identifier)


SKIN = "表1注1及附录 A.4 提示须另核经皮吸收和皮肤防护。"
NOISE_CONDITIONS = (
    "第11.2.1条及表9分三档。每周5天且每天8小时，非稳态用8小时等效声级。"
    "每周5天且每天不等于8小时，用8小时等效声级。非每周5天，用40小时等效声级。"
    "三档均为85 dB(A)。脉冲噪声另核第11.2.2条和表10，不用本表单独判定。"
)


def _grid(text):
    return [
        [
            normalize(c).replace("<br>", "").replace("—", "-").replace("―", "-")
            for c in line.strip(" |").split("|")
        ]
        for line in text.splitlines()
        if "|" in line and not re.fullmatch(r"[\s|:-]+", line)
    ]


def checked_cells(key, text):
    """Only the reviewed block and exact header columns may yield a record."""
    grid = _grid(text)
    title = normalize(text.partition("\n")[0])
    if key == "noise_limit":
        if title != "表9工作场所噪声职业接触限值" or grid != NOISE_GRID:
            return
        return dict(
            locator="表9",
            pdf_page=8,
            unit="dB(A)",
            conditions=NOISE_CONDITIONS,
            rows=grid[1:],
            column_names=grid[0],
        )
    r = AIR.get(key)
    if (
        not r
        or not re.match(r"表1(?![\d.-])", title)
        or len(grid) < 3
        or len(grid[0]) != 9
        or len(grid[1]) != 9
        or grid[0][:4] != ["序号", "中文名", "英文名", "化学文摘号CAS号"]
        or grid[0][4:7] != ["OELsmg/m3"] * 3
        or grid[1][4:7] != ["MAC", "PC-TWA", "PC-STEL"]
        or grid[0][-1] != "备注"
    ):
        return
    matches = [row for row in grid[2:] if row[0] == r.serial or (len(row) > 1 and row[1] == r.name)]
    if len(matches) != 1:
        return
    row = matches[0]
    if (
        len(row) != 9
        or row[:2] != [r.serial, r.name]
        or row[3:7] != [r.cas, "-", r.twa, r.stel]
        or row[-1] != r.remark
        or "待核" in "".join(row)
    ):
        return
    notes = [
        "按8小时工作日、40小时工作周核对时间加权结果，短时间单列15分钟口径。"
        "延长工时另核附录 A.7.3、A.7.4 的前提和例外。横线不作零值。"
    ]
    if "皮" in r.remark:
        notes.append(SKIN)
    if key == "benzene_limit":
        notes.append("第1号修改单替换主件表1序号12。G1 标识另查附录 A.6 的控制要求。")
    if key == "xylene_limit":
        notes.append("按原行全部异构体核对。只保留原表列出的三个CAS号，不向表内补号。")
    return dict(
        locator="表1",
        serial=r.serial,
        name=r.name,
        cas=r.cas,
        pdf_page=r.page,
        unit="mg/m³",
        mac=None,
        pc_twa=row[5],
        pc_stel=row[6],
        remark=row[-1],
        conditions="".join(notes),
    )


def check_limit(item, source, as_of, reader):
    key = item["id"]
    if not as_of or as_of > FOCUSED_ON or not reader:
        return
    allowed = set(APPROVED_WARNINGS)
    main = None
    if key == "noise_limit":
        digest, page, number = NOISE, 8, "GBZ 2.2-2007"
    elif key in AIR and item.get("medium") != "biological":
        row = AIR[key]
        if item.get("subject") != row.name.partition("(")[0]:
            return
        changes = [c for c in change_rows(as_of, subject=item["subject"]) if c["active"]]
        digest, page, number = MAIN, row.page, "GBZ 2.1-2019"
        if key == "benzene_limit":
            if len(changes) != 1 or changes[0]["locator"] != "4.1 表1 序号12":
                return
            digest, number = FIRST, changes[0]["standard_no"]
            allowed.add(COMBINE)
            main = section_hit(CHEMICAL_TABLE, as_of, reader)
            if not main:
                return
        elif changes:
            return
    else:
        return
    if (
        source.get("standard_no") != number
        or source.get("kind") != "table"
        or set(source["issues"]) - allowed
        or (source.get("version_check") or {}).get("status") != "eligible"
    ):
        return
    cells = checked_cells(key, source["excerpt"])
    if not cells:
        return
    for actual in reader(digest, page, as_of, chunk_id=source["chunk_id"]):
        a, b = actual["page_start"], actual["page_end"]
        if (
            actual["standard_no"] != number
            or source["pages"] != (str(a) if a == b else f"{a}-{b}")
            or actual["block_type"] != "table"
            or checked_cells(key, actual["text"]) != cells
        ):
            continue
        return (
            dict(
                cells,
                standard_no=number,
                checked_on=FOCUSED_ON,
                reopened=True,
                use="供选择引用依据，仍须按项目核对测量时段、岗位、工况和适用条件。",
            ),
            main,
        )
