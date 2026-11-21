/** Tiny multi-language syntax tokenizer. Produces tokens per line; never touches the DOM or innerHTML. */

export type TokenType = 'kw' | 'str' | 'com' | 'num' | 'fn' | 'ty' | 'key' | 'tag' | 'attr' | 'plain';
export interface Token { t: TokenType; v: string }

interface Lang {
  kw: Set<string>;
  line: string[];
  block?: Array<[string, string]>;
  quotes: string[];
  multiline?: string[]; // quote chars whose strings may span lines (template literals)
  triple?: boolean;
  caseInsensitive?: boolean;
  noCalls?: boolean;
}

const words = (s: string) => new Set(s.split(/\s+/).filter(Boolean));
const C_LIKE = ['//'];
const BLOCK_C: Array<[string, string]> = [['/*', '*/']];

const JS = words('async await break case catch class const continue debugger default delete do else enum export extends false finally for from function if implements import in instanceof interface let new null of package private protected public return static super switch this throw true try type typeof undefined var void while with yield as readonly abstract declare namespace keyof satisfies');
const PY = words('False None True and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield self cls match case');
const GO = words('break case chan const continue default defer else fallthrough for func go goto if import interface map package range return select struct switch type var true false nil');
const RUST = words('as async await break const continue crate dyn else enum extern false fn for if impl in let loop match mod move mut pub ref return self Self static struct super trait true type unsafe use where while');
const JAVA = words('abstract assert boolean break byte case catch char class const continue default do double else enum extends final finally float for if implements import instanceof int interface long native new null package private protected public return short static super switch synchronized this throw throws transient true false try void volatile while var record sealed val fun object when override open internal lateinit namespace using string bool async await partial readonly');
const C = words('auto break case char const continue default do double else enum extern float for goto if inline int long register return short signed sizeof static struct switch typedef union unsigned void volatile while class namespace template typename public private protected virtual new delete nullptr true false bool using this');
const RUBY = words('alias and begin break case class def defined do else elsif end ensure false for if in module next nil not or redo rescue retry return self super then true undef unless until when while yield require attr_accessor');
const PHP = words('abstract and array as break case catch class clone const continue declare default do echo else elseif empty extends final finally fn for foreach function global if implements include interface isset list namespace new null or print private protected public require return static switch throw trait true false try use var while yield');
const SQL = words('select from where insert into values update set delete create table index primary key foreign references not null default unique and or in as join left right inner outer on group by order having limit offset distinct union all alter add column drop if exists cascade constraint check view function returns begin end case when then else true false type extension');
const SHELL = words('if then else elif fi for while do done case esac in function return exit export local readonly echo cd set unset source alias true false');
const CSS = words('important inherit initial none auto');
const JSONLIT = words('true false null');

const LANGS: Record<string, Lang> = {
  js: { kw: JS, line: C_LIKE, block: BLOCK_C, quotes: ['"', "'", '`'], multiline: ['`'] },
  python: { kw: PY, line: ['#'], quotes: ['"', "'"], triple: true },
  go: { kw: GO, line: C_LIKE, block: BLOCK_C, quotes: ['"', "'", '`'], multiline: ['`'] },
  rust: { kw: RUST, line: C_LIKE, block: BLOCK_C, quotes: ['"'] },
  java: { kw: JAVA, line: C_LIKE, block: BLOCK_C, quotes: ['"', "'"] },
  c: { kw: C, line: C_LIKE, block: BLOCK_C, quotes: ['"', "'"] },
  ruby: { kw: RUBY, line: ['#'], quotes: ['"', "'"] },
  php: { kw: PHP, line: ['//', '#'], block: BLOCK_C, quotes: ['"', "'"] },
  sql: { kw: SQL, line: ['--'], block: BLOCK_C, quotes: ["'", '"'], caseInsensitive: true },
  shell: { kw: SHELL, line: ['#'], quotes: ['"', "'"], noCalls: true },
  css: { kw: CSS, line: [], block: BLOCK_C, quotes: ['"', "'"], noCalls: true },
  json: { kw: JSONLIT, line: [], quotes: ['"'], noCalls: true },
  yaml: { kw: words('true false null yes no'), line: ['#'], quotes: ['"', "'"], noCalls: true },
  toml: { kw: words('true false'), line: ['#'], quotes: ['"', "'"], noCalls: true },
};

const ALIASES: Record<string, string> = {
  javascript: 'js', typescript: 'js', tsx: 'js', jsx: 'js', ts: 'js', mjs: 'js', cjs: 'js', vue: 'js', svelte: 'js',
  py: 'python', python: 'python', golang: 'go', rs: 'rust', kotlin: 'java', kt: 'java', csharp: 'java', cs: 'java',
  scala: 'java', swift: 'java', dart: 'java', java: 'java', cpp: 'c', 'c++': 'c', h: 'c', hpp: 'c', rb: 'ruby',
  sh: 'shell', bash: 'shell', zsh: 'shell', shell: 'shell', dockerfile: 'shell', makefile: 'shell', scss: 'css',
  yml: 'yaml', ini: 'toml', jsonc: 'json', html: 'html', xml: 'html', markup: 'html',
};

export function resolveLanguage(lang: string | null | undefined): string | null {
  if (!lang) return null;
  const l = lang.toLowerCase();
  const key = ALIASES[l] ?? l;
  return key in LANGS || key === 'html' ? key : null;
}

// Sticky regexes match at ``lastIndex`` without copying the rest of the source (keeps tokenizing linear).
const NUM = /(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?)/y;
const IDENT = /[A-Za-z_$][\w$]*/y;
const IDENT_HY = /[A-Za-z_$][\w$-]*/y;
const AFTER_KEY = /[ \t]*[:=]/y;
const AFTER_COLON = /\s*:/y;

function matchAt(re: RegExp, src: string, i: number): string | null {
  re.lastIndex = i;
  const m = re.exec(src);
  return m ? m[0] : null;
}

function tokenizeHtml(src: string): Token[] {
  const out: Token[] = [];
  const re = /<!--[\s\S]*?(?:-->|$)|<\/?[A-Za-z][\w:-]*|\/?>|"[^"\n]*"|'[^'\n]*'|\s+|[A-Za-z_:][\w:.-]*(?==)|[^<>"'=\s]+|=|[<>"']/g;
  let inTag = false;
  for (let m = re.exec(src); m; m = re.exec(src)) {
    const v = m[0];
    if (v.startsWith('<!--')) out.push({ t: 'com', v });
    else if (/^<\/?[A-Za-z]/.test(v)) { out.push({ t: 'tag', v }); inTag = true; }
    else if (v === '>' || v === '/>') { out.push({ t: 'tag', v }); inTag = false; }
    else if (inTag && (v[0] === '"' || v[0] === "'")) out.push({ t: 'str', v });
    else if (inTag && /^[A-Za-z_:]/.test(v)) out.push({ t: 'attr', v });
    else out.push({ t: 'plain', v });
  }
  return out;
}

function tokenize(src: string, L: Lang, lang: string): Token[] {
  const out: Token[] = [];
  const push = (t: TokenType, v: string) => {
    const last = out[out.length - 1];
    if (last && last.t === t && (t === 'plain' || t === 'com')) last.v += v; else out.push({ t, v });
  };
  const n = src.length;
  let i = 0;
  while (i < n) {
    const ch = src[i];
    const rest = src.slice(i, i + 3);

    const block = L.block?.find(([s]) => src.startsWith(s, i));
    if (block) {
      const end = src.indexOf(block[1], i + block[0].length);
      const stop = end === -1 ? n : end + block[1].length;
      push('com', src.slice(i, stop)); i = stop; continue;
    }
    const lc = L.line.find((s) => src.startsWith(s, i));
    if (lc && !(lc === '#' && lang === 'c')) {
      const end = src.indexOf('\n', i);
      const stop = end === -1 ? n : end;
      push('com', src.slice(i, stop)); i = stop; continue;
    }
    if (L.triple && (rest === '"""' || rest === "'''")) {
      const end = src.indexOf(rest, i + 3);
      const stop = end === -1 ? n : end + 3;
      push('str', src.slice(i, stop)); i = stop; continue;
    }
    if (L.quotes.includes(ch)) {
      let j = i + 1;
      const multi = L.multiline?.includes(ch);
      while (j < n) {
        if (src[j] === '\\' && lang !== 'go') { j += 2; continue; }
        if (src[j] === ch) { j++; break; }
        if (src[j] === '\n' && !multi) break;
        j++;
      }
      const lit = src.slice(i, Math.min(j, n));
      const isKey = (lang === 'json' || lang === 'yaml') && matchAt(AFTER_COLON, src, Math.min(j, n)) !== null;
      push(isKey ? 'key' : 'str', lit); i = Math.min(j, n); continue;
    }
    if (ch >= '0' && ch <= '9' && !/[\w$]/.test(src[i - 1] ?? ' ')) {
      const num = matchAt(NUM, src, i);
      if (num) { push('num', num); i += num.length; continue; }
    }
    if (/[A-Za-z_$]/.test(ch)) {
      const hyphenated = lang === 'css' || lang === 'yaml' || lang === 'toml' || lang === 'shell';
      const word = matchAt(hyphenated ? IDENT_HY : IDENT, src, i)!;
      const key = L.caseInsensitive ? word.toLowerCase() : word;
      if ((lang === 'yaml' || lang === 'toml') && matchAt(AFTER_KEY, src, i + word.length) !== null) {
        push('key', word); i += word.length; continue;
      }
      if (L.kw.has(key)) push('kw', word);
      else if (!L.noCalls && src[i + word.length] === '(') push('fn', word);
      else if (/^[A-Z][A-Za-z0-9_]+$/.test(word) && lang !== 'sql') push('ty', word);
      else push('plain', word);
      i += word.length; continue;
    }
    push('plain', ch); i++;
  }
  return out;
}

/** Split a token stream into lines (tokens spanning newlines, e.g. block comments, are split per line). */
function toLines(tokens: Token[]): Token[][] {
  const lines: Token[][] = [[]];
  for (const tok of tokens) {
    const parts = tok.v.split('\n');
    parts.forEach((part, idx) => {
      if (idx > 0) lines.push([]);
      if (part) lines[lines.length - 1].push({ t: tok.t, v: part });
    });
  }
  return lines;
}

const MAX_HIGHLIGHT_CHARS = 400_000;

/** Tokenize ``code`` into lines of tokens. Unknown languages and huge inputs fall back to plain text. */
export function highlight(code: string, lang: string | null | undefined): Token[][] {
  const key = resolveLanguage(lang);
  if (!key || code.length > MAX_HIGHLIGHT_CHARS) return code.split('\n').map((l) => (l ? [{ t: 'plain' as const, v: l }] : []));
  try {
    const tokens = key === 'html' ? tokenizeHtml(code) : tokenize(code, LANGS[key], key);
    return toLines(tokens);
  } catch {
    return code.split('\n').map((l) => (l ? [{ t: 'plain' as const, v: l }] : []));
  }
}
