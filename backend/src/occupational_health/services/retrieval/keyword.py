from __future__ import annotations

import re
import uuid

from qdrant_client import QdrantClient
from qdrant_client.http import models
from qdrant_client.http.exceptions import ApiException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased

from occupational_health.db.models.content import Chunk
from occupational_health.db.models.documents import Document
from occupational_health.db.models.taxonomy import DocumentTag, Tag
from occupational_health.db.session import SessionLocal
from occupational_health.domain.enums import DocumentStatus
from occupational_health.services.indexing.schema import COLLECTION
from occupational_health.services.retrieval.ranking import (
    catalog_identity,
    expand_synonyms,
    supplemental_query,
)
from occupational_health.services.retrieval.terms import (
    CAS,
    STANDARD,
    cas_numbers,
    clause_number,
    limit_subject,
    standard_matches,
    standard_number,
)

# MinerU 会在数字与单位间补空格（"5 ℃"/"98.8 kPa"），用户一般不敲；
# 全文索引按空格切词，两种写法互不命中，所以查询时两种形态都试一遍。
_SPACE_AFTER_DIGIT = re.compile(r"(?<=[0-9])\s+")
_SPACE_BEFORE_UNIT = re.compile(r"(?<=[0-9])(?=[A-Za-z℃°%‰µ])")
# Qdrant 的多语言分词器不索引纯数字词元（"98.8"/"2025" 查询都 0 命中），
# 含数字的查询用数据库正则兜底召回，带单位的数值（35℃/98.8kPa）优先整体匹配。
_NUMBER = re.compile(r"\d+(?:\.\d+)?[⁰¹²³⁴⁵⁶⁷⁸⁹]*")
_NUMBER_UNIT = re.compile(
    r"\d+(?:\.\d+)?[⁰¹²³⁴⁵⁶⁷⁸⁹]*"
    r"(?:℃|°C|%|‰|mg|kg|g|μg|ng|m³|m²|mm|cm|km|kPa|MPa|Pa|dB|kHz|Hz|mL|min|m|h|s|L)"
)
_CJK = re.compile(r"[\u4e00-\u9fff]")


def space_variants(text: str) -> list[str]:
    variants = [text]
    squeezed = _SPACE_AFTER_DIGIT.sub("", text)
    if squeezed not in variants:
        variants.append(squeezed)
    spaced = _SPACE_BEFORE_UNIT.sub(" ", text)
    if spaced not in variants:
        variants.append(spaced)
    return variants


def numeric_terms(query: str) -> list[str]:
    if numbers := cas_numbers(query or ""):
        return numbers[:5]
    compact = re.sub(r"\s+", "", query or "")
    terms = list(dict.fromkeys(match.group(0) for match in _NUMBER_UNIT.finditer(compact)))[:3]
    for match in _NUMBER.finditer(compact):
        token = match.group(0)
        if sum(char.isdigit() for char in token) < 2:
            continue
        if any(token in term for term in terms):
            continue
        terms.append(token)
    return list(dict.fromkeys(terms))[:5]


def numeric_unit_match(query: str, text: str) -> bool | None:
    """True/False only for stand-alone measurements. Exclude digit and unit prefixes."""
    compact = re.sub(r"\s+", "", query)
    if not _NUMBER_UNIT.fullmatch(compact):
        return None
    term = re.escape(compact.replace("°C", "℃"))
    body = re.sub(r"(?<=\d)\s+(?=[a-zA-Z℃°%])", "", text).replace("°C", "℃")
    return bool(re.search(r"(?<![\d.])" + term + r"(?![a-zA-Z0-9²³])", body))


def has_numeric_unit(query: str) -> bool:
    return bool(_NUMBER_UNIT.search(re.sub(r"\s+", "", query or "")))


class KeywordRetriever:
    def __init__(self, qdrant: QdrantClient) -> None:
        self.qdrant = qdrant

    def retrieve(
        self,
        query: str,
        limit: int,
        filter: models.Filter | None,
        include_raw: bool = False,
    ) -> list[tuple[str, float]]:
        combined: dict[str, float] = {}
        extra = supplemental_query(query)
        variants = dict.fromkeys([*space_variants(query), expand_synonyms(query)], limit)
        # Carry over field permissions and filters to the small secondary pool.
        if extra in variants:
            extra = ""
        if extra:
            variants[extra] = min(limit, 20)
        for field in ("masked_text", *(["raw_text"] if include_raw else [])):
            for variant, count in variants.items():
                try:
                    result = self.qdrant.query_points(
                        collection_name=COLLECTION,
                        query=models.TextQuery(text=variant),
                        using=field,
                        query_filter=filter,
                        limit=count,
                        with_payload=False,
                    )
                except (ApiException, TimeoutError):
                    if combined and variant == extra:
                        # A failed expansion must not wipe out the original hits.
                        continue
                    raise
                for point in result.points:
                    chunk_id = str(point.id)
                    combined[chunk_id] = max(combined.get(chunk_id, 0.0), float(point.score))
        # CAS 号必须整体召回。即便 Qdrant 有部分词元命中，精确结果仍需参与排序。
        if (
            not combined
            or CAS.search(query)
            or has_numeric_unit(query)
            or (numeric_terms(query) and len(_CJK.findall(query)) < 2)
            or limit_subject(query)
        ):
            for chunk_id, score in self._numeric_matches(query, limit, filter, include_raw):
                combined[chunk_id] = max(combined.get(chunk_id, 0.0), score)
        if STANDARD.search(query):
            # 部分标准仅索引现行章节，正文里不一定包含自身编号。
            for chunk_id in _standard_hits(query, filter, include_raw):
                combined[chunk_id] = max(combined.get(chunk_id, 0.0), 25.0)
        return sorted(combined.items(), key=lambda item: -item[1])

    @staticmethod
    def _numeric_matches(
        query: str, limit: int, scope: models.Filter | None = None, include_raw: bool = False
    ) -> list[tuple[str, float]]:
        terms = numeric_terms(query)
        subject = limit_subject(query)
        if not terms and not subject:
            return []
        column = Chunk.raw_text if include_raw else Chunk.masked_text
        conditions = []
        if CAS.search(query):
            for term in terms:
                expr = r"\s*[-‐‑‒–—−－]\s*".join(term.split("-"))
                conditions.append(column.regexp_match(r"(^|[^0-9-])" + expr + r"([^0-9-]|$)"))
        else:
            for term in terms:
                expr = re.sub(r"(?<=\d)(?=[a-zA-Z℃°%])", r"\\s*", re.escape(term))
                if expr.endswith("℃") or expr.endswith("°C"):
                    expr = re.sub("℃$|°C$", "(?:℃|°C)", expr)
                conditions.append(column.regexp_match(r"(^|[^0-9.])" + expr + r"(?![0-9])"))
            if subject:
                # A Han-only name has no case variants. Avoid lower() on each large
                # OCR table while retaining case-insensitive lookup for other names.
                contains = (
                    column.contains
                    if all(_CJK.fullmatch(c) for c in subject)
                    else column.icontains
                )
                conditions.append(
                    (Chunk.block_type == "table") & contains(subject, autoescape=True)
                )
        stmt = (
            select(Chunk.id, column)
            .join(Document, Document.id == Chunk.document_id)
            .where(
                Chunk.index_visible.is_(True),
                Chunk.chunk_role != "parent",
                Document.status == DocumentStatus.SEARCHABLE,
                Document.current_version_id == Chunk.version_id,
                or_(*conditions),
                *_scope_conditions(scope),
            )
            .order_by((Chunk.block_type == "table").desc(), Chunk.id)
            .limit(limit * 4)
        )
        with SessionLocal() as db:
            rows = db.execute(stmt).all()
        scored = []
        cas = bool(CAS.search(query))
        for chunk_id, text in rows:
            compact = re.sub(r"\s+", "", text or "")
            hits = sum(term in compact for term in terms)
            if cas:
                hits = len(set(terms).intersection(cas_numbers(text)))
                if not hits:
                    continue
            if subject:
                cells = [c.strip().casefold() for c in re.split(r"\||<br>|\n", text)]
                hits += 3 if subject in cells else 0
            scored.append((str(chunk_id), 20.0 + hits, len(text)))
        scored.sort(key=lambda item: (-item[1], item[2]))
        return [(chunk_id, score) for chunk_id, score, _ in scored[:limit]]


def document_covers(db, document_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Read only the current, visible, masked cover from each candidate."""
    if not document_ids:
        return {}
    return dict(
        db.execute(
            select(Chunk.document_id, func.left(Chunk.masked_text, 350))
            .join(Document, Chunk.document_id == Document.id)
            .where(
                Chunk.document_id.in_(document_ids),
                Chunk.version_id == Document.current_version_id,
                Chunk.pipeline_revision == Document.active_pipeline_revision,
                Chunk.index_visible.is_(True),
                Chunk.ordinal == 0,
                Chunk.page_start == 1,
            )
        ).all()
    )


def _standard_hits(query: str, scope: models.Filter | None, include_raw: bool) -> list[str]:
    """One visible clause or first passage per named standard, including registered old codes."""
    codes = list(dict.fromkeys(m[0] for m in STANDARD.finditer(query)))[:8]
    numbers = [re.search(r"\d+(?:\.\d+)?", code)[0] for code in codes]
    column = Chunk.raw_text if include_raw else Chunk.masked_text
    clause = clause_number(query)
    order = [Chunk.document_id]
    if clause:
        order.append(column.regexp_match(r"(^|\n)\s*" + re.escape(clause) + r"(\s|$)").desc())
    elif re.search("测定|测量|原理", query) and not re.search(
        "封面|前言|目录|起草|发布|代替|修订|适用范围", query
    ):
        # A cover repeats both the number and title. Also anchor method queries
        # in the first numbered principle of the explicitly requested edition.
        order.append(column.regexp_match(r"^\s*\d+(\.\d+)*\s*原理").desc())
    with SessionLocal() as db:
        aliases = {
            doc_id
            for doc_id, name in db.execute(
                select(DocumentTag.document_id, Tag.name)
                .join(Tag, Tag.id == DocumentTag.tag_id)
                .where(or_(*(Tag.name.contains(n) for n in numbers)))
            )
            if STANDARD.fullmatch(name) and standard_matches(query, name)
        }
        candidates = or_(
            Document.id.in_(aliases),
            *(Document.title.contains(n) for n in numbers),
            *(Document.standard_no.contains(n) for n in numbers),
        )
        rows = db.execute(
            select(Chunk.id, Document.id, Document.standard_no, Document.title)
            .join(Document, Chunk.document_id == Document.id)
            .where(
                candidates,
                Chunk.index_visible.is_(True),
                Chunk.chunk_role != "parent",
                Document.status == DocumentStatus.SEARCHABLE,
                Document.current_version_id == Chunk.version_id,
                Document.active_pipeline_revision == Chunk.pipeline_revision,
                *_scope_conditions(scope),
            )
            .distinct(Chunk.document_id)
            .order_by(*order, Chunk.ordinal)
        )
        hits = []
        unresolved = {}
        for chunk_id, doc_id, number, title in rows:
            identifier = number or standard_number(title)
            if doc_id in aliases or standard_matches(query, identifier):
                hits.append(str(chunk_id))
            elif not number and identifier:
                unresolved[doc_id] = (chunk_id, title)
        for doc_id, cover in document_covers(db, set(unresolved)).items():
            chunk_id, title = unresolved[doc_id]
            identifier, _ = catalog_identity(None, title, cover or "")
            if standard_matches(query, identifier):
                hits.append(str(chunk_id))
        return hits


def formula_leads(
    document_ids: set[uuid.UUID], scope: models.Filter | None, include_raw: bool
) -> dict[str, str]:
    """Pair standalone formulas with their lead-in, never across files or revisions."""
    # Keep the indexed primary key lookup separate from the string parent id.
    # A re-split child may use a different chunker version than its parent.
    children = (
        select(Chunk.id, Chunk.parent_chunk_id, Chunk.document_id, Chunk.pipeline_revision)
        .join(Document, Document.id == Chunk.document_id)
        .where(
            Chunk.document_id.in_(document_ids),
            Chunk.chunk_role == "child",
            Chunk.block_type == "formula",
            Chunk.index_visible.is_(True),
            Document.current_version_id == Chunk.version_id,
            Document.active_pipeline_revision == Chunk.pipeline_revision,
            Document.status == DocumentStatus.SEARCHABLE,
            *_scope_conditions(scope),
        )
        .order_by(Chunk.document_id, Chunk.ordinal)
    )
    previous = aliased(Chunk)
    column = previous.raw_text if include_raw else previous.masked_text
    lead = (
        select(func.right(column, 240))
        .where(
            previous.version_id == Chunk.version_id,
            previous.pipeline_revision == Chunk.pipeline_revision,
            previous.chunker_version == Chunk.chunker_version,
            previous.ordinal == Chunk.ordinal - 1,
            previous.document_id == Chunk.document_id,
            previous.chunk_role == "parent",
            previous.index_visible.is_(True),
            previous.page_end.between(Chunk.page_start - 1, Chunk.page_start),
        )
        .correlate(Chunk)
        .scalar_subquery()
    )
    with SessionLocal() as db:
        links = {
            (uuid.UUID(parent), doc, rev): str(key)
            for key, parent, doc, rev in db.execute(children)
            if parent
        }
        if not links:
            return {}
        rows = db.execute(
            select(Chunk.id, Chunk.document_id, Chunk.pipeline_revision, lead)
            .where(
                Chunk.id.in_([key[0] for key in links]),
                Chunk.chunk_role == "parent",
                Chunk.index_visible.is_(True),
            )
            .order_by(Chunk.document_id, Chunk.ordinal)
        )
        return {
            links[(key, doc, rev)]: re.split(r"\n\s*\n", text.strip())[-1]
            for key, doc, rev, text in rows
            if text and (key, doc, rev) in links
        }


def _scope_conditions(scope: models.Filter | None) -> list:
    """Mirror the search filter in PostgreSQL. Unknown conditions fail closed."""
    conditions = []
    if scope is None:
        return [Document.lifecycle_status.in_(["current", "pending"])]
    for field in scope.must or []:
        key = field.key
        if key == "index_visible":
            continue
        if key == "uploaded_at":
            if field.range.gte is not None:
                conditions.append(Document.created_at >= field.range.gte)
            if field.range.lte is not None:
                conditions.append(Document.created_at <= field.range.lte)
            continue
        values = field.match.any
        if key in ("tag_ids", "category_id", "document_id"):
            values = [uuid.UUID(str(v)) for v in values]
        if key == "tag_ids":
            docs = select(DocumentTag.document_id).where(DocumentTag.tag_id.in_(values))
            conditions.append(Chunk.document_id.in_(docs))
        else:
            column = {
                "document_id": Chunk.document_id,
                "lifecycle_status": Document.lifecycle_status,
                "category_id": Document.category_id,
                "block_type": Chunk.block_type,
            }[key]
            conditions.append(column.in_(values))
    return conditions
