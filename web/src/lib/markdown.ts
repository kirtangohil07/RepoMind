/**
 * Small, dependency-free Markdown parser that produces a typed AST (never HTML), so rendering through React can
 * not inject markup. Links are restricted to http(s)/mailto. `[S1]` / `[S1, S2]` markers become citation nodes.
 * Unterminated constructs (common while an answer is still streaming) degrade to literal text / an "open" code block.
 */

export type Inline =
  | { t: 'text'; v: string }
  | { t: 'code'; v: string }
  | { t: 'strong'; c: Inline[] }
  | { t: 'em'; c: Inline[] }
  | { t: 'link'; href: string; c: Inline[] }
  | { t: 'cite'; ids: string[] }
  | { t: 'br' };

export type Align = 'left' | 'right' | 'center' | null;

export type Block =
  | { t: 'heading'; level: 1 | 2 | 3 | 4 | 5 | 6; c: Inline[] }
  | { t: 'p'; c: Inline[] }
  | { t: 'code'; lang: string; v: string; open: boolean }
  | { t: 'list'; ordered: boolean; start: number; items: Array<{ c: Inline[]; sub: Block[] }> }
  | { t: 'quote'; c: Block[] }
  | { t: 'hr' }
  | { t: 'table'; head: Inline[][]; rows: Inline[][][]; align: Align[] };

const MAX_DEPTH = 8;

/** Only absolute http(s) and mailto links are allowed. Everything else (javascript:, data:, vbscript:, relative) is dropped. */
export function safeUrl(raw: string): string | null {
  // Browsers ignore whitespace/control characters inside the scheme ("java\tscript:"), so strip them before checking.
  const compact = raw.replace(/[\u0000-\u0020\u007f-\u009f\u200b-\u200f\u2028\u2029\ufeff]/g, '');
  if (/^(https?:\/\/|mailto:)[^\s]+$/i.test(compact)) return raw.trim();
  return null;
}

// ----------------------------------------------------------------------------- inline
const CITE = /\[(S\d+(?:\s*[,;/]\s*S\d+)*)\]/y;
const BACKTICKS = /`+/y;

function at(re: RegExp, src: string, i: number): RegExpExecArray | null {
  re.lastIndex = i;
  return re.exec(src);
}
const ESCAPABLE = /[\\`*_{}[\]()#+\-.!|>~<]/;

function findClosing(src: string, from: number, marker: string): number {
  for (let i = from; i < src.length; i++) {
    if (src[i] === '\\') { i++; continue; }
    if (src[i] === '`') { // skip code spans so markers inside them do not close emphasis
      const m = at(BACKTICKS, src, i)![0];
      const end = src.indexOf(m, i + m.length);
      if (end !== -1) { i = end + m.length - 1; continue; }
    }
    if (src.startsWith(marker, i)) return i;
  }
  return -1;
}

function matchBracket(src: string, open: number): number {
  let depth = 0;
  for (let i = open; i < src.length; i++) {
    if (src[i] === '\\') { i++; continue; }
    if (src[i] === '[') depth++;
    else if (src[i] === ']' && --depth === 0) return i;
  }
  return -1;
}

export function parseInline(src: string, depth = 0): Inline[] {
  const out: Inline[] = [];
  let text = '';
  const flush = () => { if (text) { out.push({ t: 'text', v: text }); text = ''; } };
  if (depth > MAX_DEPTH) return [{ t: 'text', v: src }];

  for (let i = 0; i < src.length; i++) {
    const ch = src[i];

    if (ch === '\\' && i + 1 < src.length && ESCAPABLE.test(src[i + 1])) { text += src[++i]; continue; }
    if (ch === '\n') { text += ' '; continue; }

    if (ch === '`') {
      const run = at(BACKTICKS, src, i)![0];
      const end = src.indexOf(run, i + run.length);
      if (end !== -1) {
        let code = src.slice(i + run.length, end);
        if (code.length > 2 && code.startsWith(' ') && code.endsWith(' ') && code.trim()) code = code.slice(1, -1);
        flush(); out.push({ t: 'code', v: code }); i = end + run.length - 1; continue;
      }
      text += run; i += run.length - 1; continue;
    }

    if (ch === '[') {
      const cite = at(CITE, src, i);
      if (cite) { flush(); out.push({ t: 'cite', ids: cite[1].match(/S\d+/g)! }); i += cite[0].length - 1; continue; }
      const close = matchBracket(src, i);
      if (close !== -1 && src[close + 1] === '(') {
        let j = close + 2, parens = 1;
        for (; j < src.length; j++) {
          if (src[j] === '\\') { j++; continue; }
          if (src[j] === '(') parens++;
          else if (src[j] === ')' && --parens === 0) break;
        }
        if (parens === 0) {
          const inner = parseInline(src.slice(i + 1, close), depth + 1);
          const href = safeUrl(src.slice(close + 2, j).trim().split(/\s+"/)[0]);
          flush();
          if (href) out.push({ t: 'link', href, c: inner }); else out.push(...inner);
          i = j; continue;
        }
      }
    }

    if ((ch === '*' || ch === '_') && src[i + 1] === ch) {
      const end = findClosing(src, i + 2, ch + ch);
      if (end > i + 2) { flush(); out.push({ t: 'strong', c: parseInline(src.slice(i + 2, end), depth + 1) }); i = end + 1; continue; }
    }
    if (ch === '*' || ch === '_') {
      const prev = src[i - 1] ?? ' ';
      const intraWord = ch === '_' && /\w/.test(prev); // snake_case_names must not turn italic
      if (!intraWord && src[i + 1] && !/\s/.test(src[i + 1])) {
        const end = findClosing(src, i + 1, ch);
        if (end > i + 1 && !/\s/.test(src[end - 1]) && !(ch === '_' && /\w/.test(src[end + 1] ?? ' '))) {
          flush(); out.push({ t: 'em', c: parseInline(src.slice(i + 1, end), depth + 1) }); i = end; continue;
        }
      }
    }
    text += ch;
  }
  flush();
  return out;
}

// ----------------------------------------------------------------------------- blocks
const FENCE = /^\s{0,3}(`{3,}|~{3,})\s*([\w+#.-]*)[^\n]*$/;
const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const HR = /^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/;
const QUOTE = /^\s{0,3}>\s?/;
const LIST = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const TABLE_SEP = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;

const indentOf = (l: string) => l.length - l.trimStart().length;

function splitRow(line: string): string[] {
  let s = line.trim();
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|') && !s.endsWith('\\|')) s = s.slice(0, -1);
  const cells: string[] = [];
  let cur = '';
  for (let i = 0; i < s.length; i++) {
    if (s[i] === '\\' && s[i + 1] === '|') { cur += '|'; i++; }
    else if (s[i] === '|') { cells.push(cur.trim()); cur = ''; }
    else cur += s[i];
  }
  cells.push(cur.trim());
  return cells;
}

function startsBlock(lines: string[], i: number): boolean {
  const l = lines[i];
  return FENCE.test(l) || HEADING.test(l) || HR.test(l) || QUOTE.test(l) || LIST.test(l)
    || (l.includes('|') && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1]) && lines[i + 1].includes('-'));
}

export function parseMarkdown(src: string, depth = 0): Block[] {
  const lines = src.replace(/\r\n?/g, '\n').split('\n');
  const blocks: Block[] = [];
  if (depth > MAX_DEPTH) return [{ t: 'p', c: [{ t: 'text', v: src }] }];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }

    const fence = FENCE.exec(line);
    if (fence) {
      const marker = fence[1];
      const body: string[] = [];
      const lead = indentOf(line);
      i++;
      let closed = false;
      while (i < lines.length) {
        const m = /^\s{0,3}(`{3,}|~{3,})\s*$/.exec(lines[i]);
        if (m && m[1][0] === marker[0] && m[1].length >= marker.length) { closed = true; i++; break; }
        body.push(lines[i].slice(Math.min(lead, indentOf(lines[i]))));
        i++;
      }
      blocks.push({ t: 'code', lang: (fence[2] || '').toLowerCase(), v: body.join('\n'), open: !closed });
      continue;
    }

    const h = HEADING.exec(line);
    if (h) { blocks.push({ t: 'heading', level: h[1].length as 1, c: parseInline(h[2]) }); i++; continue; }
    if (HR.test(line)) { blocks.push({ t: 'hr' }); i++; continue; }

    if (QUOTE.test(line)) {
      const inner: string[] = [];
      while (i < lines.length && lines[i].trim() && (QUOTE.test(lines[i]) || !startsBlock(lines, i))) {
        inner.push(lines[i].replace(QUOTE, ''));
        i++;
      }
      blocks.push({ t: 'quote', c: parseMarkdown(inner.join('\n'), depth + 1) });
      continue;
    }

    if (line.includes('|') && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1]) && lines[i + 1].includes('-')) {
      const head = splitRow(line);
      const align: Align[] = splitRow(lines[i + 1]).map((c) => (c.startsWith(':') && c.endsWith(':') ? 'center' : c.endsWith(':') ? 'right' : c.startsWith(':') ? 'left' : null));
      i += 2;
      const rows: Inline[][][] = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        rows.push(splitRow(lines[i]).map((c) => parseInline(c)));
        i++;
      }
      blocks.push({ t: 'table', head: head.map((c) => parseInline(c)), rows, align });
      continue;
    }

    const li = LIST.exec(line);
    if (li) {
      const base = li[1].length;
      const ordered = /\d/.test(li[2]);
      const start = ordered ? parseInt(li[2], 10) : 1;
      const items: Array<{ c: Inline[]; sub: Block[] }> = [];
      while (i < lines.length) {
        const m = LIST.exec(lines[i]);
        if (!m || m[1].length !== base || /\d/.test(m[2]) !== ordered) break;
        const raw = [m[3]];
        i++;
        while (i < lines.length) {
          const l = lines[i];
          if (!l.trim()) {
            const next = lines.slice(i + 1).findIndex((x) => x.trim());
            if (next !== -1 && indentOf(lines[i + 1 + next]) > base) { raw.push(''); i++; continue; }
            break;
          }
          if (indentOf(l) > base) { raw.push(l.slice(Math.min(base + 2, indentOf(l)))); i++; continue; }
          if (!startsBlock(lines, i)) { raw.push(l.trim()); i++; continue; } // lazy continuation
          break;
        }
        const parsed = parseMarkdown(raw.join('\n'), depth + 1);
        if (parsed[0]?.t === 'p') items.push({ c: parsed[0].c, sub: parsed.slice(1) });
        else items.push({ c: [], sub: parsed });
        while (i < lines.length && !lines[i].trim() && LIST.test(lines[i + 1] ?? '') && indentOf(lines[i + 1]) === base) i++;
      }
      blocks.push({ t: 'list', ordered, start, items });
      continue;
    }

    const para: string[] = [];
    while (i < lines.length && lines[i].trim() && (para.length === 0 || !startsBlock(lines, i))) {
      para.push(lines[i].trim());
      i++;
    }
    blocks.push({ t: 'p', c: parseInline(para.join('\n')) });
  }
  return blocks;
}

/** Plain text of inline nodes (used for aria labels and copy). */
export function inlineText(nodes: Inline[]): string {
  return nodes.map((n) => (n.t === 'text' || n.t === 'code' ? n.v : n.t === 'br' ? ' ' : n.t === 'cite' ? `[${n.ids.join(', ')}]`
    : inlineText(n.c))).join('');
}
