'use client';
import { memo, useMemo } from 'react';
import { highlight, type Token } from '@/lib/highlight';
import { CopyButton } from './ui';

export const TokenSpans = memo(function TokenSpans({ tokens }: { tokens: Token[] }) {
  return <>{tokens.map((t, i) => (t.t === 'plain' ? t.v : <span key={i} className={`t-${t.t}`}>{t.v}</span>))}</>;
});

/** A fenced code block with a language label, syntax highlighting and a copy button. */
function CodeBlock({ lang, code, open = false }: { lang: string; code: string; open?: boolean }) {
  const lines = useMemo(() => highlight(code, lang), [code, lang]);
  return (
    <div className="codeblock">
      <div className="codeblock-head">
        <span>{lang || 'text'}</span>
        {open ? <span className="help">streaming…</span> : <CopyButton text={code} label="Copy code" />}
      </div>
      <pre tabIndex={0} aria-label={`${lang || 'text'} code`}>
        <code>
          {lines.map((l, i) => (
            <span key={i}>
              <TokenSpans tokens={l} />
              {i < lines.length - 1 ? '\n' : ''}
            </span>
          ))}
        </code>
      </pre>
    </div>
  );
}
export default memo(CodeBlock);
