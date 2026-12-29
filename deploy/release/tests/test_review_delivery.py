"""Check the public map, exact-version replay and private grant boundaries."""

import hashlib
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path

import pytest

from occupational_health.services.retrieval import (
    local_reviews as maps,
    table_corrections as tables,
)
from occupational_health.services.retrieval.table_updates import checksum, expected

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "deploy/release"))
import apply_reviews
import build_review_map
import licensed_reviews


def test_metadata_only_for_unlicensed_records():
    records = maps.registry()
    assert set(records) == set(expected())
    assert Counter(v["mode"] for v in records.values()) == {
        "order": 4,
        "local": 61,
        "licensed": 52,
        "scan": 6,
        "noise": 1,
    }
    for rec in records.values():
        if rec["mode"] == "licensed":
            assert set(rec) == {"key", "mode", "pages"}
        if rec["mode"] == "order":
            assert rec["key"].startswith(maps.ORDER + ":")
        if rec["mode"] in ("local", "scan", "noise"):
            recipe = rec["recipe"]
            assert not {"text", "rows", "raw_text", "table_html"} & set(recipe)
            for field in ("cells", "prose"):
                # No free-text leaf can serve as a cell or standalone row.
                def inspect(obj):
                    if isinstance(obj, list):
                        for child in obj:
                            inspect(child)
                    if isinstance(obj, str) and obj not in {
                        "compat",
                        "swap",
                        "SUPERSCRIPT",
                        "SUBSCRIPT",
                        "ROMAN",
                        "LATIN",
                        "MODIFIER",
                        "DEGREE",
                    }:
                        assert not any(c.isalnum() for c in obj)
                    if isinstance(obj, dict):
                        assert obj == {"flag": "missing_digit"}

                inspect(recipe.get(field))


def test_reconstruct_from_page_only():
    data = {
        "rows": [["栏目", "单位"], ["核对项目", "10 m³"]],
        "pages": [1, 1],
        "caption": "复核",
        "depth": 1,
        "note": "复查",
    }
    raw = "栏目 单位\n核对项目 10 m3"
    recipe = build_review_map.encode(data, raw)
    assert maps.reconstruct(recipe, raw) == data
    with pytest.raises(ValueError):
        build_review_map.encode(data, "栏目 单位")
    with pytest.raises(ValueError):
        maps.decode(["unverified table"], "")
    with pytest.raises(ValueError):
        maps.reconstruct(recipe, "")
    with pytest.raises(ValueError):
        maps.decode([[10, 1, []]], "x")


def sample(tmp_path, monkeypatch):
    pdf = b"synthetic fixture"
    h = hashlib.sha256(pdf).hexdigest()
    file = tmp_path / "objects" / h[:2] / (h + ".pdf")
    file.parent.mkdir(parents=True)
    file.write_bytes(pdf)
    key = h + ":1:1:" + "b" * 64
    data = {
        "rows": [["Test", "Units"], ["One", "two"]],
        "pages": [1, 1],
        "caption": "Example",
        "depth": 1,
        "note": "Reviewed",
    }
    digest = checksum(key, data)
    entry = {"checksum": digest, "data": data}
    (tmp_path / "reviewed_tables.json").write_text(
        json.dumps(dict(format=1, tables={key: entry})), "utf8"
    )
    meta = {"test": {"key": key, "pages": [1, 1], "mode": "licensed"}}
    monkeypatch.setattr(maps, "registry", lambda: meta)
    monkeypatch.setattr(tables, "_expected", lambda: {"test": digest})
    monkeypatch.setattr(licensed_reviews, "registry", lambda: meta)
    monkeypatch.setattr(licensed_reviews, "expected", lambda: {"test": digest})
    return key, file, entry


def test_rebind_only_canonical_same_page_and_digest(tmp_path, monkeypatch):
    key, file, entry = sample(tmp_path, monkeypatch)
    parent = apply_reviews.parent_for("test", entry["data"], 1)
    rec = dict(
        file_sha256=key[:64],
        page_start=1,
        page_end=1,
        table_id="test",
        table_html=parent["table_html"],
    )
    patch, error = tables.correction(rec, root=tmp_path)
    assert patch and not error
    for bad in [
        dict(page_start=2),
        dict(page_end=2),
        dict(table_html="<table/>"),
        dict(table_id="unknown"),
        dict(file_sha256="f" * 64),
    ]:
        assert tables.correction({**rec, **bad}, root=tmp_path)[0] is None
    file.write_bytes(b"changed")
    assert tables.correction(rec, root=tmp_path)[0] is None


def test_private_transfer_is_individual_and_denied_by_default(tmp_path, monkeypatch):
    key, file, entry = sample(tmp_path, monkeypatch)
    ledger = licensed_reviews.grants()

    def select():
        return licensed_reviews.select_records(tmp_path, ledger, date(2026, 12, 29))

    with pytest.raises(ValueError):
        select()
    ledger.update(approved=True, recipient="Doctor Example")
    with pytest.raises(ValueError):
        select()
    row = ledger["records"][0]
    row.update(
        approved=True,
        valid_until="2026-12-28",
        permission_reference="Synthetic licence",
    )
    with pytest.raises(ValueError):
        select()
    row["valid_until"] = "2027-01-01"
    assert select() == {"format": 1, "tables": {key: entry}}
    row["pages"] = [3, 3]
    with pytest.raises(ValueError):
        select()
    row["pages"] = [1, 1]
    file.write_bytes(b"wrong")
    with pytest.raises(ValueError):
        select()


def test_unconfirmed_noise_ocr_cannot_enter_search():
    for raw in (
        "",
        "11.2.1",
        "11.2.1见表9",
        "11.2.1见表9工作场所噪声职业接触限值11.2.2",
    ):
        with pytest.raises(ValueError):
            maps.recover_noise({}, raw)


def test_manual_channel_never_uses_unregistered_cells(tmp_path, monkeypatch):
    key, _, entry = sample(tmp_path, monkeypatch)
    target = tmp_path / "other"
    target.mkdir()
    entries = {
        "format": 1,
        "tables": {key: {"checksum": entry["checksum"], "data": {"text": "changed"}}},
    }
    (target / "reviewed_tables.json").write_text(json.dumps(entries), "utf8")
    monkeypatch.setattr(
        apply_reviews, "registry", lambda: {"test": {"key": key, "mode": "licensed"}}
    )
    monkeypatch.setattr(apply_reviews, "expected", lambda: {"test": entry["checksum"]})
    root = tmp_path / "clean"
    root.mkdir()
    with pytest.raises(ValueError):
        apply_reviews.merge(target, root, {key[:64]})
    assert not (root / "reviewed_tables.json").exists()


def test_ocr_page_rules_are_pinned_to_catalog():
    rows = json.loads((ROOT / "deploy/release/catalog.json").read_bytes())["documents"]
    by_digest = {r["sha256"]: r for r in rows}
    rules = json.loads((ROOT / "deploy/release/ocr_fixes.json").read_bytes())
    assert {by_digest[h]["id"] for h in rules if by_digest[h]["mode"]!="online"}=={487}
    assert by_digest[rows[486]["sha256"]]["mode"]=="licensed"
    assert sum(len(r.get("turn", [])) for r in rules.values()) == 15
    assert sum(len(r.get("blank", [])) for r in rules.values()) == 48
    for r in rules.values():
        assert not set(r.get("blank", [])) & set(r.get("turn", []))
        assert all(type(n) is int and n > 0 for pages in r.values() for n in pages)


def test_edition_dash_normalization_keeps_other_years_and_conflicts():
    from occupational_health.services.reporting.catalog import _identifier

    assert _identifier("GBZ 2.2——2007") == _identifier("GBZ 2.2-2007")
    assert _identifier("GBZ 159---2004") == _identifier("GBZ 159-2004")
    assert _identifier("GBZ 159---2004") != _identifier("GBZ 159-2025")
    assert _identifier("GBZ 159---2004 GBZ 159-2025") == ("", "")


def test_only_exact_release_titles_are_additional_aliases():
    from datetime import date
    from occupational_health.services.reporting.verified import (
        _RELEASE_TITLES,
        SOURCES,
        reviewed_version,
    )

    for digest, title in _RELEASE_TITLES.items():
        src = SOURCES[digest]
        rec = dict(
            file_sha256=digest,
            title=title,
            standard_no=src["no"],
            document_role=src["role"],
        )
        errors = reviewed_version(rec, date(2026, 12, 25), [], False)["reasons"]
        assert not any("目录标识" in msg for msg in errors)
        rec["title"] += "（注释版）"
        errors = reviewed_version(rec, date(2026, 12, 25), [], False)["reasons"]
        assert any("目录标识" in msg for msg in errors)


def test_managed_import_can_recover_after_history_pruning():
    from types import SimpleNamespace
    from repair_extraction import import_profile
    from occupational_health.domain.enums import JobType

    doc = SimpleNamespace(activation_epoch=1, source="https://www.nhc.gov.cn/file.pdf")
    assert import_profile(None, doc, "f" * 64, doc.source) == {
        "chunk_mode": "parent_child"
    }
    assert import_profile(None, doc, "f" * 64, None) is None
    assert (
        import_profile(None, doc, "f" * 64, "https://www.nhc.gov.cn/other.pdf") is None
    )
    doc.activation_epoch = 2
    assert import_profile(None, doc, "f" * 64, doc.source) is None
    job = SimpleNamespace(job_type=JobType.REPROCESS, input_fingerprint="f" * 64)
    assert import_profile(job, doc, "f" * 64, doc.source) is None
    job.job_type = JobType.UPLOAD
    assert import_profile(job, doc, "a" * 64, doc.source) is None


def test_reuse_requires_verified_fingerprint_and_paragraph():
    from occupational_health.services.reporting.checked_sections import (
        REUSE,
        section_hit,
    )

    def reader(h, p, d):
        assert (h, p) == (REUSE.digest, 5)
        yield {
            "document_role": "main",
            "standard_no": REUSE.number,
            "id": "a",
            "text": "6.1 " + " ".join(REUSE.phrases) + "其他不相符的来源",
        }

    assert section_hit(REUSE, "2026-12-25", reader) is None


def test_local_grid_never_uses_wrong_original(tmp_path):
    file = tmp_path / "alternate.pdf"
    file.write_bytes(b"alternate file with a misleading name")
    with pytest.raises(ValueError, match="原件"):
        list(apply_reviews.verified_missing_rows(file, []))
