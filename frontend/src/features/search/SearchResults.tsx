import { useEffect, useRef, useState } from 'react';
import type { SearchResult, SupplementalQuery, TableInfo } from '../../services/search';
import { copyPlainText, copyRichTable } from './clipboard';
import { SourceLink } from './SourceLink';
import { EmptyState } from '../../components/ui';
import { PreviewOverlay } from '../../components/PreviewOverlay';

interface PreviewState {
  title: string;
  table?: TableInfo;
  text?: string;
}

type CopyState = 'idle' | 'copied' | 'failed';

function CopyButton({
  label,
  hint,
  onCopy,
}: {
  label: string;
  hint?: string;
  onCopy: () => Promise<void>;
}) {
  const [state, setState] = useState<CopyState>('idle');
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  async function handle() {
    try {
      await onCopy();
      setState('copied');
    } catch {
      setState('failed');
    }
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setState('idle'), 2000);
  }

  const text = state === 'copied' ? '已复制' : state === 'failed' ? '复制失败' : label;
  return (
    <button
      type="button"
      className={`preview-trigger copy-trigger${state === 'copied' ? ' is-copied' : ''}${state === 'failed' ? ' is-failed' : ''}`}
      onClick={() => void handle()}
      title={hint}
      aria-label={hint ?? label}
      aria-live="polite"
    >
      {text}
    </button>
  );
}

// 单元格里的换行代表表格子行；HTML 会折叠换行，需显式渲染 <br> 分行。
function CellLines({ text }: { text: string }) {
  return text.split(/\r?\n/).map((line, index) => (
    <span key={index}>
      {index > 0 && <br />}
      {line}
    </span>
  ));
}

function TableView({ table }: { table: TableInfo }) {
  const scrollBox = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const box = scrollBox.current;
    const row = box?.querySelector<HTMLElement>('tr[data-hit]');
    if (box && row) {
      const headerHeight = box.querySelector('thead')?.getBoundingClientRect().height ?? 0;
      box.scrollTop = Math.max(
        0, row.getBoundingClientRect().top - box.getBoundingClientRect().top
          + box.scrollTop - headerHeight - 8,
      );
    }
  }, [table]);
  const headerRows = table.header_rows ?? 1;
  if (table.rows.length === 0) return <p>{table.header ?? '表格内容为空'}</p>;
  return (
    <div className="result-table table-view">
      <div className="result-table-scroll" ref={scrollBox}>
        <table>
          <thead>
            {table.rows.slice(0, headerRows).map((row, rowIndex) => (
              <tr key={rowIndex}>
                {row.map((cell, cellIndex) => (
                  <th key={cellIndex} rowSpan={cell.rowspan} colSpan={cell.colspan}>
                    <CellLines text={cell.text} />
                  </th>
                ))}
              </tr>
            ))}
          </thead>
          <tbody>
            {table.rows.slice(headerRows).map((row, index) => {
              const rowIndex = index + headerRows;
              const range = table.matched_row_range;
              const hit = table.matched_row_indices?.includes(rowIndex)
                ?? (range && rowIndex >= range[0] && rowIndex <= range[1]);
              return (
                <tr key={rowIndex} data-hit={hit || undefined}>
                  {row.map((cell, cellIndex) => (
                    <td key={cellIndex} rowSpan={cell.rowspan} colSpan={cell.colspan}
                      className={cell.text.includes('【待核') ? 'result-cell-review' : undefined}>
                      <CellLines text={cell.text} />
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function TableResult({ table, onExpand }: { table: TableInfo; onExpand: () => void }) {
  return (
    <div className="result-table">
      <div className="result-table-head">
        {table.caption && <p className="result-table-caption">{table.caption}</p>}
        <div className="result-actions">
          <CopyButton
            label="复制表格"
            hint="复制为带格式的表格，粘贴到 Word / Excel 保留合并单元格"
            onCopy={() => copyRichTable(table)}
          />
          <button type="button" className="preview-trigger" onClick={onExpand}>
            放大预览
          </button>
        </div>
      </div>
      {table.needs_review && <p className="hint">表中有待核单元格，请核对原件后再引用。</p>}
      <TableView table={table} />
      <p className="hint">整表共 {table.total_rows} 行</p>
    </div>
  );
}

function EvidenceIndex({ queries, results, supplements }: {
  queries: string[];
  results: SearchResult[];
  supplements: SupplementalQuery[];
}) {
  if (!queries.length || (queries.length === 1 && !supplements.length)) return null;
  return (
    <nav className="evidence-index" aria-label="分项检索">
      <strong>{queries.length === 1 ? '自动补查 · 候选依据' : '分项检索 · 候选依据'}</strong>
      <dl>
        {queries.map((query) => {
          const sources = results.filter((hit) => hit.evidence_queries?.includes(query));
          const attempt = supplements.find((entry) => entry.focus === query);
          return (
            <div key={query}>
              <dt>
                {query}
                {attempt && (
                  <details className="supplement-query">
                    <summary>{attempt.matched ? '自动补查已找到候选依据' : '自动补查后仍缺依据'}</summary>
                    <span>{attempt.query}</span>
                  </details>
                )}
              </dt>
              <dd>
                {sources.length === 0 && <span>本次未列出对应片段</span>}
                {sources.map((hit) => (
                  <a key={hit.chunk_id} href={`#hit-${hit.chunk_id}`}>
                    {hit.standard_no || hit.document_name}
                    {hit.document_role === 'amendment' && !hit.standard_no?.includes('修改单') && '（修改单）'}
                    {' · 第 '}{hit.page_start}{hit.page_start !== hit.page_end && `–${hit.page_end}`} 页
                  </a>
                ))}
              </dd>
            </div>
          );
        })}
      </dl>
    </nav>
  );
}

interface SearchResultsProps {
  results: SearchResult[];
  subqueries?: string[];
  supplements?: SupplementalQuery[];
  degraded: boolean;
  tookMs: number;
}

export function SearchResults({
  results, subqueries = [], supplements = [], degraded, tookMs,
}: SearchResultsProps) {
  const [preview, setPreview] = useState<PreviewState | null>(null);

  const evidence = <EvidenceIndex queries={subqueries} results={results} supplements={supplements} />;
  if (results.length === 0) {
    return (
      <>
        {evidence}
        <EmptyState title="还没有检索结果">
          可尝试更换词语、调整过滤条件或切换检索模式。
        </EmptyState>
      </>
    );
  }
  return (
    <section className="search-results" aria-label="检索结果" aria-live="polite">
      {degraded && <p className="hint">当前为降级模式，仅部分召回源可用。</p>}
      <p className="hint" role="status">
        共 {results.length} 条，耗时 {tookMs} ms
      </p>
      {evidence}
      <ol className="result-list">
        {results.map((result, index) => (
          <li key={result.chunk_id} id={`hit-${result.chunk_id}`} tabIndex={-1} className="result-row">
            <span className="result-index" aria-hidden="true">{String(index + 1).padStart(2, '0')}</span>
            <div className="result-main">
              <h3>
                {result.document_name} · 第 {result.page_start}
                {result.page_end !== result.page_start ? `-${result.page_end}` : ''} 页
                {result.kind === 'table' && <span className="result-kind">表格</span>}
              </h3>
              {result.standard_no && !result.document_name.includes(result.standard_no) && (
                <p className="hint">{result.standard_no}</p>
              )}
              {result.amendment_notice && <p className="hint">{result.amendment_notice}</p>}
              {result.kind === 'table' && result.table ? (
                <TableResult
                  table={result.table}
                  onExpand={() => setPreview({
                    title: `表格预览 · ${result.document_name} · 第 ${result.page_start} 页`,
                    table: result.table ?? undefined,
                  })}
                />
              ) : (
                <div className="result-text-block">
                  <p>{result.text}</p>
                  {result.clause_context && (
                    <div className="clause-context">
                      <strong>条款上下文</strong>
                      <p>{result.clause_context}</p>
                    </div>
                  )}
                  <div className="result-actions">
                    <CopyButton
                      label="复制正文"
                      hint="复制该正文块的完整文本"
                      onCopy={() => copyPlainText(result.clause_context ?? result.text)}
                    />
                    <button
                      type="button"
                      className="preview-trigger"
                      onClick={() => setPreview({
                        title: `${result.parent_text ? '上下文预览' : '正文预览'} · ${result.document_name} · 第 ${result.page_start} 页`,
                        text: result.parent_text ?? result.text,
                      })}
                    >
                      放大预览
                    </button>
                  </div>
                </div>
              )}
              <p className="hint">RRF {result.scores.rrf.toFixed(4)} · {result.recall_sources.join('+')}</p>
            </div>
            <div className="result-link">
              <SourceLink
                documentId={result.document_id}
                page={result.page_start}
                pageEnd={result.page_end}
                chunkId={result.chunk_id}
              />
            </div>
          </li>
        ))}
      </ol>

      {preview && (
        <PreviewOverlay
          title={preview.title}
          onClose={() => setPreview(null)}
          actions={preview.table ? (
            <CopyButton
              label="复制表格"
              hint="复制为带格式的表格，粘贴到 Word / Excel 保留合并单元格"
              onCopy={() => copyRichTable(preview.table as TableInfo)}
            />
          ) : (
            <CopyButton
              label="复制正文"
              hint="复制完整正文"
              onCopy={() => copyPlainText(preview.text ?? '')}
            />
          )}
        >
          {preview.table ? (
            <TableView table={preview.table} />
          ) : (
            <pre className="preview-text">{preview.text}</pre>
          )}
        </PreviewOverlay>
      )}
    </section>
  );
}
