from __future__ import annotations

import re
import uuid

from qdrant_client import QdrantClient
from qdrant_client.http import models
from sqlalchemy import or_, select

from occupational_health.db.models.content import Chunk
from occupational_health.db.models.documents import Document
from occupational_health.db.models.taxonomy import DocumentTag
from occupational_health.db.session import SessionLocal
from occupational_health.domain.enums import DocumentStatus
from occupational_health.services.indexing.schema import COLLECTION
from occupational_health.services.retrieval.terms import CAS, cas_numbers, limit_subject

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
        for field in ("masked_text", *(["raw_text"] if include_raw else [])):
            for variant in space_variants(query):
                result = self.qdrant.query_points(
                    collection_name=COLLECTION,
                    query=models.TextQuery(text=variant),
                    using=field,
                    query_filter=filter,
                    limit=limit,
                    with_payload=False,
                )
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
                conditions.append(
                    (Chunk.block_type == "table") & column.icontains(subject, autoescape=True)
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
