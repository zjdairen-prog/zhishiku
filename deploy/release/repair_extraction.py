"""Repair only unedited copies installed by the media tool, on a new generation."""

import json
from pathlib import Path
from sqlalchemy import select, func
from occupational_health.db.models.content import Chunk, Page
from occupational_health.db.models.documents import Document
from occupational_health.db.models.jobs import ProcessingJob
from occupational_health.db.session import SessionLocal
from occupational_health.domain.enums import DocumentStatus, JobType
from occupational_health.core.config import get_settings
from occupational_health.workers.pipeline import process_document
from seed import sources
from release_library import sha, check
import sys

RULES = json.loads(Path(__file__).with_name("ocr_fixes.json").read_bytes())
VERSION = "ocr-20261230-1"
LAYOUT_VERSION = "ocr-20261230-layout-2"


def _receipt_version(rule):
    return LAYOUT_VERSION if rule.get("layout_version") == 2 else VERSION


def _requires_rebuild(rule):
    # A previously blank-looking page can have indexed watermark fragments.
    return rule.get("layout_version") == 2 or any(
        rule.get(k) for k in ("ocr", "turn", "section_pages")
    )


def import_profile(job, doc, h, origin):
    """Job history is pruned. Require the exact original importer signature in its absence."""
    if job:
        if job.job_type != JobType.UPLOAD or job.input_fingerprint != h:
            return None
        return {
            name: getattr(job, name)
            for name in (
                "chunk_mode",
                "chunk_target_tokens",
                "chunk_max_tokens",
                "chunk_overlap_tokens",
            )
        }
    # This path is reached only for an already authenticated managed ID, exact
    # PDF hash, unchanged title/edition, no edits or masking. Edited or later
    # versions, manual uploads, and externally changed URLs do not qualify.
    if doc.activation_epoch == 1 and origin and doc.source == origin:
        return {"chunk_mode": "parent_child"}
    return None


def migrate(root, managed, rows, added, admin):
    from occupational_health.services.standard_access import allowed

    receipt = root / "extraction_rules.json"
    done = json.loads(receipt.read_bytes()) if receipt.exists() else {}
    for h in added:
        if h in RULES:
            done[h] = _receipt_version(RULES[h])
    with SessionLocal() as db:
        todo = [
            (d.id, v.id, f.sha256, f.storage_key, f.page_count)
            for d, v, f, c in sources(db)
            if f.sha256 in RULES
            and allowed(f.sha256, d.standard_no, d.title, root=root)
            and f.sha256 in rows
            and f.sha256 not in added
            and done.get(f.sha256) != _receipt_version(RULES[f.sha256])
            and managed.get(f.sha256) == str(d.id)
            and d.title == rows[f.sha256]["title"]
            and d.standard_no == rows[f.sha256]["number"]
            and v.version_number == 1
            and d.masking_revision == 0
        ]
    retired = 0
    for n, (did, vid, h, key, pages) in enumerate(todo, 1):
        rule = RULES[h]
        path = (root / key).resolve()
        check(root in path.parents and sha(path) == h, "修复前原件校验失败")
        with SessionLocal.begin() as db:
            doc = db.get(Document, did)
            prior = doc.active_pipeline_revision
            active = (Chunk.version_id == vid, Chunk.pipeline_revision == prior)
            if db.scalar(
                select(Chunk.id)
                .where(
                    *active, (Chunk.is_edited.is_(True)) | (Chunk.masking_revision != 0)
                )
                .limit(1)
            ):
                continue
            oldjob = db.scalar(
                select(ProcessingJob).where(
                    ProcessingJob.version_id == vid,
                    ProcessingJob.pipeline_revision == prior,
                )
            )
            profile = import_profile(oldjob, doc, h, rows[h].get("url"))
            if not profile:
                continue
            if not _requires_rebuild(rule):
                # A blank page was previously labelled OCR_FAILED. No index
                # content is changed or removed, even on an earlier generation.
                for page in db.scalars(
                    select(Page).where(
                        Page.version_id == vid,
                        Page.pipeline_revision == prior,
                        Page.page_number.in_(rule.get("blank", [])),
                        Page.failure_code == "OCR_FAILED",
                        Page.raw_text == "",
                    )
                ):
                    from occupational_health.domain.enums import PageStatus

                    page.status = PageStatus.EMPTY
                    page.failure_code = None
                    page.safe_failure_message = None
                done[h] = _receipt_version(rule)
                continue
            count = db.scalar(
                select(func.count())
                .select_from(Chunk)
                .where(
                    *active, Chunk.index_visible.is_(True), Chunk.chunk_role != "parent"
                )
            )
            doc.activation_epoch += 1
            job = ProcessingJob(
                document_id=did,
                version_id=vid,
                job_type=JobType.REPROCESS,
                trigger_source="catalog_ocr",
                **profile,
                target_activation_epoch=doc.activation_epoch,
                input_fingerprint=h,
                total_pages=pages,
                requested_by=admin,
            )
            db.add(job)
            db.flush()
            jid, revision = job.id, job.pipeline_revision
        print(
            f"重新识别 {n}/{len(todo)} · #{rows[h]['id']} {rows[h]['number']}",
            file=sys.stderr,
            flush=True,
        )
        cfg = get_settings().model_copy(
            update={"require_chunk_confirmation": False, "mineru_enabled": False}
        )
        process_document(jid, path, cfg, page_rules=rule)
        with SessionLocal() as db:
            d = db.get(Document, did)
            check(
                d.status == DocumentStatus.SEARCHABLE
                and d.current_version_id == vid
                and d.active_pipeline_revision == revision,
                "修复后文档不可检索，保留原实例",
            )
            check(
                db.scalar(
                    select(func.count())
                    .select_from(Page)
                    .where(Page.version_id == vid, Page.pipeline_revision == revision)
                )
                == pages,
                "修复后缺页",
            )
            check(
                db.scalar(
                    select(Chunk.id)
                    .where(
                        Chunk.version_id == vid,
                        Chunk.pipeline_revision == revision,
                        Chunk.index_visible.is_(True),
                        Chunk.chunk_role != "parent",
                    )
                    .limit(1)
                ),
                "修复后无有效索引",
            )
            check(
                db.scalar(
                    select(func.count())
                    .select_from(Chunk)
                    .where(
                        Chunk.version_id == vid,
                        Chunk.pipeline_revision == prior,
                        Chunk.chunk_role != "parent",
                    )
                )
                >= count,
                "历史片段未保留",
            )
        done[h] = _receipt_version(rule)
        retired += count
    if done:
        receipt.write_text(json.dumps(done, sort_keys=True), "utf8")
    return retired
