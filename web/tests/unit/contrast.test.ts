import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const css = readFileSync(join(__dirname, '../../src/app/globals.css'), 'utf8');

function vars(selector: string): Record<string, string> {
  const start = css.indexOf(selector + ' {');
  assert.ok(start >= 0, `missing ${selector}`);
  const body = css.slice(start, css.indexOf('\n}', start));
  const out: Record<string, string> = {};
  for (const m of body.matchAll(/--([\w-]+):\s*(#[0-9a-fA-F]{6})\b/g)) out[m[1]] = m[2];
  return out;
}

const lum = (hex: string) => {
  const c = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
};
const ratio = (a: string, b: string) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };

const TEXT_PAIRS: Array<[string, string, number]> = [
  ['text', 'bg', 4.5], ['text', 'bg-elev', 4.5], ['text', 'bg-hover', 4.5], ['text', 'bg-active', 4.5], ['text', 'accent-bg', 4.5], ['text', 'hl', 4.5],
  ['text-dim', 'bg', 4.5], ['text-dim', 'bg-elev', 4.5], ['text-dim', 'bg-active', 4.5], ['text-dim', 'bg-sunken', 4.5], ['text-dim', 'code-bg', 4.5],
  ['text-faint', 'bg', 4.5], ['text-faint', 'bg-elev', 4.5], ['text-faint', 'bg-sunken', 4.5],
  ['accent', 'bg', 4.5], ['accent', 'bg-elev', 4.5], ['accent', 'accent-bg', 4.5],
  ['on-accent', 'accent', 4.5], ['on-accent', 'accent-strong', 4.5],
  ['ok', 'ok-bg', 4.5], ['warn', 'warn-bg', 4.5], ['bad', 'bad-bg', 4.5], ['busy', 'busy-bg', 4.5], ['bad', 'bg', 4.5], ['bad', 'bg-elev', 4.5],
  ['tok-kw', 'code-bg', 4.5], ['tok-str', 'code-bg', 4.5], ['tok-com', 'code-bg', 4.5], ['tok-num', 'code-bg', 4.5], ['tok-fn', 'code-bg', 4.5],
  ['tok-ty', 'code-bg', 4.5], ['tok-key', 'code-bg', 4.5], ['tok-tag', 'code-bg', 4.5], ['tok-attr', 'code-bg', 4.5],
  ['tok-kw', 'hl', 4.5], ['tok-com', 'hl', 4.5], ['tok-str', 'hl', 4.5],
  ['code-line', 'code-bg', 3],            // line numbers (decorative, non-essential)
  ['border-strong', 'bg', 1.5],           // control outlines should be visible against the page
];

for (const [name, selector] of [['dark', ':root'], ['light', "[data-theme='light']"]] as const) {
  test(`${name} theme: every text/background pair meets WCAG contrast`, () => {
    const v = vars(selector);
    const failures: string[] = [];
    for (const [fg, bg, min] of TEXT_PAIRS) {
      assert.ok(v[fg] && v[bg], `${name}: token missing: ${fg} or ${bg}`);
      const r = ratio(v[fg], v[bg]);
      if (r < min) failures.push(`${fg} ${v[fg]} on ${bg} ${v[bg]} = ${r.toFixed(2)}:1 (needs ${min})`);
    }
    assert.deepEqual(failures, []);
  });
}

test('both themes define exactly the same set of tokens', () => {
  const d = Object.keys(vars(':root')).sort();
  const l = Object.keys(vars("[data-theme='light']")).sort();
  const missing = d.filter((k) => !l.includes(k));
  // shadow/radius/font are non-colour tokens and live only in :root
  assert.deepEqual(missing.filter((k) => !['shadow', 'radius', 'radius-sm', 'font', 'mono'].includes(k)), []);
});
