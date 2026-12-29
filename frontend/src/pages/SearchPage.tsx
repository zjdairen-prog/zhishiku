import { useEffect, useState } from 'react';
import { search, type SearchData, type SearchResult, type SupplementalQuery } from '../services/search';
import { SearchFilters } from '../features/search/SearchFilters';
import { SearchForm, type Mode } from '../features/search/SearchForm';
import { SearchResults } from '../features/search/SearchResults';
import { loadSearchState, saveSearchState } from '../features/search/searchState';
import { Alert, Card, CardGrid, CardSection, PageHeader } from '../components/ui';

const MODE_TIPS: Record<Mode, string> = {
  hybrid: '同时结合语义向量与关键词召回，适合大多数查证场景。',
  semantic: '按语义相似度召回，适合描述性提问与同义表述。',
  keyword: '按精确词语匹配，适合法规编号、化学品名称等。',
};

export function SearchPage() {
  const initial = loadSearchState();
  const [query, setQuery] = useState(initial?.query ?? '');
  const [mode, setMode] = useState<Mode>(initial?.mode ?? 'hybrid');
  const [categoryId, setCategoryId] = useState(initial?.categoryId ?? '');
  const [tagId, setTagId] = useState(initial?.tagId ?? '');
  const [blockType, setBlockType] = useState(initial?.blockType ?? '');
  const [results, setResults] = useState<SearchResult[]>([]);
  const [asOf, setAsOf] = useState(initial?.asOf ?? '');
  const [searchedScope, setSearchedScope] = useState('');
  const [checkedDate, setCheckedDate] = useState('');
  const [followUpQuery, setFollowUpQuery] = useState('');
  const [plan, setPlan] = useState<SearchData['evaluation_plan']>();
  const [deferred, setDeferred] = useState<string[]>([]);
  const [topics, setTopics] = useState<SearchData['topic_results']>([]);
  const [subqueries, setSubqueries] = useState<string[]>([]);
  const [supplements, setSupplements] = useState<SupplementalQuery[]>([]);
  const [degraded, setDegraded] = useState(false);
  const [tookMs, setTookMs] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  // A follow-up must use the same date, project description and filters as the worklist.
  const scope = JSON.stringify([query, mode, categoryId, tagId, blockType, asOf]);
  const stale = !!searchedScope && scope !== searchedScope;

  useEffect(() => {
    saveSearchState({ query, mode, categoryId, tagId, blockType, asOf });
  }, [query, mode, categoryId, tagId, blockType, asOf]);

  async function run(term = query, followUp = false) {
    if (busy || (followUp && stale)) return;
    setBusy(true);
    setError('');
    setResults([]);
    setSubqueries([]);
    setSupplements([]);
    setCheckedDate('');
    setFollowUpQuery('');
    setDegraded(false);
    setTookMs(0);
    if (!followUp) {
      setSearchedScope(scope);
      setPlan(undefined);
      setDeferred([]);
      setTopics([]);
    }
    try {
      const filters = {
        ...(asOf ? { as_of: asOf } : {}),
        ...(categoryId ? { category_ids: [categoryId] } : {}),
        ...(tagId ? { tag_ids: [tagId] } : {}),
        ...(blockType ? { block_types: [blockType] } : {}),
      };
      const response = await search({ query: term, mode, top_k: 5, filters });
      if (!followUp) {
        setPlan(response.data.evaluation_plan);
        setDeferred(response.data.deferred_queries ?? []);
        setTopics(response.data.topic_results ?? []);
      }
      setCheckedDate(asOf);
      setFollowUpQuery(followUp ? term : '');
      setResults(response.data.items);
      setSubqueries(response.data.subqueries ?? []);
      setSupplements(response.data.supplemental_queries ?? []);
      setDegraded(response.data.degraded);
      setTookMs(response.data.took_ms);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '检索失败');
    } finally {
      setBusy(false);
    }
  }

  function lookUp(term: string) {
    void run(term, true);
  }

  return (
    <main className="page search-page">
      <PageHeader
        eyebrow="WORKSPACE / 03"
        title="混合检索"
        description="在同一张卡片里完成条件设置、过滤与结果核对，减少来回跳转。"
        meta={tookMs > 0 ? `上次检索 ${tookMs} ms` : '支持语义 / 关键词 / 混合三种模式'}
      />

      <CardGrid>
        <Card
          span={8}
          eyebrow="QUERY / 01"
          title="检索条件"
          description="输入问题或关键词，选择召回模式后可进一步限定职业病场景与标签。"
        >
          {error && <Alert tone="danger">{error}</Alert>}
          <SearchForm query={query} mode={mode} busy={busy} onQuery={setQuery} onMode={setMode} onSubmit={() => void run()} />
          <CardSection
            title="过滤条件"
            description="不选择时检索全部已发布文档"
          >
            <SearchFilters
              selectedCategory={categoryId}
              onCategory={setCategoryId}
              selectedTag={tagId}
              onTag={setTagId}
              selectedBlockType={blockType}
              onBlockType={setBlockType}
            />
            <label className="field">
              <span>评价基准日（选填，按该日核对标准版本）</span>
              <input type="date" value={asOf} onChange={(event) => setAsOf(event.target.value)} />
            </label>
          </CardSection>
        </Card>

        <Card
          span={4}
          eyebrow="GUIDE / 02"
          title="当前模式"
          description={MODE_TIPS[mode]}
          tone="muted"
        >
          <ul className="tip-list">
            <li><strong>语义</strong>适合「噪声作业如何防护」这类描述性问题。</li>
            <li><strong>关键词</strong>适合查 GBZ 编号、化学式或专有名词。</li>
            <li><strong>混合</strong>会用 RRF 融合两路召回，结果更稳健。</li>
          </ul>
          <p className="hint">检索结果中的页码可直接跳转到对应文档页面。</p>
        </Card>

        <Card
          span={12}
          eyebrow="RESULTS / 03"
          title="检索结果"
          description="综合问题按分项汇总候选依据，表格高亮相关行。引用前请核对原文和适用范围。"
          actions={!stale && results.length > 0 ? <span className="chart-note">{results.length} 条命中</span> : undefined}
        >
          {stale ? (
            <Alert tone="warning">检索条件已更改，请重新检索后再查证分项。</Alert>
          ) : (
            <>
              {checkedDate && <p className="hint">本次版本核查基准日为 {checkedDate}，需另核适用范围及关联文件。</p>}
              {topics?.some(t => !t.displayed) && (
                <div className="evidence-index">
                  <strong>首轮分项检索 · 已查 {topics.length} 项，未命中 {topics.filter(t => t.state === 'unmatched').length} 项</strong>
                  <dl>{topics.filter(t => !t.displayed).map(t => (
                    <div key={t.query}>
                      <dt>{t.query}</dt>
                      <dd>
                        {t.state === 'unmatched' ? '未找到对应依据' : (
                          <span>
                            {t.standard_no || t.document || '候选依据'}
                            {t.page_start && <> · 第 {t.page_start}{t.page_end && t.page_end !== t.page_start && <>–{t.page_end}</>} 页</>}
                            {t.version_status === 'review' && ' · 版本待核'}
                            {t.version_status === 'excluded' && ' · 该版本已排除'}
                            {t.needs_review && ' · 请复核原件'}
                          </span>
                        )}
                        <button className="preview-trigger" disabled={busy} onClick={() => lookUp(t.query)}>单独查证</button>
                      </dd>
                    </div>
                  ))}</dl>
                </div>
              )}
              {deferred.length > 0 && (
                <div className="evidence-index">
                  <strong>初次检索未单独查询的事项，请逐项补查</strong>
                  <div className="result-actions">{deferred.map((term) => (
                    <button key={term} className="preview-trigger" disabled={busy} onClick={() => lookUp(term)}>{term}</button>
                  ))}</div>
                </div>
              )}
              {plan && (
                <details className="evidence-index" open>
                  <summary>{plan.report_type} · 核查清单（{plan.items.length} 项）</summary>
                  <p className="hint">按初次项目描述生成。点击分项查找候选依据，逐项对照原件与现场记录。</p>
                  {plan.missing_inputs.length > 0 && <p>待确认资料包括{plan.missing_inputs.join('、')}。</p>}
                  <dl>{plan.items.map((item) => (
                    <div key={item.id}>
                      <dt>{item.topic} · {item.timing}</dt>
                      <dd>
                        {item.standards.join('、')}
                        <button className="preview-trigger" disabled={busy} onClick={() => lookUp(item.query)}>查依据</button>
                      </dd>
                    </div>
                  ))}</dl>
                </details>
              )}
              {followUpQuery && <p>本次分项检索 · {followUpQuery}</p>}
              <SearchResults
                results={results}
                subqueries={subqueries}
                supplements={supplements}
                degraded={degraded}
                tookMs={tookMs}
              />
            </>
          )}
        </Card>
      </CardGrid>
    </main>
  );
}
