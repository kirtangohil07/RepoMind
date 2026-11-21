import test from 'node:test';
import assert from 'node:assert/strict';
import { inlineText, parseInline, parseMarkdown, safeUrl, type Block, type Inline } from '../../src/lib/markdown';
import { highlight, resolveLanguage } from '../../src/lib/highlight';

const text = (b: Block) => (b.t === 'p' || b.t === 'heading' ? inlineText(b.c) : '');
const kinds = (nodes: Inline[]) => nodes.map((n) => n.t);

test('blocks: headings, paragraphs, hr, quotes', () => {
  const b = parseMarkdown('# Title\n\nSome *text*\nacross lines.\n\n---\n\n> quoted **bold**\n> more\n\n### Sub ###');
  assert.deepEqual(b.map((x) => x.t), ['heading', 'p', 'hr', 'quote', 'heading']);
  assert.equal(text(b[0]), 'Title');
  assert.equal(text(b[1]), 'Some text across lines.');
  assert.equal((b[4] as any).level, 3);
  assert.equal(text(b[4]), 'Sub');
  assert.equal(((b[3] as any).c[0] as any).t, 'p');
});

test('lists: nesting, ordered start, loose items and fenced code inside an item', () => {
  const b = parseMarkdown('1. First\n2. Second\n   - nested a\n   - nested b\n3. Third\n\n- x\n- y');
  const ol = b[0] as Extract<Block, { t: 'list' }>;
  assert.deepEqual([ol.ordered, ol.start, ol.items.length], [true, 1, 3]);
  const nested = ol.items[1].sub[0] as Extract<Block, { t: 'list' }>;
  assert.equal(nested.t, 'list');
  assert.equal(nested.items.length, 2);
  assert.equal((b[1] as any).ordered, false);

  const withCode = parseMarkdown('1. Install:\n   ```bash\n   npm i\n   ```\n2. Run it');
  const list = withCode[0] as Extract<Block, { t: 'list' }>;
  assert.equal(list.items.length, 2);
  const code = list.items[0].sub[0] as Extract<Block, { t: 'code' }>;
  assert.deepEqual([code.t, code.lang, code.v, code.open], ['code', 'bash', 'npm i', false]);
  assert.equal(parseMarkdown('5. five\n6. six')[0].t, 'list');
  assert.equal(((parseMarkdown('5. five\n6. six')[0]) as any).start, 5);
});

test('code fences: language, tilde fences, longer closing fence, unterminated (streaming) blocks stay open', () => {
  const c = parseMarkdown('```TypeScript\nconst a = 1;\n\nlet b;\n```\ntext');
  assert.deepEqual([c[0].t, (c[0] as any).lang, (c[0] as any).v, (c[0] as any).open], ['code', 'typescript', 'const a = 1;\n\nlet b;', false]);
  assert.equal(c[1].t, 'p');
  assert.equal((parseMarkdown('~~~py\nx\n~~~~')[0] as any).open, false);
  const open = parseMarkdown('```py\nprint(1)\nprint(2)') as any[];
  assert.deepEqual([open.length, open[0].open, open[0].v], [1, true, 'print(1)\nprint(2)']);
  assert.equal((parseMarkdown('````\n```\ninner\n```\n````')[0] as any).v, '```\ninner\n```'); // nested fence kept verbatim
  assert.equal((parseMarkdown('```\n# not a heading\n- not a list\n```')[0] as any).v, '# not a heading\n- not a list');
});

test('tables with alignment and escaped pipes', () => {
  const t = parseMarkdown('| Name | Qty | Note |\n|:-----|----:|:----:|\n| a \\| b | 2 | `x` |\n| c | 3 | |')[0] as Extract<Block, { t: 'table' }>;
  assert.equal(t.t, 'table');
  assert.deepEqual(t.align, ['left', 'right', 'center']);
  assert.equal(inlineText(t.rows[0][0]), 'a | b');
  assert.deepEqual([t.head.length, t.rows.length], [3, 2]);
});

test('inline: code spans, emphasis, snake_case, escapes', () => {
  assert.deepEqual(parseInline('use `a*b` and ``x ` y``'), [{ t: 'text', v: 'use ' }, { t: 'code', v: 'a*b' }, { t: 'text', v: ' and ' }, { t: 'code', v: 'x ` y' }]);
  assert.deepEqual(kinds(parseInline('**bold** and *em* and _em2_ and __b2__')), ['strong', 'text', 'em', 'text', 'em', 'text', 'strong']);
  assert.equal(inlineText(parseInline('call my_snake_case_name and *args')), 'call my_snake_case_name and *args');
  assert.deepEqual(parseInline('2 * 3 * 4'), [{ t: 'text', v: '2 * 3 * 4' }]);
  assert.equal(inlineText(parseInline('\\*not em\\* \\[x\\]')), '*not em* [x]');
  assert.deepEqual(parseInline('**unclosed'), [{ t: 'text', v: '**unclosed' }]);
  assert.equal(inlineText(parseInline('**bold with `code *` inside**')), 'bold with code * inside');
});

test('citation markers become cite nodes (single, grouped, adjacent) but ordinary brackets do not', () => {
  assert.deepEqual(parseInline('See [S1] and [S2, S10][S3].'), [
    { t: 'text', v: 'See ' }, { t: 'cite', ids: ['S1'] }, { t: 'text', v: ' and ' }, { t: 'cite', ids: ['S2', 'S10'] },
    { t: 'cite', ids: ['S3'] }, { t: 'text', v: '.' }]);
  assert.deepEqual(kinds(parseInline('array[S] and [S1x] and [see]')), ['text']);
  assert.deepEqual(kinds(parseInline('in `[S1]` code')), ['text', 'code', 'text']);
});

test('links: only http(s)/mailto survive; script-ish URLs degrade to plain text', () => {
  assert.deepEqual(parseInline('[docs](https://example.com/a?b=1)'), [{ t: 'link', href: 'https://example.com/a?b=1', c: [{ t: 'text', v: 'docs' }] }]);
  assert.equal(parseInline('[m](mailto:a@b.co)')[0].t, 'link');
  for (const evil of ['javascript:alert(1)', 'JaVaScRiPt:alert(1)', 'java\tscript:alert(1)', 'data:text/html;base64,AAAA', 'vbscript:x',
    ' javascript:alert(1)', '//evil.com', '/relative', 'file:///etc/passwd', 'javascript&colon;alert(1)', '\u200bjavascript:alert(1)']) {
    const nodes = parseInline(`[click](${evil})`);
    assert.ok(!nodes.some((n) => n.t === 'link'), `${JSON.stringify(evil)} must not become a link`);
    assert.equal(inlineText(nodes), 'click');
  }
  assert.equal(safeUrl('https://a.b'), 'https://a.b');
  assert.equal(safeUrl('ftp://a.b'), null);
  assert.equal(parseInline('[a](https://x.y/(z))')[0].t, 'link'); // balanced parentheses inside the URL
});

test('HTML/script in the input stays inert text (the AST has no raw-HTML node)', () => {
  const nasty = '<script>alert(1)</script> <img src=x onerror=alert(1)> <a href="javascript:alert(1)">x</a>\n\n<div onclick="x()">hi</div>';
  const blocks = parseMarkdown(nasty);
  const walk = (b: Block): string[] => (b.t === 'p' || b.t === 'heading' ? b.c.map((n) => n.t) : b.t === 'quote' ? b.c.flatMap(walk) : []);
  assert.deepEqual([...new Set(blocks.flatMap(walk))], ['text']);
  assert.match(text(blocks[0]), /<script>alert\(1\)<\/script>/);
});

test('streaming: every prefix of a rich answer parses without throwing, deterministically', () => {
  const sample = '# Auth flow\n\nLogin starts in `login` [S1] and **checks** the *password*:\n\n1. Validate\n   ```ts\n   const ok = check(user);\n   ```\n2. Issue [S2, S3] a token\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n> note\n\n[link](https://x.io) done.';
  for (let i = 0; i <= sample.length; i++) {
    const a = JSON.stringify(parseMarkdown(sample.slice(0, i)));
    assert.equal(a, JSON.stringify(parseMarkdown(sample.slice(0, i))));
  }
});

test('pathological input: deep nesting is bounded and large documents parse quickly', () => {
  assert.ok(parseMarkdown('> '.repeat(500) + 'deep').length >= 1);
  assert.ok(parseMarkdown('- a\n' + '  - a\n'.repeat(1)).length >= 1);
  assert.ok(parseInline('*'.repeat(5000)).length >= 1);
  assert.ok(parseInline('['.repeat(3000)).length >= 1);
  const big = ('Paragraph with `code` and **bold** and [S1].\n\n- item\n- item\n\n```js\nlet x = 1;\n```\n\n').repeat(2500);
  const t0 = Date.now();
  parseMarkdown(big);
  assert.ok(Date.now() - t0 < 2000, `took ${Date.now() - t0}ms for ${big.length} chars`);
});

// ---------------------------------------------------------------- syntax highlighting
const flat = (lines: ReturnType<typeof highlight>) => lines.map((l) => l.map((t) => t.v).join(''));
const types = (lines: ReturnType<typeof highlight>, line: number) => lines[line].filter((t) => t.t !== 'plain').map((t) => `${t.t}:${t.v}`);

test('highlighting never loses or reorders characters (round trip), for many languages and broken input', () => {
  const samples: Array<[string, string]> = [
    ['ts', 'export async function f<T>(a: T): Promise<string> {\n  // note\n  /* multi\n line */\n  return `tpl ${a}\nsecond` + "s\\"q" + 0x1F + 3.5e3;\n}\n'],
    ['python', '@decorator\nclass A(B):\n    """Doc\n    string"""\n    def m(self, x=1): return f"{x}"  # c\n'],
    ['go', 'package main\nfunc (s *S) Run() error {\n\tx := `raw\nstring`\n\treturn nil\n}\n'],
    ['rust', "fn main<'a>() { let c = 'x'; println!(\"hi\"); }"],
    ['sql', "SELECT a, COUNT(*) FROM t WHERE x = 'it''s' -- c\nGROUP BY a;"],
    ['json', '{"a": [1, true, null], "b": {"c": "d"}}'],
    ['yaml', 'name: demo\nitems:\n  - key-one: 1  # c\n  - "q": x'],
    ['html', '<div class="a" id=\'b\'>text<!-- c --><br/></div>'],
    ['shell', 'if [ -f x ]; then echo "$HOME" # c\nfi'],
    ['ts', 'const s = "unterminated\nconst t = `never closed\nstill'],
    ['python', '"""never closed\nx = 1'],
    ['ts', '/* never closed\nfoo'],
    ['ts', ''],
    ['css', 'a:hover { color: #fff; margin: -2px; } /* c */'],
  ];
  for (const [lang, code] of samples) {
    const lines = highlight(code, lang);
    assert.deepEqual(flat(lines), code.split('\n'), `round trip failed for ${lang}: ${JSON.stringify(code.slice(0, 40))}`);
  }
});

test('highlighting classifies the common token kinds', () => {
  const ts = highlight('const x = foo(1, "s"); // hi\nclass Box {}', 'typescript');
  assert.deepEqual(types(ts, 0), ['kw:const', 'fn:foo', 'num:1', 'str:"s"', 'com:// hi']);
  assert.deepEqual(types(ts, 1), ['kw:class', 'ty:Box']);
  const py = highlight('"""doc\nmore"""\ndef f(): pass', 'py');
  assert.deepEqual([types(py, 0), types(py, 1)], [['str:"""doc'], ['str:more"""']]); // multi-line string split per line
  assert.deepEqual(types(py, 2), ['kw:def', 'fn:f', 'kw:pass']);
  assert.deepEqual(types(highlight('{"a": "b", "n": 1, "t": true}', 'json'), 0), ['key:"a"', 'str:"b"', 'key:"n"', 'num:1', 'key:"t"', 'kw:true']);
  assert.deepEqual(types(highlight('name: x\n# c', 'yaml'), 0), ['key:name']);
  assert.deepEqual(types(highlight('<a href="x">', 'html'), 0), ['tag:<a', 'attr:href', 'str:"x"', 'tag:>']);
  assert.deepEqual(types(highlight('select 1 FROM t', 'sql'), 0), ['kw:select', 'num:1', 'kw:FROM']);
  assert.deepEqual(types(highlight('x-y = 1', 'ts'), 0), ['num:1']); // hyphens are not identifier characters outside css/yaml
});

test('language aliases and unknown languages', () => {
  assert.equal(resolveLanguage('TSX'), 'js');
  assert.equal(resolveLanguage('bash'), 'shell');
  assert.equal(resolveLanguage('klingon'), null);
  assert.deepEqual(flat(highlight('a\n\nb', 'klingon')), ['a', '', 'b']);
  assert.deepEqual(highlight('plain', null), [[{ t: 'plain', v: 'plain' }]]);
});

test('highlighting a very large file stays linear (no quadratic slicing)', () => {
  const code = 'export function f(a, b) { return a + b * 2; } // c\nconst s = "x" + `y`;\n'.repeat(4000); // ~300 KB
  const t0 = Date.now();
  const lines = highlight(code, 'ts');
  const ms = Date.now() - t0;
  assert.equal(lines.length, 8001);
  assert.ok(ms < 1500, `tokenizing ${code.length} chars took ${ms}ms`);
  assert.equal(highlight('x'.repeat(500_000), 'ts').length, 1); // over the limit: plain fallback, still fast
});
