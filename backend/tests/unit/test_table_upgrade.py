"""Migration tests with fabricated annotations only. Never depend on a private library."""

import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from occupational_health.services.retrieval import table_corrections as lookup
from occupational_health.services.retrieval import table_updates as updates
from occupational_health.services.retrieval import table_upgrade as tool


@pytest.fixture
def library(tmp_path, monkeypatch):
    pdf = b"fixture"
    digest = hashlib.sha256(pdf).hexdigest()
    obj = tmp_path / "objects" / digest[:2] / (digest + ".pdf")
    obj.parent.mkdir(parents=True)
    obj.write_bytes(pdf)
    item = dict(
        file_sha256=digest, table_html="<table/>", page_start=2, page_end=2, table_id="example"
    )
    key = lookup.table_key(item)
    data = dict(
        note="旧说明",
        caption="测试",
        pages=[2, 2],
        rows=[["名称", "数值"], ["项目", "1"]],
        depth=1,
        usage="示例",
        cautions=[dict(rows=[1], note="待核")],
    )
    updated = dict(data, note="新说明", usage="更新用途", cautions=[dict(rows=[1], note="仍待核")])
    old = updates.checksum(key, data)
    new = updates.checksum(key, updated)
    doc = dict(format=1, batch="keep", tables={key: dict(data=data, checksum=old)})
    raw = json.dumps(doc, indent=2, ensure_ascii=False).replace("\n", "\r\n").encode()
    path = tmp_path / tool.FILE
    path.write_bytes(raw)
    versions = {"example": new}
    mapping = {
        old: dict(
            after=new,
            changes=[
                dict(path=["note"], value="新说明"),
                dict(path=["usage"], value="更新用途"),
                dict(path=["cautions", 0, "note"], value="仍待核"),
            ],
        )
    }
    monkeypatch.setattr(lookup, "_expected", lambda: versions)
    monkeypatch.setattr(tool, "expected", lambda: versions)
    for mod in [updates, tool]:
        monkeypatch.setattr(mod, "release", lambda: ("test", mapping))
    return path, item, mapping[old], obj


def test_release_has_valid_known_targets():
    version, patches = updates.release()
    assert version and len(patches) == 3
    assert all(updates.expected()[r["table_id"]] == r["after"] for r in patches.values())


def test_absent_is_not_a_broken_install(tmp_path):
    root = tmp_path / "empty"
    assert tool.run(root)["state"] == "absent"
    assert tool.run(root, "apply")["pending"] == 0
    with pytest.raises(ValueError):
        tool.run(root, "check", complete=True)
    assert not root.exists()


def test_readonly_upgrade_persists_only_on_request_and_rolls_back(library, tmp_path):
    path, record, _, _ = library
    old = path.read_bytes()
    for _ in range(2):
        patch, error = lookup.correction(record, root=tmp_path)
        assert not error and patch["note"] == "新说明"
        assert patch["cautions"] == [dict(rows=[1], note="仍待核")]
        assert patch["usage"] == "更新用途" and patch["rows"][1][1].text == "1"
    assert path.read_bytes() == old and not (tmp_path / "reviewed_table_backups").exists()
    assert tool.run(tmp_path, "check", complete=True, verify_pdfs=True)["pending"] == 1
    result = tool.run(tmp_path, "apply", complete=True, verify_pdfs=True)
    backup = Path(result["backup"])
    assert result["updated"] == 1 and result["pending"] == 0 and result["pdfs_checked"] == 1
    assert tool._unpack(backup)[0] == old
    new = path.read_bytes()
    assert b"\r\n" in new and json.loads(new)["batch"] == "keep"
    assert tool.run(tmp_path, "apply")["updated"] == 0 and path.read_bytes() == new
    assert len(list(backup.parent.iterdir())) == 1
    assert tool.run(tmp_path, "restore", archive=backup)["restored"]
    assert (
        old == path.read_bytes() and not tool.run(tmp_path, "restore", archive=backup)["restored"]
    )
    fresh = tmp_path / "restored"
    assert tool.run(fresh, "restore", archive=backup)["pending"] == 1
    assert (fresh / tool.FILE).read_bytes() == old


def test_backup_and_partial_library(library, tmp_path):
    path, _, _, _ = library
    doc = json.loads(path.read_bytes())
    key, row = next(iter(doc["tables"].items()))
    key2 = key.replace(":2:2:", ":3:3:")
    data = dict(row["data"], pages=[3, 3], note="private")
    local = {key2: dict(data=data, checksum=updates.checksum(key2, data))}
    path.write_text(json.dumps(dict(doc, tables=local)), encoding="utf8")
    raw = path.read_bytes()
    backup = tool.run(tmp_path, "backup")
    assert backup["custom"] == 1 and backup["missing"] == 1 and backup["state"] == "partial"
    with pytest.raises(ValueError):
        tool.run(tmp_path, "apply", complete=True)
    assert tool.run(tmp_path, "apply")["updated"] == 0 and path.read_bytes() == raw
    path.write_text(json.dumps(dict(doc, tables=doc["tables"] | local)), encoding="utf8")
    assert tool.run(tmp_path, "apply", complete=True)["custom"] == 1
    assert json.loads(path.read_bytes())["tables"][key2] == local[key2]


@pytest.mark.parametrize(
    "change", ["source", "digest", "file", "patch", "target", "unknown", "lock"]
)
def test_incomplete_or_corrupt_inputs_leave_original_alone(library, tmp_path, change):
    path, record, patch, pdf = library
    if change == "source":
        path.write_bytes(path.read_bytes().replace(b'"1"', b'"2"'))
    if change == "file":
        pdf.write_bytes(b"modified")
    if change == "digest":
        path.write_bytes(path.read_bytes().replace(b'"checksum": "', b'"checksum": "0'))
    if change == "patch":
        patch["changes"][0]["path"] = ["rows", 1, 1]
    if change == "target":
        patch["changes"][0]["value"] = "altered"
    if change == "unknown":
        path.write_bytes(b'{"format":2,"tables":{}}')
    if change == "lock":
        (tmp_path / ".reviewed_tables.lock").write_bytes(b"other")
    before = path.read_bytes()
    with pytest.raises(ValueError):
        tool.run(tmp_path, "apply", complete=True, verify_pdfs=True)
    assert path.read_bytes() == before
    if change != "lock":
        assert lookup.correction(record, root=tmp_path)[0] is None
    else:
        assert (tmp_path / ".reviewed_tables.lock").read_bytes() == b"other"


def test_restore_rejects_stale_or_corrupt_backup(library, tmp_path):
    path, *_ = library
    backup = tool.run(tmp_path, "apply")["backup"]
    other = path.read_bytes() + b" "
    path.write_bytes(other)
    with pytest.raises(ValueError):
        tool.run(tmp_path, "restore", archive=backup)
    tampered = tmp_path / "bad.zip"
    with ZipFile(tampered, "w") as z:
        z.writestr(tool.FILE, b"modification")
        z.writestr("receipt.json", json.dumps(tool._unpack(backup)[1]))
    with pytest.raises(ValueError):
        tool.run(tmp_path, "restore", archive=tampered)
    assert path.read_bytes() == other


def test_write_failure_retains_verified_backup(library, tmp_path, monkeypatch):
    path, *_ = library
    old = path.read_bytes()
    replace = tool.os.replace

    def fail(src, dst):
        if dst == path:
            raise OSError("write failed")
        return replace(src, dst)

    monkeypatch.setattr(tool.os, "replace", fail)
    with pytest.raises(OSError):
        tool.run(tmp_path, "apply")
    (backup,) = (tmp_path / "reviewed_table_backups").iterdir()
    assert tool._unpack(backup)[0] == old and path.read_bytes() == old
    assert not (tmp_path / ".reviewed_tables.lock").exists()


def test_concurrent_edit_is_not_overwritten(library, tmp_path, monkeypatch):
    path, *_ = library
    changed = path.read_bytes() + b" "
    backup = tool._backup

    def concurrent(*args):
        result = backup(*args)
        path.write_bytes(changed)
        return result

    monkeypatch.setattr(tool, "_backup", concurrent)
    with pytest.raises(ValueError):
        tool.run(tmp_path, "apply")
    assert path.read_bytes() == changed


@pytest.mark.parametrize(
    "raw", [b"[]", b'{"format":1,"format":2,"tables":{}}', b'{"format":true,"tables":{}}']
)
def test_reject_invalid_manifest(raw):
    with pytest.raises(ValueError):
        updates.manifest(raw)
