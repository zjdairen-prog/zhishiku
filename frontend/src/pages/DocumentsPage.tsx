import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { getDocument, getQualityReport, listDocuments, type Document, type QualityReport as Quality } from '../services/documents';
import { DocumentDetail } from '../features/documents/DocumentDetail';
import { PagePreview } from '../features/documents/PagePreview';
import { QualityReport as QualityReportView } from '../features/documents/QualityReport';
import { UploadForm } from '../features/documents/UploadForm';
import {
  Alert,
  Button,
  Card,
  CardGrid,
  EmptyState,
  PageHeader,
  STATUS_LABELS,
} from '../components/ui';

const STATUS_FILTERS = [
  { value: '', label: '全部状态' },
  { value: 'searchable', label: '可检索' },
  { value: 'processing', label: '处理中' },
  { value: 'needs_review', label: '需复核' },
];

const TABS = [
  { value: 'detail', label: '详情' },
  { value: 'quality', label: '质量报告' },
  { value: 'preview', label: '页面预览' },
] as const;

type Tab = (typeof TABS)[number]['value'];

export function DocumentsPage() {
  const { documentId } = useParams();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const linkChunkId = searchParams.get('chunk_id') ?? '';
  const linkPage = Number.parseInt(searchParams.get('page') ?? '', 10) || 1;
  const linkPageEnd = Number.parseInt(searchParams.get('page_end') ?? '', 10) || 0;
  const [documents, setDocuments] = useState<Document[]>([]);
  const [total, setTotal] = useState(0);
  const [status, setStatus] = useState('');
  const [selected, setSelected] = useState<Document | null>(null);
  const [report, setReport] = useState<Quality | null>(null);
  const [reportError, setReportError] = useState(false);
  const [tab, setTab] = useState<Tab>('detail');
  const [linkError, setLinkError] = useState('');

  const refresh = useCallback(async () => {
    const response = await listDocuments({ page: 1, page_size: 100, status: status || undefined });
    setDocuments(response.data.items);
    setTotal(response.data.meta.total);
  }, [status]);

  useEffect(() => {
    const id = window.setTimeout(() => { void refresh().catch(() => {}); }, 0);
    return () => window.clearTimeout(id);
  }, [refresh]);

  // 只在布尔值变化时重建定时器；15 秒一次并在页面隐藏时暂停，
  // 失败按 15/30/60 秒退避，避免处理期间持续打满限流额度。
  const hasProcessing = documents.some((document) => document.status === 'processing');
  useEffect(() => {
    if (!hasProcessing) return;
    let active = true;
    let timer = 0;
    let failures = 0;
    const tick = async () => {
      if (!active) return;
      if (document.visibilityState === 'hidden') {
        timer = window.setTimeout(() => void tick(), 15000);
        return;
      }
      try {
        await refresh();
        failures = 0;
      } catch {
        failures = Math.min(failures + 1, 3);
      }
      if (active) {
        timer = window.setTimeout(
          () => void tick(),
          Math.min(15000 * 2 ** failures, 120000),
        );
      }
    };
    timer = window.setTimeout(() => void tick(), 15000);
    const onVisible = () => {
      if (document.visibilityState !== 'visible') return;
      window.clearTimeout(timer);
      timer = window.setTimeout(() => void tick(), 0);
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      active = false;
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [hasProcessing, refresh]);

  // 检索结果「定位原文」深链：直接选中文档、切到页面预览并保留 chunk 参数。
  useEffect(() => {
    if (!documentId) return;
    let active = true;
    void (async () => {
      setLinkError('');
      setReport(null);
      setReportError(false);
      try {
        const response = await getDocument(documentId);
        if (!active) return;
        setSelected(response.data);
        setTab('preview');
      } catch {
        if (!active) return;
        setSelected(null);
        setLinkError('未找到该文档，可能已被删除。');
        return;
      }
      try {
        const response = await getQualityReport(documentId);
        if (active) setReport(response.data);
      } catch {
        if (active) setReportError(true);
      }
    })();
    return () => { active = false; };
  }, [documentId, linkChunkId, linkPage]);

  async function open(document: Document) {
    if (documentId) void navigate('/documents');
    setSelected(document);
    setTab('detail');
    setReport(null);
    setReportError(false);
    setLinkError('');
    try {
      setReport((await getQualityReport(document.id)).data);
    } catch {
      setReportError(true);
    }
  }

  function close() {
    if (documentId) void navigate('/documents');
    setSelected(null);
    setReport(null);
    setReportError(false);
    setLinkError('');
  }

  return (
    <main className="page documents-page">
      <PageHeader
        eyebrow="WORKSPACE / 02"
        title="文档与质量"
        description="上传资料、检查处理状态，并在同一视图内核对质量报告与页面原文。"
        actions={
          <label className="field status-filter">
            <span className="sr-only">按状态筛选</span>
            <select
              value={status}
              onChange={(event) => {
                setStatus(event.target.value);
              }}
            >
              {STATUS_FILTERS.map((item) => (
                <option key={item.value} value={item.value}>{item.label}</option>
              ))}
            </select>
          </label>
        }
        meta={`共 ${total} 篇`}
      />

      {linkError && <Alert tone="danger">{linkError}</Alert>}

      <CardGrid>
        <Card
          span={6}
          eyebrow="INGEST / 01"
          title="上传文档"
          description="默认语义父子块切分，可按需调整切分参数。"
        >
          <UploadForm onUploaded={() => void refresh()} />
        </Card>

        <Card
          span={6}
          eyebrow="INSPECT / 02"
          title={selected ? selected.title : '文档详情'}
          description={selected ? '在同一张卡片内切换详情、质量报告与页面预览。' : '从上方下拉框选择一篇文档开始检查。'}
          actions={selected ? <Button variant="secondary" onClick={close}>关闭</Button> : undefined}
        >
          <label className="field document-picker">
            <span>选择文档</span>
            <select
              value={selected?.id ?? ''}
              onChange={(event) => {
                const next = documents.find((item) => item.id === event.target.value);
                if (next) void open(next);
                else close();
              }}
            >
              <option value="">从 {total} 篇文档中选择…</option>
              {documents.map((document) => (
                <option key={document.id} value={document.id}>
                  {document.title}（{STATUS_LABELS[document.status] ?? document.status}）
                </option>
              ))}
            </select>
          </label>

          {!selected ? (
            <EmptyState title="未选择文档">
              从上方下拉框选择一篇文档，可在此核对切分结果、质量指标与页面文本。
            </EmptyState>
          ) : (
            <>
              <div className="tabs" role="tablist" aria-label="文档信息">
                {TABS.map((item) => (
                  <button
                    key={item.value}
                    role="tab"
                    aria-selected={tab === item.value}
                    className={`tab${tab === item.value ? ' is-active' : ''}`}
                    onClick={() => setTab(item.value)}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
              {tab === 'detail' && <DocumentDetail document={selected} />}
              {tab === 'quality' && (
                report ? (
                  <QualityReportView report={report} />
                ) : (
                  <p className="hint">{reportError ? '该文档尚未生成质量报告（可能仍在处理中）。' : '加载中…'}</p>
                )
              )}
              {tab === 'preview' && (
                report ? (
                  <PagePreview
                    documentId={selected.id}
                    pageCount={report.page_count}
                    initialPage={linkPage}
                    chunkId={linkChunkId || undefined}
                    chunkPageEnd={linkPageEnd || undefined}
                  />
                ) : (
                  <p className="hint">{reportError ? '暂无页面可预览。' : '加载中…'}</p>
                )
              )}
            </>
          )}
        </Card>
      </CardGrid>
    </main>
  );
}
