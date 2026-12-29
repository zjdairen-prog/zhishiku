"""Apply verified reviews and attach searchable rows on an isolated generation."""

import hashlib
import json
import re
from collections import defaultdict
from uuid import uuid5

from occupational_health.core.config import get_settings
from occupational_health.core.errors import ApiError
from occupational_health.db.models.content import Chunk, Page
from occupational_health.db.models.taxonomy import DocumentTag
from occupational_health.db.session import SessionLocal
from occupational_health.domain.enums import ChunkRole
from occupational_health.services.chunking.service import (
    _build_chunk,
    build_children_from_parents,
)
from occupational_health.services.embedding.client import EmbeddingClient
from occupational_health.services.extraction.pdf_reader import layout
from occupational_health.services.extraction.table_html import (
    canonical_rows,
    parse_html_table,
    rows_to_html,
    rows_to_text,
)
from occupational_health.services.indexing.qdrant import QdrantIndexer
from occupational_health.services.indexing.schema import COLLECTION
from occupational_health.services.masking.service import mask_text
from occupational_health.services.reporting.checked_limits import (
    AIR,
    FIRST,
    NOISE,
    NATIVE_VERSION,
    native_table_id,
    checked_cells,
)
from occupational_health.services.reporting.comparison import normalize
from occupational_health.services.reporting.verified import MAIN
from occupational_health.services.retrieval.local_reviews import (
    binding_for,
    bindings,
    generate,
    recover_noise,
    registry,
    scan_page,
)
from occupational_health.services.retrieval.table_corrections import _decode, correction
from occupational_health.services.retrieval.table_updates import (
    binding_digest,
    checked_record,
    expected,
    manifest,
    public_base,
)
from occupational_health.services.retrieval.table_upgrade import inspect, run
from occupational_health.workers.pipeline import _embedding_text, point_payload
import native_grid
import grading_grid
from ops import qdrant, ready
from release_library import sha
from seed import sources
from sqlalchemy import func, select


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
    item = {
        "file_sha256": h,
        "table_id": c.table_id,
        "page_start": c.page_start,
        "page_end": c.page_end,
        "table_html": c.table_html,
    }
    result, error = correction(item, root=root)
    return result is not None and not error


def active_reviews(root, *, spans=None):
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
                    if spans is not None:
                        spans[h].append((c.page_start, c.page_end))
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


def _targets(digest):
    """Only locators are used for extraction. Never source cell contents here."""
    if digest == NOISE:
        return {native_table_id(digest, 8, "表9"): ("noise_limit", 8)}
    if digest not in (MAIN, FIRST):
        return {}
    return {
        native_table_id(digest, row.page, row.serial): (key, row.page)
        for key, row in AIR.items()
        if (key == "benzene_limit") == (digest == FIRST)
    }


def _air_row(page, key):
    """Locate a unique, complete PDF grid row and its own two-tier header."""
    target = AIR[key]
    grids = [t for t in page.find_tables() if len(t.columns) == 9 and len(t.rows) >= 3]
    if len(grids) != 1:
        return
    table = grids[0]
    x0, top, x1, _ = page.bbox
    above = normalize(page.crop((x0, top, x1, table.bbox[1])).extract_text())
    # An amendment can include several unrelated tables on a single page.
    if key == "benzene_limit":
        marker = re.search(r"第1号修改单.*第4\.1条(表1序号(\d+))的内容修改为:$", above)
        if not marker or marker[2] != target.serial:
            return
        title = marker[1]
    else:
        marker = re.search(r"表1\(续\)$", above)
        if not marker:
            return
        title = marker[0]
    h1, h2, *body = table.extract()
    if (
        h1[5:7] != [None, None]
        or h2[:4] + h2[7:] != [None] * 6
        or not all(h1[:5] + h1[7:] + h2[4:7])
        or normalize(h1[7]) != "临界不良健康效应"
    ):
        return
    matches = [
        (i, line)
        for i, line in enumerate(body, 2)
        if normalize(line[0] or "") == target.serial
        or normalize(line[1] or "") == target.name
    ]
    if len(matches) != 1:
        return
    i, line = matches[0]
    if not all(line) or any(len(v.split()) != 1 for v in line[4:7]):
        return
    # Confirm column assignments by rereading the individual cell rectangles.
    # A border cutting through a glyph can disagree with the grid extractor.
    for index, cells in ((0, h1), (1, h2), (i, line)):
        for box, text in zip(table.rows[index].cells, cells, strict=True):
            if box and normalize(page.crop(box).extract_text()) != normalize(text):
                return
    # Rejoin a wrapped CAS identifier and break only at printed separators.
    # This preserves the source list and its shared single set of values.
    row = [" ".join(v.split()) for v in line]
    row[3] = re.sub(r"(?<=[;；])", "\n", "".join(line[3].split()))
    first = (
        [[normalize(v), 2, 1] for v in h1[:4]]
        + [[normalize(h1[4]), 1, 3]]
        + [[normalize(v), 2, 1] for v in h1[7:]]
    )
    second = [normalize(x) for x in h2[4:7]]
    return {
        "pages": [page.page_number] * 2,
        "rows": [first, second, row],
        "depth": 2,
        "caption": title if key == "benzene_limit" else f"{title} 序号{row[0]}",
        "note": "原件网格与单元格边界交叉核验。表注和适用条件须另核。",
    }


def _noise_table(text, page):
    """Reconcile independent clause and table OCR, preserving the source caption."""
    clean = normalize(text)
    section = clean.partition("11.2.1")[2].partition("11.2.2")[0]
    titles = list(re.finditer(r"(表9)[·.]*(工作场所噪声职业接触限值)", section))
    if len(titles) != 1 or section.count("见表9") != 1:
        return
    title = titles[0]
    data = recover_noise(
        {
            "caption": " ".join(title.groups()),
            "pages": [page] * 2,
            "depth": 1,
            "note": "原件第11.2.1条正文与表9逐档交叉核验。脉冲噪声另核。",
        },
        text,
    )
    # The scan may clip the unit or the daily schedule. Allow a clipped
    # fragment only if its legible part agrees with the independent clause.
    header, marker, body = section[title.end() :].partition("备注")
    if not marker or not header.startswith("接触时间接触限值"):
        return
    unit = header.removeprefix("接触时间接触限值").strip("[]")
    if not unit.startswith("dB") or not "dB(A)".startswith(unit):
        return
    for schedule, value, note in data["rows"][1:]:
        fragment, marker, body = body.partition(value + note)
        expected = normalize(schedule)
        allowed = {expected}
        if "," in expected:
            weekly, daily = expected.split(",")
            # A right-hand cell border can cut off the daily duration. Retain
            # the visible operator and require the independent clause above.
            if daily.startswith("="):
                allowed.add(weekly + ",")
            allowed.add(weekly + "," + daily[0])
            allowed.add(weekly + "," + daily[0] + "d")
        if not marker or fragment not in allowed:
            return
    return data


def _verified_grid(key, caption, html, text):
    # Re-run the same HTML round trip as retrieval. In particular, ambiguous
    # merged CAS/number cells can acquire a caution during canonicalization.
    hit = checked_cells(key, text)
    if not hit:
        return False
    rendered = rows_to_text(caption, canonical_rows(parse_html_table(html)))
    return checked_cells(key, rendered) == hit


def verified_missing_rows(pdf_path, recorded, *, digest=None, ocr=None):
    """Recover only exact, independently verifiable rows on unreviewed pages."""
    actual = sha(pdf_path)
    targets = _targets(actual)
    if not targets or (digest is not None and digest != actual):
        raise ValueError("限值表原件发生变化")
    missing = {
        page: (tid, key)
        for tid, (key, page) in targets.items()
        if not any(row["pages"][0] <= page <= row["pages"][1] for row in recorded)
    }
    if not missing:
        return
    with layout(pdf_path, pages=sorted(missing)) as pdf:
        for page in pdf.pages:
            tid, key = missing[page.page_number]
            try:
                if actual == NOISE:
                    text = (ocr or scan_page)(pdf_path, page.page_number)
                    data = _noise_table(text, page.page_number)
                else:
                    data = _air_row(page, key)
                if not data:
                    continue
                part = parent_for(tid, data, 0)
                if _verified_grid(
                    key, data["caption"], part["table_html"], part["text"]
                ):
                    yield tid, data
            except (ValueError, IndexError, KeyError, TypeError, ApiError):
                # Failed OCR or structural disagreement leaves the page pending.
                continue


def _native_chunks(db, doc, targets):
    """Select only importer-created, active chunks for these deterministic ids."""
    grouped = defaultdict(list)
    for chunk in db.scalars(
        select(Chunk).where(
            Chunk.document_id == doc.id,
            Chunk.version_id == doc.current_version_id,
            Chunk.pipeline_revision == doc.active_pipeline_revision,
            Chunk.table_id.in_(list(targets)),
            Chunk.block_type == "table",
            Chunk.index_visible.is_(True),
            # Earlier releases used review-v1 for PDF-native rows as well.
            Chunk.chunker_version.in_([NATIVE_VERSION, "review-v1"]),
        )
    ):
        grouped[chunk.table_id].append(chunk)
    return grouped


def _active_native(chunks, key, page):
    parents = [c for c in chunks if c.chunk_role == "parent"]
    if len(parents) != 1 or any(
        c.is_edited
        or c.chunker_version != NATIVE_VERSION
        or c.masking_revision
        or c.page_start != page
        or c.page_end != page
        or hashlib.sha256(c.raw_text.encode()).hexdigest() != c.content_hash
        for c in chunks
    ):
        return False
    parent = parents[0]
    return (
        len(chunks) > 1
        and all(
            c.chunk_role == "child" and c.parent_chunk_id == str(parent.id)
            for c in chunks
            if c is not parent
        )
        and bool(parent.table_html)
        and _verified_grid(
            key, parent.section_title, parent.table_html, parent.masked_text
        )
    )


def _original(root, digest):
    path = (root / "objects" / digest[:2] / (digest + ".pdf")).resolve()
    return path if root.resolve() in path.parents and path.is_file() else None


def active_native(root):
    """Count searchable PDF-derived evidence separately from registered reviews."""
    registry_path = root / "installed_catalog.json"
    if not registry_path.is_file():
        return 0
    managed = json.loads(registry_path.read_bytes())
    passed = set()
    with SessionLocal() as db:
        for doc, _, file, _ in sources(db):
            h = file.sha256
            targets = _targets(h)
            if not targets or managed.get(h) != str(doc.id) or doc.masking_revision:
                continue
            path = _original(root, h)
            if path is None or sha(path) != h:
                continue
            for tid, chunks in _native_chunks(db, doc, targets).items():
                if _active_native(chunks, *targets[tid]):
                    passed.add(tid)
    return len(passed)


_GRID_MODULES = (native_grid, grading_grid)
_GRID_SUPPORT = {h: m for m in _GRID_MODULES for h in m.DIGESTS}


def _grid_rows(path, h):
    """Re-read the pinned original. Never carry a cell over from a review."""
    module = _GRID_SUPPORT[h]
    candidates = module.targets(h)
    identities = {k: native_table_id(h, p, k) for k, p in candidates.items()}
    report = module.evidence(path, h)
    fresh = {}
    for item in report["items"]:
        key = item["key"]
        tid = identities[key]
        if tid in fresh or item["pages"][0] != candidates[key]:
            raise ValueError("自动核表序号或页码冲突")
        fresh[tid] = item
    return set(identities.values()), fresh, report["rejected"]


def _all_children(expected, chunks):
    config = get_settings()
    children = build_children_from_parents(
        [expected],
        config.child_chunk_target_tokens,
        config.child_chunk_max_tokens,
        config.child_chunk_overlap_tokens,
        sentence_level=config.child_sentence_level,
    )
    linked = sorted(
        (c for c in chunks if c.chunk_role == "child"), key=lambda c: c.ordinal
    )
    return len(linked) == len(children) and all(
        c.raw_text == ref["text"] and c.page_offsets == ref["page_offsets"]
        for c, ref in zip(linked, children, strict=True)
    )


def _intact_grid(chunks, tid, item):
    parents = [c for c in chunks if c.chunk_role == "parent"]
    if len(parents) != 1 or len(chunks) < 2:
        return False
    parent = parents[0]
    expected = parent_for(tid, item, 0)
    if (
        parent.raw_text != expected["text"]
        or parent.table_html != expected["table_html"]
        or parent.section_title != item["caption"]
        or (parent.page_offsets or {}).get("header_rows") != item["depth"]
        or not _all_children(expected, chunks)
    ):
        return False
    return all(
        c.table_id == tid
        and c.chunker_version == NATIVE_VERSION
        and not c.is_edited
        and not c.masking_revision
        and [c.page_start, c.page_end] == item["pages"]
        and c.masked_text == mask_text(c.raw_text)[0]
        and hashlib.sha256(c.raw_text.encode()).hexdigest() == c.content_hash
        and (
            c is parent
            or c.chunk_role == "child"
            and c.parent_chunk_id == str(parent.id)
        )
        for c in chunks
    )


def active_grids(root, *, reviewed_spans=None):
    """Count only searchable, internally linked evidence whose parent matches the PDF."""
    result = {
        "serials": 0,
        "grading": 0,
        "rejected": [],
        "unlinked": 0,
        "superseded": 0,
    }
    registry_path = root / "installed_catalog.json"
    if not registry_path.is_file():
        return result
    managed = json.loads(registry_path.read_bytes())
    with SessionLocal() as db:
        for doc, _, file, _ in sources(db):
            h = file.sha256
            module = _GRID_SUPPORT.get(h)
            if not module or managed.get(h) != str(doc.id) or doc.masking_revision:
                continue
            path = _original(root, h)
            if path is None or sha(path) != h:
                continue
            ids, fresh, rejected = _grid_rows(path, h)
            result["rejected"].extend(dict(x, digest=h) for x in rejected)
            visible = _native_chunks(db, doc, ids)
            for tid, item in fresh.items():
                start, end = item["pages"]
                if any(
                    a <= end and start <= b
                    for a, b in (reviewed_spans or {}).get(h, ())
                ):
                    result["superseded"] += 1
                elif _intact_grid(visible.get(tid, []), tid, item):
                    result["serials" if module is native_grid else "grading"] += 1
                else:
                    result["unlinked"] += 1
    return result


def _grid_changes(db, root, doc, h, reviews, retired):
    if h not in _GRID_SUPPORT or (path := _original(root, h)) is None:
        return {}
    ids, fresh, _ = _grid_rows(path, h)
    # A verified human review has priority on any overlapping page, including
    # continuation pages. A known target that now fails verification is retired.
    for tid, item in list(fresh.items()):
        a, b = item["pages"]
        if any(x["pages"][0] <= b and a <= x["pages"][1] for _, x in reviews):
            fresh.pop(tid)
    for tid, chunks in _native_chunks(db, doc, ids).items():
        if tid in fresh and _intact_grid(chunks, tid, fresh[tid]):
            fresh.pop(tid)
            continue
        for chunk in chunks:
            chunk.index_visible = False
            if chunk.chunk_role == "child":
                retired.add(str(chunk.id))
    return fresh


def _native_changes(db, root, doc, h, reviews, retired):
    """Skip complete evidence on replay. A later signed review takes precedence."""
    targets = _targets(h)
    if not targets or (path := _original(root, h)) is None:
        return {}
    existing = _native_chunks(db, doc, targets)
    records = [value for _, value in reviews]
    valid = set()
    for tid, chunks in existing.items():
        key, page = targets[tid]
        if _active_native(chunks, key, page):
            valid.add(tid)
            records.append({"pages": [page, page]})
    fresh = dict(verified_missing_rows(path, records, digest=h))
    for tid, chunks in existing.items():
        _, page = targets[tid]
        if tid not in valid or any(
            r["pages"][0] <= page <= r["pages"][1] for _, r in reviews
        ):
            # Preserve historical rows. The caller is operating on the isolated
            # generation, and applies the same visibility changes to Qdrant.
            for chunk in chunks:
                chunk.index_visible = False
                if chunk.chunk_role == "child":
                    retired.add(str(chunk.id))
    return fresh


def attach(root, entries, managed):
    """Append missing parents only on importer-owned copies. Leave user edits in place."""
    config = get_settings()
    by_file = defaultdict(list)
    for tid, entry, signature in bindings(entries) if entries else ():
        key = entry["key"]
        if key in entries and entries[key]["checksum"] == signature:
            by_file[key[:64]].append((tid, entries[key]["data"]))
    retired = set()
    with SessionLocal.begin() as db:
        pending = []
        for doc, version, file, _ in sources(db):
            h = file.sha256
            if managed.get(h) != str(doc.id) or (
                h not in by_file and not _targets(h) and h not in _GRID_SUPPORT
            ):
                continue
            where = (
                Chunk.version_id == version.id,
                Chunk.pipeline_revision == doc.active_pipeline_revision,
            )
            if doc.masking_revision or db.scalar(
                select(Chunk.id)
                .where(
                    *where, Chunk.is_edited.is_(True) | (Chunk.masking_revision != 0)
                )
                .limit(1)
            ):
                continue
            native = _native_changes(db, root, doc, h, by_file[h], retired)
            native.update(_grid_changes(db, root, doc, h, by_file[h], retired))
            if not by_file[h] and not native:
                continue
            parents = current_parents(db, doc) if by_file[h] else []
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
            start = (db.scalar(select(func.max(Chunk.ordinal)).where(*where)) or 0) + 1
            parents = []
            for tid, value in [*by_file[h], *native.items()]:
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
                revision = (
                    NATIVE_VERSION if part.get("table_id") in native else "review-v1"
                )
                cid = uuid5(doc.active_pipeline_revision, f"{revision}:{ordinal}")
                ids[ordinal] = cid
                masked = mask_text(part["text"])[0]
                is_parent = part["chunk_role"] == "parent"
                chunk = Chunk(
                    id=cid,
                    document_id=doc.id,
                    version_id=version.id,
                    pipeline_revision=doc.active_pipeline_revision,
                    chunker_version=revision,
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
                    table_header=part.get("table_header"),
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
        if not pending and not retired:
            return 0
        db.flush()
        client = qdrant()
        try:
            ready(client)
            if retired:
                client.set_payload(
                    COLLECTION, {"index_visible": False}, sorted(retired), wait=True
                )
            if not pending:
                return len(retired)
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
                            {
                                "id": str(c.id),
                                "vector": {"masked_dense": vector},
                                "payload": payload,
                            }
                        )
                    indexer.upsert(points)
        finally:
            client.close()
    return len(retired)
