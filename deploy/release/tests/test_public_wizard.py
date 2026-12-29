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
    assert ("--limit" in args) == (not public and action != "selected")
    assert args[args.index("--folder") + 1] == "my-documents"
    assert args[args.index("--reviews") + 1] == "my-reviewed.json"
    assert ("--ids" in args) == (action == "selected")
