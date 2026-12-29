import { useEffect, useState } from 'react';
import { Alert, Button, Card, CardGrid, PageHeader, TextField } from '../components/ui';
import {
  getMineruSettings,
  updateMineruSettings,
  type MineruMode,
  type MineruSettings,
} from '../services/settings';

const MODE_OPTIONS: { value: MineruMode; label: string; hint: string }[] = [
  { value: 'local', label: '本地解析（默认）', hint: '使用本机 mineru-kit 与本地模型，不需要联网。' },
  { value: 'cloud', label: 'MinerU 官方云', hint: 'PDF 会上传到 mineru.net，按官方额度计费；当前仅支持 standard 档。' },
  { value: 'selfhosted', label: '自建 MinerU 服务', hint: '指向自建的 mineru-kit api-server，文档不出内网。' },
];

const TIERS = ['flash', 'basic', 'standard', 'advanced'];

export function SettingsPage() {
  const [settings, setSettings] = useState<MineruSettings | null>(null);
  const [mode, setMode] = useState<MineruMode>('local');
  const [apiKey, setApiKey] = useState('');
  const [remoteUrl, setRemoteUrl] = useState('');
  const [tier, setTier] = useState('standard');
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        const response = await getMineruSettings();
        if (!active) return;
        const data = response.data;
        setSettings(data);
        setMode(data.mode);
        setRemoteUrl(data.remote_url ?? '');
        setTier(data.tier);
      } catch (caught) {
        if (active) setError(caught instanceof Error ? caught.message : '读取设置失败');
      }
    })();
    return () => { active = false; };
  }, []);

  async function save(clearKey = false) {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const payload = {
        mode,
        tier: mode === 'cloud' ? 'standard' : tier,
        ...(mode === 'selfhosted' ? { remote_url: remoteUrl.trim() } : {}),
        ...(clearKey ? { api_key: '' } : apiKey.trim() ? { api_key: apiKey.trim() } : {}),
      };
      const response = await updateMineruSettings(payload);
      setSettings(response.data);
      setMode(response.data.mode);
      setTier(response.data.tier);
      setRemoteUrl(response.data.remote_url ?? '');
      setApiKey('');
      setNotice(clearKey ? '已清除 API Key' : '设置已保存，下一次解析生效');
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '保存失败');
    } finally {
      setBusy(false);
    }
  }

  const modeHint = MODE_OPTIONS.find((item) => item.value === mode)?.hint ?? '';
  const keyPlaceholder = settings?.api_key_set
    ? `已保存（${settings.api_key_hint ?? '已设置'}），留空不修改`
    : '粘贴 MinerU API Key';

  return (
    <main className="page settings-page">
      <PageHeader
        eyebrow="SETTINGS / 05"
        title="设置"
        description="配置 MinerU 解析方式与密钥；保存后下一次解析生效，无需重启服务。"
      />

      {error && <Alert tone="danger">{error}</Alert>}
      {notice && <Alert tone="info">{notice}</Alert>}

      <CardGrid>
        <Card
          span={8}
          eyebrow="PARSER / 01"
          title="MinerU 解析"
          description="本地、官方云或自建服务三选一；密钥只保存在本机数据目录，不会回显。"
        >
          <form
            className="settings-form"
            onSubmit={(event) => {
              event.preventDefault();
              void save();
            }}
          >
            <label className="field">
              <span>解析方式</span>
              <select value={mode} onChange={(event) => setMode(event.target.value as MineruMode)}>
                {MODE_OPTIONS.map((item) => (
                  <option key={item.value} value={item.value}>{item.label}</option>
                ))}
              </select>
            </label>
            <p className="hint">{modeHint}</p>

            {mode !== 'local' && (
              <TextField
                label="API Key"
                type="password"
                value={apiKey}
                placeholder={keyPlaceholder}
                autoComplete="new-password"
                onChange={(event) => setApiKey(event.target.value)}
              />
            )}

            {mode === 'selfhosted' && (
              <TextField
                label="服务地址"
                value={remoteUrl}
                placeholder="http://gpu-host:9000"
                onChange={(event) => setRemoteUrl(event.target.value)}
              />
            )}

            {mode !== 'local' && (
              <label className="field">
                <span>解析档位</span>
                <select
                  value={mode === 'cloud' ? 'standard' : tier}
                  disabled={mode === 'cloud'}
                  onChange={(event) => setTier(event.target.value)}
                >
                  {TIERS.map((item) => (
                    <option key={item} value={item}>{item}</option>
                  ))}
                </select>
              </label>
            )}

            <p className="hint">
              修改后仅影响之后的解析任务；正在运行的任务仍使用提交时的配置。
              官方云只支持 standard 档，密钥可在 mineru.net 控制台轮换。
            </p>

            <div className="form-actions">
              {settings?.api_key_set && mode !== 'local' && (
                <Button
                  variant="secondary"
                  disabled={busy}
                  onClick={() => void save(true)}
                >
                  清除密钥
                </Button>
              )}
              <Button type="submit" loading={busy}>保存设置</Button>
            </div>
          </form>
        </Card>

        <Card
          span={4}
          eyebrow="STATUS / 02"
          title="当前状态"
          description="配置保存在本机数据目录的 settings.json。"
        >
          <dl className="detail-list">
            <dt>解析方式</dt><dd>{MODE_OPTIONS.find((item) => item.value === settings?.mode)?.label ?? '—'}</dd>
            <dt>API Key</dt><dd>{settings?.api_key_set ? settings.api_key_hint : '未设置'}</dd>
            <dt>服务地址</dt><dd>{settings?.remote_url || '—'}</dd>
            <dt>档位</dt><dd>{settings?.tier ?? '—'}</dd>
          </dl>
          <p className="hint">
            官方云需要联网并消耗 mineru.net 额度；涉密资料请使用自建服务。
          </p>
        </Card>
      </CardGrid>
    </main>
  );
}
