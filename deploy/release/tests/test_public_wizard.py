"""Exercise both installation modes without a live Docker engine or display."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

pytest.importorskip("tkinter")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wizard  # noqa: E402


def test_preflight(tmp_path, monkeypatch):
    # Keep these paths short for Windows installations with a long TEMP prefix.
    bundle = tmp_path / "i"
    bundle.mkdir()
    (bundle / "OHKB.exe").touch()
    info = bundle / "release.json"
    info.write_text(json.dumps({"distribution": "public-base-v1"}))
    monkeypatch.setattr(wizard.library, "catalog", lambda *_: {"documents": []})
    monkeypatch.setattr(wizard.shutil, "which", lambda *_: "docker")
    monkeypatch.setattr(wizard, "socket", MagicMock())
    monkeypatch.setattr(
        wizard.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=0, stdout=b"linux/amd64"),
    )

    def check():
        return wizard.preflight(bundle, tmp_path / "home", 18080, True)

    with pytest.raises(ValueError, match="model.zip"):
        check()
    (bundle / "model.zip").touch()
    with pytest.raises(ValueError, match="runtime"):
        check()
    recipe = bundle / "runtime/deploy/release/Dockerfile"
    recipe.parent.mkdir(parents=True)
    recipe.touch()
    assert "Linux x64" in check()
    info.write_text(json.dumps({"parts": [{"name": "images.tar.gz.001", "size": 1}]}))
    (bundle / "images.tar.gz.001").touch()
    with pytest.raises(ValueError, match="镜像分卷"):
        check()


@pytest.mark.parametrize("action", ["install", "sync", "selected"])
@pytest.mark.parametrize("public", [True, False])
def test_public_wizard_never_requests_standard_download(
    monkeypatch, tmp_path, action, public
):
    ui = Mock(
        public=public,
        acquisition=False,
        bundle=tmp_path / "setup",
        actions=[],
        rows={"1": {"mode": "online"}},
    )
    if action != "install":
        (tmp_path / "current.json").touch()
    ui.home.get.return_value = str(tmp_path)
    ui.port.get.return_value = "18080"
    ui.pwd.get.return_value = ui.confirm.get.return_value = "synthetic-pwd"
    ui.folder.get.return_value = "my-documents"
    ui.reviews.get.return_value = "my-reviewed.json"
    ui.permission.get.return_value = ""
    ui.online.get.return_value = True
    ui.batch.get.return_value = "5"
    ui.tree.selection.return_value = ("1",)
    monkeypatch.setattr(wizard.messagebox, "askokcancel", lambda *a: True)
    monkeypatch.setattr(wizard, "preflight", lambda *a: "ok")
    monkeypatch.setattr(
        wizard,
        "threading",
        SimpleNamespace(Thread=lambda target, **kw: SimpleNamespace(start=target)),
    )
    launch = Mock()
    monkeypatch.setattr(wizard, "launch", launch)
    wizard.Wizard.prepare(ui, action)
    launch.assert_called_once()
    args = launch.call_args.args[1]
    assert ("--official" in args) == (not public)
    assert ("--confirm-rights" in args) == (not public)
    assert ("--limit" in args) == (not public and action != "selected")
    assert args[args.index("--folder") + 1] == "my-documents"
    assert args[args.index("--reviews") + 1] == "my-reviewed.json"
    assert ("--ids" in args) == (action == "selected")


def test_acquisition_only_on_supported_edition():
    public = {"distribution": "public-base-v1"}
    assert not wizard.supports_official(public)
    assert not wizard.supports_official({"acquisition": "official-v1"})
    assert not wizard.supports_official(dict(public, acquisition="unknown"))
    assert wizard.supports_official(dict(public, acquisition="official-v1"))


@pytest.fixture
def permitted(monkeypatch, tmp_path):
    ui = Mock(
        public=True,
        acquisition=True,
        catalog_digest="a" * 64,
        bundle=tmp_path / "pkg",
        actions=[],
        rows={
            "1": {"mode": "online"},
            "2": {"mode": "online"},
            "3": {"mode": "manual"},
            "101": {"mode": "bundle"},
            "487": {"mode": "licensed"},
            "500": {"mode": "catalog"},
        },
        stats={"failed_ids": [1, 487, 500, 3, 1000]},
    )
    ui.home.get.return_value = str(tmp_path)
    ui.port.get.return_value = "18080"
    ui.pwd.get.return_value = ui.confirm.get.return_value = "private-test-pass"
    ui.folder.get.return_value = "self-provided"
    ui.reviews.get.return_value = "private.json"
    ui.permission.get.return_value = "grant.json"
    ui.online.get.return_value = False
    ui.only_selected.get.return_value = False
    ui.batch.get.return_value = "5"
    ui.tree.selection.return_value = ("2", "487")
    launch = Mock()
    consent = Mock(return_value=True)
    monkeypatch.setattr(wizard, "confirm_acquisition", consent)
    monkeypatch.setattr(wizard.messagebox, "askokcancel", lambda *args: True)
    monkeypatch.setattr(wizard, "preflight", lambda *_: "ok")
    monkeypatch.setattr(
        wizard,
        "threading",
        SimpleNamespace(Thread=lambda target, **_: SimpleNamespace(start=target)),
    )
    monkeypatch.setattr(wizard, "launch", launch)

    def run(action):
        if action != "install":
            (tmp_path / "current.json").touch()
        wizard.Wizard.prepare(ui, action)
        return launch.call_args.args[1] if launch.called else None

    return ui, consent, run


@pytest.mark.parametrize("action", ["install", "sync", "selected"])
def test_default_is_local_even_with_online_selection(permitted, action):
    ui, consent, run = permitted
    args = run(action)
    assert "--official" not in args and "--confirm-rights" not in args
    assert "--folder" in args and "--reviews" in args
    consent.assert_not_called()


@pytest.mark.parametrize("action", ["install", "sync", "selected", "retry"])
def test_consent_cancellation_does_not_launch(permitted, action):
    ui, consent, run = permitted
    consent.return_value = False
    ui.online.get.return_value = True
    assert run(action) is None
    consent.assert_called_once()


@pytest.mark.parametrize("action", ["install", "sync", "selected"])
def test_narrow_consent_scope_and_batch_limit(permitted, action):
    ui, consent, run = permitted
    ui.online.get.return_value = True
    ui.only_selected.get.return_value = action != "selected"
    args = run(action)
    consent.assert_called_once_with(ui.win, [("2", ui.rows["2"])], "5", False)
    assert "--official" in args and "--confirm-rights" in args
    assert args[args.index("--limit") + 1] == "5"
    assert args[args.index("--confirmed-catalog") + 1] == "a" * 64
    ids = args[args.index("--ids") + 1 : args.index("--official")]
    assert ids == (["2", "487", "101"] if action == "install" else ["2", "487"])


def test_full_scope_only_offers_online_rows(permitted):
    ui, consent, run = permitted
    ui.online.get.return_value = True
    ui.batch.get.return_value = "全部"
    args = run("install")
    consent.assert_called_once_with(
        ui.win, [("1", ui.rows["1"]), ("2", ui.rows["2"])], "全部", False
    )
    assert "--limit" not in args and "--ids" not in args
    assert "--official" in args and "--confirm-rights" in args


def test_retry_ignores_other_selections_and_private_material(permitted):
    ui, consent, run = permitted
    args = run("retry")
    consent.assert_called_once_with(ui.win, [("1", ui.rows["1"])], "5", True)
    assert args[0] == "sync" and "--official" in args and "--confirm-rights" in args
    assert "--retry-failed" in args and args[args.index("--limit") + 1] == "5"
    assert args[args.index("--ids") + 1 : args.index("--official")] == ["1"]
    assert not {"--folder", "--reviews", "--gb-license"}.intersection(args)


def test_retry_never_offers_unmatched_file_fingerprints(permitted):
    ui, consent, run = permitted
    ui.stats.update(
        failed_ids=[1, 2], failed_fingerprints={"1": "a" * 64, "2": "b" * 64}
    )
    ui.rows["1"]["sha256"] = "c" * 64
    ui.rows["2"]["sha256"] = "b" * 64
    args = run("retry")
    consent.assert_called_once_with(ui.win, [("2", ui.rows["2"])], "5", True)
    assert args[args.index("--ids") + 1 : args.index("--official")] == ["2"]


def test_empty_retry_does_not_fall_back_to_all(permitted):
    ui, consent, run = permitted
    ui.stats["failed_ids"] = [True, None, 487, 500, 3]
    with pytest.raises(ValueError, match="没有待重试"):
        run("retry")
    consent.assert_not_called()


def test_empty_selection_never_expands_scope(permitted):
    ui, consent, run = permitted
    ui.online.get.return_value = True
    ui.only_selected.get.return_value = True
    ui.tree.selection.return_value = ()
    with pytest.raises(ValueError, match="选中"):
        run("install")
    consent.assert_not_called()


def test_restricted_selection_cannot_trigger_network(permitted):
    ui, consent, run = permitted
    ui.online.get.return_value = True
    ui.tree.selection.return_value = ("3", "487")
    args = run("selected")
    assert "--official" not in args and "--confirm-rights" not in args
    consent.assert_not_called()
