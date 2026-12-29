import { api } from './http';
import type { Category, Tag } from './documents';

export interface TableCell {
  text: string;
  rowspan: number;
  colspan: number;
}
export interface TableInfo {
  correction?: { note: string; pages: [number, number] };
  id: string;
  caption: string | null;
  header: string | null;
  total_rows: number;
  header_rows?: number;
  needs_review?: boolean;
  review_reasons?: string[];
  matched_row_indices?: number[];
  matched_row_range?: [number, number] | null;
  row_count?: number;
  column_count?: number;
  row_range?: [number, number];
  rows: TableCell[][];
}
export interface SearchResult {
  correction?: { note: string; non_table?: boolean } | null;
  version_check?: {
    succession?: { old: string; new: string; effective_date: string; lookup: string;
      kind: string; note: string; references: string[] }[];
    method_check?: { note: string; check_against: string[]; policy: string };
    status: 'eligible' | 'review' | 'excluded';
    effective_date?: string;
    date_source?: string;
    scope?: string;
    printed_no?: string;
    verification_note?: string;
    sources?: string[];
    changes?: { subject: string; locator: string; action: string; medium: string;
      standard_no: string; effective_date: string; active: boolean }[];
    reasons: string[];
  } | null;
  evidence_queries?: string[];
  chunk_id: string; parent_chunk_id?: string | null; matched_chunk_id?: string | null;
  text: string; parent_text?: string | null; clause_context?: string | null;
  document_id: string; document_name: string; version_number: number;
  page_start: number; page_end: number; category: Category | null; tags: Tag[];
  lifecycle_status: string; document_role: string; standard_no?: string | null;
  related_documents?: { document_id: string; title: string; relation_type: string; volume_no?: string | null }[];
  amendment_notice?: string | null;
  scores: { semantic?: number | null; keyword?: number | null; rrf: number };
  recall_sources: string[]; highlights: { start_offset: number; end_offset: number }[];
  kind: 'chunk' | 'table';
  table: TableInfo | null;
}
export interface SupplementalQuery {
  focus: string;
  query: string;
  matched: boolean;
}
export interface SearchData {
  topic_results?: { query: string; state: 'candidate' | 'unmatched'; displayed: boolean;
    standard_no?: string | null; document?: string; page_start?: number; page_end?: number;
    chunk_id?: string; needs_review?: boolean; version_status?: 'eligible' | 'review' | 'excluded' | null }[];
  evaluation_plan?: {
    report_type: string;
    missing_inputs: string[];
    items: { id: string; topic: string; timing: string; query: string; standards: string[] }[];
  } | null;
  deferred_queries?: string[];
  subqueries?: string[];
  supplemental_queries?: SupplementalQuery[];
  unmatched_queries?: string[];
  items: SearchResult[]; total: number; took_ms: number; mode: string; ranking: string;
  degraded: boolean; degraded_sources: string[]; suggestions: string[];
}
export interface SearchParams {
  query: string; mode: 'semantic' | 'keyword' | 'hybrid'; top_k: number;
  filters?: {
    document_ids?: string[];
    category_ids?: string[];
    tag_ids?: string[];
    // "text" 正文 / "table" 表格；不传则不过滤。
    block_types?: string[];
    scenario_ids?: string[];
    include_replaced?: boolean;
    as_of?: string;
  };
  include_raw?: boolean;
}

export async function search(params: SearchParams) {
  return api<SearchData>('/search', { method: 'POST', body: JSON.stringify(params) });
}
