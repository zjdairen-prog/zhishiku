"""Offline distribution guardrails. Only synthetic content, no running Docker required."""

import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
RELEASE = ROOT / "deploy/release"
sys.path.insert(0, str(RELEASE))
import build_media  # noqa: E402
import cold  # noqa: E402
import kbctl  # noqa: E402
import seed  # noqa: E402


def test_compose_separates_volumes_and_ports():
    config = yaml.safe_load((RELEASE / "stack.yaml").read_text("utf8"))
    assert len(config["volumes"]) == 4
    assert all(
        row["external"] and "KB_INSTANCE" in row["name"] for row in config["volumes"].values()
    )
    ports = [(k, p) for k, s in config["services"].items() for p in s.get("ports", [])]
    assert len(ports) == 1 and ports[0][0] == "api" and ports[0][1].startswith("127.0.0.1:")
    assert all("env_file" not in s for s in config["services"].values())
    assert {"api", "postgres", "redis", "qdrant", "indexing", "worker", "vector"} <= config[
        "services"
    ].keys()


def test_parts_and_hashes(tmp_path):
    parts = build_media.Parts(tmp_path, size=3)
    parts.write(b"a")
    parts.write(b"bcdefg")
    parts.finish()
    assert [p["size"] for p in parts.parts] == [3, 3, 1]
    assert b"".join((tmp_path / p["name"]).read_bytes() for p in parts.parts) == b"abcdefg"
    for p in parts.parts:
        assert kbctl.digest(tmp_path / p["name"]) == p["sha256"]


@pytest.mark.parametrize("name", ["/pg/a", "files/../bad", "not-a-volume/a", "pg/../../x"])
def test_archive_member_paths(name):
    with pytest.raises(ValueError):
        cold.regular(tarfile.TarInfo(name))


@pytest.mark.parametrize(
    "kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.FIFOTYPE]
)
def test_archive_rejects_links_and_devices(kind):
    h = tarfile.TarInfo("pg/path")
    h.type = kind
    with pytest.raises(ValueError):
        cold.regular(h)


def test_cold_round_trip_to_empty_only(tmp_path, monkeypatch):
    root = tmp_path / "cold"
    for k in cold.VOLUMES:
        (root / k).mkdir(parents=True)
    (root / "pg/PG_VERSION").write_text("16")
    raw = root / "files/doc.txt"
    raw.write_text("local-only")
    monkeypatch.setattr(cold, "ROOT", root)
    monkeypatch.setattr(cold, "ARCHIVE", tmp_path / "private.tar")
    cold.backup()
    with pytest.raises(ValueError):
        cold.restore()
    new = tmp_path / "dest"
    for k in cold.VOLUMES:
        (new / k).mkdir(parents=True)
    monkeypatch.setattr(cold, "ROOT", new)
    cold.restore()
    assert (new / "files/doc.txt").read_bytes() == raw.read_bytes()


def test_allowlist_deny_by_default_and_no_credentials():
    candidate = dict(
        sha256="a" * 64, public_title="测试材料", approved=False, reviewed=False, rights=""
    )
    rows = [candidate]

    def check():
        return seed.approvals(dict(format=seed.FORMAT, documents=rows))

    with pytest.raises(ValueError):
        check()
    candidate.update(approved=True)
    with pytest.raises(ValueError):
        check()
    candidate.update(rights="自编测试", reviewed=True)
    rows.append(dict(candidate, sha256="b" * 64, approved=False))
    assert check() == {"a" * 64: "测试材料"}
    candidate["public_title"] = "姓名：测试员"
    with pytest.raises(ValueError):
        check()
    for names in seed.FIELDS.values():
        assert not set(names.split()) & {
            "password_hash",
            "raw_text",
            "created_by",
            "uploader_id",
            "source",
            "notes",
            "original_filename",
            "api_key",
            "session_secret",
            "merged_snapshot",
        }


def test_wrong_backup_cannot_replace_data(tmp_path):
    old = {"schema": "same", "model": {}, "images": {"PG": "p", "REDIS": "r", "QD": "q"}}
    file = tmp_path / "private.tar"
    file.write_bytes(b"first")
    receipt = dict(kind="ohkb-private-v1", release=old, sha256=kbctl.digest(file), size=5)
    kbctl.write(tmp_path / "receipt.json", receipt)
    assert kbctl.private_backup(tmp_path, old) == receipt
    with pytest.raises(ValueError):
        kbctl.private_backup(tmp_path, dict(old, schema="other"))
    file.write_bytes(b"other")
    with pytest.raises(ValueError):
        kbctl.private_backup(tmp_path, old)


def test_lock_and_initialization_guard(tmp_path, monkeypatch):
    with kbctl.locked(tmp_path), pytest.raises(FileExistsError), kbctl.locked(tmp_path):
        pytest.fail("concurrent access")
    kbctl.write(tmp_path / "current.json", {"name": "old"})
    monkeypatch.setattr(kbctl, "docker", lambda *a, **kw: "linux/amd64")
    monkeypatch.setattr(kbctl.shutil, "which", lambda cmd: "docker")
    with pytest.raises(ValueError, match="禁止重复初始化"):
        kbctl.main(["install", "--home", str(tmp_path)])
    with pytest.raises(ValueError, match="现有库"):
        kbctl.main(["upgrade", "--home", str(tmp_path), "--seed", str(tmp_path)])
    assert kbctl.read(tmp_path / "current.json") == {"name": "old"}


def test_reject_corrupt_or_unlisted_model_files(tmp_path):
    archive = tmp_path / "model.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("../outside", "no")
    with pytest.raises(ValueError):
        kbctl.model_install(tmp_path, tmp_path, dict(model_zip=kbctl.digest(archive)))
    assert not (tmp_path / "outside").exists()
