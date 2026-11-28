from __future__ import annotations

import re

from qdrant_client import QdrantClient
from qdrant_client.http import models
from sqlalchemy import or_, select

from occupational_health.db.models.content import Chunk
from occupational_health.db.session import SessionLocal
from occupational_health.services.indexing.schema import COLLECTION

# MinerU 会在数字与单位间补空格（"5 ℃"/"98.8 kPa"），用户一般不敲；
# 全文索引按空格切词，两种写法互不命中，所以查询时两种形态都试一遍。
_SPACE_AFTER_DIGIT = re.compile(r"(?<=[0-9])\s+")
_SPACE_BEFORE_UNIT = re.compile(r"(?<=[0-9])(?=[A-Za-z℃°%‰µ])")
# Qdrant 的多语言分词器不索引纯数字词元（"98.8"/"2025" 查询都 0 命中），
# 含数字的查询用数据库 LIKE 兜底召回；带单位的数值（35℃/98.8kPa）优先整体匹配。
_NUMBER = re.compile(r"\d+(?:\.\d+)?[⁰¹²³⁴⁵⁶⁷⁸⁹]*")
_NUMBER_UNIT = re.compile(
    r"\d+(?:\.\d+)?[⁰¹²³⁴⁵⁶⁷⁸⁹]*"
    r"(?:℃|°C|%|‰|mg|kg|g|μg|ng|m³|m²|m|mm|cm|km|kPa|MPa|Pa|dB|kHz|Hz|mL|min|h|s|L)"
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
                    combined[chunk_id] = max(
                        combined.get(chunk_id, 0.0), float(point.score)
                    )
        # 纯数值/短单位查询走数据库兜底；带较多中文的整句交给 Qdrant，避免额外扫表。
        if not combined or (
            has_numeric_unit(query) and len(_CJK.findall(query)) < 2
        ):
            for chunk_id, score in self._numeric_matches(query, limit):
                combined[chunk_id] = max(combined.get(chunk_id, 0.0), score)
        return sorted(combined.items(), key=lambda item: -item[1])

    @staticmethod
    def _numeric_matches(query: str, limit: int) -> list[tuple[str, float]]:
        terms = numeric_terms(query)
        if not terms:
            return []
        patterns = [f"%{term}%" for term in terms]
        for term in terms:
            for variant in space_variants(term):
                pattern = f"%{variant}%"
                if pattern not in patterns:
                    patterns.append(pattern)
        conditions = [Chunk.raw_text.like(pattern) for pattern in patterns]
        with SessionLocal() as db:
            rows = db.execute(
                select(Chunk.id, Chunk.raw_text)
                .where(Chunk.index_visible.is_(True), or_(*conditions))
                .limit(limit * 4)
            ).all()
        scored = []
        for chunk_id, text in rows:
            matched = sum(1 for term in terms if term in (text or ""))
            # 数值/单位逐字命中比通用词更强，排到关键词列表前部。
            score = 20.0 * matched / max(len(terms), 1)
            scored.append((str(chunk_id), score, len(text or "")))
        scored.sort(key=lambda item: (-item[1], item[2]))
        return [(chunk_id, score) for chunk_id, score, _length in scored[:limit]]
