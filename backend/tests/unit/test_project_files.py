"""Small fabricated documents exercise the offline reader, without project data on disk."""

from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas
import pytest
from docx import Document

from occupational_health.services.reporting.project_files import read_project_file


@pytest.fixture
def folder():
    with TemporaryDirectory() as name:
        yield Path(name)


def test_txt_source_position_and_simulated_input(folder):
    path = folder / "现场调查记录.txt"
    path.write_text("清洗车间\n\n岗位：清洗工；班次：8h", encoding="gb18030")
    source = read_project_file(path, kind="survey", simulated=True)
    assert source["kind"] == "survey" and source["simulated"]
    assert source["name"] == path.name
    assert source["warnings"] and "GB18030" in source["warnings"][0]
    assert source["segments"][-1] == {"locator": "第3行", "text": "岗位：清洗工；班次：8h"}


@pytest.mark.parametrize(("ext", "sep"), [("csv", ","), ("tsv", "\t")])
def test_csv_dates_quoted_multiline_units_and_no_fill(folder, ext, sep):
    path = folder / f"检测.{ext}"
    text = (
        "岗位,危害因素,实测值（mg/m³）,备注\n"
        '清洗工,甲苯,45,"第一行\n第二行"\n'
        ",甲醇,37,\n"
        "清洗工,甲醇,=123,\n"
        "混料工,甲醇,21,\n"
    )
    path.write_text(text.replace(",", sep), encoding="utf-8-sig")
    data = read_project_file(path)
    assert data["segments"] == [
        {
            "locator": "第2–3行",
            "text": "岗位：清洗工；危害因素：甲苯；实测值：45 mg/m³；备注：第一行 第二行",
        },
        {"locator": "第6行", "text": "岗位：混料工；危害因素：甲醇；实测值：21 mg/m³"},
    ]
    assert len(data["warnings"]) == 2


def test_units_from_the_same_header_only(folder):
    path = folder / "噪声检测报告.csv"
    path.write_text(
        "岗位,每周工作天数(d),接触时间/h,8h等效声级/dB(A),备注\n打磨,5,6,82,\n机修,5,4,88 dB,\n",
        encoding="utf8",
    )
    data = read_project_file(path)
    assert data["segments"][0]["text"] == (
        "岗位：打磨；每周工作天数：5 d；接触时间：6 h；8h等效声级：82 dB(A)"
    )
    assert data["segments"][1]["text"].endswith("8h等效声级/dB(A)：88 dB")


def test_markdown_header_change_cannot_mix_columns(folder):
    path = folder / "可研.md"
    path.write_text(
        "## 生产工艺\n|岗位|设备名称|\n|:---|---:|\n|打磨工|砂轮机|\n"
        "|设备名称|岗位|\n|喷枪|喷漆工|\n\n项目拟改造。\n",
        encoding="utf8",
    )
    data = read_project_file(path)
    assert [x["locator"] for x in data["segments"]] == ["第1行", "第4行", "第8行"]
    assert data["segments"][1]["text"] == "岗位：打磨工；设备名称：砂轮机"
    assert "表头变化" in data["warnings"][0]


def test_docx_keeps_order_joins_runs_and_skips_merged_grid(folder):
    path = folder / "设计文件.docx"
    doc = Document()
    doc.add_paragraph("拟设置").add_run("喷漆房")
    table = doc.add_table(rows=2, cols=2)
    for cell, text in zip(table._cells, ["岗位", "设施", "喷漆工", "排风机"], strict=True):
        cell.text = text
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).merge(table.cell(0, 1)).text = "合并内容"
    doc.add_paragraph("拟新增打磨工序")
    doc.save(path)
    data = read_project_file(path, kind="design")
    assert data["segments"] == [
        {"locator": "正文第1段", "text": "拟设置喷漆房"},
        {"locator": "表1第2行", "text": "岗位：喷漆工；设施：排风机"},
        {"locator": "正文第2段", "text": "拟新增打磨工序"},
    ]
    assert "表2" in data["warnings"][0]


def test_xlsx_preserves_sheet_row_shared_text_and_percentage_avoids_formula(folder):
    path = folder / "原材料.xlsx"
    with ZipFile(path, "w") as z:
        z.writestr(
            "xl/workbook.xml",
            """
            <workbook xmlns="urn:sheet" xmlns:r="urn:relation"><sheets>
            <sheet name="稀释剂" r:id="i1"/><sheet name="作废" state="hidden" r:id="i2"/>
            </sheets></workbook>""",
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            """
            <Relationships><Relationship Id="i1" Target="worksheets/sheet2.xml"/>
            <Relationship Id="i2" TargetMode="External" Target="file:///not-retrieved"/>
            </Relationships>""",
        )
        z.writestr(
            "xl/sharedStrings.xml",
            """
            <sst><si><t>成分</t></si><si><t>含量</t></si>
            <si><r><t>甲</t></r><r><t>苯</t></r></si></sst>""",
        )
        z.writestr(
            "xl/styles.xml",
            """
            <styleSheet><cellXfs><xf numFmtId="0"/><xf numFmtId="9"/>
            <xf numFmtId="14"/></cellXfs></styleSheet>""",
        )
        z.writestr(
            "xl/worksheets/sheet2.xml",
            """
            <worksheet><sheetData>
            <row r="1"><c r="A1" t="inlineStr"><is><t>清洗剂资料</t></is></c></row>
            <row r="2"><c r="A2" t="s"><v>0</v></c><c r="B2" t="s"><v>1</v></c>
            <c r="C2" t="inlineStr"><is><t>日期</t></is></c></row>
            <row r="3"><c r="A3" t="s"><v>2</v></c><c r="B3" s="1"><v>0.25</v></c>
            <c r="C3" s="2"><v>46023</v></c></row>
            <row r="4"><c r="A4" t="s"><v>2</v></c><c r="B4"><f>3+6</f><v>9</v></c></row>
            <row r="6"><c r="A6" t="s"><v>2</v></c><c r="C6"><v>88</v></c></row>
            <row r="8" hidden="1"><c r="A8" t="s"><v>2</v></c></row>
            </sheetData><mergeCells><mergeCell ref="A1:C1"/></mergeCells></worksheet>""",
        )
    data = read_project_file(path, kind="sds")
    assert data["segments"] == [
        {"locator": "工作表「稀释剂」第1行", "text": "清洗剂资料"},
        {"locator": "工作表「稀释剂」第3行", "text": "成分：甲苯；含量：25%；日期：2026-01-01"},
    ]
    assert len(data["warnings"]) == 4
    assert all(
        any(term in w for w in data["warnings"]) for term in ("作废", "第4行", "第6行", "隐藏行")
    )


def test_native_pdf_keeps_table_rows_once_and_warns_blank_pages(folder):
    path = folder / "检测报告.pdf"
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = Canvas(str(path), pagesize=(595, 842))
    pdf.setFont("STSong-Light", 11)
    pdf.drawString(55, 802, "清洗工位调查记录")
    for x in [50, 160, 270]:
        pdf.line(x, 712, x, 772)
    for y in [70, 100, 130]:
        pdf.line(50, 842 - y, 270, 842 - y)
    for i, row in enumerate([["岗位", "危害因素"], ["清洗工", "甲苯"]]):
        for j, text in enumerate(row):
            pdf.drawString(55 + 110 * j, 752 - 30 * i, text)
    pdf.showPage()
    pdf.showPage()
    pdf.save()
    data = read_project_file(path, kind="measurement")
    assert len(data["segments"]) == 2
    assert data["segments"][0]["text"] == "清洗工位调查记录"
    assert {"locator": "第1页表1第2行", "text": "岗位：清洗工；危害因素：甲苯"} in data["segments"]
    assert any("第2页" in w and "OCR" in w for w in data["warnings"])


@pytest.mark.parametrize(
    ("raw", "error"),
    [(b" " * 1_000_000, "解压"), (b"<!DOCTYPE x><document/>", "声明"), (b"<broken>", "完整性")],
)
def test_reject_malformed_and_high_ratio_office_files(folder, raw, error):
    path = folder / "设计.docx"
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", raw)
    with pytest.raises(ValueError, match=error):
        read_project_file(path)


@pytest.mark.parametrize(
    ("ext", "text", "error"),
    [
        ("xls", "abc", "XLSX"),
        ("txt", "   ", "没有可用文字"),
        ("txt", "项目\n" * 2001, "2000"),
        ("txt", "a" * 20001, "过长"),
        ("csv", "岗位,岗位\n清洗,机修", "表头不明确"),
    ],
)
def test_reject_unsupported_empty_ambiguous_or_oversized_input(folder, ext, text, error):
    path = folder / f"设备.{ext}"
    path.write_text(text, encoding="utf8")
    with pytest.raises(ValueError, match=error):
        read_project_file(path)


def test_reject_unc_and_urls():
    for path in ("//files.invalid/share/report.txt", "https://example.invalid/file.txt"):
        with pytest.raises(ValueError, match="本地普通文件"):
            read_project_file(Path(path))
