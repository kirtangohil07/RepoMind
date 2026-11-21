// Shared helpers for the browser tests: start the Python dev server, launch Chromium, a tiny test runner.
import { createRequire } from 'node:module';
import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { mkdirSync } from 'node:fs';
import { build } from './build.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const repo = resolve(here, '../../..');
const require = createRequire(import.meta.url);

export function loadPlaywright() {
  try { return require('playwright'); } catch { return require(process.env.PLAYWRIGHT_PATH || '/home/claude/.npm-global/lib/node_modules/playwright'); }
}
export const freePort = () => new Promise((res) => { const s = createServer().listen(0, () => { const p = s.address().port; s.close(() => res(p)); }); });

export async function startServer({ indexDelay = 0.25, tokenDelay = 0.012 } = {}) {
  const port = await freePort();
  await build({ apiUrl: `http://127.0.0.1:${port}` });
  const proc = spawn('python3', ['-m', 'tests.devserver', '--port', String(port), '--static', join(here, 'dist'), '--index-delay', String(indexDelay), '--token-delay', String(tokenDelay)],
    { cwd: join(repo, 'shared'), stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' } });
  let log = '';
  proc.stderr.on('data', (d) => { log += d; });
  await new Promise((res, rej) => {
    proc.stdout.on('data', (d) => { if (String(d).includes('dev server on')) res(); });
    proc.on('exit', (c) => rej(new Error(`dev server exited (${c}): ${log}`)));
    setTimeout(() => rej(new Error('dev server did not start: ' + log)), 15000);
  });
  return { port, url: `http://127.0.0.1:${port}`, stop: () => proc.kill(), log: () => log };
}

export async function launch() {
  process.env.PLAYWRIGHT_BROWSERS_PATH ||= '/opt/pw-browsers';
  const { chromium } = loadPlaywright();
  return chromium.launch();
}

export const shots = join(here, 'screenshots');
mkdirSync(shots, { recursive: true });

export function runner() {
  const results = [];
  return {
    async test(name, fn) {
      const t0 = Date.now();
      try { await fn(); results.push({ name, ok: true, ms: Date.now() - t0 }); console.log(`  ok   ${name} (${Date.now() - t0}ms)`); }
      catch (e) { results.push({ name, ok: false, error: e }); console.log(`  FAIL ${name}\n       ${String(e.message || e).split('\n').slice(0, 6).join('\n       ')}`); }
    },
    summary() {
      const failed = results.filter((r) => !r.ok);
      console.log(`\n${results.length - failed.length}/${results.length} passed`);
      return failed.length;
    },
  };
}
