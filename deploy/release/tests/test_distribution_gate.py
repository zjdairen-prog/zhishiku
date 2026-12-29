"""Rights are a condition on use, separate from identity, dates and possession."""

from datetime import date, timedelta
from pathlib import Path
import hashlib
import json
import sys
import pytest

from occupational_health.services import standard_access as access
from occupational_health.services.reporting import catalog, workflow

RELEASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RELEASE))
import kbctl as k
import release_library as library
import audit_components
import seed


def record(tmp_path):
    proof = tmp_path / "evidence.pdf"
    proof.write_bytes(b"%PDF-1.4\nSYNTHETIC TEST ONLY\n%%EOF")
    return dict(
        approved=True,
        holder="test",
        issuer="test",
        reviewer="test",
        reference="synthetic",
        standard=access.NUMBER,
        scope=["local_storage", "index_search", "professional_report"],
        sha256=hashlib.sha256(b"synthetic-work").hexdigest(),
        valid_from=(date.today() - timedelta(days=5)).isoformat(),
        review_until=(date.today() + timedelta(days=1)).isoformat(),
        evidence_sha256=hashlib.sha256(proof.read_bytes()).hexdigest(),
    )


def test_record_only_accepts_reviewed_exact_files_and_scopes(tmp_path):
    root = tmp_path / "private"
    root.mkdir()
    good = record(tmp_path)
    src = tmp_path / access.NAME
    assert not access.authorized(good["sha256"], root)
    for fail in (
        dict(approved=False),
        dict(scope=["local_storage", "index_search"]),
        dict(valid_from="2999-01-01"),
        dict(review_until="2020-01-01"),
        dict(issuer=""),
        dict(review_until=None),
        dict(scope=[{}]),
        dict(evidence_sha256=int("8" * 64)),
        dict(evidence_sha256="1" * 64),
        dict(standard="unrelated"),
    ):
        src.write_text(json.dumps(dict(good, **fail)))
        with pytest.raises(ValueError):
            access.import_record(tmp_path, root)
        assert not access.authorized(good["sha256"], root)
    src.write_text(json.dumps(dict(good, drop_this_field=True)))
    access.import_record(tmp_path, root)
    assert access.authorized(good["sha256"], root)
    assert access.allowed(good["sha256"], access.NUMBER, root=root)
    assert not access.allowed("1" * 64, access.NUMBER, root=root)
    saved = root / "permissions" / access.NAME
    assert "drop_this_field" not in json.loads(saved.read_bytes())
    assert not (saved.parent / "evidence.pdf").exists()
    saved.write_text(json.dumps(dict(good, review_until="2001-01-01")))
    assert not access.authorized(good["sha256"], root)
    saved.write_text("[]")
    assert not access.authorized(good["sha256"], root)


def test_catalog_cannot_enable_personal_download_or_export(tmp_path, monkeypatch):
    data = library.validate(k.read(RELEASE / "catalog.json"))
    r = data["documents"][486]
    assert library.fingerprints(r) == access.DIGESTS == library.PRIVATE_GB
    assert r["mode"] == "licensed" and not r.get("url")
    assert all(".pdf" not in u for u in r["references"])
    monkeypatch.setattr(
        library, "local_files", lambda *a: {h: tmp_path / h for h in access.DIGESTS}
    )
    monkeypatch.setattr(library, "build_opener", lambda *a: None)

    def stage(h=None):
        return library.stage(
            tmp_path,
            tmp_path,
            data,
            tmp_path,
            set(),
            online=True,
            ids={487},
            license_sha=h,
        )[0]

    assert stage() == {} and stage("1" * 64) == {}
    with pytest.raises(ValueError, match="授权"):
        library.materialize(tmp_path, data, {r["sha256"]: tmp_path / "nonexistent.pdf"})
    for h in access.DIGESTS:
        assert stage(h) == {h: tmp_path / h}
        with pytest.raises(ValueError):
            library.obtain(tmp_path, {"transport": h}, None)
        with pytest.raises((ValueError, RuntimeError)):
            seed.approvals(
                {
                    "format": seed.FORMAT,
                    "documents": [
                        dict(
                            sha256=h,
                            approved=True,
                            reviewed=True,
                            rights="x",
                            public_title="x",
                        )
                    ],
                }
            )
    r["mode"] = "online"
    with pytest.raises(ValueError):
        library.validate(data)


def test_unauthorized_archive_is_not_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(
        access,
        "get_settings",
        lambda: type("Settings", (), dict(storage_root=tmp_path))(),
    )
    for h in access.DIGESTS:
        assert not access.allowed(h, "unrelated", "renamed.pdf", root=tmp_path)
        state = catalog.assess_version(
            dict(file_sha256=h, standard_no=access.NUMBER, title="renamed"),
            "2026-12-25",
        )
        assert state["status"] == "excluded" and state["permission_required"]
    for title in (
        "ＧＢ３９８００．１－２０２０.pdf",
        "GB_39800.1-2020.pdf",
        "gb39800.1",
    ):
        assert not access.allowed("0" * 64, None, title, root=tmp_path)
    assert access.allowed("0" * 64, "GB 39800.10-2020", root=tmp_path)
    e = workflow._research(
        dict(id="ppe", standards=["GB 39800.1"]), "2026-12-25", None, None
    )
    assert e["permission_required"] and not e["sources"] and e["state"] == "review"
    assert e["reference_only"]["catalog"] == access.STANDARD_URL


def test_redis_cannot_downgrade_or_distribute_private_image(monkeypatch):
    clean = {"images": {"REDIS": k.BSD_REDIS}}
    assert k.preserve_redis(clean, k.BSD_REDIS) == clean
    monkeypatch.setattr(k, "image_id", lambda x: None)
    for unknown in (k.PREVIOUS_REDIS, "sha256:" + "f" * 64):
        with pytest.raises(ValueError):
            k.preserve_redis(clean, unknown)
    monkeypatch.setattr(k, "image_id", lambda x: x)
    private = k.preserve_redis(clean, k.PREVIOUS_REDIS)
    assert private["images"]["REDIS"] == k.PREVIOUS_REDIS
    assert clean["images"]["REDIS"] == k.BSD_REDIS
    with pytest.raises(ValueError):
        audit_components.check_distribution(private)
    with pytest.raises(ValueError):
        k.preserve_redis(private, k.BSD_REDIS)


def test_unverified_pdf_cannot_be_read_as_project_material(tmp_path, monkeypatch):
    from occupational_health.services.reporting.project_files import read_project_file

    monkeypatch.setattr(
        access, "get_settings", lambda: type("S", (), dict(storage_root=tmp_path))()
    )
    path = tmp_path / "GB 39800.1-2020.pdf"
    path.write_bytes(b"%PDF-1.4\n% TEST ONLY")
    with pytest.raises(ValueError, match="机构"):
        read_project_file(path)
    other = tmp_path / "record.pdf"
    path.rename(other)
    monkeypatch.setattr(
        access, "DIGESTS", frozenset({hashlib.sha256(other.read_bytes()).hexdigest()})
    )
    with pytest.raises(ValueError, match="机构"):
        read_project_file(other)


def test_preexisting_archived_page_access_denied_even_when_raw(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from uuid import uuid4
    from occupational_health.core.errors import ApiError
    from occupational_health.services.documents import service

    doc = SimpleNamespace(
        current_version_id=uuid4(),
        status=service.DocumentStatus.SEARCHABLE,
        title="renamed",
        standard_no=None,
    )
    for raw in (False, True):
        session = MagicMock()
        version = SimpleNamespace(content_sha256=next(iter(access.DIGESTS)))
        session.__enter__.return_value.get.side_effect = [doc, version]
        monkeypatch.setattr(service, "SessionLocal", lambda: session)
        with pytest.raises(ApiError) as exc:
            service.DocumentService(SimpleNamespace(storage_root=tmp_path)).get_page(
                uuid4(), 1, raw
            )
        assert exc.value.status_code == 403
        session.__enter__.return_value.scalar.assert_not_called()


def test_model_attribution_requires_exact_weight_content():
    assert len(audit_components.OCR_MODELS) == 3
    for h, filename in audit_components.OCR_MODELS.items():
        record = audit_components.model_notices(filename, h)
        assert record["license"] == "Apache-2.0"
        assert record["license_source"].endswith("/python/MODEL_LICENSES.md")
        assert (
            "PaddleOCR" in record["texts"][0] and "Apache License" in record["texts"][1]
        )
        with pytest.raises(ValueError):
            audit_components.model_notices(filename, "f" * 64)


def test_layer_scan_follows_part_boundaries_and_finds_obscured_files(tmp_path):
    import check_saved_images
    import io

    first = tmp_path / "001"
    second = tmp_path / "002"
    first.write_bytes(b"pymu")
    second.write_bytes(b"pdf/__init__.py")
    with io.BufferedReader(check_saved_images.Volumes([first, second])) as fp:
        name = fp.read().decode()
    for path in (
        name,
        "opt/python/lib/fitz/__init__.py",
        "site-packages/PyMuPDF-1.28.2.dist-info/LICENSE",
        "storage/permissions/gb39800.1.json",
        "storage/objects/00/" + ("0" * 64) + ".pdf",
    ):
        assert check_saved_images.EXCLUDED.search(path)
    assert not check_saved_images.EXCLUDED.search(
        "site-packages/pypdfium2_raw/libpdfium.so"
    )


def test_joined_noise_year_requires_original_identity_dates_and_replacement():
    from occupational_health.services.reporting.checked_limits import NOISE

    line = "GBZ 2.22007\n代替GBZ2-2002\n2007-04-12发布\n2007-11-01实施"
    base = dict(
        title="GBZ 2.2.pdf",
        standard_no="GBZ 2.2-2007",
        file_sha256=NOISE,
        cover=line,
        document_role="main",
        lifecycle_status="current",
        status="searchable",
    )

    def assess(**changes):
        return catalog.assess_version(dict(base, **changes), "2026-12-25")

    assert (
        assess()["status"] == "eligible" and assess()["date_source"] == "checked_cover"
    )
    assert assess(file_sha256="a" * 64)["status"] != "eligible"
    assert assess(original_issue="摘要异常")["status"] != "eligible"
    assert assess(cover=line.replace("2002", "2010"))["status"] != "eligible"
    assert (
        assess(cover=line.replace("2007-04-12", "2007-04-22"))["status"] != "eligible"
    )
    assert (
        assess(cover=line.replace("2007-11-01", "2007-11-02"))["status"] != "eligible"
    )
    assert assess(standard_no="GBZ 2.2-2010")["status"] != "eligible"


def test_native_text_keeps_chinese_order_explicit_columns_and_line_breaks():
    from types import SimpleNamespace
    from occupational_health.services.extraction.pdf_reader import text_runs

    def glyph(x, y, t):
        return dict(x0=x, x1=x + 10, size=10, matrix=(1, 0, 0, 1, x, y), text=t)

    page = SimpleNamespace(
        chars=[
            glyph(0, 50, "总"),
            glyph(12, 50, "体"),
            glyph(24, 50, "布"),
            glyph(35, 50, "局"),
            glyph(0, 30, "甲"),
            glyph(10, 30, "  "),
            glyph(20, 30, "乙"),
            glyph(195, 30, "附"),
        ]
    )
    assert text_runs(page) == "总体布局\n甲  乙\n附"


def test_unavailable_extraction_must_not_fall_back_to_another_pdf_engine(monkeypatch):
    from contextlib import contextmanager
    from occupational_health.services.extraction import pdf_reader

    @contextmanager
    def pages(*args, **kwargs):
        yield [None]

    def locked(*args, **kwargs):
        raise ValueError("文件权限不允许提取文本")

    monkeypatch.setattr(pdf_reader, "_reader", pages)
    monkeypatch.setattr(pdf_reader, "layout", locked)
    monkeypatch.setattr(
        pdf_reader, "_page_text", lambda *args: pytest.fail("受限时不能更换解析器读取")
    )
    with pytest.raises(ValueError, match="权限"):
        pdf_reader.text_pages(Path("blocked.pdf"))
