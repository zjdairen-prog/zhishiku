"""Apply verified reviews and attach searchable rows on an isolated generation."""

from collections import defaultdict
from occupational_health.services.retrieval.local_reviews import bindings, binding_for
from uuid import uuid5
import json

from sqlalchemy import select, func
from ops import qdrant, ready
from seed import sources
from occupational_health.core.config import get_settings
from occupational_health.db.models.content import Chunk, Page
from occupational_health.db.models.taxonomy import DocumentTag
from occupational_health.db.session import SessionLocal
from occupational_health.domain.enums import ChunkRole
from occupational_health.services.chunking.service import (
    _build_chunk,
    build_children_from_parents,
)
from occupational_health.services.embedding.client import EmbeddingClient
from occupational_health.services.extraction.table_html import (
    rows_to_html,
    rows_to_text,
)
from occupational_health.services.indexing.qdrant import QdrantIndexer
from occupational_health.services.masking.service import mask_text
from occupational_health.services.retrieval.local_reviews import registry, generate
from occupational_health.services.retrieval.table_corrections import _decode, correction
from occupational_health.services.retrieval.table_updates import (
    binding_digest,
    checked_record,
    expected,
    manifest,
    public_base,
)
from occupational_health.services.retrieval.table_upgrade import inspect, run
from occupational_health.workers.pipeline import point_payload, _embedding_text


def merge(folder, root, visible):
    index = root / "reviewed_tables.json"
    current = (
        manifest(index.read_bytes()) if index.exists() else {"format": 1, "tables": {}}
    )
    entries = current["tables"]
    changed = False
    incoming = folder / "reviewed_tables.json"
    allowed = {rec["key"]: expected()[tid] for tid, rec in registry().items()}
    # Private packages retain their verified locators. Public builds use only
    # signatures, so incoming records must match their own PDF and entire key.
    if incoming.is_file():
        raw = manifest(incoming.read_bytes())["tables"]
        public = public_base()
        if public:
            allowed = {rec["key"]: signature for _, rec, signature in bindings(raw)}
        for key, rec in raw.items():
            if key.split(":")[0] not in visible or key in entries:
                continue
            if public and rec["checksum"] in public["old_checksums"]:
                checked_record(key, rec)
            if key not in allowed:
                continue
            checked = checked_record(key, rec, allowed[key])
            _decode(checked["data"])
            entries[key] = {"checksum": checked["checksum"], "data": checked["data"]}
            changed = True
    needed = {
        rec["key"][:64]
        for _, rec, _ in bindings()
        if rec["mode"] != "licensed"
        and rec["key"] not in entries
        and rec["key"][:64] in visible
    }
    for h in needed:
        pdf = root / "objects" / h[:2] / (h + ".pdf")
        for key, entry in generate(pdf, h).items():
            if key not in entries:
                _decode(entry["data"])
                entries[key] = entry
                changed = True
    if changed:
        payload = json.dumps(current, ensure_ascii=False, allow_nan=False).encode()
        inspect(payload, root, verify_pdfs=True)
        index.write_bytes(payload)
        run(root, "check", verify_pdfs=True)
    return entries


def current_parents(db, doc):
    return list(
        db.scalars(
            select(Chunk).where(
                Chunk.document_id == doc.id,
                Chunk.version_id == doc.current_version_id,
                Chunk.pipeline_revision == doc.active_pipeline_revision,
                Chunk.index_visible.is_(True),
                Chunk.chunk_role != "child",
                Chunk.table_id.in_(list(expected())),
            )
        )
    )


def bound(c, h, records, root):
    entry = binding_for(c.table_id, h, records)
    if (
        not entry
        or entry["key"] not in records
        or entry["key"][:64] != h
        or c.is_edited
    ):
        return False
    if c.block_type == "text" and c.chunker_version == "review-v1":
        row = checked_record(
            entry["key"], records[entry["key"]], binding_digest(c.table_id, h)
        )["data"]
        return (
            row.get("non_table")
            and row["text"] == c.raw_text
            and row["pages"] == [c.page_start, c.page_end]
        )
    item = dict(
        file_sha256=h,
        table_id=c.table_id,
        page_start=c.page_start,
        page_end=c.page_end,
        table_html=c.table_html,
    )
    result, error = correction(item, root=root)
    return result is not None and not error


def active_reviews(root):
    index = root / "reviewed_tables.json"
    if not index.is_file():
        return 0
    records = manifest(index.read_bytes())["tables"]
    relevant = {k[:64] for k in records}
    passed = set()
    with SessionLocal() as db:
        for doc, _, file, _ in sources(db):
            h = file.sha256
            if h not in relevant:
                continue
            parents = current_parents(db, doc)
            children = set(
                db.scalars(
                    select(Chunk.parent_chunk_id).where(
                        Chunk.version_id == doc.current_version_id,
                        Chunk.pipeline_revision == doc.active_pipeline_revision,
                        Chunk.parent_chunk_id.in_([str(c.id) for c in parents]),
                        Chunk.index_visible.is_(True),
                    )
                )
            )
            for c in parents:
                if c.chunk_role == "parent" and str(c.id) not in children:
                    continue
                if bound(c, h, records, root):
                    passed.add(c.table_id)
    return len(passed)


def parent_for(tid, value, n):
    row = _decode(value)
    title = row["caption"]
    if row.get("non_table"):
        return _build_chunk(
            row["text"],
            row["pages"],
            n,
            0,
            table_id=tid,
            section_title=title,
            chunk_role=ChunkRole.PARENT,
        )
    body = rows_to_text(title, row["rows"])
    return _build_chunk(
        body,
        row["pages"],
        n,
        0,
        block_type="table",
        table_id=tid,
        section_title=title,
        html=rows_to_html(row["rows"]),
        chunk_role=ChunkRole.PARENT,
        page_offsets={"header_rows": row["depth"]},
    )


def verified_missing_rows(pdf_path, recorded):
    """Extract a missing registered limit row from its own grid, never a neighbour."""
    from occupational_health.services.extraction.pdf_reader import layout
    from occupational_health.services.reporting.checked_limits import AIR, checked_cells
    from occupational_health.services.reporting.verified import MAIN
    from uuid import NAMESPACE_URL
    from release_library import sha

    have = {
        p for data in recorded for p in range(data["pages"][0], data["pages"][1] + 1)
    }
    if sha(pdf_path) != MAIN:
        raise ValueError("限值表原件发生变化")
    with layout(pdf_path) as pdf:
        for key, row in AIR.items():
            if key == "benzene_limit" or row.page in have:
                continue
            page = pdf.pages[row.page - 1]
            if "表1（续）" not in "".join(page.extract_text().split()):
                continue
            candidates = []
            for table in page.find_tables():
                if len(table.columns) != 9 or len(table.rows) < 3:
                    continue
                values = table.extract()
                h1, h2 = values[:2]
                if h1[5:7] != [None, None] or any(h2[:4] + h2[7:]):
                    continue
                if not all(h1[:5] + h1[7:] + h2[4:7]):
                    continue
                norm = lambda x: "".join(x.split()) if x else ""
                first = (
                    [[norm(v), 2, 1] for v in h1[:4]]
                    + [[norm(h1[4]), 1, 3]]
                    + [[norm(v), 2, 1] for v in h1[7:]]
                )
                second = [norm(x) for x in h2[4:7]]
                for line in values[2:]:
                    if (
                        not all(line)
                        or norm(line[0]) != row.serial
                        or norm(line[1]) != row.name
                    ):
                        continue
                    content = {
                        "pages": [row.page, row.page],
                        "rows": [first, second, [" ".join(v.split()) for v in line]],
                        "depth": 2,
                        "caption": f"表1（续） 序号{row.serial}",
                        "note": "从本机原件表格网格提取的单行，表注和适用条件须另核。",
                    }
                    identifier = str(
                        uuid5(NAMESPACE_URL, f"{MAIN}/{row.page}/{row.serial}")
                    )
                    parent = parent_for(identifier, content, 0)
                    if checked_cells(key, parent["text"]):
                        candidates.append((identifier, content))
            if len(candidates) == 1:
                yield candidates[0]


def attach(root, entries, managed):
    """Append missing parents only on importer-owned copies. Leave user edits in place."""
    config = get_settings()
    by_file = defaultdict(list)
    for tid, entry, signature in bindings(entries):
        key = entry["key"]
        if key in entries and entries[key]["checksum"] == signature:
            by_file[key[:64]].append((tid, entries[key]["data"]))
    # PDF-native rows outside the correction registry are tracked separately.
    # Never count them as any of the 124 reviewed records.
    from occupational_health.services.reporting.verified import MAIN

    native = set()
    if MAIN in managed and MAIN in by_file:
        path = root / "objects" / MAIN[:2] / (MAIN + ".pdf")
        if path.is_file():
            for ident, content in verified_missing_rows(
                path, [entry[1] for entry in by_file[MAIN]]
            ):
                native.add(ident)
                by_file[MAIN].append((ident, content))
    if not by_file:
        return
    with SessionLocal.begin() as db:
        pending = []
        for doc, version, file, _ in sources(db):
            h = file.sha256
            if h not in by_file or managed.get(h) != str(doc.id):
                continue
            parents = current_parents(db, doc)
            linked = set(
                db.scalars(
                    select(Chunk.parent_chunk_id).where(
                        Chunk.version_id == version.id,
                        Chunk.pipeline_revision == doc.active_pipeline_revision,
                        Chunk.parent_chunk_id.in_([str(c.id) for c in parents]),
                        Chunk.index_visible.is_(True),
                        Chunk.chunk_role == "child",
                    )
                )
            )
            present = {
                c.table_id
                for c in parents
                if (c.chunk_role != "parent" or str(c.id) in linked)
                and bound(c, h, entries, root)
            }
            where = (
                Chunk.version_id == version.id,
                Chunk.pipeline_revision == doc.active_pipeline_revision,
            )
            if native and h == MAIN:
                present.update(
                    db.scalars(
                        select(Chunk.table_id).where(*where, Chunk.table_id.in_(native))
                    )
                )
            if db.scalar(
                select(Chunk.id).where(*where, Chunk.is_edited.is_(True)).limit(1)
            ):
                continue
            start = (db.scalar(select(func.max(Chunk.ordinal)).where(*where)) or 0) + 1
            parents = []
            for tid, value in by_file[h]:
                if tid in present:
                    continue
                if value["pages"][1] > file.page_count:
                    raise ValueError("校订页码超出原件")
                parents.append(parent_for(tid, value, start + len(parents)))
            if not parents:
                continue
            children = build_children_from_parents(
                parents,
                config.child_chunk_target_tokens,
                config.child_chunk_max_tokens,
                config.child_chunk_overlap_tokens,
                sentence_level=config.child_sentence_level,
            )
            kinds = dict(
                db.execute(
                    select(Page.page_number, Page.source_type).where(
                        Page.version_id == version.id,
                        Page.pipeline_revision == doc.active_pipeline_revision,
                    )
                ).all()
            )
            ids = {}
            tags = [
                str(tag)
                for tag in db.scalars(
                    select(DocumentTag.tag_id).where(DocumentTag.document_id == doc.id)
                )
            ]
            for part in [*parents, *children]:
                ordinal = part["ordinal"]
                cid = uuid5(doc.active_pipeline_revision, "review-v1:" + str(ordinal))
                ids[ordinal] = cid
                masked = mask_text(part["text"])[0]
                is_parent = part["chunk_role"] == "parent"
                chunk = Chunk(
                    id=cid,
                    document_id=doc.id,
                    version_id=version.id,
                    pipeline_revision=doc.active_pipeline_revision,
                    chunker_version="review-v1",
                    ordinal=ordinal,
                    page_start=part["page_start"],
                    page_end=part["page_end"],
                    raw_text=part["text"],
                    masked_text=masked,
                    source_types=sorted(
                        {
                            kinds[p].value
                            for p in range(part["page_start"], part["page_end"] + 1)
                            if p in kinds
                        }
                    ),
                    block_type=part["block_type"],
                    table_id=part.get("table_id"),
                    source_table_id=part.get("table_id"),
                    section_title=part.get("section_title"),
                    table_html=part.get("table_html"),
                    chunk_role=part["chunk_role"],
                    parent_chunk_id=None
                    if is_parent
                    else str(ids[part["parent_ordinal"]]),
                    page_offsets=part.get("page_offsets") or {},
                    token_count=part["token_count"],
                    content_hash=part["content_hash"],
                    embedding_model=config.qwen_model_id,
                    embedding_revision=config.qwen_revision,
                    embedding_dimensions=1024,
                    index_visible=True,
                )
                db.add(chunk)
                if not is_parent:
                    pending.append((chunk, doc, tags))
        if not pending:
            return
        db.flush()
        client = qdrant()
        try:
            ready(client)
            indexer = QdrantIndexer(client)
            with EmbeddingClient(
                config.embedding_url, config.embedding_timeout_seconds
            ) as embed:
                embed.wait_until_ready(config.embedding_warmup_timeout_seconds)
                for i in range(0, len(pending), 16):
                    group = pending[i : i + 16]
                    vectors = embed.embed(
                        [
                            _embedding_text(c, config.table_embedding_max_tokens)
                            for c, _, _ in group
                        ]
                    )
                    points = []
                    for (c, d, t), vector in zip(group, vectors, strict=True):
                        payload = point_payload(c, d, t)
                        payload["index_visible"] = True
                        points.append(
                            dict(
                                id=str(c.id),
                                vector={"masked_dense": vector},
                                payload=payload,
                            )
                        )
                    indexer.upsert(points)
        finally:
            client.close()
