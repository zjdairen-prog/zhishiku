from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field, field_validator


class SearchFilters(BaseModel):
    document_ids: list[str] = Field(default_factory=list, max_length=100)
    category_ids: list[str] = Field(default_factory=list, max_length=100)
    tag_ids: list[str] = Field(default_factory=list, max_length=100)
    # 物理过滤返回格式：text 正文 / table 表格（table 兼容历史 table_row、table_summary）。
    block_types: list[str] = Field(default_factory=list, max_length=10)
    # 自动识别场景只用于排序加权，不作为硬过滤。
    scenario_ids: list[str] = Field(default_factory=list, max_length=20)
    include_replaced: bool = False
    as_of: str = ""
    uploaded_from: str | None = None
    uploaded_to: str | None = None

    @field_validator("as_of")
    @classmethod
    def valid_date(cls, value: str) -> str:
        if value and date.fromisoformat(value).isoformat() != value:
            raise ValueError("评价基准日请用 YYYY-MM-DD 格式")
        return value


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=512)
    mode: str = "hybrid"
    top_k: int = Field(default=5, ge=1, le=5)
    filters: SearchFilters = Field(default_factory=SearchFilters)
    include_raw: bool = False
    rrf_k: int | None = None


class SearchResult(BaseModel):
    chunk_id: str
    evidence_queries: list[str] = Field(default_factory=list)
    parent_chunk_id: str | None = None
    matched_chunk_id: str | None = None
    text: str
    # 父块全文：text 是命中的句子，parent_text 提供上下文（整表返回时为 None）。
    parent_text: str | None = None
    clause_context: str | None = None
    document_id: str
    document_name: str
    version_number: int
    page_start: int
    page_end: int
    category: dict | None = None
    tags: list[dict] = []
    lifecycle_status: str = "current"
    document_role: str = "main"
    standard_no: str | None = None
    related_documents: list[dict] = []
    amendment_notice: str | None = None
    version_check: dict | None = None
    scores: dict
    recall_sources: list[str]
    highlights: list[dict]
    kind: str = "chunk"  # "chunk" | "table"
    table: dict | None = None
    correction: dict | None = None
    review_reasons: list[str] = Field(default_factory=list)


class SupplementalQuery(BaseModel):
    focus: str
    query: str
    matched: bool


class SearchData(BaseModel):
    items: list[SearchResult]
    topic_results: list[dict] = Field(default_factory=list)
    subqueries: list[str] = Field(default_factory=list)
    supplemental_queries: list[SupplementalQuery] = Field(default_factory=list)
    unmatched_queries: list[str] = Field(default_factory=list)
    deferred_queries: list[str] = Field(default_factory=list)
    evaluation_plan: dict | None = None
    total: int
    took_ms: int
    mode: str
    ranking: str
    degraded: bool
    degraded_sources: list[str]
    suggestions: list[str]
