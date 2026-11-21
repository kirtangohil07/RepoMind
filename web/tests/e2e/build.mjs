// Bundles the real screens + a hash-router shim into tests/e2e/dist (static files served by the dev server).
import { createRequire } from 'node:module';
import { mkdirSync, writeFileSync, rmSync } from 'node:fs';
import path, { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const web = resolve(here, '../..');
const require = createRequire(import.meta.url);
let esbuild;
try { esbuild = require('esbuild'); } catch {
  const g = process.env.ESBUILD_PATH || '/home/claude/.npm-global/lib/node_modules/tsx/node_modules/esbuild';
  esbuild = require(g);
}

export async function build({ apiUrl }) {
  const dist = join(here, 'dist');
  rmSync(dist, { recursive: true, force: true });
  mkdirSync(dist, { recursive: true });
  const resolveAt = {
    name: 'repomind-aliases',
    setup(b) {
      b.onResolve({ filter: /^@\/lib\/nav$/ }, () => ({ path: join(here, 'harness/nav.tsx') }));
      b.onResolve({ filter: /^@\// }, (args) => b.resolve('./' + args.path.slice(2), { resolveDir: join(web, 'src'), kind: args.kind }));
    },
  };
  const result = await esbuild.build({
    entryPoints: [join(here, 'harness/main.tsx')], bundle: true, outdir: dist, format: 'iife', platform: 'browser', target: 'es2020',
    jsx: 'automatic', sourcemap: 'inline', logLevel: 'warning', plugins: [resolveAt], nodePaths: (process.env.NODE_PATH || '').split(path.delimiter).filter(Boolean),
    define: { 'process.env.NODE_ENV': '"development"', 'process.env.NEXT_PUBLIC_API_URL': JSON.stringify(apiUrl) },
    loader: { '.css': 'css' },
  });
  writeFileSync(join(dist, 'index.html'), `<!doctype html><html lang="en" data-theme="dark"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>RepoMind</title><link rel="stylesheet" href="/main.css"></head><body><a class="skip-link" href="#main">Skip to content</a><div id="root"></div><script src="/main.js"></script><script>/* hash-router harness only: a plain #main anchor would change the route, so emulate in-page anchor behaviour */document.addEventListener('click',function(e){var a=e.target.closest&&e.target.closest('a.skip-link');if(!a)return;e.preventDefault();var m=document.getElementById('main');if(m){m.setAttribute('tabindex','-1');m.focus();}});</script></body></html>`);
  return result;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  await build({ apiUrl: process.env.API_URL || 'http://127.0.0.1:8000' });
  console.log('built tests/e2e/dist');
}
