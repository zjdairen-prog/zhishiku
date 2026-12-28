"""A private transcription is valid only for the reviewed PDF, page span and table."""

import hashlib
import json
import uuid
from types import SimpleNamespace

import pytest

from occupational_health.core.config import Settings
from occupational_health.services.reporting.workflow import _table_excerpt
from occupational_health.services.retrieval import service, table_corrections
from occupational_health.services.retrieval.table_evidence import table_payload


@pytest.fixture
def reviewed(tmp_path, monkeypatch):
    content = b"%PDF-1.7 source fixture"
    sha = hashlib.sha256(content).hexdigest()
    pdf = tmp_path / "objects" / sha[:2] / f"{sha}.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(content)
    record = dict(
        table_html="<table><tr><td>名称</td><td>编号</td></tr>"
        "<tr><td>测试项</td><td>532-27-5</td></tr></table>",
        page_start=7,
        page_end=7,
        file_sha256=sha,
        table_id="local-review",
        page_offsets={"row_start": 36, "row_end": 40},
    )
    data = dict(
        pages=[7, 8],
        caption="表 2",
        note="核对原件跨页表",
        depth=1,
        rows=[["名称", "CAS号", "PC-TWA"], [["测试项", 2, 1], "532-27-4", "2"], ["其他形态", "3"]],
    )
    key = table_corrections.table_key(record)
    index = tmp_path / "reviewed_tables.json"
    monkeypatch.setattr(
        table_corrections, "get_settings", lambda: SimpleNamespace(storage_root=tmp_path)
    )

    def save():
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True).encode()
        digest = hashlib.sha256(key.encode() + raw).hexdigest()
        monkeypatch.setattr(table_corrections, "_expected", lambda: {"local-review": digest})
        doc = {"format": 1, "tables": {key: {"data": data, "checksum": digest}}}
        index.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf8")

    save()
    return record, data, pdf, index, save


def test_reviewed_table_rematches_and_preserves_merged_condition(reviewed):
    record, *_ = reviewed
    hit = table_payload(record, {"row_start": 36, "row_end": 37}, query="532-27-4")
    assert not hit["needs_review"] and hit["matched_row_indices"] == [1]
    assert not hit["matched_row_range"] and hit["row_range"] == [1, 3]
    assert hit["correction"] == {"pages": [7, 8], "note": "核对原件跨页表"}
    assert "532-27-5" not in str(hit)
    excerpt, issues = _table_excerpt(dict(hit, matched_row_indices=[2]), "测试项")
    assert not issues and "测试项 | 其他形态 | 3" in excerpt
    amended = table_payload(record, amendments={"532-27-4": "第1号修改单"})
    assert "第1号修改单" in amended["markdown"]
    assert "修改单" not in table_payload(record, include_raw=True)["markdown"]


def test_notes_and_values_are_masked_without_mutating_cached_source(reviewed):
    record, data, _, _, save = reviewed
    data["warn"] = data["note"] = data["rows"][-1][0] = "姓名：李明"
    save()
    hit = table_payload(record)
    assert hit["needs_review"] and "李明" not in str(hit)
    assert "李明" in table_payload(record, include_raw=True)["markdown"]


def test_reviewed_prose_is_never_exposed_as_a_numeric_table(reviewed):
    record, data, _, _, save = reviewed
    data.pop("rows")
    data.update(non_table=True, text="示例文字", note="原为引用清单", warn="题名待核")
    save()
    hit = table_payload(record)
    assert hit["non_table"] and hit["markdown"] == "示例文字" and not hit["rows"]
    assert "题名待核" in hit["correction"]["note"]
    assert "532-27" not in str(hit)


def test_row_note_follows_checked_row_and_invalid_row_blocks_patch(reviewed):
    record, data, _, _, save = reviewed
    data.update(cautions=[{"note": "原印符号待核", "rows": [2]}], usage="仅作示范")
    save()
    hit = table_payload(record)
    assert hit["needs_review"] and not hit["review_reasons"]
    assert "【待核" not in hit["rows"][1][-1]["text"]
    assert "【待核" in hit["rows"][2][-1]["text"]
    assert "仅作示范" in hit["markdown"]
    data["cautions"][0]["rows"] = [99]
    save()
    assert table_payload(record)["review_reasons"]


@pytest.mark.parametrize(
    "fault",
    ["pdf", "absent", "page", "ocr", "digest", "manifest", "empty", "layout", "checksum", "header"],
)
def test_on_mismatch_no_transcribed_number_is_reused(reviewed, fault):
    record, data, pdf, index, save = reviewed
    assert table_payload(record).get("correction")
    if fault == "pdf":
        pdf.write_bytes(pdf.read_bytes().replace(b"source", b"second"))
    elif fault == "absent":
        pdf.unlink()
    elif fault == "page":
        record["page_end"] = 8
    elif fault == "ocr":
        record["table_html"] += " "
    elif fault == "digest":
        record.pop("file_sha256")
    elif fault == "manifest":
        index.unlink()
    elif fault == "empty":
        index.write_text('{"format":1,"tables":{}}', encoding="utf8")
    elif fault == "layout":
        data["rows"][1][0][1] = 3
        save()
    elif fault == "header":
        del data["caption"]
        save()
    else:
        index.write_text(
            index.read_text(encoding="utf8").replace("532-27-4", "532-27-422"), encoding="utf8"
        )
    result = table_payload(record)
    assert "correction" not in result and "532-27-4" not in result["markdown"]
    assert result["review_reasons"] and result["needs_review"]


@pytest.mark.parametrize("target", ["original", "review"])
def test_same_length_edit_is_detected_even_with_unchanged_file_stamp(reviewed, monkeypatch, target):
    record, _, pdf, index, _ = reviewed
    path, old, new = (
        (pdf, b"source", b"second") if target == "original" else (index, b"532-27-4", b"532-27-6")
    )
    stamp = path.stat()
    stat = type(path).stat
    monkeypatch.setattr(
        type(path), "stat", lambda p, **kwargs: stamp if p == path else stat(p, **kwargs)
    )
    assert table_payload(record).get("correction")
    path.write_bytes(path.read_bytes().replace(old, new))
    result = table_payload(record)
    assert "correction" not in result and result["needs_review"]


def test_corrected_cas_controls_exact_filter_and_orphans_are_suppressed(reviewed, monkeypatch):
    record, *_ = reviewed
    doc_id, child, parent = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    common = dict(document_id=doc_id, block_type="table", version_number=1, text="532-27-5")
    visible = {
        child: dict(common, chunk_role="child", parent_chunk_id=str(parent)),
        parent: dict(record, **common, chunk_role="parent"),
    }
    stub = SimpleNamespace(retrieve=lambda *a, **kw: [(str(child), 1.0)])
    retriever = service.RetrievalService(Settings(_env_file=None), keyword=stub)
    monkeypatch.setattr(
        service, "visible_chunks", lambda ids: {i: visible[i] for i in ids if i in visible}
    )
    monkeypatch.setattr(retriever, "_contexts", lambda ids: {doc_id: dict(name="本地测试")})

    def search(query):
        return retriever.search(None, query, "keyword", 5, {}, False)["items"]

    item = search("532-27-4")[0]
    assert item["page_end"] == 8 and item["table"]["correction"]
    assert not search("532-27-5")
    visible[parent]["table_html"] = ""
    blocked = search("表格")[0]
    assert blocked["table"]["needs_review"] and "532-27-5" not in blocked["text"]
    visible[parent]["document_id"] = uuid.uuid4()
    assert not search("表格")
    del visible[parent]
    assert not search("表格")
