"""Reproducible network tests. No real credentials, original files or caches."""

from pathlib import Path
import sys
import time
from urllib.error import HTTPError

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_public
import release_library as lib


@pytest.fixture
def data():
    return build_public.public_catalog()


def test_fallback_bound_to_matching_publication_and_user_scope(
    tmp_path, monkeypatch, data
):
    record = data["documents"][141]
    assert lib.reviewed(record)
    alt = record["permission"]["alternate"]
    assert record["size"] == alt["size"] and record["sha256"] == alt["sha256"]
    calls = []

    def serve(cache, row, *args):
        calls.append(row["url"])
        if len(calls) == 1:
            raise HTTPError(row["url"], 404, "gone", {}, None)
        return cache / row["sha256"]

    monkeypatch.setattr(lib, "resolve_pdf", serve)
    result, failed = lib.stage(
        tmp_path, tmp_path, data, None, set(), online=True, confirmed=True, ids={142}
    )
    assert not failed and list(result) == [record["sha256"]]
    assert calls == [record["url"], alt["url"]]
    alt["url"] = "https://www.nhc.gov.cn/other.pdf"
    assert not lib.reviewed(record)
    with pytest.raises(ValueError):
        lib.stage(
            tmp_path,
            tmp_path,
            data,
            None,
            set(),
            online=True,
            confirmed=True,
            ids={142},
        )


@pytest.mark.parametrize("problem", [lib.SitePaused("403"), ValueError("摘要变化")])
def test_no_switch_on_permission_block_or_integrity_failure(
    tmp_path, monkeypatch, data, problem
):
    calls = []

    def no(cache, r, *args):
        calls.append(r["url"])
        raise problem

    monkeypatch.setattr(lib, "resolve_pdf", no)
    result, failed = lib.stage(
        tmp_path, tmp_path, data, None, set(), online=True, confirmed=True, ids={142}
    )
    assert not result and len(failed) == 1 and len(calls) == 1


def test_concurrent_download_stays_in_selected_scope_and_catalog_order(
    tmp_path, monkeypatch, data
):
    selected = {1, 2, 3, 4, 5, 6, 7, 8}
    order = [x for x in data["documents"] if x["id"] in selected][:6]
    calls = []

    def serve(cache, r, *a):
        calls.append(r["id"])
        time.sleep((7 - r["id"]) * 0.001)
        return cache / r["sha256"]

    monkeypatch.setattr(lib, "resolve_pdf", serve)
    result, failures = lib.stage(
        tmp_path,
        tmp_path,
        data,
        None,
        set(),
        ids=selected,
        limit=6,
        online=True,
        confirmed=True,
    )
    assert not failures and sorted(calls) == [1, 2, 3, 4, 5, 6]
    assert list(result) == [x["sha256"] for x in order]


def test_unconfirmed_locked_archive_does_not_expand(tmp_path, data):
    assert (
        len([r for r in data["documents"] if r.get("url", "").endswith(".zip")]) == 18
    )
    with pytest.raises(ValueError):
        lib.stage(tmp_path, tmp_path, data, None, set(), ids={16, 84}, online=True)


def test_clean_public_verifier_uses_no_personal_registry():
    # Run this with PYTHONPATH pointed at a public runtime tree.
    from occupational_health.services.retrieval import table_updates
    from occupational_health.services.retrieval import local_reviews

    root = Path(table_updates.__file__).parent
    if not (root / "public_base.json").is_file():
        pytest.skip("public build only")
    assert table_updates.public_base() and not local_reviews.registry()
    assert not any(
        (root / n).exists()
        for n in (
            "local_review_map.json",
            "reviewed_table_updates.json",
            "official_copies.json",
            "verified_page_variants.json",
        )
    )
