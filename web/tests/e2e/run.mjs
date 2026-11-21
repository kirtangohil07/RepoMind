// Browser end-to-end tests: the real screens in Chromium against the real service layer (shared/tests/devserver.py).
import assert from 'node:assert/strict';
import { join } from 'node:path';
import { launch, runner, shots, startServer } from './lib.mjs';

const only = process.argv[2];
const server = await startServer({ indexDelay: 0.2 });
const browser = await launch();
const { test: rawTest, summary } = runner();
const errors = [];
const test = (name, fn) => (only && !name.toLowerCase().includes(only.toLowerCase()) ? Promise.resolve() : rawTest(name, fn));

async function newPage(opts = {}) {
  const ctx = await browser.newContext({ viewport: { width: 1360, height: 860 }, ...opts });
  const page = await ctx.newPage();
  page.setDefaultTimeout(8000);
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) errors.push(`console.error: ${m.text()}`); });
  return page;
}
const shot = (page, name) => page.screenshot({ path: join(shots, name + '.png') });
const go = (page, hash) => page.goto(server.url + '/#' + hash);
const send = async (page, text) => { await page.locator('#composer').fill(text); await page.getByRole('button', { name: 'Send message' }).click(); };
const lastAnswer = (page) => page.locator('article.msg-ai').last();
const waitIdle = (page, t = 15000) => page.getByRole('button', { name: 'Send message' }).waitFor({ state: 'visible', timeout: t });
const answered = async (page) => { await page.locator('article.msg-ai[data-status="complete"]').last().waitFor({ timeout: 15000 }); };

let repoId = null;
const page = await newPage();

try {
  // =============================================================== indexing flow
  console.log('\nAutomated mode: URL -> progress -> ready');
  await test('submitting a URL shows live indexing progress, then the workspace', async () => {
    await go(page, '/');
    await page.getByLabel('GitHub repository URL').fill('https://github.com/demo/shop');
    await page.getByRole('button', { name: 'Analyze a GitHub Repository' }).click();
    await page.getByRole('progressbar', { name: 'Overall progress' }).waitFor();
    repoId = page.url().split('/repos/')[1];
    assert.ok(repoId, 'navigated to the repository page');
    const seen = new Set();
    let sawRunning = false;
    for (let i = 0; i < 80; i++) {
      const v = Number(await page.getByRole('progressbar', { name: 'Overall progress' }).getAttribute('aria-valuenow').catch(() => null));
      if (!Number.isNaN(v)) seen.add(v);
      if (await page.locator('.steps-list li.step-running').count()) sawRunning = true;
      if (i === 3) await shot(page, 'indexing-progress');
      if (await page.locator('#composer').count()) break;
      await page.waitForTimeout(100);
    }
    await page.locator('#composer').waitFor({ timeout: 15000 });
    assert.ok(seen.size >= 2, `progress changed over time (${[...seen].join(',')})`);
    assert.ok(sawRunning, 'a step was shown as running');
  });

  await test('the workspace shows three panes with the repository facts', async () => {
    await page.getByRole('heading', { name: 'Ask anything about shop' }).waitFor();
    await page.getByRole('tree', { name: 'Repository files' }).waitFor();
    assert.ok((await page.getByText('Ready', { exact: true }).count()) >= 1);
    assert.ok((await page.locator('.ws-bar').innerText()).match(/FastAPI|Next\.js/), 'frameworks detected');
    assert.ok((await page.locator('.suggest button').count()) >= 5);
    await shot(page, 'workspace-empty');
  });

  // =============================================================== explorer
  console.log('\nExplorer');
  await test('file tree: expand folders, open a file, syntax-highlighted source with line numbers', async () => {
    const tree = page.getByRole('tree', { name: 'Repository files' });
    await tree.getByRole('treeitem', { name: /^api/ }).first().waitFor();
    await tree.getByRole('treeitem', { name: /app\s*\d*$/ }).first().click().catch(() => undefined);
    // navigate down by clicking the folders until auth.py is visible
    for (const name of ['app', 'services']) {
      const item = tree.locator(`[role=treeitem][data-dir="1"][data-path$="${name}"]`).first();
      if ((await item.getAttribute('aria-expanded')) === 'false') await item.click();
    }
    await tree.locator('[data-path="api/app/services/auth.py"]').click();
    await page.getByRole('tab', { name: 'File', exact: true }).waitFor();
    await page.locator('.code-view').waitFor();
    assert.ok((await page.locator('.fv-path').innerText()).includes('api/app/services/auth.py'));
    assert.ok((await page.locator('.code-line').count()) > 10);
    assert.ok((await page.locator('.code-view .t-kw').count()) > 0, 'keywords are highlighted');
    assert.ok((await page.locator('.code-view .t-str').count()) > 0, 'strings are highlighted');
    assert.equal((await page.locator('.code-line .ln').first().innerText()).trim(), '1');
    await page.locator('.symbol-list summary').first().click();
    assert.ok((await page.locator('.symbol-list button').count()) >= 3, 'symbol outline lists functions');
    await shot(page, 'file-viewer');
  });

  await test('symbol outline highlights and scrolls to the symbol; imports link to other files', async () => {
    await page.locator('.symbol-list button', { hasText: 'verify_token' }).click();
    assert.ok((await page.locator('.code-line.hl').count()) >= 1);
    await page.locator('.symbol-list summary', { hasText: 'Imports' }).click();
    await page.locator('.symbol-list .detail-list button', { hasText: 'api/app/db.py' }).click();
    await page.locator('.fv-path', { hasText: 'api/app/db.py' }).waitFor();
  });

  await test('file search filters the tree; unknown query shows an empty state', async () => {
    await page.locator('#file-filter').fill('auth');
    await page.locator('.search-hit', { hasText: 'api/app/middleware/auth.py' }).waitFor();
    assert.ok((await page.locator('.search-hit').count()) >= 2);
    await page.locator('#file-filter').fill('zzzzqqq');
    await page.getByText('No files match').waitFor();
    await page.locator('#file-filter').fill('');
    await page.getByRole('tree', { name: 'Repository files' }).waitFor();
  });

  await test('Ctrl+K opens the file palette: type, arrow, Enter opens the file', async () => {
    await page.locator('body').click({ position: { x: 5, y: 300 } });
    await page.keyboard.press('Control+k');
    const dialog = page.getByRole('dialog', { name: 'Open file' });
    await dialog.waitFor();
    await page.locator('#palette-input').fill('main');
    await dialog.locator('[role=option]').first().waitFor();
    await page.keyboard.press('Enter');
    await dialog.waitFor({ state: 'detached' });
    await page.locator('.fv-path', { hasText: 'main.py' }).waitFor();
  });

  // =============================================================== chat
  console.log('\nChat');
  await test('a question streams in, with markdown, highlighted code, citations and relevant files', async () => {
    await send(page, 'Where is the token generated?');
    await page.locator('article.msg-ai').last().waitFor();
    await page.getByText('Searching the repository').or(page.locator('.caret')).first().waitFor({ timeout: 5000 }).catch(() => undefined);
    // while streaming: the text grows and the Stop button replaces Send
    await page.getByRole('button', { name: 'Stop generating' }).waitFor();
    const a = (await lastAnswer(page).locator('.prose').innerText().catch(() => '')).length;
    await page.waitForTimeout(250);
    const b = (await lastAnswer(page).locator('.prose').innerText().catch(() => '')).length;
    assert.ok(b > a, `answer grew while streaming (${a} -> ${b})`);
    await answered(page);
    await waitIdle(page);
    const ans = lastAnswer(page);
    assert.ok((await ans.locator('.codeblock').count()) >= 1, 'code block rendered');
    assert.ok((await ans.locator('.codeblock .t-kw').count()) > 0, 'code block highlighted');
    assert.ok((await ans.locator('.cite').count()) >= 1, 'citation chips');
    assert.ok((await ans.locator('.refs .ref').count()) >= 1, 'relevant files list');
    assert.match(await ans.locator('.refs').innerText(), /api\/app\/services\/auth\.py:\d+-\d+/);
    assert.ok((await page.getByRole('tab', { name: /Sources \(\d+\)/ }).count()) === 1);
    await shot(page, 'chat-answer');
  });

  await test('clicking a citation opens the cited lines, highlighted, in the file viewer', async () => {
    await lastAnswer(page).locator('.cite').first().click();
    await page.getByRole('tab', { name: 'File', exact: true }).waitFor();
    await page.locator('.code-line.hl').first().waitFor();
    assert.ok((await page.locator('.code-line.hl').count()) >= 3);
    const box = await page.locator('.code-line.hl').first().boundingBox();
    const view = await page.locator('.code-view').boundingBox();
    assert.ok(box && view && box.y >= view.y - 2 && box.y <= view.y + view.height, 'cited range scrolled into view');
    await shot(page, 'citation-opened');
  });

  await test('clicking a relevant-file entry and the Sources tab also open code', async () => {
    await page.getByRole('tab', { name: /Sources/ }).click();
    const first = page.locator('.source-item').first();
    await first.waitFor();
    assert.ok((await page.locator('.source-item').count()) >= 1);
    await first.click();
    await page.locator('.code-line.hl').first().waitFor();
    await lastAnswer(page).locator('.refs .ref').first().click();
    await page.locator('.code-line.hl').first().waitFor();
  });

  await test('follow-up question keeps the conversation; reload restores it', async () => {
    await send(page, 'And where is that token verified?');
    await answered(page);
    await waitIdle(page);
    assert.equal(await page.locator('article.msg-ai').count(), 2);
    assert.equal(await page.locator('.msg-user').count(), 2);
    await page.reload();
    await page.locator('article.msg-ai').nth(1).waitFor();
    assert.equal(await page.locator('.msg-user').count(), 2, 'history restored after reload');
    const opts = await page.locator('#conv-select option').allInnerTexts();
    assert.ok(opts.length >= 2 && /token/i.test(opts[1]), `conversation listed: ${opts.join(' | ')}`);
  });

  await test('regenerate replaces the latest answer without duplicating the question', async () => {
    const before = await lastAnswer(page).locator('.prose').innerText();
    await lastAnswer(page).getByRole('button', { name: 'Regenerate' }).click();
    await answered(page);
    await waitIdle(page);
    assert.equal(await page.locator('article.msg-ai').count(), 2);
    assert.equal(await page.locator('.msg-user').count(), 2);
    assert.ok((await lastAnswer(page).locator('.prose').innerText()).length > 20);
    void before;
  });

  await test('stop generation keeps the partial answer, marks it Stopped and persists it', async () => {
    await send(page, 'SLOW explain the authenticate function');
    await page.getByRole('button', { name: 'Stop generating' }).waitFor();
    await page.waitForFunction(() => (document.querySelectorAll('article.msg-ai')[2]?.querySelector('.prose')?.textContent || '').length > 15);
    await page.getByRole('button', { name: 'Stop generating' }).click();
    await page.locator('article.msg-ai[data-status="stopped"]').waitFor();
    await page.getByRole('button', { name: 'Send message' }).waitFor({ state: 'visible' });
    assert.ok((await lastAnswer(page).locator('.badge', { hasText: 'Stopped' }).count()) === 1);
    const partial = await lastAnswer(page).locator('.prose').innerText();
    assert.ok(partial.length > 10);
    await page.waitForTimeout(400);
    await page.reload();
    await page.locator('article.msg-ai[data-status="stopped"]').waitFor();
    assert.ok((await lastAnswer(page).locator('.prose').innerText()).length >= 10, 'partial text was saved on the server');
    await shot(page, 'chat-stopped');
  });

  await test('Escape also stops generation', async () => {
    await send(page, 'SLOW how does login work');
    await page.getByRole('button', { name: 'Stop generating' }).waitFor();
    await page.locator('body').click({ position: { x: 5, y: 300 } });
    await page.keyboard.press('Escape');
    await page.locator('article.msg-ai[data-status="stopped"]').nth(1).waitFor();
  });

  await test('a provider error mid-answer keeps the partial text and offers Try again', async () => {
    await send(page, 'ERROR show the login route');
    await page.locator('article.msg-ai[data-status="error"]').waitFor({ timeout: 15000 });
    const banner = lastAnswer(page).getByRole('alert');
    await banner.waitFor();
    assert.match(await banner.innerText(), /interrupted/i);
    assert.match(await banner.innerText(), /failed on purpose/);
    assert.ok((await lastAnswer(page).locator('.prose').innerText()).length > 5, 'partial answer kept');
    await lastAnswer(page).getByRole('button', { name: 'Try again' }).waitFor();
    await shot(page, 'chat-error');
  });

  await test('hallucinated file paths and dead citation markers are flagged / removed', async () => {
    await send(page, 'GHOST BADCITE explain login');
    await answered(page);
    await waitIdle(page);
    const ans = lastAnswer(page);
    assert.match(await ans.innerText(), /does not exist in the repository/);
    assert.ok(!(await ans.locator('.prose').innerText()).includes('[S99]'), 'unknown [S99] marker removed');
  });

  await test('"/" focuses the composer; "?" opens shortcuts; Escape closes; focus returns', async () => {
    await page.locator('body').click({ position: { x: 5, y: 300 } });
    await page.keyboard.press('/');
    assert.equal(await page.evaluate(() => document.activeElement?.id), 'composer');
    await page.locator('body').click({ position: { x: 5, y: 300 } });
    await page.keyboard.press('?');
    const d = page.getByRole('dialog', { name: 'Keyboard shortcuts' });
    await d.waitFor();
    await page.keyboard.press('Tab'); await page.keyboard.press('Tab'); await page.keyboard.press('Tab');
    assert.ok(await page.evaluate(() => !!document.activeElement?.closest('[role=dialog]')), 'focus stays trapped in the dialog');
    await page.keyboard.press('Escape');
    await d.waitFor({ state: 'detached' });
  });

  await test('Ask AI about a file attaches it as context; selection attaches exact lines', async () => {
    await page.getByRole('tab', { name: 'File', exact: true }).click();
    await page.locator('#file-filter').fill('routers/users');
    await page.locator('.search-hit').first().click();
    await page.locator('.fv-path', { hasText: 'users.py' }).waitFor();
    await page.getByRole('button', { name: 'Ask AI about this file' }).click();
    const chip = page.locator('.ctx-chip');
    await chip.waitFor();
    assert.match(await chip.innerText(), /routers\/users\.py/);
    assert.match(await page.locator('#composer').inputValue(), /users\.py/);
    await chip.getByRole('button', { name: 'Remove attached context' }).click();
    assert.equal(await page.locator('.ctx-chip').count(), 0);
    // select a few lines by dragging over them
    await page.locator('.code-line[data-line="6"] .lc').scrollIntoViewIfNeeded();
    const a = await page.locator('.code-line[data-line="6"] .lc').boundingBox();
    const b = await page.locator('.code-line[data-line="9"] .lc').boundingBox();
    await page.mouse.move(a.x + 2, a.y + a.height / 2);
    await page.mouse.down(); await page.mouse.move(b.x + 120, b.y + b.height / 2, { steps: 6 }); await page.mouse.up();
    const ask = page.getByRole('button', { name: /Ask about lines 6/ });
    await ask.waitFor();
    await ask.click();
    assert.match(await page.locator('.ctx-chip').innerText(), /users\.py:6-\d+/);
    await send(page, 'What does this code do?');
    await answered(page);
    await waitIdle(page);
    assert.match(await lastAnswer(page).innerText(), /users\.py/);
  });

  // =============================================================== architecture
  console.log('\nArchitecture');
  await test('architecture tab shows the diagram; selecting a component lists key files', async () => {
    await page.getByRole('tab', { name: 'Architecture' }).click();
    await page.locator('.arch-svg').waitFor();
    assert.ok((await page.locator('.arch-node').count()) >= 5);
    await page.locator('.arch-node', { hasText: 'Services' }).click();
    await page.locator('.detail-list a', { hasText: 'auth.py' }).waitFor();
  });

  await test('full architecture page: inspect a component, keyboard activation, open a file from it', async () => {
    await go(page, `/repos/${repoId}/architecture`);
    await page.locator('.arch-svg').waitFor();
    await shot(page, 'architecture');
    const node = page.getByRole('button', { name: /Services, \d+ files?/ });
    await node.focus();
    await page.keyboard.press('Enter');
    await page.getByRole('heading', { name: 'Services' }).waitFor();
    assert.equal(await node.getAttribute('aria-pressed'), 'true');
    assert.ok((await page.locator('aside .detail-list button', { hasText: 'api/app/services/auth.py' }).count()) >= 1);
    assert.match(await page.locator('aside').innerText(), /Depends on/);
    assert.match(await page.locator('aside').innerText(), /Used by/);
    assert.ok((await page.locator('.sr-only li').count()) >= 3, 'text alternative lists the connections');
    await page.locator('aside .detail-list button', { hasText: 'api/app/services/auth.py' }).first().click();
    await page.locator('.fv-path', { hasText: 'auth.py' }).waitFor();
  });

  // =============================================================== dashboard
  console.log('\nDashboard');
  await test('dashboard card shows status, commit, languages, frameworks and actions', async () => {
    await go(page, '/repos');
    const card = page.locator('article.repo-card[aria-label="demo/shop"]');
    await card.waitFor();
    assert.match(await card.innerText(), /demo\s*\/\s*shop/);
    assert.match(await card.innerText(), /Ready/);
    assert.match(await card.innerText(), /c0ffee1/);
    assert.ok((await card.locator('.lang-bar span').count()) >= 1);
    assert.ok((await card.locator('.chip').count()) >= 1);
    assert.ok((await card.getByRole('link', { name: /Open/ }).count()) === 1);
    await shot(page, 'dashboard');
  });

  await test('filter narrows the list; re-index runs and returns to Ready', async () => {
    await page.getByLabel('Filter repositories').fill('nomatch-xyz');
    await page.getByText('No repositories match').waitFor();
    await page.getByLabel('Filter repositories').fill('shop');
    await page.locator('article.repo-card[aria-label="demo/shop"]').waitFor();
    await page.getByRole('button', { name: 'Re-index demo/shop' }).click();
    await page.getByText(/Re-indexing demo\/shop|already running/).first().waitFor();
    await page.locator('article.repo-card[aria-label="demo/shop"]').getByText('Ready', { exact: true }).waitFor({ timeout: 15000 });
  });

  // =============================================================== manual mode
  console.log('\nManual mode');
  await test('manual wizard: filter -> scan preview -> chunking -> embeddings -> index -> architecture -> chat', async () => {
    const p2 = await newPage();
    await go(p2, '/');
    await p2.getByLabel('GitHub repository URL').fill('github.com/acme/widgets');
    await p2.getByRole('button', { name: 'Try manually' }).click();
    await p2.getByRole('heading', { name: 'Manual setup' }).waitFor();
    assert.equal(await p2.locator('.stepper button').count(), 7);
    assert.equal(await p2.locator('.stepper button:not([disabled])').count(), 1, 'later steps are locked until reached');
    await p2.getByRole('button', { name: 'Continue' }).click();
    // exclude the web folder, scan, and look at the preview
    const dirs = p2.getByLabel('Ignored directories');
    await dirs.fill((await dirs.inputValue()) + '\nweb');
    await p2.getByRole('button', { name: 'Scan & preview' }).click();
    await p2.getByText('files will be indexed').waitFor({ timeout: 15000 });
    const body = await p2.locator('section.card').innerText();
    assert.match(body, /Secret \/ credentials file|Ignored directory/);
    assert.ok(!(await p2.locator('.file-table div', { hasText: 'web/src' }).count()), 'excluded folder is absent from the preview');
    await shot(p2, 'setup-filtering');
    await p2.getByRole('button', { name: 'Continue' }).click();
    await p2.getByLabel('Maximum chunk size (characters)').fill('900');
    await p2.getByRole('button', { name: 'Re-scan with these settings' }).click();
    await p2.getByText('estimated chunks').waitFor({ timeout: 15000 });
    await p2.getByRole('button', { name: 'Continue' }).click();
    await p2.getByText('Offline lexical embeddings').waitFor();
    await shot(p2, 'setup-embeddings');
    await p2.getByRole('button', { name: 'Continue' }).click();
    await p2.getByRole('button', { name: 'Start indexing' }).click();
    await p2.getByRole('progressbar', { name: 'Overall progress' }).waitFor();
    await p2.getByRole('heading', { name: 'Repository ready' }).waitFor({ timeout: 20000 });
    await p2.getByRole('button', { name: 'Continue' }).click();
    await p2.locator('.arch-svg').waitFor();
    await p2.getByRole('button', { name: 'Continue' }).click();
    await p2.getByRole('button', { name: 'Open the workspace' }).click();
    await p2.locator('#composer').waitFor({ timeout: 10000 });
    // the chosen filter really applied: no web/ files in the index
    await p2.locator('#file-filter').fill('web/');
    await p2.getByText('No files match').waitFor();
    await p2.context().close();
  });

  // =============================================================== themes, responsive, a11y
  console.log('\nTheme, responsive, accessibility');
  await test('theme toggle switches to light, persists across reloads, and renders the workspace', async () => {
    await go(page, `/repos/${repoId}`);
    await page.locator('#composer').waitFor();
    await page.getByRole('button', { name: /Switch to light theme/ }).click();
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'light');
    assert.equal(await page.evaluate(() => localStorage.getItem('repomind-theme')), 'light');
    await shot(page, 'workspace-light');
    await page.getByRole('button', { name: /Switch to dark theme/ }).click();
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), 'dark');
  });

  await test('mobile layout: tabs switch between Files, Chat and Context', async () => {
    const m = await newPage({ viewport: { width: 420, height: 860 } });
    await go(m, `/repos/${repoId}`);
    await m.locator('#composer').waitFor();
    const tabs = m.getByRole('tablist', { name: 'Workspace panels' });
    await tabs.waitFor();
    assert.ok(await m.locator('.pane-center').isVisible());
    assert.ok(!(await m.locator('.pane-left').isVisible()));
    await tabs.getByRole('tab', { name: 'Files' }).click();
    assert.ok(await m.locator('.pane-left').isVisible());
    await m.getByRole('tree').locator('[role=treeitem]').first().waitFor();
    await tabs.getByRole('tab', { name: 'Chat' }).click();
    await shot(m, 'workspace-mobile');
    const overflow = await m.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert.ok(overflow <= 1, `no horizontal page scroll on mobile (${overflow}px)`);
    await m.context().close();
  });

  await test('keyboard: skip link works and the file tree supports arrow-key navigation', async () => {
    const k = await newPage();
    await go(k, `/repos/${repoId}`);
    await k.locator('#composer').waitFor();
    await k.evaluate(() => (document.activeElement instanceof HTMLElement ? document.activeElement.blur() : null));
    await k.keyboard.press('Tab');
    assert.equal(await k.evaluate(() => document.activeElement?.className), 'skip-link', 'the skip link is the first tab stop');
    await k.keyboard.press('Enter');
    await k.waitForTimeout(100);
    assert.equal(await k.evaluate(() => document.activeElement?.id), 'main', 'activating the skip link moves focus to the main landmark');
    const tree = k.getByRole('tree', { name: 'Repository files' });
    const first = tree.locator('[role=treeitem]').first();
    await first.focus();
    await k.keyboard.press('ArrowDown');
    const p1 = await k.evaluate(() => document.activeElement?.getAttribute('data-path'));
    assert.ok(p1, 'ArrowDown moved focus to another row');
    await k.keyboard.press('ArrowRight');
    await k.keyboard.press('ArrowUp');
    await k.keyboard.press('Home');
    assert.equal(await k.evaluate(() => document.activeElement?.getAttribute('data-path')), await first.getAttribute('data-path'));
    await k.context().close();
  });

  await test('accessibility: landmarks, named controls, labelled inputs, no duplicate ids', async () => {
    for (const hash of ['/', '/repos', `/repos/${repoId}`, `/repos/${repoId}/architecture`]) {
      await go(page, hash);
      await page.waitForTimeout(700);
      const report = await page.evaluate(() => {
        const out = [];
        const name = (el) => (el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') && document.getElementById(el.getAttribute('aria-labelledby'))?.textContent || el.textContent || el.getAttribute('title') || '').trim();
        document.querySelectorAll('button, a[href], [role=button], [role=tab], [role=treeitem], [role=option]').forEach((el) => { if (!name(el)) out.push(`unnamed ${el.tagName.toLowerCase()}.${el.className}`); });
        document.querySelectorAll('input:not([type=hidden]), textarea, select').forEach((el) => {
          const labelled = el.id && document.querySelector(`label[for="${el.id}"]`) || el.getAttribute('aria-label') || el.closest('label');
          if (!labelled) out.push(`unlabelled input#${el.id}`);
        });
        const ids = [...document.querySelectorAll('[id]')].map((e) => e.id); const dup = ids.filter((x, i) => ids.indexOf(x) !== i);
        if (dup.length) out.push('duplicate ids: ' + [...new Set(dup)].join(','));
        if (!document.querySelector('main')) out.push('no <main> landmark');
        if (!document.querySelector('header')) out.push('no <header> landmark');
        if (document.querySelectorAll('h1').length > 1) out.push('multiple h1');
        document.querySelectorAll('svg').forEach((s) => { if (!s.closest('[role=group],[role=button]') && s.getAttribute('aria-hidden') !== 'true' && !s.getAttribute('aria-label')) out.push('svg without aria-hidden/label'); });
        return out;
      });
      assert.deepEqual(report, [], `${hash}: ${report.join('; ')}`);
    }
  });

  // =============================================================== failures & security
  console.log('\nFailure modes and security');
  await test('API unreachable: clear error with Retry, no crash', async () => {
    const f = await newPage();
    await f.route('**/api/repositories', (r) => r.abort());
    await go(f, '/repos');
    await f.getByRole('alert').filter({ hasText: /Could not load your repositories/ }).waitFor();
    assert.match(await f.getByRole('alert').innerText(), /Cannot reach the RepoMind API/);
    await f.unroute('**/api/repositories');
    await f.getByRole('button', { name: 'Retry' }).click();
    await f.locator('article.repo-card').first().waitFor();
    await f.context().close();
  });

  await test('chat rate limit (429): friendly message with retry delay; Retry re-sends the question', async () => {
    const f = await newPage();
    let blocked = true;
    await f.route('**/chat', (r) => (blocked ? (blocked = false, r.fulfill({ status: 429, contentType: 'application/json', body: JSON.stringify({ error: { code: 'rate_limited', message: 'Too many requests. Try again in 7 seconds.', details: { retry_after: 7 } } }) })) : r.continue()));
    await go(f, `/repos/${repoId}`);
    await f.locator('#composer').waitFor();
    await f.evaluate((id) => localStorage.removeItem(`repomind:conv:${id}`), repoId);
    await f.reload();
    await f.locator('#composer').waitFor();
    await send(f, 'How does login work?');
    const alert = f.getByRole('alert').filter({ hasText: 'Slow down a little' });
    await alert.waitFor();
    assert.match(await alert.innerText(), /Try again in 7s/);
    assert.equal(await f.locator('.msg-user').count(), 0, 'failed question is not left in the log');
    await alert.getByRole('button', { name: 'Retry' }).click();
    await f.locator('article.msg-ai[data-status="complete"]').waitFor({ timeout: 15000 });
    assert.equal(await f.locator('.msg-user').count(), 1, 'retry did not duplicate the question');
    await f.context().close();
  });

  await test('stream dropped before completion: shown as an interrupted answer, not a hang', async () => {
    const f = await newPage();
    await f.route('**/chat', (r) => r.fulfill({ status: 200, contentType: 'text/event-stream', body:
      'event: meta\ndata: {"conversation_id":"11111111-1111-1111-1111-111111111111","user_message_id":"u","assistant_message_id":"a","intent":"qa","model":"m","provider":"p","generative":true,"warnings":[]}\n\nevent: delta\ndata: {"text":"Half an ans"}\n\n' }));
    await go(f, `/repos/${repoId}`);
    await f.locator('#composer').waitFor();
    await send(f, 'anything');
    await f.locator('article.msg-ai[data-status="error"]').waitFor();
    assert.match(await f.locator('article.msg-ai').innerText(), /connection was lost/);
    assert.match(await f.locator('article.msg-ai .prose').innerText(), /Half an ans/);
    await f.context().close();
  });

  await test('XSS: malicious markdown in an answer renders as inert text', async () => {
    const f = await newPage();
    const evil = ['Click [me](javascript:window.__xss=1) or [data](data:text/html;base64,PHNjcmlwdD4=)', '', '<img src=x onerror="window.__xss=1"> <script>window.__xss=1</script>', '',
      '`<svg onload=window.__xss=1>` and **bold** [S1]', '', '[ok link](https://example.com/page)'].join('\n');
    const frames = [{ event: 'meta', data: { conversation_id: '22222222-2222-2222-2222-222222222222', user_message_id: 'u2', assistant_message_id: 'a2', intent: 'qa', model: 'm', provider: 'p', generative: true, warnings: [] } },
      { event: 'sources', data: { count: 0, degraded: false, sources: [] } }, { event: 'delta', data: { text: evil } },
      { event: 'citations', data: { citations: [], unknown_ids: [], unverified_paths: [], answer: null } }, { event: 'done', data: { message_id: 'a2', latency_ms: 1, warnings: [], usage: { input_tokens: 1, output_tokens: 1 } } }];
    await f.route('**/chat', (r) => r.fulfill({ status: 200, contentType: 'text/event-stream', body: frames.map((x) => `event: ${x.event}\ndata: ${JSON.stringify(x.data)}\n\n`).join('') }));
    await go(f, `/repos/${repoId}`);
    await f.locator('#composer').waitFor();
    await send(f, 'xss please');
    await f.locator('article.msg-ai[data-status="complete"]').waitFor();
    const prose = f.locator('article.msg-ai .prose');
    assert.equal(await prose.locator('img, script, svg, iframe').count(), 0, 'no injected elements');
    const hrefs = await prose.locator('a').evaluateAll((as) => as.map((a) => a.getAttribute('href')));
    assert.deepEqual(hrefs, ['https://example.com/page'], 'only the safe link survives');
    assert.match(await prose.innerText(), /<img src=x onerror=/, 'the markup is shown as text');
    assert.equal(await f.evaluate(() => window.__xss), undefined, 'no script ran');
    assert.equal(await prose.locator('a').first().getAttribute('rel'), 'noopener noreferrer nofollow');
    await f.context().close();
  });

  await test('deleting a repository asks for confirmation (Escape cancels), then removes it', async () => {
    await go(page, '/repos');
    await page.locator('article.repo-card[aria-label="demo/shop"]').waitFor();
    const del = page.getByRole('button', { name: 'Delete demo/shop' });
    await del.click();
    const dlg = page.getByRole('dialog', { name: 'Delete repository?' });
    await dlg.waitFor();
    await page.keyboard.press('Escape');
    await dlg.waitFor({ state: 'detached' });
    assert.equal(await page.evaluate(() => document.activeElement?.getAttribute('aria-label')), 'Delete demo/shop', 'focus returns to the trigger');
    await del.click();
    await dlg.getByRole('button', { name: 'Delete' }).click();
    await page.getByText('Deleted demo/shop').waitFor();
    await page.locator('article.repo-card[aria-label="demo/shop"]').waitFor({ state: 'detached' });
    assert.equal(await page.locator('article.repo-card[aria-label="acme/widgets"]').count(), 1, 'other repositories are untouched');
  });
} finally {
  await browser.close();
  server.stop();
}
const failed = summary();
if (errors.length) console.log('\nBrowser errors:\n' + [...new Set(errors)].join('\n'));
process.exit(failed || errors.length ? 1 : 0);
