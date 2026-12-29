"""Verify that public deployment uses local builds and no supplied standards."""

import json
from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_public as bp
import public_runtime as pr
import release_library as library


def test_public_inventory_has_one_order_no_download_by_default(tmp_path, monkeypatch):
    data = bp.public_catalog()

    def fail(*args, **kw):
        pytest.fail("automatic download")

    monkeypatch.setattr(library, "obtain", fail)
    assert len(data["documents"]) == 570
    assert {r["mode"] for r in data["documents"]} == {
        "private",
        "manual",
        "catalog",
        "licensed",
        "online",
        "bundle",
    }
    assert [r["id"] for r in data["documents"] if r["mode"] == "bundle"] == [101]
    with pytest.raises(ValueError, match="确认"):
        library.stage(tmp_path, tmp_path, data, None, {library.ORDER}, online=True)
    have, errors = library.stage(tmp_path, tmp_path, data, None, {library.ORDER})
    assert not have and not errors
    assert data["documents"][486]["mode"] == "licensed"

    # A registered alternative of an existing edition must stay selectable.
    assert len(library.fingerprints(data["documents"][48])) == 2


def runtime(tmp_path):
    root = tmp_path / "runtime"
    marker = root / pr.MARKER
    marker.parent.mkdir(parents=True)
    marker.write_text(json.dumps(dict(distribution=pr.PUBLIC)), "utf8")
    file = root / "deploy/release/Dockerfile"
    file.parent.mkdir(parents=True)
    file.write_text("FROM scratch", "utf8")
    return dict(
        runtime=pr.manifest(root), images={k: d for k, (_, d) in pr.SERVERS.items()}
    )


@pytest.mark.parametrize("name", sorted(pr.PRIVATE))
def test_refuse_private_data(tmp_path, name):
    info = runtime(tmp_path)
    (tmp_path / "runtime" / name).touch()
    with pytest.raises(ValueError):
        pr.provision(tmp_path, info, None, None)


def test_build_private_host_only_from_checked_files(tmp_path):
    info = runtime(tmp_path)
    commands = []
    labels = {}

    def docker(*args, **options):
        commands.append(args[0])
        if args[0] == "image":
            return labels.get(args[-1], "")
        if args[0] == "build":
            labels[args[-2]] = args[args.index("--label") + 1].split("=")[1]

    pr.provision(
        tmp_path, info, docker, lambda r: "sha256:" + "e" * 64 if r in labels else r
    )
    assert commands.count("build") == 2 and not {"pull", "load"}.intersection(commands)
    assert set(info["images"]) == {"APP", "VECTOR", "REDIS", "PG", "QD"}
    assert "runtime" not in info


def test_reject_changed_dockerfile_before_docker_execution(tmp_path):
    info = runtime(tmp_path)
    (tmp_path / "runtime/deploy/release/Dockerfile").write_text("changed", "utf8")
    with pytest.raises(ValueError):
        pr.provision(tmp_path, info, None, None)
