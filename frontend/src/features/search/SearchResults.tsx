import { useEffect, useRef, useState } from 'react';
import type { SearchResult, SupplementalQuery, TableInfo } from '../../services/search';
import { copyPlainText, copyRichTable } from './clipboard';
import { SourceLink } from './SourceLink';
import { EmptyState } from '../../components/ui';
import { PreviewOverlay } from '../../components/PreviewOverlay';

function SourceNotes({ result }: { result: SearchResult }) {
  return (
    <>
      {result.amendment_notice && <p className="hint">{result.amendment_notice}</p>}
      {result.correction?.non_table && (
        <p className="hint">已按原件恢复为文字 · {result.correction.note}</p>
      )}
      {result.version_check && (
        <p className="hint">
          {({ eligible: '版本初筛通过', review: '版本待核', excluded: '该版本已排除' })[result.version_check.status]}
          {result.version_check.effective_date && ` · ${result.version_check.effective_date} 实施`}
          {result.version_check.date_source === 'cover' && '（封面提取）'}
          {result.version_check.date_source === 'checked_cover' && '（已核对原件封面）'}
          {result.version_check.date_source === 'verified_source' && '（已查证版本）'}
          {result.version_check.reasons.map((reason) => <span key={reason}> · {reason}</span>)}
        </p>
      )}
    </>
  );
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
  return (
    <div className="result-table table-view">
      {table.correction && <p className="hint">已按原件校对 · {table.correction.note}</p>}
      {table.review_reasons?.length ? (
        <p role="alert">整表待核，暂停引用数值。{table.review_reasons.join('。')}</p>
      ) : table.needs_review && <p className="hint">表中有待核单元格，请核对原件后再引用。</p>}
      {table.rows.length === 0 && <p>{table.header ?? '表格内容为空'}</p>}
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
          {!table.review_reasons?.length && <CopyButton
            label="复制表格"
            hint="复制为带格式的表格，粘贴到 Word / Excel 保留合并单元格"
            onCopy={() => copyRichTable(table)}
          />}
          <button type="button" className="preview-trigger" onClick={onExpand}>
            放大预览
          </button>
        </div>
      </div>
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
  const [preview, setPreview] = useState<SearchResult | null>(null);
  const previewText = preview?.parent_text ?? preview?.text ?? '';
  const previewKind = preview?.table ? '表格' : preview?.parent_text ? '上下文' : '正文';

  const evidence = <EvidenceIndex queries={subqueries} results={results} supplements={supplements} />;
  if (results.length === 0) {
    return (
      <>
        {degraded && <p className="hint">当前为降级模式，仅部分召回源可用。</p>}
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
              <SourceNotes result={result} />
              {!!result.version_check?.succession?.length && (
                <details className="evidence-index">
                  <summary>版本替代与转号记录</summary>
                  {result.version_check.succession.map(link => (
                    <p key={link.old}>
                      {link.old} → {link.new} · {link.effective_date}
                      {link.kind === 'replacement' ? ' 实施' : ' 转号'}。{link.note}
                      {link.lookup && <> 按基准日查证 {link.lookup}。</>}
                      {link.references.map((url, i) => (
                        <a key={url} href={url} target="_blank" rel="noreferrer">依据 {i + 1} </a>
                      ))}
                    </p>
                  ))}
                </details>
              )}
              {result.version_check?.method_check && (
                <p className="hint">
                  {result.version_check.method_check.note}
                  {result.version_check.method_check.check_against.length > 0 &&
                    <> 按物质核对 {result.version_check.method_check.check_against.join('、')}。</>}
                  <a href={result.version_check.method_check.policy} target="_blank" rel="noreferrer">方法衔接通知</a>
                </p>
              )}
              {result.version_check?.scope && (
                <details className="evidence-index">
                  <summary>适用范围及查证依据</summary>
                  <p>{result.version_check.scope}</p>
                  {result.version_check.printed_no && result.version_check.printed_no !== result.standard_no && (
                    <p>原件编号 {result.version_check.printed_no}</p>
                  )}
                  <p>{result.version_check.verification_note}</p>
                  {result.version_check.changes?.map(change => (
                    <p key={change.locator}>{change.active ? '已施行' : '尚未施行'} · {change.effective_date} · {change.standard_no} · {change.action}{change.locator} · {change.subject}（{change.medium}）</p>
                  ))}
                  {result.version_check.sources?.map((url, index) => (
                    <a key={url} href={url} target="_blank" rel="noreferrer"> 查证来源 {index + 1} </a>
                  ))}
                </details>
              )}
              {result.kind === 'table' && result.table ? (
                <TableResult
                  table={result.table}
                  onExpand={() => setPreview(result)}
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
                      onClick={() => setPreview(result)}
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
          title={`${previewKind}预览 · ${preview.document_name} · 第 ${preview.page_start} 页`}
          onClose={() => setPreview(null)}
          actions={preview.table?.review_reasons?.length ? null : preview.table ? (
            <CopyButton
              label="复制表格"
              hint="复制为带格式的表格，粘贴到 Word / Excel 保留合并单元格"
              onCopy={() => copyRichTable(preview.table as TableInfo)}
            />
          ) : (
            <CopyButton
              label="复制正文"
              hint="复制完整正文"
              onCopy={() => copyPlainText(previewText)}
            />
          )}
        >
          <SourceNotes result={preview} />
          {preview.table ? (
            <TableView table={preview.table} />
          ) : (
            <pre className="preview-text">{previewText}</pre>
          )}
        </PreviewOverlay>
      )}
    </section>
  );
}
