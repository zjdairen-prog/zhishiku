import { existsSync } from 'node:fs';
import { chromium, expect, test } from '@playwright/test';
import { build } from 'vite';

// Prefer Playwright's browser. The Windows desktop installation also supports system Chrome.
if (process.platform === 'win32' && !existsSync(chromium.executablePath())) {
  test.use({ channel: 'chrome' });
}

test('离线打开生产构建时提示无法连接，不显示受保护的检索内容', async ({ page }) => {
  test.setTimeout(60_000);
  const result = await build({ logLevel: 'error', build: { write: false } });
  const assets = new Map<string, { body: Buffer | string; contentType: string }>();
  for (const bundle of Array.isArray(result) ? result : [result]) {
    if (!('output' in bundle)) throw new Error('需要一次性生产构建结果');
    for (const file of bundle.output) {
      const source = file.type === 'chunk' ? file.code : file.source;
      const body = typeof source === 'string' ? source : Buffer.from(source);
      const contentType = file.fileName.endsWith('.html') ? 'text/html; charset=utf-8'
        : file.fileName.endsWith('.css') ? 'text/css'
        : file.fileName.endsWith('.js') ? 'text/javascript' : 'application/octet-stream';
      assets.set('/' + file.fileName, { body, contentType });
    }
  }
  const origin = 'http://127.0.0.1:4173';
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  // Serve only the actual build. Never contact an existing server or forge a session.
  await page.route('**/*', (route) => {
    const request = route.request();
    const { origin: target, pathname } = new URL(request.url());
    const file = assets.get(pathname === '/search' ? '/index.html' : pathname);
    if (target === origin && file && request.method() === 'GET') {
      return route.fulfill(file);
    }
    return route.abort('connectionrefused');
  });
  await page.goto(origin + '/search');
  await expect(page.getByRole('alert')).toContainText('无法连接服务', { timeout: 15_000 });
  await expect(page.getByRole('heading', { name: '职业健康知识库' })).toBeVisible();
  await expect(page.getByLabel('账号')).toBeVisible();
  await expect(page.getByLabel('密码')).toBeVisible();
  await expect(page.getByRole('search')).toHaveCount(0);
  expect(errors).toEqual([]);
});
