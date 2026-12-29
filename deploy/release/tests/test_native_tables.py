"""Exercise the PDF-native path with generated pages and an isolated in-memory index."""

import hashlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from occupational_health.services.reporting.checked_limits import Limit
from occupational_health.services.retrieval import table_evidence
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import apply_reviews as reviews

SAMPLE = Limit(1, "7", "样品(试验)", "12-34-5;67-89-0", "1.2", "4", "-")
CHANGE = "第1号修改单 一、第4.1条 表1 序号7 的内容修改为："


def _pdf(root, title="表1（续）", *, duplicate=False, twa="1.2", unit="mg/m3"):
    """Synthetic two-level table with a physical break inside the second identifier."""
    stream = io.BytesIO()
    pdf = Canvas(stream, pagesize=(900, 350))
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf.setFont("STSong-Light", 12)
    pdf.drawString(50, 310, title)
    x = [20, 68, 175, 280, 391, 466, 551, 626, 795, 860]
    bottom = 90 if duplicate else 150
    for i, start in enumerate(x):
        pdf.line(start, bottom, start, 230 if i in (5, 6) else 270)
    for y in range(bottom, 211, 60):
        pdf.line(x[0], y, x[-1], y)
    pdf.line(x[0], 270, x[-1], 270)
    pdf.line(x[4], 230, x[7], 230)
    for i, token in enumerate(
        (
            "序号",
            "中文名",
            "英文名",
            "化学文摘号CAS号",
            "OELs " + unit,
            "",
            "",
            "临界不良健康效应",
            "备注",
        )
    ):
        pdf.drawString(x[i] + 5, 245, token)
    for i, token in enumerate(("MAC", "PC-TWA", "PC-STEL"), 4):
        pdf.drawString(x[i] + 5, 219, token)
    for y in range(bottom, 200, 60):
        for i, token in enumerate(
            ("7", "样品（试验）", "Sample", "12-34-5;67-", "-", twa, "4", "模拟", "-")
        ):
            pdf.drawString(x[i] + 5, y + 28, token)
        pdf.drawString(x[3] + 5, y + 10, "89-0")
    pdf.save()
    data = stream.getvalue()
    h = hashlib.sha256(data).hexdigest()
    path = root / "objects" / h[:2] / (h + ".pdf")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture
def original(tmp_path, monkeypatch):
    path = _pdf(tmp_path)
    monkeypatch.setattr(reviews, "MAIN", path.stem)
    monkeypatch.setitem(reviews.AIR, "xylene_limit", SAMPLE)
    return path


def test_native_grid_survives_html_and_replay(original, monkeypatch):
    monkeypatch.setattr(table_evidence, "correction", lambda _: (None, ""))
    result = list(reviews.verified_missing_rows(original, []))
    assert result == list(reviews.verified_missing_rows(original, []))
    [(identifier, record)] = result
    assert record["rows"][-1][3] == "12-34-5;\n67-89-0"
    parent = reviews.parent_for(identifier, record, 0)
    payload = table_evidence.table_payload(parent, query="67-89-0")
    assert not payload["needs_review"] and payload["matched_row_indices"] == [2]
    assert reviews.checked_cells("xylene_limit", payload["markdown"])["pc_twa"] == "1.2"
    assert not list(reviews.verified_missing_rows(original, [{"pages": [1, 2]}]))
    with pytest.raises(ValueError, match="原件"):
        list(reviews.verified_missing_rows(original, [], digest=reviews.FIRST))
    original.write_bytes(b"replacement")
    with pytest.raises(ValueError, match="原件"):
        list(reviews.verified_missing_rows(original, []))


@pytest.mark.parametrize(
    "options",
    [{"duplicate": True}, {"unit": "ppm"}, {"twa": "12"}, {"title": "表10（续）"}],
)
def test_native_grid_rejects_ambiguous_or_changed_cells(tmp_path, monkeypatch, options):
    path = _pdf(tmp_path, **options)
    monkeypatch.setattr(reviews, "MAIN", path.stem)
    monkeypatch.setitem(reviews.AIR, "xylene_limit", SAMPLE)
    assert not list(reviews.verified_missing_rows(path, []))


def test_amendment_requires_its_own_table_and_serial(tmp_path, monkeypatch):
    monkeypatch.setitem(reviews.AIR, "benzene_limit", SAMPLE)
    for title in (
        CHANGE,
        CHANGE.replace("序号7", "序号8"),
        CHANGE.replace("表1", "表4"),
        "表1（续）",
    ):
        path = _pdf(tmp_path, title=title)
        monkeypatch.setattr(reviews, "FIRST", path.stem)
        rows = list(reviews.verified_missing_rows(path, []))
        assert bool(rows) == (title == CHANGE)


SCAN = (
    "11.2.1每周工作5d,每天工作8h,稳态85dB(A),非稳态85dB(A)；"
    "每周工作5d,每天工作时间不等于8h,需计算8h等效声级,限值85dB(A)；"
    "每周工作不是5d,需计算40h等效声级,限值85dB(A)，见表9。"
    "表9·工作场所噪声职业接触限值\n接触时间 接触限值dB( 备注\n"
    "5d/w, 85 非稳态噪声计算8h等效声级\n"
    "5d/w,≠d 85 计算8h等效声级\n"
    "≠5d/w 85 计算40h等效声级\n11.2.2"
)


def test_scan_reconciles_clause_and_table_without_filling_conflicts():
    data = reviews._noise_table(SCAN, 8)
    parent = reviews.parent_for("example", data, 0)
    assert reviews._verified_grid(
        "noise_limit", data["caption"], parent["table_html"], parent["text"]
    )
    assert reviews._noise_table(SCAN.replace("5d/w,≠d", "5d/w,≠"), 8)==data
    for before, after in [
        ("5d/w,≠d", "5d/w,="),
        ("5d/w,≠d", "5d/w,"),
        ("5d/w,≠d", "5d/w,≠7h/d"),
        ("5d/w,≠d", "5d/w,=8h/d"),
        ("≠5d/w", "≠6d/w"),
        ("限值dB(", "限值dB(C)"),
        ("工作时间不等于", "工作时间等于"),
        ("85 计算40h", "86 计算40h"),
        ("见表9", "见表10"),
    ]:
        try:
            candidate = reviews._noise_table(SCAN.replace(before, after), 8)
        except ValueError:
            continue
        assert not candidate


def test_scan_only_reads_the_registered_page_and_skips_ocr_failures(
    tmp_path, monkeypatch
):
    path = tmp_path / "example.pdf"
    pdf = Canvas(str(path))
    for page in range(8):
        pdf.drawString(90, 100, str(page + 1))
        pdf.showPage()
    pdf.save()
    monkeypatch.setattr(reviews, "NOISE", reviews.sha(path))
    full = (
        SCAN.replace("dB( 备注", "[dB(A)] 备注")
        .replace("5d/w, 85", "5d/w,=8h/d 85")
        .replace("5d/w,≠d", "5d/w,≠8h/d")
    )
    read = MagicMock(return_value=full)
    [(tid, data)] = reviews.verified_missing_rows(path, [], ocr=read)
    read.assert_called_once_with(path, 8)
    assert data["pages"] == [8, 8]
    assert [(tid, data)] == list(
        reviews.verified_missing_rows(path, [], ocr=lambda *_: SCAN)
    )
    read.reset_mock()
    assert not list(reviews.verified_missing_rows(path, [{"pages": [7, 8]}], ocr=read))
    read.assert_not_called()
    read.side_effect = reviews.ApiError(503, "MODEL_UNAVAILABLE", "模拟不可用")
    assert not list(reviews.verified_missing_rows(path, [], ocr=read))
    read.side_effect = None
    read.return_value = SCAN.replace("85", "83")
    assert not list(reviews.verified_missing_rows(path, [], ocr=read))


def test_attach_clean_install_replay_edits_and_signed_upgrade(
    original, tmp_path, monkeypatch
):
    engine = create_engine("sqlite://")
    monkeypatch.setattr(
        engine.dialect.type_compiler_instance,
        "visit_JSONB",
        lambda *_a, **_k: "JSON",
        raising=False,
    )
    for model in (reviews.Page, reviews.Chunk, reviews.DocumentTag):
        model.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    doc = SimpleNamespace(
        id=uuid4(),
        current_version_id=uuid4(),
        active_pipeline_revision=uuid4(),
        masking_revision=0,
    )
    version = SimpleNamespace(id=doc.current_version_id)
    file = SimpleNamespace(sha256=original.stem, page_count=1)
    owner = {original.stem: str(doc.id)}
    (tmp_path / "installed_catalog.json").write_text(json.dumps(owner), "utf8")
    monkeypatch.setattr(reviews, "SessionLocal", sessions)
    monkeypatch.setattr(reviews, "sources", lambda db: [(doc, version, file, "")])
    monkeypatch.setattr(reviews, "expected", lambda: pytest.fail("未提供登记校订"))
    monkeypatch.setattr(reviews, "bindings", lambda *_: pytest.fail("未提供登记校订"))
    monkeypatch.setattr(reviews, "bound", lambda c, *args: c.table_id == "signed")
    monkeypatch.setattr(reviews, "point_payload", lambda c, d, t: {})
    monkeypatch.setattr(reviews, "ready", lambda client: None)
    client, embed, indexer = MagicMock(), MagicMock(), MagicMock()
    embed.return_value.__enter__.return_value.embed.side_effect = lambda texts: [
        [0.0] for _ in texts
    ]
    monkeypatch.setattr(reviews, "EmbeddingClient", embed)
    monkeypatch.setattr(reviews, "QdrantIndexer", lambda c: indexer)
    monkeypatch.setattr(reviews, "qdrant", lambda: client)
    assert reviews.attach(tmp_path, {}, {}) == 0
    assert reviews.active_native(tmp_path) == 0
    doc.masking_revision = 1
    assert reviews.attach(tmp_path, {}, owner) == 0
    assert not indexer.upsert.called
    doc.masking_revision = 0
    assert reviews.attach(tmp_path, {}, owner) == 0
    assert reviews.active_native(tmp_path) == 1
    assert reviews.active_reviews(tmp_path) == 0
    assert not (tmp_path / "reviewed_tables.json").exists()
    assert reviews.attach(tmp_path, {}, owner) == 0
    assert indexer.upsert.call_count == 1
    with sessions.begin() as db:
        parts = list(db.scalars(select(reviews.Chunk).order_by(reviews.Chunk.ordinal)))
        assert [c.chunk_role for c in parts] == ["parent", "child"]
        parent, child = parts
        cid = str(child.id)
        pid = parent.id
        parent.is_edited = True
    [(tid, value)] = reviews.verified_missing_rows(original, [])
    incoming = {original.stem + ":1:1:example": {"checksum": "test", "data": value}}
    monkeypatch.setattr(reviews, "expected", lambda: {"signed": "test"})
    monkeypatch.setattr(
        reviews,
        "bindings",
        lambda entries: [("signed", {"key": key}, "test") for key in entries],
    )
    assert reviews.attach(tmp_path, incoming, owner) == 0
    assert reviews.active_native(tmp_path) == 0
    assert not client.set_payload.called
    with sessions.begin() as db:
        db.get(reviews.Chunk, pid).is_edited = False
    assert reviews.attach(tmp_path, incoming, owner) == 1
    assert reviews.active_native(tmp_path) == 0
    client.set_payload.assert_called_once_with(
        reviews.COLLECTION, {"index_visible": False}, [cid], wait=True
    )
    assert reviews.attach(tmp_path, incoming, owner) == 0
    assert indexer.upsert.call_count == 2
    with sessions() as db:
        all_chunks = list(db.scalars(select(reviews.Chunk)))
        assert len(all_chunks) == 4
        assert {c.table_id for c in all_chunks if c.index_visible} == {"signed"}
        assert {c.table_id for c in all_chunks if not c.index_visible} == {tid}
    engine.dispose()


def test_direct_row_lookup_requires_identical_live_source_and_scope():
    from occupational_health.services.reporting import workflow, checked_limits

    raw = reviews._noise_table(SCAN, 8)
    text = reviews.parent_for("example", raw, 0)["text"]
    key = "noise_limit"
    item = dict(id=key, kind="limit", standards=["GBZ 2.2"])
    day = "2026-12-25"
    authoritative = dict(
        id="row",
        document_id="doc",
        document_name="试验文件",
        standard_no="GBZ 2.2-2007",
        lifecycle_status="current",
        document_role="main",
        block_type="table",
        text=text,
        page_start=8,
        page_end=8,
        version_check={"status": "eligible"},
    )
    seen = []

    class Search:
        @staticmethod
        def verified_table(label, as_of):
            assert (label, as_of) == (key, day)
            return authoritative

        @staticmethod
        def checked_source(h, page, as_of, *, chunk_id=None):
            seen.append((h, page, as_of, chunk_id))
            yield dict(authoritative, text=Search.reopened)

    engine = Search()
    Search.reopened = text
    refs = []
    workflow._native_candidate(
        item, engine, day, refs, {"document_ids": ["another-doc"]}
    )
    assert not refs and not seen
    Search.reopened = text.replace("85", "90")
    workflow._native_candidate(item, engine, day, refs, {})
    assert not refs and seen
    Search.reopened = text
    workflow._native_candidate(item, engine, day, refs, {})
    assert refs[0]["native_verification"] and refs[0]["pages"] == "8"
    assert seen[-1] == (checked_limits.NOISE, 8, day, "row")
    refs.clear()
    for change in (
        dict(is_edited=True),
        dict(needs_review=True),
        dict(version_check={"status": "review"}),
    ):
        previous = authoritative.copy()
        authoritative.update(change)
        workflow._native_candidate(item, engine, day, refs, {})
        assert not refs
        authoritative.clear()
        authoritative.update(previous)


def test_locators_use_identical_digests_and_table_ids():
    from occupational_health.services.reporting.checked_limits import native_location

    for key in [*reviews.AIR, "noise_limit"]:
        h, page, ident = native_location(key)
        assert reviews._targets(h)[ident] == (key, page)
    assert native_location("unknown") is None
