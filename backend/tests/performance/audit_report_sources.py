"""Read-only audit of report sources. Run from backend using the configured database.

python tests/performance/audit_report_sources.py --as-of YYYY-MM-DD --out NEW_FILE.md
"""

from __future__ import annotations

import argparse
import re
from datetime import date
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from occupational_health.db.session import engine
from occupational_health.services.reporting.catalog import audit_catalog, load_catalog
from occupational_health.services.retrieval.table_evidence import table_payload

_TABLES = text("""
    SELECT c.document_id, c.page_start, c.page_end, c.section_title, c.table_html, c.table_id,
           v.content_sha256 AS file_sha256,
           row_number() OVER (
               PARTITION BY c.document_id, c.page_start ORDER BY c.ordinal, c.id
           ) AS page_index
    FROM chunks c
    JOIN documents d ON d.id = c.document_id
        AND d.current_version_id = c.version_id AND d.active_pipeline_revision = c.pipeline_revision
    JOIN document_versions v ON v.id = c.version_id AND v.document_id = d.id
    WHERE d.status = 'searchable' AND d.deleted_at IS NULL AND c.index_visible
        AND c.block_type = 'table' AND c.chunk_role <> 'child'
    ORDER BY d.title, d.id, c.page_start, c.ordinal, c.id
""")
_GAPS = {
    "standard_no": "标准号未登记",
    "issue_date": "发布日期未登记",
    "effective_date": "实施日期未登记",
    "cover": "缺少封面文本",
    "low_quality_cover": "封面解析质量较低",
}
_SENSITIVE = re.compile(
    r"(?:[A-Za-z]:[\\/]|\\\\|://|^/|\bBearer\s|(?:token|password|api[_-]?key)\s*[:=])",
    re.I,
)


def _cell(value: str) -> str:
    # Keep standard numbers such as GBZ/T intact. Never include a path, URL or credential.
    value = " ".join(value.split())
    if _SENSITIVE.search(value):
        return "内容已隐藏，请在文档管理中核对"
    return value.replace("|", r"\|").replace("<", "&lt;").replace(">", "&gt;")


def _section(title: str, note: str, headers: list[str], rows: list[tuple]) -> list[str]:
    if not rows:
        return []
    lines = [f"## {title}（{len(rows)}）", "", note, ""]
    for row in [headers, ["---"] * len(headers), *rows]:
        lines.append("| " + " | ".join(_cell(v) for v in row) + " |")
    return [*lines, ""]


def _table_findings(conn, names: dict[str, str]) -> tuple[int, list, list]:
    count, blocked, local = 0, [], []
    for row in conn.execute(_TABLES).mappings():
        table = table_payload(row)
        if table.get("non_table"):
            continue
        count += 1
        if not table["needs_review"]:
            continue
        start, end = row["page_start"], row["page_end"]
        if table.get("correction"):
            start, end = table["correction"]["pages"]
        pages = str(start) if start == end else f"{start}–{end}"
        match = re.match(r"^附?表\s*(?:[A-Z]\s*\.\s*)?\d+(?:[.\-]\d+)*", table["caption"] or "")
        label = re.sub(r"\s+", "", match[0]) if match else f"本页第 {row['page_index']} 块"
        location = (names[str(row["document_id"])], pages, label)
        if table["review_reasons"]:
            blocked.append((*location, "。".join(table["review_reasons"])))
        else:
            positions = [
                f"第 {i} 行第 {j} 格"
                for i, cells in enumerate(table["rows"], 1)
                for j, cell in enumerate(cells, 1)
                if "【待核" in cell["text"]
            ]
            local.append((*location, "、".join(positions)))
    return count, blocked, local


def build_report(conn, as_of: date) -> str:
    records = [r for r in load_catalog(conn) if r["status"] == "searchable"]
    audit = audit_catalog(records, as_of.isoformat())
    names = {r["document_id"]: r["title"] or "未命名文件" for r in audit["items"]}
    total, blocked, local = _table_findings(conn, names)
    originals = [(r["title"], r["original_issue"]) for r in records if r.get("original_issue")]
    versions, maintenance = [], []
    for item in audit["items"]:
        title = names[item["document_id"]]
        if item["status"] != "eligible":
            state = "暂排除" if item["status"] == "excluded" else "待核实"
            versions.append((state, title, "。".join(item["reasons"])))
        elif item["catalog_gaps"]:
            gaps = [_GAPS[key] for key in item["catalog_gaps"]]
            if item["date_source"] == "cover":
                gaps.append("本次实施日期取自封面，需核实后补录")
            elif item["date_source"] == "checked_cover":
                gaps.append(
                    f"原件封面已核对，{item['standard_no']} 于 {item['effective_date']} 实施"
                )
            elif item["date_source"] == "verified_source":
                gaps.append(f"已核原件及出处，{item['standard_no']}，详见版本核查记录")
            maintenance.append((title, "、".join(gaps)))
    duplicates = [
        (edition, "、".join(names[key] for key in keys))
        for edition, keys in sorted(audit["duplicate_editions"].items())
    ]
    counts, gaps = audit["counts"], audit["catalog_gaps"]
    lines = [
        "# 评价报告标准与表格待核清单",
        "",
        f"评价基准日为 **{as_of}**。本次检查 {audit['total']} 份可检索文件，"
        f"以及当前入库版本中 {total} 个可见表格块。跨页表格可能分成多块，"
        "已按原件还原为文字的块不计入表格。",
        "",
        "| 检查范围 | 需核对 | 其他结果 |",
        "| --- | --- | --- |",
        f"| 文件版本 | {counts['review']} 份待核实，{counts['excluded']} 份暂排除 | "
        f"{counts['eligible']} 份通过库内版本初筛 |",
        f"| 原件可用性 | {len(originals)} 份待核实 | "
        f"{len(records) - len(originals)} 份原件与入库摘要一致 |",
        f"| 表格 | {len(blocked)} 块整表待核，{len(local)} 块仅局部待核 | "
        f"{total - len(blocked) - len(local)} 块未触发检查规则 |",
        f"| 逐份查证 | {audit['verified_sources']} 份已核查 | 包含核查后待核实和排除项 |",
        f"| 目录 | {len(duplicates)} 组存在同号同版主件 | "
        f"{audit['inferred_from_cover']} 份日期来自封面识别，"
        f"{audit['checked_covers']} 份来自已核对的原件封面 |",
        "",
        f"目录中有 {gaps.get('standard_no', 0)} 份未登记标准号，"
        f"{gaps.get('issue_date', 0)} 份未登记发布日期，"
        f"{gaps.get('effective_date', 0)} 份未登记实施日期，"
        f"{gaps.get('low_quality_cover', 0)} 份封面解析质量较低。",
        "",
        "先核对本项目拟采用的文件和表格。同一文件可能有多项问题，各项数量不能相加。"
        "初筛只检查库内记录，仍需查证正式发布信息、适用范围和修改单。"
        "表格页码按 PDF 文件页序计，未标记的单元格仍应对照原件核实。",
        "",
    ]
    lines += _section(
        "优先核对 · 原件可用性",
        "请先核对数据库对应的存储目录和备份。解析文本无法证明原件完整。",
        ["文档名称", "检查结果"],
        originals,
    )
    lines += _section(
        "优先核对 · 整表暂停引用",
        "核对整张原表的表头、条件、单位与表注。修正解析结果后重新检查。",
        ["文档名称", "PDF 页", "表号或位置", "暂停原因"],
        blocked,
    )
    lines += _section(
        "优先核对 · 文件版本与修改范围",
        "从文件封面、发布公告及相关修改文件核对以下问题。法规等无标准号文件应另查文号与施行日期。",
        ["状态", "文档名称", "原因"],
        sorted(versions),
    )
    lines += _section(
        "按引用位置核对 · 局部待核",
        "以下单元格已有待核标记，核实前不可引用其数值。行号从解析表头开始，"
        "格号按该行原始单元格计数，均从 1 起算。合并单元格可能使格号与显示列号不同。",
        ["文档名称", "PDF 页", "表号或位置", "待核位置"],
        local,
    )
    lines += _section(
        "目录维护 · 同号同版主件",
        "比较来源、完整性与扫描质量，确认应优先使用的原件。仅凭编号相同不能认定内容重复。",
        ["标准编号", "同版文档名称"],
        duplicates,
    )
    lines += _section(
        "目录维护 · 补录与封面复核",
        "仅列已通过版本初筛且存在目录缺项或封面质量问题的文件，避免重复列出版本待核项。",
        ["文档名称", "维护任务"],
        maintenance,
    )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="只读检查可检索文件及表格，生成 Markdown 清单")
    parser.add_argument(
        "--as-of", required=True, type=date.fromisoformat, help="评价基准日 YYYY-MM-DD"
    )
    parser.add_argument("--out", required=True, type=Path, help="新建的 Markdown 文件")
    args = parser.parse_args()
    if args.out.exists():
        parser.error("输出文件已存在，请指定新文件名")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            report = build_report(conn, args.as_of)
        with args.out.open("x", encoding="utf-8", newline="\n") as output:
            output.write(report)
    except SQLAlchemyError:
        parser.error("只读检查失败，请核对数据库配置和访问权限")
    except FileExistsError:
        parser.error("输出文件已存在，请指定新文件名")
    except OSError:
        parser.error("清单写入失败，请核对输出目录和写入权限")


if __name__ == "__main__":
    main()
