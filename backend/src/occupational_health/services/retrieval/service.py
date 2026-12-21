from __future__ import annotations

import re
import time
import uuid

from qdrant_client.http import models
from sqlalchemy import select

from occupational_health.core.logging import request_id_context
from occupational_health.db.models.documents import Document
from occupational_health.db.models.taxonomy import (
    Category,
    DocumentRelation,
    DocumentTag,
    Tag,
)
from occupational_health.db.session import SessionLocal
from occupational_health.domain.enums import DocumentRole, RetrievalMode
from occupational_health.services.extraction.cleaning import correct_ocr_text
from occupational_health.services.retrieval.aggregation import combine, distinct_passages
from occupational_health.services.retrieval.engineering import engineering_task
from occupational_health.services.retrieval.fusion import reciprocal_rank_fusion
from occupational_health.services.retrieval.highlights import find_highlights
from occupational_health.services.retrieval.keyword import (
    document_covers,
    formula_leads,
    numeric_unit_match,
)
from occupational_health.services.retrieval.planning import subqueries
from occupational_health.services.retrieval.ranking import (
    QueryProfile,
    catalog_identity,
    compact,
    diversify,
)
from occupational_health.services.retrieval.support import alternate
from occupational_health.services.retrieval.table_evidence import (
    amendment_rows,
    flag_unversioned_limits,
)
from occupational_health.services.retrieval.table_evidence import (
    table_payload as _table_payload,
)
from occupational_health.services.retrieval.terms import (
    CAS,
    STANDARD,
    cas_numbers,
    evidence_weight,
    extract_exact_terms,
    standard_number,
)
from occupational_health.services.retrieval.validation import validate_query
from occupational_health.services.retrieval.visibility import visible_chunks


class RetrievalService:
    def __init__(
        self, settings, semantic=None, keyword=None, document_service=None, audit=None
    ) -> None:
        self.settings = settings
        self.semantic = semantic
        self.keyword = keyword
        self.document_service = document_service
        self.audit = audit

    def search(
        self,
        principal,
        query: str,
        mode: str,
        top_k: int,
        filters: dict,
        include_raw: bool,
    ) -> dict:
        query, resolved_mode, top_k = validate_query(
            query,
            self.settings.max_query_characters,
            mode,
            top_k,
            self.settings.max_top_k,
        )
        # 旧措辞里的 OCR 误读（如"采样点漏度"）在查询侧按同一张校正表还原。
        query = correct_ocr_text(query) or query
        started = time.perf_counter()
        qdrant_filter = self._build_filter(filters)
        plan = [] if len(filters.get("document_ids") or []) == 1 else subqueries(query, top_k)
        original, degraded = self._search_one(
            query, resolved_mode, top_k, filters, include_raw, qdrant_filter
        )
        if {"semantic", "keyword"}.issubset(degraded):
            from occupational_health.core.errors import ApiError

            raise ApiError(503, "INDEX_UNAVAILABLE", "检索服务暂时不可用，请稍后重试")
        # Don't multiply retries for an unavailable index. Keep the same scope,
        # visibility checks and masking permissions for every surviving branch.
        branch_mode = resolved_mode
        if degraded:
            if resolved_mode != RetrievalMode.HYBRID:
                plan = []
            else:
                branch_mode = (
                    RetrievalMode.KEYWORD if "semantic" in degraded else RetrievalMode.SEMANTIC
                )
        branches = []
        for focus in plan:
            hits, failures = self._search_one(
                focus, branch_mode, top_k, filters, include_raw, qdrant_filter
            )
            degraded.extend(failures)
            branches.append((focus, hits))
        # Reuse the initial result for a single engineering question. Only a
        # missing passage should incur the cost of a second retrieval.
        if (
            not plan
            and not degraded
            and top_k >= 2
            and not filters.get("document_ids")
            and not STANDARD.search(query)
            and not CAS.search(query)
            and (task := engineering_task(query))
        ):
            plan = [task.focus]
            branches = [(task.focus, original)]
        attempts = []
        searched = {query, *plan}

        def recover(focus: str) -> list[dict]:
            # An outage is not evidence of missing content. Avoid retry storms.
            if degraded or len(attempts) >= 2:
                return []
            rewrite = alternate(focus)
            if rewrite in searched or len(rewrite) > self.settings.max_query_characters:
                return []
            searched.add(rewrite)
            attempts.append({"focus": focus, "query": rewrite})
            hits, failures = self._search_one(
                rewrite, branch_mode, top_k, filters, include_raw, qdrant_filter
            )
            degraded.extend(failures)
            return hits

        items = combine(original, branches, top_k, recover) if branches else original
        covered = {q for item in items for q in item.get("evidence_queries", [])}
        degraded = list(dict.fromkeys(degraded))
        flag_unversioned_limits(items)
        for item in items:
            terms = []
            for phrase in item.get("evidence_queries") or [query]:
                terms.extend(
                    extract_exact_terms(phrase) or [t for t in phrase.split() if len(t) >= 2][:8]
                )
            item["highlights"] = find_highlights(item["text"], terms)
        took_ms = round((time.perf_counter() - started) * 1000)
        self._audit(
            principal,
            query,
            resolved_mode,
            filters,
            top_k,
            len(items),
            took_ms,
            degraded,
        )
        suggestions = []
        if not items:
            suggestions = ["change_keywords", "relax_filters", "switch_mode"]
        ranking = f"RRF(k={self.settings.rrf_k}), standard and passage reranking"
        if len(plan) == 1:
            ranking += ", engineering clause verification"
        elif plan:
            ranking += ", interleaved subqueries"
        return {
            "items": items,
            "subqueries": plan,
            "supplemental_queries": [dict(a, matched=a["focus"] in covered) for a in attempts],
            "unmatched_queries": [focus for focus in plan if focus not in covered],
            "total": len(items),
            "took_ms": took_ms,
            "mode": resolved_mode.value,
            "ranking": ranking,
            "degraded": bool(degraded),
            "degraded_sources": degraded,
            "suggestions": suggestions,
        }

    def _search_one(
        self,
        query: str,
        resolved_mode: RetrievalMode,
        top_k: int,
        filters: dict,
        include_raw: bool,
        qdrant_filter: models.Filter | None,
    ) -> tuple[list[dict], list[str]]:
        profile = QueryProfile(query)
        # 显式过滤后候选池可以减半；自动场景只加权，不缩小范围。
        has_scope = bool(filters.get("category_ids") or filters.get("tag_ids"))
        recall_multiplier = 10 if has_scope else 20
        recall_limit = max(self.settings.recall_candidates, top_k * recall_multiplier)
        degraded: list[str] = []

        def retrieve_with(qfilter):
            semantic_ranked: list[str] = []
            keyword_ranked: list[str] = []
            local_degraded: list[str] = []
            if resolved_mode in (RetrievalMode.SEMANTIC, RetrievalMode.HYBRID):
                try:
                    semantic_ranked = [
                        chunk_id
                        for chunk_id, _ in self.semantic.retrieve(query, recall_limit, qfilter)
                    ]
                except Exception:
                    local_degraded.append("semantic")
            if resolved_mode in (RetrievalMode.KEYWORD, RetrievalMode.HYBRID):
                try:
                    keyword_ranked = [
                        chunk_id
                        for chunk_id, _ in self.keyword.retrieve(
                            query,
                            recall_limit,
                            qfilter,
                            include_raw=include_raw,
                        )
                    ]
                except Exception:
                    local_degraded.append("keyword")
            ranked_lists = (
                [semantic_ranked, keyword_ranked]
                if resolved_mode == RetrievalMode.HYBRID
                else (
                    [semantic_ranked]
                    if resolved_mode == RetrievalMode.SEMANTIC
                    else [keyword_ranked]
                )
            )
            return (
                reciprocal_rank_fusion(ranked_lists, self.settings.rrf_k),
                semantic_ranked,
                keyword_ranked,
                local_degraded,
            )

        fused, semantic_ranked, keyword_ranked, degraded = retrieve_with(qdrant_filter)
        chunk_ids = [uuid.UUID(chunk_id) for chunk_id, _ in fused]
        visible = visible_chunks(chunk_ids)
        leads = {}
        if profile.formula and visible and keyword_ranked:
            # The equation itself may contain no words. Look at the sentence directly
            # before each formula in the already recalled, in-scope documents.
            leads = formula_leads(
                {item["document_id"] for item in visible.values()}, qdrant_filter, include_raw
            )
            extra = [
                key
                for key, lead in leads.items()
                if uuid.UUID(key) not in visible and profile.relevant_lead(lead)
            ][:recall_limit]
            if extra:
                visible.update(visible_chunks([uuid.UUID(key) for key in extra]))
                keyword_ranked.extend(extra)
                fused = reciprocal_rank_fusion(
                    [semantic_ranked, keyword_ranked], self.settings.rrf_k
                )
        parent_ids = [
            uuid.UUID(record["parent_chunk_id"])
            for record in visible.values()
            if record.get("parent_chunk_id")
        ]
        parents = visible_chunks(parent_ids) if parent_ids else {}
        contexts = self._contexts(
            {item["document_id"] for item in [*visible.values(), *parents.values()]}
        )
        document_weights = {key: profile.document_weight(ctx) for key, ctx in contexts.items()}
        best: dict[uuid.UUID, tuple[float, dict, dict, dict]] = {}
        scenario_ids = {str(value) for value in filters.get("scenario_ids") or []}
        required_cas = set(cas_numbers(query)) if CAS.fullmatch(query) else set()
        for chunk_id, _score in fused:
            child_id = uuid.UUID(chunk_id)
            child = visible.get(child_id)
            if not child or not child.get("parent_chunk_id"):
                record = child
                target_id = child_id
                display = child
            else:
                target_id = uuid.UUID(child["parent_chunk_id"])
                record = parents.get(target_id)
                display = child
                if not record:
                    record = child
                    target_id = child_id
            if not record:
                continue
            context_text = record["raw_text"] if include_raw else record["text"]
            # 正文块展示命中的句子子块；整段父块放在 parent_text 里供「上下文」查看。
            if record["block_type"] == "table":
                text = context_text
                parent_text = None
            else:
                text = display["raw_text"] if include_raw else display["text"]
                parent_text = context_text if display is not record else None
            context = contexts.get(record["document_id"], {})
            if not filters.get("include_replaced") and context.get(
                "lifecycle_status", "current"
            ) not in {"current", "pending"}:
                continue
            common = {
                # chunk_id 指向命中的句子块，前端据此在原文里高亮这一句。
                "chunk_id": str(child_id) if display is not record else str(target_id),
                "parent_chunk_id": str(target_id) if display is not record else None,
                "matched_chunk_id": str(child_id),
                "text": text,
                "parent_text": parent_text,
                "clause_context": clause_context(text, parent_text),
                "document_id": str(record["document_id"]),
                "document_name": context.get("name", ""),
                "version_number": record["version_number"],
                "page_start": record["page_start"],
                "page_end": record["page_end"],
                "category": context.get("category"),
                "tags": context.get("tags", []),
                "lifecycle_status": context.get("lifecycle_status", "current"),
                "document_role": context.get("document_role", "main"),
                "standard_no": context.get("standard_no")
                or standard_number(context.get("name", "")),
                "related_documents": context.get("related_documents", []),
                "amendment_notice": context.get("amendment_notice"),
                "scores": {"rrf": round(_score, 4)},
                "recall_sources": [
                    name
                    for name, ids in (("semantic", semantic_ranked), ("keyword", keyword_ranked))
                    if chunk_id in ids
                ],
            }
            category = common.get("category") or {}
            boost = 1.1 if scenario_ids and str(category.get("id")) in scenario_ids else 1.0
            boost *= document_weights.get(record["document_id"], 1.0)
            if common.get("document_role") in {"amendment", "corrigendum", "supplement"}:
                boost *= 1.8 if record["block_type"] == "table" else 1.05
            if ("修改单" in query and common["document_role"] == "amendment") or (
                "勘误" in query and common["document_role"] == "corrigendum"
            ):
                boost *= 2
            if common.get("lifecycle_status") in {"replaced", "abolished", "superseded"}:
                boost *= 0.8
            # 对命中的子块评分后再按父块去重，保留真正命中的行区间。
            is_table = record["block_type"] == "table"
            evidence = display["raw_text" if include_raw else "text"]
            if numeric_unit_match(query, evidence) is False:
                continue
            if required_cas and not required_cas.intersection(cas_numbers(evidence)):
                continue
            lead = leads.get(chunk_id, "")
            if lead and record["block_type"] == "formula" and lead not in context_text:
                # Keep the original equation in text, and make its label available to readers.
                common["clause_context"] = f"{lead}\n\n{common['clause_context'] or text}"[:1200]
            boost *= profile.passage_weight(
                evidence,
                record["block_type"],
                lead,
                correction=common["document_role"] in {"amendment", "corrigendum"}
                and common["lifecycle_status"] == "current",
            )
            # Compare the formula caption, whether attached to the equation or
            # stored separately. Explanatory definitions need not be present.
            score_text = evidence
            if lead and profile.formula and record["block_type"] == "formula":
                score_text = compact(lead) + "\n" + evidence
            rank_score = (
                _score * boost * evidence_weight(profile.body, score_text, is_table, self.settings)
            )
            if target_id not in best or rank_score > best[target_id][0]:
                best[target_id] = (rank_score, common, record, display)

        items = []
        ranked = sorted(best.values(), key=lambda entry: -entry[0])
        if top_k > 2 and not profile.identified and not filters.get("document_ids"):
            ranked = diversify(ranked)
        for _, item, record, display in distinct_passages(ranked)[:top_k]:
            item["kind"] = "chunk"
            if record["block_type"] == "table":
                table = _table_payload(
                    record,
                    display.get("page_offsets"),
                    include_raw,
                    contexts.get(record["document_id"], {}).get("amended_rows"),
                    query=query,
                )
                if table["rows"]:
                    item["kind"] = "table"
                    item["text"] = table.pop("markdown")
                    item["table"] = table
                    if table.get("row_amendments"):
                        item["amendment_notice"] = "表内有修改单或勘误涉及的条目，请核对标注行。"
            items.append(item)
        return items, degraded

    def _build_filter(self, filters: dict) -> models.Filter | None:
        must: list[models.Condition] = [
            models.FieldCondition(key="index_visible", match=models.MatchValue(value=True))
        ]
        if not filters.get("include_replaced"):
            must.append(
                models.FieldCondition(
                    key="lifecycle_status",
                    match=models.MatchAny(any=["current", "pending"]),
                )
            )
        # scenario_ids 只用于排序加权，不能写入 Qdrant filter。
        if filters.get("document_ids"):
            must.append(
                models.FieldCondition(
                    key="document_id",
                    match=models.MatchAny(any=[str(value) for value in filters["document_ids"]]),
                )
            )
        if filters.get("category_ids"):
            category_ids = [str(value) for value in filters["category_ids"]]
            # 场景过滤默认包含通用场景，避免漏掉普适标准。
            with SessionLocal() as db:
                general = db.scalar(
                    select(Category).where(Category.code == "general", Category.active.is_(True))
                )
            if general and str(general.id) not in category_ids:
                category_ids.append(str(general.id))
            must.append(
                models.FieldCondition(
                    key="category_id",
                    match=models.MatchAny(any=category_ids),
                )
            )
        if filters.get("tag_ids"):
            must.append(
                models.FieldCondition(
                    key="tag_ids",
                    match=models.MatchAny(any=[str(value) for value in filters["tag_ids"]]),
                )
            )
        block_types = filters.get("block_types") or []
        if block_types:
            expanded: set[str] = set()
            for item in block_types:
                if item == "table":
                    # 兼容改造前的行级与父块数据。
                    expanded.update({"table", "table_row", "table_summary"})
                elif item == "text":
                    # 公式块属于正文，不应被“只要正文”的过滤条件排除。
                    expanded.update({"text", "formula"})
                else:
                    expanded.add(item)
            must.append(
                models.FieldCondition(key="block_type", match=models.MatchAny(any=sorted(expanded)))
            )
        if filters.get("uploaded_from") or filters.get("uploaded_to"):
            range_filter: dict = {}
            if filters.get("uploaded_from"):
                range_filter["gte"] = filters["uploaded_from"]
            if filters.get("uploaded_to"):
                range_filter["lte"] = filters["uploaded_to"]
            must.append(
                models.FieldCondition(key="uploaded_at", range=models.DatetimeRange(**range_filter))
            )
        return models.Filter(must=must)

    def _contexts(self, document_ids: set[uuid.UUID]) -> dict:
        if not document_ids:
            return {}
        with SessionLocal() as db:
            documents = {
                document.id: document
                for document in db.scalars(select(Document).where(Document.id.in_(document_ids)))
            }
            category_ids = {document.category_id for document in documents.values()}
            categories = {
                category.id: category
                for category in db.scalars(select(Category).where(Category.id.in_(category_ids)))
            }
            relations = list(
                db.scalars(
                    select(DocumentRelation).where(
                        (DocumentRelation.source_document_id.in_(document_ids))
                        | (DocumentRelation.target_document_id.in_(document_ids))
                    )
                )
            )
            related_ids = {
                other
                for relation in relations
                for other in (relation.source_document_id, relation.target_document_id)
            }
            related_documents = (
                {
                    document.id: document
                    for document in db.scalars(select(Document).where(Document.id.in_(related_ids)))
                }
                if related_ids
                else {}
            )
            amendments = amendment_rows(db, documents.values())
            covers = document_covers(db, document_ids)
            contexts = {}
            tags_by_doc: dict[uuid.UUID, list] = {}
            for doc_id, tag in db.execute(
                select(DocumentTag.document_id, Tag)
                .join(Tag, DocumentTag.tag_id == Tag.id)
                .where(DocumentTag.document_id.in_(document_ids))
            ):
                tags_by_doc.setdefault(doc_id, []).append(tag)
            for document in documents.values():
                tags = tags_by_doc.get(document.id, [])
                category = categories.get(document.category_id)
                doc_relations = [
                    relation
                    for relation in relations
                    if document.id in {relation.source_document_id, relation.target_document_id}
                ]
                related_items = []
                amendment_notice = None
                for relation in doc_relations:
                    other_id = (
                        relation.target_document_id
                        if relation.source_document_id == document.id
                        else relation.source_document_id
                    )
                    other = related_documents.get(other_id)
                    if not other or other.status.value == "deleted":
                        continue
                    related_items.append(
                        {
                            "document_id": str(other.id),
                            "title": other.title,
                            "relation_type": relation.relation_type.value,
                            "volume_no": relation.volume_no,
                        }
                    )
                    if relation.relation_type.value in {"amends", "corrects"}:
                        label = "修改单" if relation.relation_type.value == "amends" else "勘误"
                        if other.document_role == DocumentRole.MAIN:
                            label = "主标准"
                        note = f"请核对关联{label}《{other.title}》"
                        amendment_notice = (
                            f"{amendment_notice}。{note}" if amendment_notice else note
                        )
                identifier, search_title = catalog_identity(
                    document.standard_no, document.title, covers.get(document.id) or ""
                )
                contexts[document.id] = {
                    "name": document.title,
                    "search_title": search_title,
                    "amended_rows": (
                        amendments.get(document.standard_no or standard_number(document.title), {})
                        if document.document_role == DocumentRole.MAIN
                        else {}
                    ),
                    "lifecycle_status": document.lifecycle_status.value,
                    "document_role": document.document_role.value,
                    "standard_no": identifier,
                    "related_documents": related_items,
                    "amendment_notice": amendment_notice,
                    "category": (
                        {
                            "id": str(category.id),
                            "code": category.code,
                            "name": category.name,
                        }
                        if category
                        else None
                    ),
                    "tags": [{"id": str(tag.id), "name": tag.name} for tag in tags],
                }
            return contexts

    def _audit(
        self,
        principal,
        query: str,
        mode,
        filters: dict,
        top_k: int,
        result_count: int,
        took_ms: int,
        degraded: list[str],
    ) -> None:
        if self.audit:
            self.audit.record_search(
                principal.actor_type,
                principal.id,
                request_id_context.get() or "system",
                mode,
                query,
                filters,
                top_k,
                result_count,
                took_ms,
                bool(degraded),
                degraded,
            )


_CLAUSE = re.compile(
    r"(?m)^[ \t]*(?:[A-Z]\.)?\d+(?:\.\d+){1,5}(?=\s)|^第[一二三四五六七八九十百千零\d]+条"
)


def clause_context(text: str, parent: str | None, limit: int = 1200) -> str | None:
    """Locate the hit inside its clause. Preserve a bounded window around late hits."""
    if not parent or parent.strip() == text.strip():
        return None
    anchor = text.strip()
    position = parent.find(anchor)
    if position < 0:
        anchor = anchor.split("\n\n")[-1].strip()
        position = parent.find(anchor)
    if position < 0:
        return parent if len(parent) <= limit else None
    starts = [m.start() for m in _CLAUSE.finditer(parent)]
    left = max((i for i in starts if i <= position), default=0)
    right = next((i for i in starts if i >= position + len(anchor)), len(parent))
    if right - left > limit:
        left = max(left, min(position - max(0, limit - len(anchor)) // 2, right - limit))
        right = left + limit
        # Do not turn a number cut at the edge into a different value.
        while left < position and left > 0 and parent[left - 1].isdigit():
            left += 1
        while right < len(parent) and right > left and parent[right - 1] in "0123456789.":
            right -= 1
    result = parent[left:right].strip()
    return result if result and result != text.strip() else None
