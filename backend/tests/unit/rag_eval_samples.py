"""rag_eval 单元测试用的样例数据：字段形状照仓库代码的真实返回格式构造。

- HTTP 检索：services/retrieval/service.py 的结果字段 + _table_payload 的 table 字典
  （rows 是未展开的单元格，带 rowspan/colspan）。
- MCP：用 mcp/server.py 里真实的 _table_window_markdown / _table_markdown 生成 table_markdown。
"""

from __future__ import annotations

import json
import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path

from occupational_health.mcp.server import _table_markdown, _table_window_markdown
from rag_eval.schema import GoldenItem, validate_lines

BACKEND = Path(__file__).resolve().parents[2]


@contextmanager
def work_dir():
    """测试用临时目录：放在 backend/var/tmp 下（已被 .gitignore 忽略），用完删除，不写 C 盘。"""
    root = BACKEND / "var" / "tmp" / "rag_eval_tests"
    path = root / uuid.uuid4().hex
    path.mkdir(parents=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def cell(text: str, rowspan: int = 1, colspan: int = 1) -> dict:
    return {"text": text, "rowspan": rowspan, "colspan": colspan}


GBZ21_ROWS = [
    ("1", "安妥", "ANTU", "86-88-4", "-", "0.3", "-", "甲状腺效应；恶心", "-"),
    ("2", "氨", "Ammonia", "7664-41-7", "-", "20", "30", "眼和上呼吸道刺激", "-"),
    ("11", "苯胺", "Aniline", "62-53-3", "-", "3", "-", "高铁血红蛋白血症", "皮"),
    ("12", "苯", "Benzene", "71-43-2", "-", "6", "10", "头晕、头痛；白血病", "皮，G1"),
    ("13", "甲苯", "Toluene", "108-88-3", "-", "50", "100", "中枢神经系统损害", "皮"),
]


def gbz21_table(*, lead: str = "lines", filler: int = 20) -> dict:
    """GBZ 2.1 表 1 的样子：两层表头（OELs 横跨 MAC/PC-TWA/PC-STEL），可选铅的分档行。

    lead="lines"：铅尘/铅烟用换行分在一格里；lead="glued"：粘连成“铅尘铅烟”“0.050.03”；
    lead=None：没有铅这一行。
    """
    header = [
        cell("序号", 2),
        cell("中文名", 2),
        cell("英文名", 2),
        cell("化学文摘号CAS号", 2),
        cell("OELs mg/m³", 1, 3),
        cell("临界不良健康效应", 2),
        cell("备注", 2),
    ]
    rows = [header, [cell("MAC"), cell("PC-TWA"), cell("PC-STEL")]]
    rows.extend([cell(value) for value in row] for row in GBZ21_ROWS)
    if lead == "lines":
        rows.append(
            [
                cell("224"),
                cell("铅及其无机化合物（按Pb计）\n铅尘\n铅烟"),
                cell("Lead and inorganic Compounds, as Pb"),
                cell("7439-92-1（Pb）"),
                cell("-"),
                cell("0.05\n0.03"),
                cell("-"),
                cell("中枢神经系统损害"),
                cell("G2B"),
            ]
        )
    elif lead == "glued":
        rows.append(
            [
                cell("224"),
                cell("铅及其无机化合物（按Pb计）铅尘铅烟"),
                cell("Lead and inorganic Compounds, as Pb Lead dust Lead fume"),
                cell("7439-92-1（Pb）--"),
                cell("--"),
                cell("0.050.03"),
                cell("--"),
                cell("中枢神经系统损害"),
                cell("G2B（铅），G2A（铅的无机化合物）"),
            ]
        )
    for index in range(filler):
        rows.append(
            [
                cell(value)
                for value in (str(300 + index), f"物质{index}", "X", "-", "-", "1", "-", "x", "-")
            ]
        )
    return table_payload(rows, "表1 工作场所空气中化学有害因素职业接触限值")


def dust_table() -> dict:
    """GBZ 2.1 表 2 的样子：PC-TWA 横跨总尘/呼尘；矽尘按游离 SiO2 含量分三档（换行写在一格）。"""
    header = [
        cell("序号", 2),
        cell("中文名", 2),
        cell("英文名", 2),
        cell("化学文摘号CAS号", 2),
        cell("PC-TWA mg/m3", 1, 2),
        cell("临界不良健康效应", 2),
        cell("备注", 2),
    ]
    rows = [header, [cell("总尘"), cell("呼尘")]]
    rows.append(
        [
            cell("40"),
            cell("矽尘\n10 %≤游离SiO₂含量≤50 %\n50 %＜游离SiO₂含量≤80 %\n游离SiO₂含量＞80 %"),
            cell("Silica dust"),
            cell("14808-60-7"),
            cell("1\n0.7\n0.5"),
            cell("0.7\n0.3\n0.2"),
            cell("矽肺"),
            cell("G1（结晶型）"),
        ]
    )
    rows.append(
        [
            cell(value)
            for value in (
                "39",
                "碳纤维粉尘",
                "Carbon fiber dust",
                "-",
                "3",
                "-",
                "上呼吸道刺激",
                "-",
            )
        ]
    )
    return table_payload(rows, "表2 工作场所空气中粉尘职业接触限值")


def table_payload(rows: list[list[dict]], caption: str) -> dict:
    """照 services/retrieval/service.py::_table_payload 的字段。"""
    return {
        "id": "tbl-1",
        "caption": caption,
        "header": "| " + " | ".join(item["text"] for item in rows[0]) + " |",
        "total_rows": len(rows),
        "row_count": len(rows),
        "column_count": sum(item.get("colspan", 1) for item in rows[0]),
        "row_range": [1, len(rows)],
        "rows": rows,
    }


def api_item(
    document_name: str = "GBZ2.1规范.pdf",
    *,
    table: dict | None = None,
    text: str = "",
    parent_text: str | None = None,
    document_id: str = "doc-gbz21",
    score: float = 0.0312,
    **meta,
) -> dict:
    """一条 HTTP 检索结果（SearchResult 的全部字段）。"""
    item = {
        "chunk_id": str(uuid.uuid4()),
        "parent_chunk_id": None,
        "matched_chunk_id": str(uuid.uuid4()),
        "text": text or (json.dumps(table, ensure_ascii=False)[:200] if table else ""),
        "parent_text": parent_text,
        "document_id": document_id,
        "document_name": document_name,
        "version_number": 1,
        "page_start": 7,
        "page_end": 8,
        "category": {"id": "c1", "code": "chemical", "name": "化学毒物"},
        "tags": [],
        "lifecycle_status": "current",
        "document_role": "main",
        "standard_no": None,
        "related_documents": [],
        "amendment_notice": None,
        "scores": {"rrf": score},
        "recall_sources": ["keyword"],
        "highlights": [],
        "kind": "table" if table else "chunk",
        "table": table,
    }
    item.update(meta)
    return item


def api_data(*items: dict) -> dict:
    """POST /api/v1/search 的 data。"""
    return {
        "items": list(items),
        "total": len(items),
        "took_ms": 12,
        "mode": "hybrid",
        "ranking": "RRF(k=60), equal weights",
        "degraded": False,
        "degraded_sources": [],
        "suggestions": [],
    }


def mcp_result_from_api(item: dict, *, query: str = "", detail: str = "brief") -> dict:
    """把一条 HTTP 结果按 mcp/server.py::search_knowledge 的规则转成 MCP 结果。"""
    start, end = item.get("page_start"), item.get("page_end")
    result = {
        "document": item.get("document_name"),
        "document_id": item.get("document_id"),
        "pages": f"{start}-{end}" if start and end and start != end else str(start or ""),
        "kind": item.get("kind"),
        "chunk_id": item.get("chunk_id"),
        "matched_chunk_id": item.get("matched_chunk_id"),
        "version_number": item.get("version_number"),
        "lifecycle_status": item.get("lifecycle_status"),
        "document_role": item.get("document_role"),
        "standard_no": item.get("standard_no"),
        "related_documents": item.get("related_documents") or [],
        "amendment_notice": item.get("amendment_notice"),
        "score": round(float((item.get("scores") or {}).get("rrf") or 0), 4),
    }
    table = item.get("table")
    if table:
        if detail == "brief":
            markdown, preview = _table_window_markdown(table, query)
        else:
            markdown, preview = _table_markdown(table), {"row_window": False}
        result.update(
            table_markdown=markdown,
            table_preview=preview,
            row_count=table.get("row_count"),
            column_count=table.get("column_count"),
            row_range=table.get("row_range"),
        )
    else:
        text = (item.get("text") or "").strip()
        result["text"] = text if len(text) <= 600 else f"{text[:600]}…（已截断）"
    return result


def mcp_payload(*results: dict, query: str = "q") -> dict:
    """MCP search_knowledge 返回的字典。"""
    return {
        "query": query,
        "mode": "hybrid",
        "detail": {"requested": "auto", "effective": "brief", "reason": "default"},
        "scenario": None,
        "scenario_source": "none",
        "total": len(results),
        "took_ms": 15,
        "degraded": False,
        "results": list(results),
        "citation_rule": "引用时写明文档名与页码；数值与标准号原样照抄。",
    }


def golden_record(**overrides) -> dict:
    record = {
        "id": "g1-benzene",
        "group": "g1",
        "category": "limit_value",
        "query": "苯的PC-TWA和PC-STEL是多少",
        "alt_queries": ["苯 职业接触限值"],
        "source": {
            "file": "GBZ2.1规范.pdf",
            "standard": "GBZ 2.1-2019",
            "pdf_page": 7,
            "printed_page": "4",
            "locator": "表1 序号12",
        },
        "doc_type": "text",
        "expected_docs": ["GBZ2.1规范.pdf"],
        "reference_contexts": ["12 | 苯 | Benzene | 71-43-2 | — | 6 | 10"],
        "answer": "苯：PC-TWA 6，PC-STEL 10（原表值）",
        "key": "苯",
        "expect": [
            {"field": "PC-TWA", "value": "6", "unit": "mg/m³"},
            {"field": "PC-STEL", "value": "10", "unit": "mg/m³"},
        ],
        "forbidden": [],
        "formula": None,
        "verified_by": "text_layer",
        "evidence": "测试数据",
    }
    record.update(overrides)
    return record


def golden(**overrides) -> GoldenItem:
    report = validate_lines([json.dumps(golden_record(**overrides), ensure_ascii=False)])
    assert not report.errors, report.errors
    return report.items[0]
