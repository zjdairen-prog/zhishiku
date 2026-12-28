import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { ChunkReviewPage } from './ChunkReviewPage';
import { getChunks, confirmChunks, type ChunkReview } from '../services/chunks';
import { subscribePendingJobs, refreshPendingJobs } from '../services/pendingJobs';
import type { Job } from '../services/jobs';

vi.mock('../services/chunks', () => ({ getChunks: vi.fn(), confirmChunks: vi.fn() }));
vi.mock('../services/pendingJobs', () => ({
  subscribePendingJobs: vi.fn(),
  refreshPendingJobs: vi.fn(),
}));

function job(id: string): Job {
  return {
    id, filename: id + '.pdf', document_id: id, document_title: null, version_id: null,
    status: 'pending_confirmation', current_stage: 'chunking', job_type: 'upload',
    total_pages: 1, processed_pages: 1, attempt_count: 1, max_attempts: 3,
    created_at: '2026-01-01', started_at: null, finished_at: null, heartbeat_at: null,
    retry_of_job_id: null, error: null,
  };
}

function response(id: string) {
  const data: ChunkReview = {
    job: job(id), editable: true, tables: [],
    items: [{
      id: 'chunk', ordinal: 0, page_start: 1, page_end: 1, block_type: 'text',
      table_header: null, table_id: null, section_title: null, table_html: null,
      text: id + '正文', raw_text: '', token_count: 2, is_edited: false,
      index_visible: false, merged: false,
    }],
  };
  return { code: 'OK', message: '', request_id: id, data };
}

let publish: (jobs: Job[]) => void;
function queue(...ids: string[]) {
  act(() => publish(ids.map(job)));
}

beforeEach(() => {
  vi.mocked(subscribePendingJobs).mockImplementation((listener) => {
    publish = listener;
    listener([]);
    return () => {};
  });
  vi.mocked(getChunks).mockImplementation((id) => Promise.resolve(response(id)));
});

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
  vi.restoreAllMocks();
});

function open(path = '/review') {
  render(<MemoryRouter initialEntries={[path]}><ChunkReviewPage /></MemoryRouter>);
}

test('URL 指定任务优先于列表首项，空队列关闭预览并清除编辑区', async () => {
  open('/review?job=B');
  queue('A', 'B');
  expect(await screen.findByDisplayValue('B正文')).toBeVisible();
  expect(getChunks).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: '放大预览' }));
  expect(screen.getByRole('dialog')).toHaveTextContent('B正文');
  queue();
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByRole('textbox')).toBeNull();
  expect(screen.getByText('暂无待确认任务')).toBeVisible();
});

test('切换后立即撤下旧草稿和操作，迟到的响应不能覆盖最新任务', async () => {
  open();
  queue('A', 'B');
  fireEvent.change(await screen.findByDisplayValue('A正文'), { target: { value: '旧草稿' } });
  let finish!: (data: ReturnType<typeof response>) => void;
  vi.mocked(getChunks).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  fireEvent.click(screen.getByRole('button', { name: /B\.pdf/ }));
  expect(screen.queryByRole('textbox')).toBeNull();
  expect(screen.queryByText('确认并向量化入库')).toBeNull();
  queue('A');
  expect(await screen.findByDisplayValue('A正文')).toBeVisible();
  await act(async () => {
    finish(response('B'));
    await Promise.resolve();
  });
  expect(screen.getByRole('textbox')).toHaveValue('A正文');
});

test('确认后立即移除已完成任务，不会沿用 URL 再次加载旧内容', async () => {
  vi.spyOn(window, 'confirm').mockReturnValue(true);
  vi.mocked(confirmChunks).mockResolvedValue({
    code: 'OK', message: '', request_id: 'confirm',
    data: { job_id: 'A', chunk_count: 1, status: 'embedding' },
  });
  open('/review?job=A');
  queue('A', 'B');
  fireEvent.click(await screen.findByRole('button', { name: '确认并向量化入库' }));
  expect(await screen.findByDisplayValue('B正文')).toBeVisible();
  expect(getChunks).toHaveBeenCalledTimes(2);
  expect(refreshPendingJobs).toHaveBeenCalledOnce();
});
