"""Offline tests for reviewed sources, alternate forms and evidence precedence."""

import copy
import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import apply_reviews as ar
import build_public as bp
import release_library as lib


@pytest.fixture
def data():
    return bp.public_catalog()


def test_only_reviewed_originals_and_documents(data):
    raw = bp.k.read(bp.k.BASE / "catalog.json")["documents"]
    records = bp.k.read(bp.k.BASE / "origin_audit.json")["entries"]
    assert len(records) == 67
    assert {x["id"] for x in records} == {
        r["id"] for r in raw if r["mode"] not in ("online", "bundle")
    }
    approved = {x["id"] for x in records if "file" in x}
    assert len(approved) == 18
    docs = data["documents"]
    for item in records:
        i = item["id"]
        orig = raw[i - 1]
        assert orig["sha256"] == item["original"]
        d = docs[i - 1]
        assert orig["sha256"] in lib.fingerprints(d)
        assert (d["mode"] == "online") == (i in approved)
        if i not in approved:
            assert not d.get("url") and "permission" not in d
    assert docs[202]["status"] == docs[32]["status"] == "review"
    assert all(docs[i - 1]["mode"] == "manual" for i in [203, 300, 500, 174, 306])
    assert not lib.safe_url(docs[202]["references"][0], download=True)
    assert all(
        docs[i - 1]["mode"] == "catalog" for i in [32, 123, 165, 331, 369, 463, 552]
    )
    assert not lib.safe_url("https://rsj.wuhan.gov.cn/other.pdf", download=True)
    assert not lib.safe_url("https://www.gjxfj.gov.cn/other.htm", download=True)
    for old in (False, True):
        probe = lib.inventory_probe(data, legacy=old)
        assert all(
            "url" not in row and "legacy" not in row for row in probe["documents"]
        )


@pytest.mark.parametrize("i", [53, 139, 162, 185, 293, 339, 409, 488, 542])
def test_alternate_keeps_exact_original_identity_and_extension(data, i, tmp_path):
    row = data["documents"][i - 1]
    before = bp.k.read(bp.k.BASE / "catalog.json")["documents"][i - 1]
    current, legacy = lib.choices([row])
    for key in lib.LEGACY_FIELDS:
        assert before[key] == legacy[key]
    assert current["sha256"] != legacy["sha256"]
    assert "url" not in legacy and "permission" not in legacy
    existing = {legacy["sha256"]}
    assert lib.stage(
        tmp_path, tmp_path, data, None, existing, ids={i}, online=True, confirmed=True
    ) == ({}, {})
    row["legacy"]["suffix"] = ".md" if before["suffix"] == ".pdf" else ".pdf"
    with pytest.raises(ValueError):
        lib.validate(data)


@pytest.mark.parametrize("i", [162, 488, 542])
def test_html_identity_is_double_bound(data, i, tmp_path):
    row = data["documents"][i - 1]
    assert lib.verified_web(row) and lib.reviewed(row)
    for key, replacement in [
        ("transport", "a" * 64),
        ("sha256", "b" * 64),
        ("suffix", ".pdf"),
        ("url", row["url"] + "?test=1"),
    ]:
        changed = copy.deepcopy(data)
        d = changed["documents"][i - 1]
        d[key] = replacement
        assert not lib.reviewed(d)
        with pytest.raises(ValueError):
            lib.validate(changed)
    path = tmp_path / row["transport"]
    path.write_bytes(b"not the requested regulation")
    assert lib.sha(path) != row["transport"]


def test_verified_grid_replay_manual_upgrade_and_retirement(monkeypatch, tmp_path):
    item = dict(
        key="sample",
        pages=[4, 5],
        caption="合成跨页表",
        depth=1,
        rows=[["名称", "数值"], ["试验", "1"]],
        note="仅测试",
    )
    digest = "e" * 64
    tid = ar.native_table_id(digest, 4, "sample")
    expected = ar.parent_for(tid, item, 0)

    def chunk(role, text):
        return SimpleNamespace(
            id=role,
            chunk_role=role,
            chunker_version=ar.NATIVE_VERSION,
            table_id=tid,
            raw_text=text,
            masked_text=text,
            is_edited=False,
            masking_revision=0,
            page_start=4,
            page_end=5,
            content_hash=hashlib.sha256(text.encode()).hexdigest(),
            section_title=item["caption"],
            table_html=expected["table_html"],
            index_visible=True,
            page_offsets={"header_rows": 1},
            parent_chunk_id="parent" if role == "child" else None,
        )

    parent = chunk("parent", expected["text"])
    child_spec = ar.build_children_from_parents([expected], 256, 512, 0)[0]
    child = chunk("child", child_spec["text"])
    child.ordinal = 1
    child.page_offsets = child_spec["page_offsets"]
    module = SimpleNamespace(
        targets=lambda _: {"sample": 4},
        evidence=lambda *_: dict(items=[item], rejected=[]),
    )
    monkeypatch.setitem(ar._GRID_SUPPORT, digest, module)
    monkeypatch.setattr(ar, "_original", lambda *_: tmp_path / "sample")
    monkeypatch.setattr(ar, "_native_chunks", lambda *_: {tid: [parent, child]})
    retired = set()
    args = (None, tmp_path, None, digest)
    assert not ar._grid_changes(*args, [], retired)
    assert not retired and parent.index_visible and child.index_visible
    parent.table_html += "changed"
    assert ar._grid_changes(*args, [], retired) == {tid: item}
    assert retired == {"child"} and not parent.index_visible and not child.index_visible
    retired.clear()
    parent.index_visible = child.index_visible = True
    assert not ar._grid_changes(*args, [("signed", dict(pages=[5, 5]))], retired)
    assert retired == {"child"} and not parent.index_visible and not child.index_visible


def test_compressed_government_response_without_ambiguous_ranges(data, tmp_path):
    import gzip
    import io

    class Response(io.BytesIO):
        status = 200
        headers = {"Content-Encoding": "gzip", "Content-Type": "text/html"}

        def geturl(self):
            return page["url"]

    class Server:
        def open(self, req, timeout):
            assert not req.has_header("Range")
            return Response(gzip.compress(content))

    content = b"<html>" + b"x" * 1500 + b"</html>"
    page = data["documents"][487]
    digest = hashlib.sha256(content).hexdigest()
    assert (
        lib._government_body(Response(gzip.compress(content)), len(content)) == content
    )
    for problem in [
        b"invalid",
        gzip.compress(content)[:-1],
        gzip.compress(content) + b"x",
        gzip.compress(content * 100),
    ]:
        with pytest.raises(ValueError):
            lib._government_body(Response(problem), len(content))
    # A stale partial response must not be resumed using decoded byte offsets.
    partial = tmp_path / (page["transport"] + ".part")
    partial.write_bytes(b"partial")
    assert digest != page["transport"]
    with pytest.raises(ValueError, match="大小|长度"):
        lib.obtain(tmp_path, page, Server())
    assert not (tmp_path / page["sha256"]).exists()


def test_multi_child_table_requires_all_visible_windows(monkeypatch):
    monkeypatch.setattr(
        ar,
        "get_settings",
        lambda: SimpleNamespace(
            child_chunk_target_tokens=15,
            child_chunk_max_tokens=55,
            child_chunk_overlap_tokens=0,
            child_sentence_level=False,
        ),
    )
    source = dict(
        pages=[4, 5],
        caption="合成分级矩阵",
        depth=1,
        note="合成",
        rows=[
            ["组别", "复核条件"],
            *[[str(i), "一段有长度的合成条件"] for i in range(10)],
        ],
    )
    parent = ar.parent_for("table", source, 0)
    parts = ar.build_children_from_parents([parent], 15, 55, 0)
    stored = [
        SimpleNamespace(
            ordinal=c["ordinal"],
            chunk_role="child",
            raw_text=c["text"],
            page_offsets=c["page_offsets"],
        )
        for c in parts
    ]
    assert len(stored) > 2 and ar._all_children(parent, stored[::-1])
    assert not ar._all_children(parent, stored[1:])
    assert not ar._all_children(parent, stored + stored[:1])
    stored[1].page_offsets = {"row_start": 0, "row_end": 100}
    assert not ar._all_children(parent, stored)


def test_obsolete_or_unverifiable_native_row_retires(monkeypatch, tmp_path):
    parent = SimpleNamespace(
        chunk_role="parent",
        index_visible=True,
        is_edited=False,
        chunker_version="review-v1",
    )
    child = SimpleNamespace(chunk_role="child", index_visible=True, id="child")
    monkeypatch.setattr(ar, "_targets", lambda _: {"t": ("noise_limit", 8)})
    monkeypatch.setattr(ar, "_original", lambda *_: tmp_path / "sample")
    monkeypatch.setattr(ar, "_native_chunks", lambda *_: {"t": [parent, child]})
    monkeypatch.setattr(ar, "verified_missing_rows", lambda *a, **kw: [])
    retired = set()
    assert not ar._native_changes(None, tmp_path, None, "digest", [], retired)
    assert not parent.index_visible and not child.index_visible
    assert retired == {"child"}


def test_superseded_grid_not_counted_as_missing(monkeypatch, tmp_path):
    import json
    from contextlib import nullcontext

    h = "a" * 64
    monkeypatch.setitem(ar._GRID_SUPPORT, h, ar.grading_grid)
    (tmp_path / "installed_catalog.json").write_text(json.dumps({h: "doc"}), "utf8")
    monkeypatch.setattr(ar, "SessionLocal", lambda: nullcontext())
    monkeypatch.setattr(
        ar,
        "sources",
        lambda _: [
            (
                SimpleNamespace(id="doc", masking_revision=0),
                None,
                SimpleNamespace(sha256=h),
                None,
            )
        ],
    )
    monkeypatch.setattr(ar, "_original", lambda *_: tmp_path / "sample")
    monkeypatch.setattr(ar, "sha", lambda _: h)
    monkeypatch.setattr(ar, "_native_chunks", lambda *_: {})
    monkeypatch.setattr(
        ar,
        "_grid_rows",
        lambda *_: ({"a", "b"}, {"a": {"pages": [4, 5]}, "b": {"pages": [6, 6]}}, []),
    )
    assert ar.active_grids(tmp_path)["unlinked"] == 2
    result = ar.active_grids(tmp_path, reviewed_spans={h: [(5, 5)]})
    assert result["unlinked"] == result["superseded"] == 1


def test_unreviewed_pdf_requires_matching_published_grid(monkeypatch):
    """A label or a measurement alone is never sufficient for comparison."""
    from uuid import uuid4

    from occupational_health.services.reporting import (
        checked_limits,
        checked_sections,
        comparison,
    )

    item = {"id": "noise_limit"}
    day = "2026-12-25"
    key = item["id"]
    h, p, tid = checked_limits.native_location(key)
    cid = str(uuid4())
    text = "表9 工作场所噪声职业接触限值\n" + "\n".join(
        "|" + "|".join(r) + "|" for r in checked_limits.NOISE_GRID
    )
    record = "包装岗位，每周工作5天，每天工作8小时，每日接触8小时，正常生产，非稳态噪声，实测8h等效声级为79dB(A)。"
    source = {
        "kind": "table",
        "pages": "8",
        "excerpt": text,
        "chunk_id": cid,
        "issues": [],
        "standard_no": "GBZ 2.2-2007",
        "version_check": {"status": "eligible"},
    }
    original = dict(
        standard_no=source["standard_no"],
        page_start=8,
        page_end=8,
        block_type="table",
        text=text,
    )
    seen = []

    def reader(h0, p0, d, *, chunk_id, native_id):
        seen.append((h0, p0, d, chunk_id, native_id))
        if (h0, p0, d, chunk_id, native_id) == (h, p, day, cid, tid):
            yield original

    monkeypatch.setattr(checked_sections, "read_published", reader)

    def evaluate(ref, record_text=record):
        return comparison.compute(
            item, record_text, "现状评价", day, ref, record_source="合成检测记录第1页"
        )

    assert evaluate(source)["result"] == "below" and len(seen) == 1
    assert not evaluate(source, record.replace("非稳态", "脉冲"))
    assert not evaluate(source, record.replace("正常生产", "非正常生产"))
    assert not evaluate(source, record.replace("8h等效声级", "40h等效声级"))
    for fields in [
        dict(pages="9"),
        dict(chunk_id=str(uuid4())),
        dict(excerpt=text.replace("85", "83")),
        dict(is_edited=True),
        dict(needs_review=True),
        dict(version_check={"status": "review"}),
    ]:
        assert not evaluate(dict(source, **fields))
    original["text"] = text.replace("85", "90")
    assert not evaluate(dict(source, reopened=True, native_verification=True))


def test_room_temperatures_do_not_establish_workspace_provision():
    from occupational_health.services.reporting.workflow import topic_issues

    task = {"id": "auxiliary_rooms"}
    for text in (
        "辅助用室 冬季 采暖温度 浴室 更衣室",
        "车间卫生特征",
        "盥洗室气温，采暖设备应设置在外墙",
    ):
        assert topic_issues(task, text)
    for text in (
        "按岗位卫生特征配置浴室",
        "根据污染程度设置辅助用室",
        "车间应设更衣室",
        "按最大班人数确定盥洗室面积",
    ):
        assert not topic_issues(task, text)
