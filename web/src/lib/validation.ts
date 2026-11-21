/** Client-side GitHub URL validation. Mirrors the server rules so users get instant feedback (the server stays authoritative). */

export type UrlCheck = { ok: true; normalized: string; owner: string; repo: string } | { ok: false; message: string };

const OWNER = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$/;
const REPO = /^[A-Za-z0-9._-]{1,100}$/;

export function validateGithubUrl(input: string): UrlCheck {
  let v = input.trim();
  if (!v) return { ok: false, message: 'Enter a GitHub repository URL.' };
  if (/\s/.test(v)) return { ok: false, message: 'The URL must not contain spaces.' };
  if (/^[A-Za-z0-9-]+\/[A-Za-z0-9._-]+$/.test(v)) v = `https://github.com/${v}`;
  else if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(v)) v = `https://${v}`;
  let u: URL;
  try {
    u = new URL(v);
  } catch {
    return { ok: false, message: 'That does not look like a URL.' };
  }
  if (u.protocol !== 'https:' && u.protocol !== 'http:') return { ok: false, message: 'Only https://github.com URLs are supported.' };
  if (u.username || u.password) return { ok: false, message: 'Do not include credentials in the URL.' };
  const host = u.hostname.toLowerCase();
  if (host !== 'github.com' && host !== 'www.github.com') return { ok: false, message: 'Only github.com repositories are supported.' };
  const parts = u.pathname.split('/').filter(Boolean);
  if (parts.length < 2) return { ok: false, message: 'Include both the owner and the repository, e.g. github.com/owner/repository.' };
  const owner = parts[0];
  const repo = parts[1].replace(/\.git$/i, '');
  if (!OWNER.test(owner) || owner.includes('--')) return { ok: false, message: `"${owner}" is not a valid GitHub owner name.` };
  if (!REPO.test(repo) || repo === '.' || repo === '..') return { ok: false, message: `"${repo}" is not a valid repository name.` };
  return { ok: true, normalized: `https://github.com/${owner}/${repo}${parts[2] === 'tree' && parts[3] ? `/tree/${parts.slice(3).join('/')}` : ''}`, owner, repo };
}
