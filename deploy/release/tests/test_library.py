"""Offline checks for release media and materialized standard updates."""

import hashlib
import io
import sys
import zipfile
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
RELEASE = ROOT / "deploy/release"
sys.path.insert(0, str(RELEASE))
import kbctl as k
import release_library as lib
import seed


def catalog():
    return lib.validate(k.read(RELEASE / "catalog.json"))


def test_catalog_totals_permissions_and_crosslinks():
    data = catalog()
    rows = data["documents"]
    assert len(rows) == 570
    assert Counter(r["mode"] for r in rows) == {
        "bundle": 1,
        "online": 502,
        "licensed": 1,
        "manual": 48,
        "catalog": 17,
        "private": 1,
    }
    assert {r["sha256"] for r in rows if r["mode"] == "bundle"} == lib.APPROVED
    for i in (123, 165, 331, 369, 463, 552):
        assert rows[i - 1]["mode"] == "catalog" and not rows[i - 1].get("url")
        assert rows[i - 1]["references"] and "限制" in rows[i - 1]["rights"]
    assert all(r["references"] and r["basis"] for r in rows if r["mode"] != "private")
    assert all(r["rights"] and r["evidence"] for r in rows)
    assert rows[549]["references"] == [] and rows[549]["mode"] == "private"
    assert {tuple(x) for x in data["relations"]} == {
        (rows[i - 1]["sha256"], rows[389]["sha256"], "amends") for i in (79, 534)
    }
    for i, date in ((390, "2020-04-01"), (534, "2022-11-08"), (79, "2025-05-01")):
        assert rows[i - 1]["effective"] == date and rows[i - 1]["mode"] == "online"


@pytest.mark.parametrize(
    "url",
    [
        "http://www.nhc.gov.cn/a.pdf",
        "https://www.nhc.gov.cn@localhost/a.pdf",
        "https://www.nhc.gov.cn.evil.cn/a.pdf",
        "https://localhost/x.pdf",
        "file:///D:/foo.pdf",
        "https://www.nhc.gov.cn:88/a.pdf",
        "https://www.nhc.gov.cn\\@example.com/a.pdf",
    ],
)
def test_reject_non_authoritative_url(url):
    assert not lib.safe_url(url, download=True)
    with pytest.raises(ValueError):
        lib.OfficialRedirects().redirect_request(None, None, 302, "", {}, url)


def test_catalog_tamper_and_unauthorized_bundle(tmp_path):
    data = catalog()
    k.write(tmp_path / "catalog.json", data)
    with pytest.raises(ValueError):
        lib.catalog(tmp_path, {"catalog": "0" * 64})
    data["documents"][0]["mode"] = "bundle"
    with pytest.raises(ValueError):
        lib.validate(data)
    data = catalog()
    data["documents"][0]["sha256"] = lib.ORDER
    with pytest.raises(ValueError):
        lib.validate(data)


def fixture(content):
    h = hashlib.sha256(content).hexdigest()
    return dict(
        id=1,
        mode="online",
        sha256=h,
        suffix=".pdf",
        size=len(content),
        url="https://www.nhc.gov.cn/example.pdf",
        transport=h,
        bytes=len(content),
        number="TEST",
    )


class Response(io.BytesIO):
    def __init__(self, data, url, offset=0):
        super().__init__(data[offset:])
        self.url = url
        self.status = 206 if offset else 200
        self.headers = {"Content-Range": f"bytes {offset}-{len(data) - 1}/{len(data)}"}

    def geturl(self):
        return self.url


def test_resume_change_and_cache(tmp_path):
    data = b"%PDF synthetic"
    row = fixture(data)
    part = tmp_path / (row["transport"] + ".part")
    part.write_bytes(data[:4])

    def serve(req, timeout):
        assert req.get_header("Range") == "bytes=4-"
        return Response(data, row["url"], 4)

    path = lib.obtain(tmp_path, row, SimpleNamespace(open=serve))
    assert lib.obtain(tmp_path, row, None) == path
    path.write_bytes(b"broken")
    with pytest.raises(ValueError):
        lib.obtain(
            tmp_path,
            row,
            SimpleNamespace(
                open=lambda *a, **kw: Response(b"x" * len(data), row["url"])
            ),
        )
    assert not part.exists() and lib.sha(path) != row["sha256"]


def test_select_member_by_digest_and_no_path_extraction(tmp_path):
    data = b"%PDF good"
    row = fixture(data)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("bad.pdf", b"%PDF evil")
        z.writestr("../../escape.pdf", data)
    payload = buf.getvalue()
    row.update(
        transport=hashlib.sha256(payload).hexdigest(),
        bytes=len(payload),
        url="https://www.chinacdc.cn/lib.zip",
    )
    opener = SimpleNamespace(open=lambda *a, **kw: Response(payload, row["url"]))
    folder = tmp_path / "cache"
    folder.mkdir()
    assert lib.resolve_pdf(folder, row, opener).read_bytes() == data
    assert not (tmp_path / "escape.pdf").exists()
    assert not (folder / "escape.pdf").exists()


def test_local_only_and_no_clobber(tmp_path):
    folder = tmp_path / "mine"
    folder.mkdir()
    pdf = folder / "same-number-different-file.pdf"
    pdf.write_bytes(b"%PDF fake")
    row = fixture(b"%PDF real")
    data = {"documents": [row]}
    assert lib.stage(tmp_path, tmp_path, data, folder, set()) == ({}, {})
    pdf.write_bytes(b"%PDF real")
    h = row["sha256"]
    assert lib.stage(tmp_path, tmp_path, data, folder, {h}, online=True) == ({}, {})
    prepared, failed = lib.stage(tmp_path, tmp_path, data, folder, set())
    assert prepared == {h: pdf} and not failed
    pdf.write_bytes(b"%PDF changed")
    with pytest.raises(ValueError):
        lib.materialize(tmp_path, data, prepared)
    row["mode"] = "catalog"
    assert not lib.local_files(folder, [row])


def test_searchable_not_total_uploads_or_stored():
    data = catalog()
    state = dict(
        stored=[lib.ORDER, "other"],
        searchable=["other"],
        numbers=[],
        points=0,
        reviews=0,
    )
    result = lib.report(data, state)
    assert result["stored"] == 1 and result["searchable"] == 0
    assert result["status"]["101"] == "原件已存，需复核"
    state["searchable"].append(lib.ORDER)
    assert lib.report(data, state)["searchable"] == 1


def test_missing_original_does_not_promote_by_title():
    data = catalog()
    state = dict(
        stored=[], searchable=[], numbers=["GBZ 188-2025"], points=0, reviews=0
    )
    result = lib.report(data, state)
    assert result["status"]["422"] == "同号异件，保留原库"
    assert result["searchable"] == 0


def test_verified_hash_recalculated_without_weakening_text_checks(monkeypatch):
    class Entry:
        masked_text = "测试片段"
        content_hash = hashlib.sha256(masked_text.encode()).hexdigest()

    monkeypatch.setitem(seed.FIELDS, Entry, "masked_text content_hash")
    assert seed.serialize(Entry())["content_hash"] == Entry.content_hash
    Entry.content_hash = "a" * 64
    with pytest.raises(ValueError):
        seed.serialize(Entry())
    Entry.masked_text = "password=example_password"
    Entry.content_hash = hashlib.sha256(Entry.masked_text.encode()).hexdigest()
    with pytest.raises(ValueError):
        seed.serialize(Entry())
