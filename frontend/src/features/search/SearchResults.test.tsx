import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, test } from 'vitest';
import { SearchResults } from './SearchResults';
import type { SearchResult } from '../../services/search';

const result: SearchResult = {
  chunk_id: 'c1',
  text: '',
  document_id: 'd1',
  document_name: '测试文档',
  version_number: 1,
  page_start: 1,
  page_end: 1,
  category: null,
  tags: [],
  lifecycle_status: 'current',
  document_role: 'main',
  scores: { rrf: 1 },
  recall_sources: ['keyword'],
  highlights: [],
  kind: 'table',
  table: {
    id: 't1',
    caption: '表 1 职业接触限值',
    header: null,
    total_rows: 2,
    rows: [
      [
        { text: '中文名', rowspan: 1, colspan: 1 },
        { text: '英文名', rowspan: 1, colspan: 1 },
      ],
      [
        { text: '粉尘\n纤维', rowspan: 1, colspan: 1 },
        { text: 'Asbestos dust\nAsbestos fibre', rowspan: 1, colspan: 1 },
      ],
    ],
  },
};

afterEach(cleanup);

test('单项补查未命中时显示检索词，不把相似结果标成证据', () => {
  const focus = '通风净化装置 风速与风量的测定';
  render(
    <MemoryRouter>
      <SearchResults results={[result]} subqueries={[focus]}
        supplements={[{ focus, query: '风速与风量的测定 应符合', matched: false }]}
        degraded={false} tookMs={2} />
    </MemoryRouter>,
  );
  expect(screen.getByText('自动补查后仍缺依据')).toBeVisible();
  expect(screen.getByText('本次未列出对应片段')).toBeVisible();
  expect(screen.getByText('风速与风量的测定 应符合')).toBeInTheDocument();
});

test('单项检索无需补查时不额外显示分项列表', () => {
  render(<SearchResults results={[]} subqueries={['设备要求']}
    supplements={[]} degraded={false} tookMs={2} />);
  expect(screen.queryByRole('navigation', { name: '分项检索' })).toBeNull();
});

test('每项补查保留检索词和独立状态，未匹配项不挂靠其他文件', () => {
  const queries = ['水处理检测项目', '检修记录'];
  const supplements = [
    { focus: queries[0]!, query: '水处理 检测岗位 表', matched: true },
    { focus: queries[1]!, query: '设备检修记录', matched: false },
  ];
  render(
    <MemoryRouter>
      <SearchResults results={[{ ...result, evidence_queries: queries.slice(0, 1) }]}
        subqueries={queries} supplements={supplements} degraded={false} tookMs={5} />
    </MemoryRouter>,
  );
  expect(screen.getByText('自动补查已找到候选依据')).toBeVisible();
  expect(screen.getByText('自动补查后仍缺依据')).toBeVisible();
  expect(screen.getByText('本次未列出对应片段')).toBeVisible();
  expect(screen.getByText('设备检修记录')).toBeInTheDocument();
});

test('没有结果时仍可查看未取得候选依据的分项', () => {
  render(<SearchResults results={[]} subqueries={['检测方法', '监督记录']}
    supplements={[{ focus: '检测方法', query: '空气中测定方法', matched: false }]}
    degraded={false} tookMs={2} />);
  expect(screen.getByText('自动补查后仍缺依据')).toBeVisible();
  expect(screen.getAllByText('本次未列出对应片段')).toHaveLength(2);
});

test('分项索引把多个查询关联到同一份依据，并显示未列出的分项', () => {
  const queries = ['供水检测', '岗位调查', '采样周期'];
  const item = { ...result, standard_no: 'WS/T 123—2016', evidence_queries: queries.slice(0, 2) };
  render(
    <MemoryRouter>
      <SearchResults results={[item]} subqueries={queries} degraded={false} tookMs={2} />
    </MemoryRouter>,
  );
  expect(screen.getByRole('navigation', { name: '分项检索' })).toBeVisible();
  const links = screen.getAllByRole('link', { name: /WS\/T 123—2016 · 第 1 页/ });
  expect(links).toHaveLength(2);
  expect(links[0]).toHaveAttribute('href', '#hit-c1');
  expect(document.getElementById('hit-c1')).toBeInTheDocument();
  expect(screen.getByText('本次未列出对应片段')).toBeInTheDocument();
});

test('表格单元格内的子行按换行分行显示', () => {
  const { container } = render(
    <MemoryRouter>
      <SearchResults results={[result]} degraded={false} tookMs={1} />
    </MemoryRouter>,
  );

  expect(container.querySelectorAll('td br')).toHaveLength(2);
  expect(screen.queryByRole('navigation', { name: '分项检索' })).not.toBeInTheDocument();
  expect(screen.getByText('粉尘')).toBeInTheDocument();
  expect(screen.getByText('纤维')).toBeInTheDocument();
  expect(screen.getByText('Asbestos dust')).toBeInTheDocument();
  expect(screen.getByText('Asbestos fibre')).toBeInTheDocument();
});

test('命中句、条款上下文和修改提示默认可见', () => {
  const item: SearchResult = {
    ...result, kind: 'chunk', table: null, text: '本项应复核。',
    clause_context: '4.3 复核条件。本项应复核。', amendment_notice: '存在修改单',
  };
  render(<MemoryRouter><SearchResults results={[item]} degraded={false} tookMs={2} /></MemoryRouter>);
  expect(screen.getByText('4.3 复核条件。本项应复核。')).toBeVisible();
  expect(screen.getByText('存在修改单')).toBeVisible();
});

test('可疑数值保留待核提示并标出命中行', () => {
  const item: SearchResult = { ...result, table: {
    ...result.table!, matched_row_range: [1, 1], needs_review: true,
    rows: [result.table!.rows[0]!, [{ text: '【待核，请查原件】', rowspan: 1, colspan: 1 }]],
  } };
  const { container } = render(
    <MemoryRouter><SearchResults results={[item]} degraded={false} tookMs={2} /></MemoryRouter>,
  );
  expect(container.querySelector('tr[data-hit] td.result-cell-review')).toHaveTextContent('待核');
});
