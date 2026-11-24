"""Code review of real changes: a commit or a pull request of an indexed GitHub repository.

Flow: fetch the diff from GitHub -> deterministic checks (no AI) -> AI review grounded in the diff plus the
indexed code of the changed files -> findings that point at files outside the diff are dropped.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field

from repomind_common.ai.base import ChatMessage
from repomind_common.ai.factory import get_llm_provider
from repomind_common.config import get_settings
from repomind_common.errors import GitHubRateLimited, NetworkError, RepoMindError, ValidationFailed
from repomind_common.secrets_scan import find_secrets, redact_secrets

logger = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"
MAX_DIFF_CHARS = 40_000
MAX_CONTEXT_CHARS = 12_000
SEVERITIES = ("critical", "high", "medium", "low", "info")
_SHA = re.compile(r"^[0-9a-f]{7,40}$")
_FULL_NAME = re.compile(r"^[\w.-]+/[\w.-]+$")


class ChangeNotFound(RepoMindError):
    code = "change_not_found"
    http_status = 404
    default_message = "That commit or pull request was not found on GitHub."


# --------------------------------------------------------------------------------------------- diff parsing
@dataclass
class DiffFile:
    path: str
    status: str = "modified"  # added | deleted | modified | renamed
    added: list[tuple[int, str]] = field(default_factory=list)  # (new line number, text)
    removed: int = 0


def parse_diff(diff: str) -> list[DiffFile]:
    """Unified diff -> files with added lines and their line numbers in the new version."""
    files: list[DiffFile] = []
    cur: DiffFile | None = None
    new_line = 0
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            m = re.match(r"diff --git a/(.+?) b/(.+)$", raw)
            cur = DiffFile(path=m.group(2) if m else raw[11:])
            files.append(cur)
            continue
        if cur is None:
            continue
        if raw.startswith("new file mode"):
            cur.status = "added"
        elif raw.startswith("deleted file mode"):
            cur.status = "deleted"
        elif raw.startswith("rename from"):
            cur.status = "renamed"
        elif raw.startswith("@@"):
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", raw)
            new_line = int(m.group(1)) if m else 0
        elif raw.startswith("+++") or raw.startswith("---"):
            continue
        elif raw.startswith("+"):
            cur.added.append((new_line, raw[1:]))
            new_line += 1
        elif raw.startswith("-"):
            cur.removed += 1
        elif not raw.startswith("\\"):
            new_line += 1
    return files


# ------------------------------------------------------------------------------------ deterministic checks
_CHECKS: list[tuple[str, str, str, re.Pattern]] = [
    ("high", "security", "SQL built with string formatting - use parameters instead",
     re.compile(r"""(?:execute|query|raw)\s*\(\s*f?["'`].*(?:SELECT|INSERT|UPDATE|DELETE)\b.*(?:\{|%s|\$\{|"\s*\+)""", re.I)),
    ("high", "security", "eval() runs arbitrary code", re.compile(r"(?<![\w.])eval\s*\(")),
    ("medium", "security", "dangerouslySetInnerHTML can allow XSS if the HTML is not sanitised",
     re.compile(r"dangerouslySetInnerHTML")),
    ("medium", "error-handling", "Bare except hides every error", re.compile(r"^\s*except\s*:")),
    ("low", "error-handling", "Empty catch block swallows errors", re.compile(r"catch\s*(?:\([^)]*\))?\s*\{\s*\}")),
    ("low", "debugging", "Debug statement left in the code", re.compile(r"(?<![\w.])(?:console\.log|debugger\b|breakpoint\(\)|pdb\.set_trace)")),
    ("info", "maintenance", "New TODO/FIXME", re.compile(r"\b(?:TODO|FIXME|HACK|XXX)\b")),
]
_CODE_FILE = re.compile(r"\.(?:py|js|jsx|ts|tsx|mjs|cjs|go|rb|php|java|kt|cs|rs|swift|scala|vue|svelte)$")


def deterministic_checks(files: list[DiffFile]) -> list[dict]:
    """Rule-based findings on added lines only. Each has file + line, so they are always grounded."""
    out: list[dict] = []
    for f in files:
        if f.status == "deleted":
            continue
        code = bool(_CODE_FILE.search(f.path))
        for line_no, text in f.added:
            for s in find_secrets(text):
                out.append({"severity": "critical", "category": "secret", "file": f.path, "line": line_no,
                            "message": f"Possible hardcoded secret ({s.kind}). Move it to an environment variable.",
                            "source": "static"})
            if not code:
                continue
            for severity, category, message, pattern in _CHECKS:
                if pattern.search(text):
                    out.append({"severity": severity, "category": category, "file": f.path, "line": line_no,
                                "message": message, "source": "static"})
        if code and len(f.added) > 400:
            out.append({"severity": "info", "category": "size", "file": f.path, "line": None,
                        "message": f"{len(f.added)} lines added in one file - consider splitting the change.",
                        "source": "static"})
    return out[:60]


# ------------------------------------------------------------------------------------------------ AI review
SYSTEM_PROMPT = """You are a senior code reviewer for the GitHub repository "{repo}".
Review ONLY the change in the diff. Use the "current code" excerpts only to understand how the changed code is used.

Rules:
- Every finding must name a file that appears in the diff, and a line number from the new version when possible.
- Report real problems: bugs, security issues, missing error handling, breaking changes, performance, missing tests.
  Do not invent issues, and do not repeat the automated static findings you are given.
- If the change looks fine, say so and return few or no findings.
- Reply with JSON only, in exactly this shape:
{{"summary": "2-4 sentences: what the change does and its overall quality",
  "risk": "low" | "medium" | "high",
  "findings": [{{"severity": "critical|high|medium|low|info", "category": "bug|security|performance|error-handling|style|breaking-change|tests",
                 "file": "path/from/diff", "line": 12, "message": "what is wrong", "suggestion": "how to fix it"}}],
  "test_gaps": [{{"file": "path/from/diff", "reason": "what should be tested"}}],
  "breaking_changes": [{{"description": "what could break for callers"}}]}}"""


def build_prompt(repo: str, title: str, diff: str, files: list[DiffFile], context: str, static: list[dict]) -> tuple[str, str]:
    redacted, _ = redact_secrets(diff[:MAX_DIFF_CHARS], preserve_lines=True)
    truncated = "\n[diff truncated]" if len(diff) > MAX_DIFF_CHARS else ""
    summary = ", ".join(f"{f.path} ({f.status}, +{len(f.added)}/-{f.removed})" for f in files[:40])
    static_txt = "\n".join(f"- {s['file']}:{s['line']} {s['message']}" for s in static[:20]) or "none"
    user = (f"Change: {title}\nFiles: {summary}\n\nAutomated static findings (already reported):\n{static_txt}\n\n"
            f"Diff:\n```diff\n{redacted}{truncated}\n```\n\nCurrent code of changed files (from the index):\n{context or 'not available'}")
    return SYSTEM_PROMPT.format(repo=repo), user


def parse_review_json(raw: str) -> dict:
    """Parse the model's JSON, tolerating ```json fences or surrounding prose."""
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            text = text[start:end + 1]
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {"summary": (raw or "").strip()[:1500]}


def normalise_review(data: dict, files: list[DiffFile]) -> dict:
    """Keep only findings about files in the diff; clamp severities and field sizes."""
    paths = {f.path for f in files}

    def clean(items, keys):
        out = []
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict):
                out.append({k: (str(it[k])[:600] if isinstance(it.get(k), str) else it.get(k)) for k in keys if k in it})
        return out

    findings, dropped = [], 0
    for f in clean(data.get("findings"), ("severity", "category", "file", "line", "message", "suggestion")):
        if f.get("file") not in paths or not f.get("message"):
            dropped += 1
            continue
        f["severity"] = f.get("severity") if f.get("severity") in SEVERITIES else "info"
        f["line"] = f["line"] if isinstance(f.get("line"), int) and f["line"] > 0 else None
        f["source"] = "ai"
        findings.append(f)
    risk = data.get("risk") if data.get("risk") in ("low", "medium", "high") else None
    return {
        "summary": str(data.get("summary") or "").strip()[:2000],
        "risk": risk,
        "findings": findings[:40],
        "test_gaps": [g for g in clean(data.get("test_gaps"), ("file", "reason")) if g.get("file") in paths][:15],
        "breaking_changes": clean(data.get("breaking_changes"), ("description",))[:10],
        "dropped_findings": dropped,
    }


def sort_findings(items: list[dict]) -> list[dict]:
    order = {s: i for i, s in enumerate(SEVERITIES)}
    return sorted(items, key=lambda f: (order.get(f.get("severity"), 9), f.get("file") or "", f.get("line") or 0))


# ------------------------------------------------------------------------------------------------- GitHub
def _gh_headers(accept: str = "application/vnd.github+json") -> dict:
    h = {"User-Agent": "RepoMind/2.0", "Accept": accept}
    token = get_settings().github_token
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _rate_limit_message(reset: str | None) -> str:
    wait = ""
    try:
        minutes = max(1, round((int(reset) - time.time()) / 60))
        wait = f" It resets in about {minutes} minute{'s' if minutes != 1 else ''}."
    except (TypeError, ValueError):
        pass
    if get_settings().github_token:
        return "GitHub's API rate limit for the configured GITHUB_TOKEN was reached." + wait
    return ("GitHub's rate limit for anonymous requests (60 an hour, shared by every app on this server's IP "
            "address) was reached. Set GITHUB_TOKEN in the server's environment to get your own 5,000 an hour." + wait)


# Small in-process cache. Commit and PR diffs are immutable per ref; change lists go stale slowly. When GitHub
# refuses (rate limit, outage) a stale entry is served instead of an error.
_CACHE: dict[tuple, tuple[float, object]] = {}
_CACHE_MAX = 200
LIST_TTL_S = 300
CHANGE_TTL_S = 3600
STALE_MAX_S = 86400


def _cache_get(key: tuple, ttl: float):
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    return None


def _cache_put(key: tuple, value) -> None:
    if len(_CACHE) >= _CACHE_MAX:  # drop the oldest entry
        _CACHE.pop(min(_CACHE, key=lambda k: _CACHE[k][0]), None)
    _CACHE[key] = (time.time(), value)


async def _cached(key: tuple, ttl: float, load):
    fresh = _cache_get(key, ttl)
    if fresh is not None:
        return fresh
    try:
        value = await load()
    except (GitHubRateLimited, NetworkError):
        stale = _cache_get(key, STALE_MAX_S)
        if stale is not None:
            logger.warning("GitHub unavailable; serving cached %s", key[0])
            return stale
        raise
    _cache_put(key, value)
    return value


async def _gh_get(client, path: str, *, accept: str = "application/vnd.github+json", params: dict | None = None):
    try:
        resp = await client.get(f"{GITHUB_API}{path}", headers=_gh_headers(accept), params=params)
    except Exception as exc:  # timeouts, DNS, resets
        raise NetworkError(f"Could not reach GitHub ({type(exc).__name__}).") from exc
    if resp.status_code == 404:
        raise ChangeNotFound()
    if resp.status_code in (403, 429) and resp.headers.get("x-ratelimit-remaining") == "0":
        raise GitHubRateLimited(_rate_limit_message(resp.headers.get("x-ratelimit-reset")),
                                details={"reset": resp.headers.get("x-ratelimit-reset")})
    if resp.status_code >= 400:
        raise NetworkError(f"GitHub returned HTTP {resp.status_code}.")
    return resp


def _client():
    import httpx
    return httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10), follow_redirects=True)


async def list_changes(full_name: str, *, limit: int = 15) -> dict:
    """Recent commits on the default branch and recent pull requests."""
    if not _FULL_NAME.match(full_name or ""):
        raise ValidationFailed("Invalid repository name.")
    return await _cached(("changes", full_name.lower(), limit), LIST_TTL_S, lambda: _load_changes(full_name, limit))


async def _load_changes(full_name: str, limit: int) -> dict:
    async with _client() as client:
        commits = (await _gh_get(client, f"/repos/{full_name}/commits", params={"per_page": limit})).json()
        pulls = (await _gh_get(client, f"/repos/{full_name}/pulls",
                               params={"state": "all", "per_page": limit, "sort": "updated", "direction": "desc"})).json()
    return {
        "commits": [{
            "sha": c["sha"], "title": (c["commit"]["message"] or "").splitlines()[0][:200],
            "author": (c.get("author") or {}).get("login") or c["commit"]["author"].get("name"),
            "date": c["commit"]["author"].get("date"), "url": c.get("html_url"),
        } for c in commits if isinstance(c, dict) and c.get("sha")],
        "pulls": [{
            "number": p["number"], "title": p["title"][:200], "state": "merged" if p.get("merged_at") else p["state"],
            "author": (p.get("user") or {}).get("login"), "date": p.get("updated_at"), "url": p.get("html_url"),
            "head_sha": (p.get("head") or {}).get("sha"),
        } for p in pulls if isinstance(p, dict) and p.get("number")],
    }


async def fetch_change(full_name: str, kind: str, ref: str) -> dict:
    """-> {title, url, head_sha, base_sha, number, diff}"""
    if not _FULL_NAME.match(full_name or ""):
        raise ValidationFailed("Invalid repository name.")
    if kind == "commit" and not _SHA.match(ref or ""):
        raise ValidationFailed("A commit SHA (7-40 hex characters) is required.")
    # A PR's head can move, so PRs use the shorter list TTL; a commit SHA never changes.
    ttl = CHANGE_TTL_S if kind == "commit" else LIST_TTL_S
    return await _cached(("change", full_name.lower(), kind, str(ref)), ttl, lambda: _load_change(full_name, kind, ref))


async def _load_change(full_name: str, kind: str, ref: str) -> dict:
    async with _client() as client:
        if kind == "commit":
            if not _SHA.match(ref or ""):
                raise ValidationFailed("A commit SHA (7-40 hex characters) is required.")
            meta = (await _gh_get(client, f"/repos/{full_name}/commits/{ref}")).json()
            diff = (await _gh_get(client, f"/repos/{full_name}/commits/{ref}", accept="application/vnd.github.diff")).text
            parents = meta.get("parents") or []
            return {"title": (meta["commit"]["message"] or "").splitlines()[0][:200], "url": meta.get("html_url"),
                    "head_sha": meta["sha"], "base_sha": parents[0]["sha"] if parents else None, "number": 0, "diff": diff}
        if kind == "pr":
            try:
                number = int(ref)
            except (TypeError, ValueError):
                raise ValidationFailed("A pull request number is required.") from None
            meta = (await _gh_get(client, f"/repos/{full_name}/pulls/{number}")).json()
            diff = (await _gh_get(client, f"/repos/{full_name}/pulls/{number}", accept="application/vnd.github.diff")).text
            return {"title": meta["title"][:200], "url": meta.get("html_url"), "head_sha": meta["head"]["sha"],
                    "base_sha": meta["base"]["sha"], "number": number, "diff": diff}
    raise ValidationFailed("kind must be 'commit' or 'pr'.")


# ---------------------------------------------------------------------------------------------- orchestration
async def _indexed_context(session, repo_id: str, paths: list[str]) -> str:
    from sqlalchemy import text
    if not paths:
        return ""
    rows = (await session.execute(text(
        "SELECT file_path, start_line, end_line, content FROM code_chunks "
        "WHERE repository_id = CAST(:rid AS uuid) AND file_path = ANY(:paths) "
        "ORDER BY file_path, chunk_index LIMIT 60"), {"rid": repo_id, "paths": paths[:30]})).mappings().all()
    parts, used = [], 0
    for r in rows:
        block = f"--- {r['file_path']}:{r['start_line']}-{r['end_line']}\n{r['content']}\n"
        if used + len(block) > MAX_CONTEXT_CHARS:
            break
        parts.append(block)
        used += len(block)
    return redact_secrets("".join(parts), preserve_lines=True)[0]


async def _ask_model(system: str, user: str) -> tuple[str, str | None]:
    s = get_settings()
    llm = get_llm_provider(s, model=s.review_model) if s.review_model and s.review_model != s.llm_model else get_llm_provider(s)
    if not llm.generative:
        return "", None
    llm.check_configured()
    model, parts = getattr(llm, "model", None), []
    async for ev in llm.stream([ChatMessage("user", user)], system=system, max_tokens=max(s.llm_max_tokens, 4096),
                               temperature=0.1, json_mode=True):
        if ev.type == "delta":
            parts.append(ev.text)
        elif ev.type == "model" and ev.text:
            model = ev.text
    return "".join(parts), model


async def review_change(session_factory, repo: dict, kind: str, ref: str) -> dict:
    """Fetch, analyse and store a review. ``repo`` needs ``id`` and ``full_name``. Returns the stored review."""
    from sqlalchemy import text
    t0 = time.monotonic()
    change = await fetch_change(repo["full_name"], kind, ref)
    files = parse_diff(change["diff"])
    if not files:
        raise ValidationFailed("This change has no file differences to review.")
    static = deterministic_checks(files)
    async with session_factory() as session:
        context = await _indexed_context(session, str(repo["id"]), [f.path for f in files if f.status != "deleted"])

    status, error, model, ai = "completed", None, None, normalise_review({}, files)
    try:
        label = f"Pull request #{change['number']}" if kind == "pr" else f"Commit {change['head_sha'][:7]}"
        system, user = build_prompt(repo["full_name"], f"{label}: {change['title']}", change["diff"], files, context, static)
        raw, model = await _ask_model(system, user)
        ai = normalise_review(parse_review_json(raw), files) if raw else ai
        if not raw:
            ai["summary"] = "No AI model is configured, so only the automated static checks ran."
    except RepoMindError as exc:  # keep the static results even if the AI part fails
        status, error = "partial", exc.message
        ai["summary"] = f"The AI review failed ({exc.message}). Showing the automated static checks only."
        logger.warning("AI review failed for %s %s: %s", kind, ref, exc.message)

    findings = sort_findings(static + ai["findings"])
    security = [f for f in findings if f.get("category") in ("security", "secret")]
    signals = {
        "kind": kind, "risk": ai["risk"], "error": error, "dropped_findings": ai["dropped_findings"],
        "files": [{"path": f.path, "status": f.status, "added": len(f.added), "removed": f.removed} for f in files[:200]],
        "static_count": len(static), "truncated": len(change["diff"]) > MAX_DIFF_CHARS,
    }
    latency = int((time.monotonic() - t0) * 1000)
    params = {
        "rid": str(repo["id"]), "pr": change["number"], "title": change["title"], "url": change["url"],
        "head": change["head_sha"][:40], "base": (change["base_sha"] or "")[:40] or None, "status": status,
        "summary": ai["summary"], "findings": json.dumps(findings), "security": json.dumps(security),
        "tests": json.dumps(ai["test_gaps"]), "breaking": json.dumps(ai["breaking_changes"]),
        "signals": json.dumps(signals), "model": model, "latency": latency,
    }
    async with session_factory() as session:
        row = (await session.execute(text("""
            INSERT INTO pull_request_reviews (repository_id, pr_number, pr_title, pr_url, head_sha, base_sha, status,
                summary, findings, security_findings, test_gaps, breaking_changes, deterministic_signals, model_used, latency_ms)
            VALUES (CAST(:rid AS uuid), :pr, :title, :url, :head, :base, :status, :summary, CAST(:findings AS jsonb),
                CAST(:security AS jsonb), CAST(:tests AS jsonb), CAST(:breaking AS jsonb), CAST(:signals AS jsonb), :model, :latency)
            ON CONFLICT (repository_id, pr_number, head_sha) DO UPDATE SET
                pr_title = EXCLUDED.pr_title, pr_url = EXCLUDED.pr_url, status = EXCLUDED.status, summary = EXCLUDED.summary,
                findings = EXCLUDED.findings, security_findings = EXCLUDED.security_findings, test_gaps = EXCLUDED.test_gaps,
                breaking_changes = EXCLUDED.breaking_changes, deterministic_signals = EXCLUDED.deterministic_signals,
                model_used = EXCLUDED.model_used, latency_ms = EXCLUDED.latency_ms, updated_at = NOW()
            RETURNING CAST(id AS text) AS id"""), params)).mappings().one()
        await session.commit()
    logger.info("Reviewed %s %s of %s: %d findings in %d ms", kind, ref, repo["full_name"], len(findings), latency)
    return {"id": row["id"]}
