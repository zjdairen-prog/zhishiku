"""End-to-end policies for user-confirmed, source-pinned acquisition."""

import copy
import io
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.robotparser import RobotFileParser

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kbctl as cli
import build_public as media
import release_library as library


@pytest.fixture
def catalog():
    return media.public_catalog()


def test_individual_gate_and_no_redistribution(catalog):
    raw = cli.read(media.k.BASE / "catalog.json")
    registered = {r["id"] for r in raw["documents"] if r["mode"] == "online"}
    screened = [r for r in catalog["documents"] if "permission" in r]
    assert len(registered) == 502 and len(screened) == 520
    extras = {
        33,
        53,
        139,
        156,
        162,
        175,
        185,
        252,
        293,
        339,
        342,
        352,
        409,
        470,
        488,
        516,
        535,
        542,
    }
    assert {r["id"] for r in screened} == registered | extras
    assert all(not r["permission"]["redistribution"] for r in screened)
    assert all(r["permission"]["professional_use"] == "not_granted" for r in screened)
    for r in screened:
        if r["mode"] == "online":
            assert library.reviewed(r)
            assert not r["permission"]["limited_use_pages"]
            assert not library.reviewed(dict(r, sha256="a" * 64))
            assert not library.reviewed(
                dict(r, url="https://www.nhc.gov.cn/unrelated.pdf")
            )
        else:
            assert not r.get("url")
    assert all(
        catalog["documents"][i - 1]["mode"] != "online"
        for i in (123, 165, 331, 369, 463, 487, 550, 552)
    )
    assert all(
        "www.nhc.gov.cn" in catalog["documents"][i - 1]["url"] for i in (135, 153)
    )


def test_scope_and_explicit_consent_before_network(tmp_path, catalog, monkeypatch):
    refused = []
    monkeypatch.setattr(
        library, "resolve_pdf", lambda *args: refused.append(args[1]["id"])
    )
    with pytest.raises(ValueError):
        library.stage(
            tmp_path, tmp_path, catalog, None, set(), online=True, confirmed=False
        )
    assert not refused
    library.stage(
        tmp_path,
        tmp_path,
        catalog,
        None,
        set(),
        online=True,
        confirmed=True,
        ids={1, 2, 3, 487},
        limit=2,
    )
    assert refused == [1, 2]


def test_bad_binding_does_not_partially_download(tmp_path, monkeypatch, catalog):
    corrupt = copy.deepcopy(catalog)
    corrupt["documents"][1]["permission"]["binding"] = "c" * 64
    monkeypatch.setattr(
        library, "obtain", lambda *args: pytest.fail("no fetch on invalid gate")
    )
    with pytest.raises(ValueError, match="许可"):
        library.stage(
            tmp_path, tmp_path, corrupt, None, set(), online=True, confirmed=True
        )


def args(**extra):
    return SimpleNamespace(
        **dict(
            dict(
                action="sync",
                ids=None,
                folder=None,
                official=True,
                retry_failed=True,
                confirm_rights=True,
                reviews=None,
                gb_license=None,
                limit=None,
                seed=None,
            ),
            **extra,
        )
    )


@pytest.mark.parametrize(
    "change",
    [
        dict(official=False),
        dict(confirm_rights=False),
        dict(action="install"),
        dict(reviews="private"),
        dict(folder="originals"),
    ],
)
def test_retry_requires_unambiguous_operation(tmp_path, change):
    with pytest.raises(ValueError):
        cli.check_request(args(**change), tmp_path)


def test_failed_only_keeps_scope_and_unrelated_failures(tmp_path, catalog):
    app = SimpleNamespace(directory=tmp_path)
    state = dict(stored=[], searchable=[], points=0, numbers=[], reviews=0)
    a, b = catalog["documents"][:2]
    failures = {a["sha256"]: "timeout", b["sha256"]: "hash mismatch"}
    cli.record_status(app, catalog, state, failures)
    cli.record_status(app, catalog, state)
    assert cli.requested_ids(args(ids=[2, 487, 550]), catalog, app) == {2}
    with pytest.raises(ValueError):
        cli.requested_ids(args(ids=[487]), catalog, app)
    with pytest.raises(ValueError):
        cli.requested_ids(args(), dict(catalog, version="2027.1"), app)
    cli.record_status(
        app, catalog, dict(state, stored=[a["sha256"]], searchable=[a["sha256"]])
    )
    assert cli.requested_ids(args(), catalog, app) == {2}
    result = cli.read(tmp_path / "coverage.json")
    assert result["official_searchable"] == 1 and result["failure_details"] == {
        "2": "hash mismatch"
    }
    cli.record_status(app, catalog, dict(state, stored=[a["sha256"], b["sha256"]]))
    with pytest.raises(ValueError):
        cli.requested_ids(args(), catalog, app)


def test_zero_retries_do_not_reset_to_all(tmp_path, catalog):
    app = SimpleNamespace(directory=tmp_path)
    with pytest.raises(ValueError):
        cli.requested_ids(args(), catalog, app)
    assert cli.requested_ids(
        args(retry_failed=False, action="install", ids=[1, 2]), catalog, None
    ) == {1, 2, 101}


def rules(allow):
    robot = RobotFileParser()
    robot.parse(["User-agent: *", "Allow: /" if allow else "Disallow: /"])
    return robot


def test_robots_denial_and_access_challenges_stop_download(
    monkeypatch, tmp_path, catalog
):
    a = catalog["documents"][0]
    calls = []

    def answer(req, timeout):
        calls.append(req.full_url)
        raise HTTPError(a["url"], 403, "restricted", {}, None)

    opener = SimpleNamespace(open=answer)
    monkeypatch.setattr(library, "host_rules", lambda url: rules(False))
    with pytest.raises(ValueError):
        library.obtain(tmp_path, a, opener, library.DownloadSession())
    assert calls == []
    monkeypatch.setattr(library, "host_rules", lambda url: rules(True))
    session = library.DownloadSession()
    with pytest.raises(library.SitePaused) as exc:
        library.obtain(tmp_path, a, opener, session)
    session.error(a, exc.value)
    with pytest.raises(library.SitePaused):
        session.check(a)
    assert calls == [a["url"]]


def test_retry_corrects_temporary_fault_but_never_accepts_new_version(
    tmp_path, monkeypatch, catalog
):
    a = catalog["documents"][0]
    monkeypatch.setattr(library, "host_rules", lambda url: rules(True))
    monkeypatch.setattr(library.time, "sleep", lambda *_: None)
    called = []

    def open_response(req, timeout):
        called.append(req.full_url)
        if len(called) < 3:
            raise HTTPError(a["url"], 503, "retry", {}, None)
        f = io.BytesIO(b"X" * a["size"])
        f.status = 200
        f.geturl = lambda: a["url"]
        f.headers = {}
        return f

    with pytest.raises(ValueError, match="变化"):
        library.obtain(
            tmp_path, a, SimpleNamespace(open=open_response), library.DownloadSession()
        )
    assert len(called) == 3 and not (tmp_path / a["sha256"]).exists()


def test_explicit_previous_public_release_does_not_support_official(tmp_path):
    c = cli.read(media.k.BASE / "catalog.json")
    cli.write(tmp_path / "catalog.json", c)
    cli.write(
        tmp_path / "release.json",
        dict(
            distribution="public-base-v1",
            catalog=library.sha(tmp_path / "catalog.json"),
        ),
    )
    with pytest.raises(ValueError, match="基础版"):
        cli.check_request(args(retry_failed=False), tmp_path)


def test_catalog_is_bound_to_consent():
    request = args(confirmed_catalog="f" * 64)
    cli.confirmed_scope(request, {"catalog": "f" * 64})
    with pytest.raises(ValueError, match="目录已变化"):
        cli.confirmed_scope(request, {"catalog": "a" * 64})


def test_limited_batches_progress_despite_repeated_failure(
    catalog, tmp_path, monkeypatch
):
    first = catalog["documents"][0]
    queue = cli.queue_for_download(catalog, {first["sha256"]: "timeout"})
    calls = []
    monkeypatch.setattr(library, "resolve_pdf", lambda *a: calls.append(a[1]["id"]))
    library.stage(
        tmp_path,
        tmp_path,
        queue,
        None,
        {library.ORDER},
        online=True,
        confirmed=True,
        limit=2,
    )
    assert calls == [2, 3] and catalog["documents"][0] == first


def test_rights_export(catalog, tmp_path):
    import csv

    media.write_rights(tmp_path, catalog)
    with (tmp_path / "OFFICIAL-ACCESS.csv").open(encoding="utf-8-sig") as fp:
        lines = list(csv.reader(fp))
    assert len(lines) == 521
    indexed = [dict(zip(lines[0], r, strict=True)) for r in lines[1:]]
    assert len({r["原件 SHA-256"] for r in indexed}) == 520
    assert sum(bool(r["同指纹备用入口"]) for r in indexed) == 33
    assert all(
        r["专业报告使用"] == "未确认，单独核实"
        and r["公开再分发"] == "无随包再分发许可"
        for r in indexed
    )


def test_official_zip_imports_only_confirmed_member(tmp_path, monkeypatch, catalog):
    import zipfile
    import hashlib

    items = [
        r
        for r in catalog["documents"]
        if r["mode"] == "online" and r["url"].lower().endswith(".zip")
    ]
    assert len(items) == 18 and len({r["transport"] for r in items}) == 1
    # Synthetic response, one permitted PDF inside a shared official archive.
    allowed = b"%PDF selected document"
    other = b"%PDF other"
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("../outside.pdf", other)
        archive.writestr("folder/selected.pdf", allowed)
    payload = stream.getvalue()
    r = items[0]
    r.update(
        sha256=hashlib.sha256(allowed).hexdigest(),
        size=len(allowed),
        transport=hashlib.sha256(payload).hexdigest(),
        bytes=len(payload),
    )
    r["permission"]["binding"] = library.eligibility(r)

    def download(req, timeout):
        response = io.BytesIO(payload)
        response.geturl = lambda: r["url"]
        response.status = 200
        response.headers = {}
        return response

    monkeypatch.setattr(library, "host_rules", lambda _: rules(True))
    monkeypatch.setattr(
        library, "build_opener", lambda *_: SimpleNamespace(open=download)
    )
    got, failed = library.stage(
        tmp_path,
        tmp_path,
        catalog,
        None,
        set(),
        ids={r["id"]},
        online=True,
        confirmed=True,
    )
    assert (
        not failed
        and set(got) == {r["sha256"]}
        and got[r["sha256"]].read_bytes() == allowed
    )
    assert not (tmp_path / "outside.pdf").exists()
    assert {p.name for p in (tmp_path / "official-cache").iterdir()} == {r["sha256"]}


def test_site_failure_does_not_block_another_host_or_retry_challenge(
    tmp_path, monkeypatch, catalog
):
    seen = []

    def rejected(url):
        seen.append(library.urlsplit(url).hostname)
        raise library.SitePaused("网站要求人工处理")

    monkeypatch.setattr(library, "host_rules", rejected)
    got, fail = library.stage(
        tmp_path,
        tmp_path,
        catalog,
        None,
        set(),
        ids={1, 2, 3},
        online=True,
        confirmed=True,
    )
    assert (
        not got and len(fail) == 3 and seen == ["www.chinacdc.cn", "niohp.chinacdc.cn"]
    )


def test_long_table_timeout_only_applies_to_maintenance():
    import yaml

    conf = yaml.safe_load((media.k.BASE / "stack.yaml").read_text("utf8"))
    services = conf["services"]
    assert services["tools"]["environment"]["OH_EMBEDDING_TIMEOUT_SECONDS"] == 300
    assert (
        services["tools"]["environment"]["OH_EMBEDDING_URL"]
        == services["api"]["environment"]["OH_EMBEDDING_URL"]
    )
    assert services["api"]["environment"]["OH_EMBEDDING_QUERY_TIMEOUT_SECONDS"] == 60
    assert "OH_EMBEDDING_TIMEOUT_SECONDS" not in services["api"]["environment"]
