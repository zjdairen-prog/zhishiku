import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';
import { search, type SearchData } from '../services/search';
import { SearchPage } from './SearchPage';

vi.mock('../services/search', () => ({ search: vi.fn() }));
vi.mock('../features/search/SearchFilters', () => ({ SearchFilters: () => null }));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  sessionStorage.clear();
});

function response(data: Partial<SearchData>) {
  return {
    code: 'OK', message: 'success', request_id: 'test',
    data: {
      items: [], total: 0, took_ms: 1, mode: 'hybrid', ranking: 'RRF',
      degraded: false, degraded_sources: [], suggestions: [], ...data,
    },
  };
}

test('基准日关联分项及版本提示，修改日期后须重新检索', async () => {
  vi.mocked(search)
    .mockResolvedValueOnce(response({
      evaluation_plan: {
        report_type: '预评价',
        missing_inputs: ['工作时间'],
        items: [{ id: 'reuse', topic: '利旧', query: '利旧范围', timing: '初步调查', standards: [] }],
      },
      topic_results: [
        { query: '甲苯', state: 'candidate', displayed: false,
          standard_no: 'GBZ 2.1', page_start: 2, page_end: 3, version_status: 'review', needs_review: true },
        { query: '乙醇', state: 'unmatched', displayed: false },
      ],
      deferred_queries: ['喷漆工艺'],
    }))
    .mockResolvedValueOnce(response({ degraded: true }))
    .mockResolvedValueOnce(response({}));
  render(<SearchPage />);
  const date = screen.getByLabelText(/评价基准日/);
  fireEvent.change(screen.getByLabelText('查询'), { target: { value: '技改预评价' } });
  fireEvent.change(date, { target: { value: '2026-02-01' } });
  fireEvent.click(screen.getByRole('button', { name: '检索' }));
  expect(await screen.findByText(/GBZ 2.1 · 第 2–3 页/)).toHaveTextContent('版本待核 · 请复核原件');
  expect(screen.getByText(/首轮分项检索/)).toHaveTextContent('未命中 1 项');
  fireEvent.click(screen.getByRole('button', { name: '查依据' }));
  expect(await screen.findByText(/本次分项检索/)).toHaveTextContent('利旧范围');
  expect(screen.getByText(/降级模式/)).toBeVisible();
  expect(screen.getByText(/工作时间/)).toBeVisible();
  expect(search).toHaveBeenNthCalledWith(2, expect.objectContaining({
    query: '利旧范围', filters: { as_of: '2026-02-01' },
  }));
  fireEvent.change(date, { target: { value: '2026-01-31' } });
  expect(screen.getByText(/请重新检索/)).toBeVisible();
  expect(screen.queryByText('查依据')).toBeNull();
  expect(screen.queryByText('喷漆工艺')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '检索' }));
  expect(await screen.findByText(/本次版本核查基准日为 2026-01-31/)).toBeVisible();
  expect(screen.queryByText(/核查清单/)).toBeNull();
  expect(screen.queryByText(/降级模式/)).toBeNull();
  cleanup();
  render(<SearchPage />);
  expect(screen.getByLabelText(/评价基准日/)).toHaveValue('2026-01-31');
});
