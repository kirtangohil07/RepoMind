"""GitHub integration: strict URL validation, metadata, and safe archive download/extraction.

Public repositories work with no token. A token (``GITHUB_TOKEN``) is optional and is only
sent to ``api.github.com`` - never to any other host.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import stat
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse, unquote

from repomind_common.config import get_settings
from repomind_common.errors import (
    GitHubRateLimited, InvalidGitHubUrl, NetworkError, RepositoryAccessDenied, RepositoryEmpty,
    RepositoryNotFound, RepositoryTooLarge, UnsafeArchive,
)

logger = logging.getLogger(__name__)

_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_REF_RE = re.compile(r"^[A-Za-z0-9._/@+-]{1,200}$")
_ALLOWED_HOSTS = {"github.com", "www.github.com"}
_RESERVED_REPO_NAMES = {".", ".."}


@dataclass(frozen=True)
class ParsedGitHubUrl:
    owner: str
    name: str
    ref: str | None = None  # branch/tag from /tree/<ref> URLs

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def clone_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.name}.git"

    @property
    def html_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.name}"


def parse_github_url(raw: str) -> ParsedGitHubUrl:
    """Validate and normalize a GitHub repository reference.

    Accepts ``https://github.com/o/r``, ``github.com/o/r``, ``o/r``, ``.git`` suffixes and
    ``/tree/<branch>`` URLs. Rejects other hosts, credentials in the URL, and odd characters.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise InvalidGitHubUrl("Enter a GitHub repository URL.")
    value = raw.strip()
    if len(value) > 300 or any(c.isspace() or ord(c) < 32 for c in value):
        raise InvalidGitHubUrl()

    if re.match(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$", value):  # owner/repo shorthand
        value = f"https://github.com/{value}"
    elif not re.match(r"^[a-z][a-z0-9+.-]*://", value, re.I):
        value = f"https://{value}"

    parsed = urlparse(value)
    if parsed.scheme.lower() not in ("http", "https"):
        raise InvalidGitHubUrl("Only http(s) GitHub URLs are supported.")
    if parsed.username or parsed.password:
        raise InvalidGitHubUrl("Do not include credentials in the URL.")
    if (parsed.hostname or "").lower() not in _ALLOWED_HOSTS or parsed.port not in (None, 443, 80):
        raise InvalidGitHubUrl("Only github.com repositories are supported.")

    parts = [unquote(p) for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        raise InvalidGitHubUrl("The URL must include both an owner and a repository name.")

    owner, name = parts[0], parts[1]
    if name.lower().endswith(".git"):
        name = name[:-4]
    if not _OWNER_RE.match(owner) or "--" in owner:
        raise InvalidGitHubUrl(f"'{owner}' is not a valid GitHub owner name.")
    if not _REPO_RE.match(name) or name in _RESERVED_REPO_NAMES:
        raise InvalidGitHubUrl(f"'{name}' is not a valid GitHub repository name.")

    ref = None
    if len(parts) >= 4 and parts[2] == "tree":
        ref = "/".join(parts[3:])
        if not _REF_RE.match(ref) or ".." in ref.split("/"):
            raise InvalidGitHubUrl("The branch name in the URL is not valid.")
    return ParsedGitHubUrl(owner=owner, name=name, ref=ref)


# --------------------------------------------------------------------------- metadata

@dataclass
class RepoMetadata:
    owner: str
    name: str
    description: str | None
    default_branch: str
    size_kb: int
    private: bool
    archived: bool
    fork: bool
    stars: int
    language: str | None
    topics: list[str]
    html_url: str
    commit_sha: str | None = None
    source: str = "api"  # "api" or "archive_fallback"


def _headers(*, api: bool = True) -> dict[str, str]:
    h = {"User-Agent": "RepoMind/2.0", "Accept": "application/vnd.github+json"}
    token = get_settings().github_token
    if token and api:
        h["Authorization"] = f"Bearer {token}"
    return h


def _map_status(resp, parsed: ParsedGitHubUrl) -> None:
    """Translate GitHub HTTP errors into typed errors."""
    code = resp.status_code
    if code < 400:
        return
    remaining = resp.headers.get("x-ratelimit-remaining")
    if code == 429 or (code == 403 and remaining == "0"):
        raise GitHubRateLimited(details={"reset": resp.headers.get("x-ratelimit-reset")})
    if code == 404:
        raise RepositoryNotFound(f"Repository {parsed.full_name} was not found, or it is private.")
    if code in (401, 403):
        raise RepositoryAccessDenied(f"Repository {parsed.full_name} cannot be accessed.")
    if code == 451:
        raise RepositoryAccessDenied(f"Repository {parsed.full_name} is unavailable for legal reasons.")
    raise NetworkError(f"GitHub returned HTTP {code}.")


async def _request_with_retry(client, method: str, url: str, **kw):
    """Retry transient failures (5xx, timeouts, connection resets) with exponential backoff."""
    import asyncio
    import httpx

    attempts = get_settings().http_max_retries
    last: Exception | None = None
    for i in range(attempts):
        try:
            resp = await client.request(method, url, **kw)
            if resp.status_code >= 500 and i < attempts - 1:
                await asyncio.sleep(0.5 * 2**i)
                continue
            return resp
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last = exc
            await asyncio.sleep(0.5 * 2**i)
    raise NetworkError(f"Could not reach GitHub: {type(last).__name__}") from last


async def fetch_repo_metadata(parsed: ParsedGitHubUrl) -> RepoMetadata:
    """Fetch repository metadata and the head commit SHA.

    If the unauthenticated API rate limit is exhausted, falls back to resolving the HEAD
    commit through ``git ls-remote``-equivalent public endpoints so public repos still work.
    """
    import httpx

    s = get_settings()
    base = s.github_api_url.rstrip("/")
    async with httpx.AsyncClient(timeout=s.http_timeout_s, follow_redirects=True) as client:
        try:
            resp = await _request_with_retry(
                client, "GET", f"{base}/repos/{parsed.owner}/{parsed.name}", headers=_headers())
            _map_status(resp, parsed)
        except GitHubRateLimited:
            return await _fallback_metadata(client, parsed)
        data = resp.json()
        if data.get("private"):
            raise RepositoryAccessDenied("Private repositories are not supported without a GitHub token.")
        if data.get("size", 0) == 0 and not data.get("pushed_at"):
            raise RepositoryEmpty()
        branch = parsed.ref or data.get("default_branch") or "main"
        sha = await _resolve_sha(client, base, parsed, branch)
        return RepoMetadata(
            owner=data["owner"]["login"], name=data["name"], description=data.get("description"),
            default_branch=data.get("default_branch") or branch, size_kb=int(data.get("size", 0)),
            private=bool(data.get("private")), archived=bool(data.get("archived")),
            fork=bool(data.get("fork")), stars=int(data.get("stargazers_count", 0)),
            language=data.get("language"), topics=list(data.get("topics") or []),
            html_url=data.get("html_url") or parsed.html_url, commit_sha=sha,
        )


async def _resolve_sha(client, base: str, parsed: ParsedGitHubUrl, ref: str) -> str | None:
    resp = await _request_with_retry(
        client, "GET", f"{base}/repos/{parsed.owner}/{parsed.name}/commits/{ref}",
        headers={**_headers(), "Accept": "application/vnd.github.sha"})
    if resp.status_code == 409:  # empty repository
        raise RepositoryEmpty()
    if resp.status_code == 404:
        raise RepositoryNotFound(f"Branch '{ref}' was not found in {parsed.full_name}.")
    if resp.status_code >= 400:
        return None
    sha = resp.text.strip()
    return sha if re.fullmatch(r"[0-9a-f]{40}", sha) else None


async def _fallback_metadata(client, parsed: ParsedGitHubUrl) -> RepoMetadata:
    """Rate-limit fallback: probe the public codeload endpoint for existence."""
    ref = parsed.ref or "HEAD"
    resp = await _request_with_retry(
        client, "HEAD", f"https://codeload.github.com/{parsed.owner}/{parsed.name}/zip/{ref}",
        headers=_headers(api=False))
    if resp.status_code == 404:
        raise RepositoryNotFound(f"Repository {parsed.full_name} was not found, or it is private.")
    if resp.status_code >= 400:
        raise GitHubRateLimited()
    return RepoMetadata(
        owner=parsed.owner, name=parsed.name, description=None, default_branch=parsed.ref or "HEAD",
        size_kb=0, private=False, archived=False, fork=False, stars=0, language=None, topics=[],
        html_url=parsed.html_url, commit_sha=None, source="archive_fallback")


# --------------------------------------------------------------------------- download

async def download_archive(parsed: ParsedGitHubUrl, ref: str, dest_zip: Path) -> int:
    """Stream the repo zip to disk, aborting as soon as the size limit is crossed."""
    import httpx

    s = get_settings()
    limit = s.max_repo_size_mb * 1024 * 1024
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://codeload.github.com/{parsed.owner}/{parsed.name}/zip/{ref}"
    written = 0
    async with httpx.AsyncClient(timeout=s.http_timeout_s, follow_redirects=True) as client:
        try:
            async with client.stream("GET", url, headers=_headers(api=False)) as resp:
                _map_status(resp, parsed)
                declared = int(resp.headers.get("content-length") or 0)
                if declared and declared > limit:
                    raise RepositoryTooLarge(
                        f"Repository archive is {declared // 1048576} MB; the limit is {s.max_repo_size_mb} MB.")
                with open(dest_zip, "wb") as fh:
                    async for chunk in resp.aiter_bytes(65536):
                        written += len(chunk)
                        if written > limit:
                            raise RepositoryTooLarge(
                                f"Repository is larger than the {s.max_repo_size_mb} MB limit.")
                        fh.write(chunk)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise NetworkError(f"Download failed: {type(exc).__name__}") from exc
        except Exception:
            dest_zip.unlink(missing_ok=True)
            raise
    if written == 0:
        raise RepositoryEmpty()
    return written


def safe_extract_zip(zip_path: Path, dest: Path, *, max_total_bytes: int, max_files: int) -> int:
    """Extract a zip defensively. Returns the number of files written.

    Rejects: absolute paths, ``..`` traversal, symlinks, device files, absurd compression
    ratios (zip bombs), and archives exceeding file-count / uncompressed-size limits.
    Nothing from the archive is ever executed.
    """
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    total = 0
    count = 0
    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        raise UnsafeArchive("The repository archive is corrupt.") from exc
    with zf:
        infos = zf.infolist()
        if len(infos) > max_files * 4:
            raise RepositoryTooLarge(f"Archive contains too many entries ({len(infos)}).")
        for info in infos:
            name = info.filename.replace("\\", "/")
            posix = PurePosixPath(name)
            if posix.is_absolute() or ".." in posix.parts or re.match(r"^[A-Za-z]:", name):
                raise UnsafeArchive(f"Unsafe path in archive: {name!r}")
            mode = (info.external_attr >> 16) & 0xFFFF
            if mode and stat.S_ISLNK(mode):
                continue  # never materialize symlinks
            if mode and (stat.S_ISCHR(mode) or stat.S_ISBLK(mode) or stat.S_ISFIFO(mode)):
                continue
            if info.is_dir():
                continue
            if info.compress_size and info.file_size / max(info.compress_size, 1) > 1000 and info.file_size > 10_000_000:
                raise UnsafeArchive("Archive has a suspicious compression ratio.")
            total += info.file_size
            count += 1
            if total > max_total_bytes:
                raise RepositoryTooLarge("Repository is too large once extracted.")
            target = (dest / name).resolve()
            if dest != target and dest not in target.parents:
                raise UnsafeArchive(f"Path escapes extraction directory: {name!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, 1024 * 256)
    return count


def strip_single_root(directory: Path) -> Path:
    """GitHub zips wrap everything in ``repo-<ref>/``; return that inner directory."""
    entries = [p for p in directory.iterdir()]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return directory


async def fetch_repository(parsed: ParsedGitHubUrl, ref: str, workdir: Path) -> Path:
    """Download + safely extract a repo into ``workdir``. Returns the repository root path."""
    s = get_settings()
    if workdir.exists():
        shutil.rmtree(workdir, ignore_errors=True)
    workdir.mkdir(parents=True, exist_ok=True)
    zip_path = workdir / "_archive.zip"
    extract_dir = workdir / "src"
    try:
        await download_archive(parsed, ref, zip_path)
        files = safe_extract_zip(
            zip_path, extract_dir, max_total_bytes=s.max_extracted_mb * 1024 * 1024, max_files=s.max_files * 4)
        if files == 0:
            raise RepositoryEmpty()
    finally:
        zip_path.unlink(missing_ok=True)
    return strip_single_root(extract_dir)


def safe_join(root: Path, relative: str) -> Path:
    """Resolve a user-supplied relative path inside ``root`` or raise (path-traversal guard)."""
    root = root.resolve()
    candidate = (root / relative.lstrip("/")).resolve()
    if candidate != root and root not in candidate.parents:
        raise UnsafeArchive("Invalid file path.")
    return candidate
