"""Only user-supplied records may activate a public build's table checks."""

import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import apply_reviews
from occupational_health.services.extraction.table_html import rows_to_html
from occupational_health.services.retrieval import (
    local_reviews,
    table_corrections,
    table_updates,
    table_upgrade,
)


def write(path, doc):
    path.write_text(json.dumps(doc), "utf8")


@pytest.fixture
def public(tmp_path, monkeypatch):
    incoming = tmp_path / "incoming"
    root = tmp_path / "storage"
    incoming.mkdir()
    root.mkdir()
    pdf = b"%PDF-1.4\n% test fixture"
    h = hashlib.sha256(pdf).hexdigest()
    path = root / "objects" / h[:2] / (h + ".pdf")
    path.parent.mkdir(parents=True)
    path.write_bytes(pdf)
    key = h + ":1:1:" + "c" * 64
    data = dict(
        pages=[1, 1],
        rows=[["科目", "值"], ["模拟", "1"]],
        depth=1,
        caption="样表",
        note="模拟",
    )
    record = dict(checksum=table_updates.checksum(key, data), data=data)
    old = dict(data, note="旧记载")
    alternate = key.replace(h, table_updates._ALTERNATE)
    marker = {
        "format": 1,
        "distribution": "public-base-v1",
        "old_checksums": [table_updates.checksum(key, old)],
        "variants": {"test": table_updates.checksum(alternate, data)},
    }
    write(tmp_path / "public_base.json", marker)
    write(tmp_path / "reviewed_table_checksums.json", {"test": record["checksum"]})
    # The four private source files do not exist in the simulated distribution.
    for mod in (table_updates, local_reviews):
        monkeypatch.setattr(mod, "__file__", str(tmp_path / "module.py"))
    caches = (
        table_updates.public_base,
        table_updates.page_variants,
        table_updates.expected,
        table_updates.release,
        local_reviews.registry,
    )
    for fn in caches:
        fn.cache_clear()
    try:
        yield incoming, root, key, record, path
    finally:
        for fn in caches:
            fn.cache_clear()


def test_empty_then_explicit_import(public):
    incoming, root, key, record, path = public
    assert table_upgrade.run(root)["state"] == "absent"
    assert not local_reviews.registry()
    assert not local_reviews.generate(path, path.stem)
    assert not apply_reviews.merge(incoming, root, {path.stem})
    assert not (root / "reviewed_tables.json").exists()
    write(incoming / "reviewed_tables.json", dict(format=1, tables={key: record}))
    assert not apply_reviews.merge(incoming, root, set())
    accepted = apply_reviews.merge(incoming, root, {path.stem})
    assert accepted == {key: record}
    assert table_upgrade.run(root, complete=True, verify_pdfs=True)["matched"] == 1
    tid, locator, signature = next(local_reviews.bindings(accepted))
    assert (
        tid == "test"
        and locator["mode"] == "licensed"
        and signature == record["checksum"]
    )
    html = rows_to_html(table_corrections._decode(record["data"])["rows"])
    chunk = dict(
        table_id=tid, file_sha256=path.stem, page_start=1, page_end=1, table_html=html
    )
    review, error = table_corrections.correction(chunk, root=root)
    assert not error and review["note"] == "模拟"
    path.write_bytes(b"changed")
    assert not table_corrections.correction(chunk, root=root)[0]


def test_signed_review_can_span_more_than_the_original_fragment(public, monkeypatch):
    incoming, root, key, record, path = public
    data = dict(record["data"], pages=[1, 2])
    verified = table_updates.checksum(key, data)
    monkeypatch.setattr(local_reviews, "expected", lambda: {"test": verified})
    monkeypatch.setattr(table_updates, "expected", lambda: {"test": verified})
    saved = {key: dict(data=data, checksum=verified)}
    write(root / "reviewed_tables.json", dict(format=1, tables=saved))
    assert local_reviews.binding_for("test", path.stem, saved)["pages"] == [1, 2]
    html = rows_to_html(table_corrections._decode(data)["rows"])
    item = dict(
        table_id="test",
        file_sha256=path.stem,
        page_start=1,
        page_end=2,
        table_html=html,
    )
    assert table_corrections.correction(item, root=root)[0]
    assert not table_corrections.correction(dict(item, page_end=3), root=root)[0]


def test_changed_data_or_replaced_file_never_becomes_visible(public):
    incoming, root, key, record, path = public
    bad = dict(record, data=dict(record["data"], note="替换"))
    write(incoming / "reviewed_tables.json", dict(format=1, tables={key: bad}))
    with pytest.raises(ValueError, match="校验失败"):
        apply_reviews.merge(incoming, root, {path.stem})
    assert not (root / "reviewed_tables.json").exists()
    write(incoming / "reviewed_tables.json", dict(format=1, tables={key: record}))
    path.write_bytes(b"different")
    with pytest.raises(ValueError, match="原件摘要"):
        apply_reviews.merge(incoming, root, {path.stem})
    assert not (root / "reviewed_tables.json").exists()


def test_no_silent_downgrade_or_overwrite_for_prior_records(public):
    incoming, root, key, record, path = public
    prior = dict(data=dict(record["data"], note="旧记载"))
    prior["checksum"] = table_updates.checksum(key, prior["data"])
    doc = dict(format=1, tables={key: prior})
    write(incoming / "reviewed_tables.json", doc)
    with pytest.raises(ValueError, match="旧校订转换"):
        apply_reviews.merge(incoming, root, {path.stem})
    saved = root / "reviewed_tables.json"
    write(saved, doc)
    before = saved.read_bytes()
    with pytest.raises(ValueError, match="旧校订转换"):
        table_upgrade.run(root, "apply")
    assert saved.read_bytes() == before


def test_alternate_counts_once_and_is_bound_to_its_own_source(public):
    _, root, key, record, path = public
    alternate = key.replace(path.stem, table_updates._ALTERNATE)
    other = dict(record, checksum=table_updates.checksum(alternate, record["data"]))
    tables = {key: record, alternate: other}
    write(root / "reviewed_tables.json", dict(format=1, tables=tables))
    assert table_upgrade.run(root, complete=True)["matched"] == 1
    assert (
        local_reviews.binding_for("test", table_updates._ALTERNATE, tables)["key"]
        == alternate
    )
    assert table_updates.binding_digest("test", path.stem) != other["checksum"]
