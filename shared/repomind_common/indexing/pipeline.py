"""The indexing job: validate -> download -> scan -> parse+chunk -> embed -> architecture -> finalize.

Properties
  * Never executes repository code (static analysis only; files are read as bytes).
  * Memory-light: files are processed in small batches; embeddings are paged from the database.
  * Cached: same commit + same settings + fully embedded => reused without any work.
  * Incremental: unchanged files (by content hash) keep their chunks and embeddings.
  * Resumable: embedding progress lives in the data, so a crashed/cancelled job continues where it stopped.
  * Cancellable: the cancel flag is polled between files and embedding batches.
  * Safe failure: a failed re-index never destroys a previously working index unless it had already started changing it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from repomind_common.ai.embedding_pipeline import embed_texts
from repomind_common.ai.prompts import build_analysis_prompt, extract_json
from repomind_common.analyzer import analyze_project
from repomind_common.ast_parser import parse_file
from repomind_common.chunker import ChunkConfig, chunk_file
from repomind_common.config import Settings, get_settings
from repomind_common.errors import (
    IndexingCancelled, IndexingFailed, RepoMindError, RepositoryEmpty, RepositoryNotFound, RepositoryTooLarge,
    UnsupportedRepository,
)
from repomind_common.github import fetch_repo_metadata, fetch_repository, parse_github_url
from repomind_common.ignore import IgnoreRules, looks_binary
from repomind_common.imports import ImportResolver
from repomind_common.indexing.architecture import assign_role, build_architecture, validate_ai_analysis
from repomind_common.indexing.models import (
    SCAN_STAGE_STEPS, DepRecord, FileRecord, SymbolRecord, make_fingerprint,
)
from repomind_common.indexing.progress import ProgressTracker
from repomind_common.indexing.scan import ScanResult, preview_chunking, preview_filtering, scan_repository
from repomind_common.languages import detect_language
from repomind_common.secrets_scan import redact_secrets

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- per-file work (runs in threads)

def process_file(root: Path, rel: str, prev_hash: str | None, rules: IgnoreRules, cfg: ChunkConfig,
                 resolver: ImportResolver, roles: dict[str, list[str]]):
    """Read, validate, parse and chunk one file. Returns a tagged tuple; never raises for bad files."""
    try:
        full = (root / rel)
        if full.is_symlink():
            return ("skip", rel, "symlink")
        raw = full.read_bytes()
    except OSError:
        return ("skip", rel, "unreadable")
    if len(raw) > rules.max_file_size_bytes:
        return ("skip", rel, "too_large")
    if looks_binary(raw[:8000]):
        return ("skip", rel, "binary")
    digest = hashlib.sha256(raw).hexdigest()
    if prev_hash is not None and prev_hash == digest:
        return ("unchanged", rel, digest)
    text = raw.decode("utf-8", errors="replace")
    if text.count("\ufffd") > max(8, len(text) * 0.05):
        return ("skip", rel, "not_text")
    if rules.is_generated(text):
        return ("skip", rel, "generated")

    lang = detect_language(rel)
    findings = []
    if cfg.redact:
        text, findings = redact_secrets(text, preserve_lines=True)  # line numbers are preserved
    parsed = parse_file(rel, text)  # parse the redacted text: no secrets leak into signatures/docs
    chunks = chunk_file(rel, text, lang, parsed, dataclasses.replace(cfg, redact=False))

    imports: list[str] = []
    deps: list[DepRecord] = []
    for d in parsed.dependencies:
        resolved = resolver.resolve(rel, d.target_name, parsed.language, d.names)
        if resolved:
            for target in sorted(resolved):
                deps.append(DepRecord(target, d.dependency_type, d.line, True))
                if target not in imports:
                    imports.append(target)
        else:
            deps.append(DepRecord(d.target_name, d.dependency_type, d.line, False))
    symbols = [SymbolRecord(s.name, s.kind, s.signature, s.start_line, s.end_line, s.qualified_name, s.parent,
                            s.doc, s.meta) for s in parsed.symbols]
    record = FileRecord(path=rel, language=lang, size_bytes=len(raw), content_hash=digest,
                        line_count=len(text.splitlines()), parser=parsed.parser, secret_count=len(findings),
                        role=assign_role(rel, roles), content=text, imports=imports)
    return ("ok", record, symbols, deps, chunks)


# --------------------------------------------------------------------------- pipeline

class _Ctx:
    def __init__(self, job: dict, repo: dict, tracker: ProgressTracker):
        self.job, self.repo, self.tracker = job, repo, tracker
        self.repo_id: str = repo["id"]
        self.stage: str = (job.get("settings") or {}).get("stage", "index")
        self.force: bool = bool((job.get("settings") or {}).get("force"))
        self.mutated = False
        self.stats: dict = {}
        self.had_index = bool(repo.get("indexed_commit_sha"))
        self.workdir: Path | None = None


class IndexPipeline:
    def __init__(self, store, *, embedder, llm=None, fetcher=None, metadata_fetcher=None,
                 settings: Settings | None = None, workdir_root: Path | str | None = None):
        self.store, self.embedder, self.llm = store, embedder, llm
        self.s = settings or get_settings()
        self.fetcher = fetcher or fetch_repository
        self.metadata_fetcher = metadata_fetcher or fetch_repo_metadata
        self.workdir_root = Path(workdir_root or Path(self.s.cache_dir) / "repos")

    # ------------------------------------------------------------------ public entry
    async def run(self, job_id: str) -> dict:
        t0 = time.monotonic()
        job = await self.store.get_job(job_id)
        if not job:
            raise IndexingFailed(f"Index job {job_id} does not exist.")
        repo = await self.store.get_repository(job["repository_id"])
        if not repo:
            raise IndexingFailed("Repository no longer exists.")
        stage = (job.get("settings") or {}).get("stage", "index")
        tracker = ProgressTracker(self.store, job_id, only=SCAN_STAGE_STEPS if stage == "scan" else None)
        ctx = _Ctx(job, repo, tracker)
        await self.store.update_job(job_id, status="running", started_at=_utcnow(), attempt=(job.get("attempt") or 0) + 1,
                                    error=None, error_code=None)
        await self.store.update_repository(ctx.repo_id, index_status="indexing", error_message=None, error_code=None)
        try:
            await asyncio.wait_for(self._execute(ctx), timeout=self.s.index_timeout_s)
            ctx.stats["duration_s"] = round(time.monotonic() - t0, 2)
            await self.store.update_job(job_id, status="completed", progress=100, current_step=None, stats=ctx.stats,
                                        steps=tracker.steps, finished_at=_utcnow())
            logger.info("index job %s completed in %.1fs: %s", job_id, ctx.stats["duration_s"], self._log_stats(ctx.stats))
            return {"status": "completed", **ctx.stats}
        except IndexingCancelled:
            return await self._fail(ctx, "cancelled", "indexing_cancelled", "Indexing was cancelled.", t0)
        except RepoMindError as exc:
            await tracker.fail(exc.message)
            return await self._fail(ctx, "failed", exc.code, exc.message, t0)
        except asyncio.TimeoutError:
            limit = self.s.index_timeout_s
            msg = f"Indexing timed out after {limit // 60 if limit >= 60 else limit} {'minutes' if limit >= 60 else 'seconds'}."
            await tracker.fail(msg)
            return await self._fail(ctx, "failed", "indexing_timeout", msg, t0)
        except asyncio.CancelledError:  # worker shutting down
            await self._fail(ctx, "failed", "interrupted", "Indexing was interrupted; it will resume if retried.", t0)
            raise
        except Exception as exc:
            logger.exception("index job %s crashed", job_id)
            msg = f"Indexing failed unexpectedly ({type(exc).__name__}). Check the worker logs."
            await tracker.fail(msg)
            return await self._fail(ctx, "failed", "internal_error", msg, t0)
        finally:
            if ctx.workdir and ctx.stage != "scan" and not self.s.keep_workdir:
                shutil.rmtree(ctx.workdir, ignore_errors=True)

    @staticmethod
    def _log_stats(stats: dict) -> str:
        keep = ("files_indexed", "files_unchanged", "files_deleted", "chunks_total", "reused", "truncated")
        return " ".join(f"{k}={stats[k]}" for k in keep if k in stats)

    async def _fail(self, ctx: _Ctx, status: str, code: str, message: str, t0: float) -> dict:
        ctx.stats["duration_s"] = round(time.monotonic() - t0, 2)
        try:
            await self.store.update_job(ctx.job["id"], status=status, error=None if status == "cancelled" else message,
                                        error_code=code, finished_at=_utcnow(), stats=ctx.stats,
                                        steps=ctx.tracker.steps, current_step=None)
            if ctx.had_index:  # keep serving the previous index unless this run had started changing it
                repo_status = "stale" if ctx.mutated else "ready"
            else:
                repo_status = "cancelled" if status == "cancelled" else ("pending" if ctx.stage == "scan" else "failed")
            await self.store.update_repository(ctx.repo_id, index_status=repo_status,
                                               error_message=None if status == "cancelled" else message, error_code=code)
        except Exception:
            logger.exception("could not record failure for job %s", ctx.job["id"])
        return {"status": status, "error_code": code, "error": message}

    # ------------------------------------------------------------------ steps
    async def _execute(self, ctx: _Ctx) -> None:
        tr, store, repo = ctx.tracker, self.store, ctx.repo
        job_settings = ctx.job.get("settings") or {}
        repo_settings = repo.get("settings") or {}
        rules = IgnoreRules.from_settings({**(repo_settings.get("filters") or {}), **(job_settings.get("filters") or {})})
        cfg = ChunkConfig.from_settings({**(repo_settings.get("chunking") or {}), **(job_settings.get("chunking") or {})})
        fingerprint = make_fingerprint(rules, cfg, self.embedder)

        # ---- 1. validate (cheap checks first: fail before downloading anything)
        await tr.begin("validate", "Checking repository")
        if ctx.stage != "scan":
            self.embedder.check_configured()
        parsed = parse_github_url(repo.get("github_url") or repo.get("clone_url") or f"{repo['owner']}/{repo['name']}")
        if repo_settings.get("ref") or job_settings.get("ref"):  # branch/tag chosen by the user
            parsed = dataclasses.replace(parsed, ref=job_settings.get("ref") or repo_settings["ref"])
        meta = await self.metadata_fetcher(parsed)
        if meta.size_kb > self.s.max_repo_size_mb * 1024:
            raise RepositoryTooLarge(f"This repository is about {meta.size_kb // 1024} MB; the limit is "
                                     f"{self.s.max_repo_size_mb} MB.")
        commit = meta.commit_sha
        await store.update_repository(ctx.repo_id, description=meta.description, default_branch=meta.default_branch,
                                      commit_sha=commit, stars=meta.stars, size_kb=meta.size_kb,
                                      html_url=meta.html_url, github_url=parsed.html_url)
        await store.update_job(ctx.job["id"], commit_sha=commit)
        ctx.stats.update(commit_sha=commit, branch=meta.default_branch)
        await tr.done("validate", f"{meta.owner}/{meta.name}" + (f" @ {commit[:7]}" if commit else ""))

        # ---- cache: identical commit + settings + fully embedded index => nothing to do
        if ctx.stage != "scan" and not ctx.force and commit and repo.get("indexed_commit_sha") == commit \
                and repo_settings.get("index_fingerprint") == fingerprint:
            counts = await store.chunk_counts(ctx.repo_id)
            if counts["total"] > 0 and counts["embedded"] == counts["total"]:
                for key in ("download", "scan", "parse", "embed", "architecture"):
                    await tr.skip(key, "Reused existing index (same commit)")
                await store.update_repository(ctx.repo_id, index_status="ready", error_message=None, error_code=None)
                await tr.done("finalize", "Index is up to date")
                ctx.stats.update(reused=True, chunks_total=counts["total"])
                return

        # ---- 2. download
        await tr.begin("download", "Downloading source archive")
        root = await self._download(ctx, parsed, commit or parsed.ref or meta.default_branch)
        await tr.done("download", "Source downloaded and extracted safely")

        # ---- 3. scan + analyze
        await tr.begin("scan", "Analyzing project structure")
        scan: ScanResult = await asyncio.to_thread(scan_repository, root, rules, max_files=self.s.max_files)
        if scan.total_files == 0:
            raise RepositoryEmpty()
        if not scan.included:
            raise UnsupportedRepository(
                "No indexable source files were found (everything was filtered out or is an unsupported file type).")
        analysis_obj = await asyncio.to_thread(analyze_project, root, rules)
        analysis = analysis_obj.to_dict()
        analysis["test_files"] = analysis.get("test_files", [])[:50]
        ctx.stats.update(files_scanned=scan.total_files, files_in_scope=len(scan.included),
                         files_skipped=scan.skipped, truncated=bool(scan.dropped_over_limit))
        scan_summary = {"total_files": scan.total_files, "included": len(scan.included), "skipped": scan.skipped,
                        "dropped_over_limit": scan.dropped_over_limit, "ignored_dirs": scan.ignored_dirs[:30]}
        await tr.done("scan", f"{scan.total_files} files analyzed, {len(scan.included)} in scope; "
                              f"{', '.join(analysis.get('project_types') or ['project type unknown'])}")
        if ctx.stage == "scan":
            # Manual mode: show what these filter/chunk settings would do before committing to a full index.
            preview = {
                "filtering": await asyncio.to_thread(preview_filtering, root, rules, max_files=self.s.max_files),
                "chunking": await asyncio.to_thread(preview_chunking, root, rules, cfg, max_files=self.s.max_files),
            }
            analysis["preview"] = preview
            await store.update_repository(ctx.repo_id, index_status="pending", analysis={**analysis, "scan": scan_summary},
                                          languages=analysis.get("languages") or {}, frameworks=analysis.get("frameworks") or [])
            return

        # ---- 4. parse + chunk (+ store). Embeddings are produced in the next step.
        await self._parse_and_store(ctx, root, scan, analysis, rules, cfg, fingerprint)

        # ---- 5. embed
        await self._embed(ctx)

        # ---- 6. architecture
        await tr.begin("architecture", "Building architecture graph")
        files = await store.list_files(ctx.repo_id)
        arch = build_architecture(analysis, files)
        ai = await self._enrich(ctx, analysis, arch, files)
        if ai:
            arch["ai"] = ai
        await store.update_repository(ctx.repo_id, architecture=arch)
        ctx.stats["architecture"] = {"components": arch["stats"]["components"], "edges": len(arch["edges"]),
                                     "ai_summary": bool(ai)}
        await tr.done("architecture", f"{arch['stats']['components']} components, {len(arch['edges'])} connections")

        # ---- 7. finalize
        await tr.begin("finalize", "Finalizing")
        await store.link_dependencies(ctx.repo_id)
        counts = await store.chunk_counts(ctx.repo_id)
        await store.update_repository(
            ctx.repo_id, index_status="ready", indexed_commit_sha=commit, commit_sha=commit,
            languages=analysis.get("languages") or {}, frameworks=analysis.get("frameworks") or [],
            analysis={**analysis, "scan": scan_summary}, chunk_count=counts["total"],
            file_count=len(files), symbol_count=await store.symbol_count(ctx.repo_id),
            settings={**(ctx.repo.get("settings") or {}), "index_fingerprint": fingerprint, "filters": rules.to_dict(),
                      "chunking": cfg.to_dict()},
            last_indexed_at=_utcnow(), error_message=None, error_code=None)
        ctx.stats.update(chunks_total=counts["total"], chunks_embedded=counts["embedded"], files_total=len(files))
        await tr.done("finalize", f"{len(files)} files, {counts['total']} chunks")

    # ------------------------------------------------------------------ download
    async def _download(self, ctx: _Ctx, parsed, ref: str) -> Path:
        workdir = self.workdir_root / ctx.repo_id
        ctx.workdir = workdir
        marker = workdir / ".marker.json"
        if marker.exists():
            try:
                m = json.loads(marker.read_text())
                reuse = workdir / m["root"]
                if m.get("ref") == ref and reuse.is_dir():
                    return reuse
            except (OSError, ValueError, KeyError):
                pass
        try:
            root = await self.fetcher(parsed, ref, workdir)
        except RepositoryNotFound:
            if ref in (parsed.ref, "HEAD"):
                raise
            root = await self.fetcher(parsed, parsed.ref or "HEAD", workdir)  # sha not downloadable -> branch tip
        marker.write_text(json.dumps({"ref": ref, "root": str(Path(root).relative_to(workdir))}))
        return Path(root)

    # ------------------------------------------------------------------ parse + chunk
    async def _parse_and_store(self, ctx, root: Path, scan: ScanResult, analysis: dict, rules, cfg, fingerprint) -> None:
        tr, store = ctx.tracker, self.store
        await tr.begin("parse", "Parsing source files")
        existing = await store.existing_files(ctx.repo_id)
        reprocess_all = ctx.force or (ctx.repo.get("settings") or {}).get("index_fingerprint") != fingerprint
        in_scope = {f.path for f in scan.included}
        removed = sorted(p for p in existing if p not in in_scope)
        if removed:
            ctx.mutated = True
            await store.delete_files(ctx.repo_id, removed)
        resolver = ImportResolver(in_scope)
        roles = analysis.get("roles") or {}
        counts = {"new": 0, "updated": 0, "unchanged": 0, "skipped": 0}
        skipped: dict[str, int] = dict(ctx.stats.get("files_skipped") or {})
        chunk_total = sum(e["chunk_count"] for p, e in existing.items() if p in in_scope and not reprocess_all)
        n_symbols = secret_files = new_chunks = 0
        sem = asyncio.Semaphore(max(1, self.s.index_file_concurrency))
        batch = max(1, self.s.index_batch_files)
        files = scan.included
        ctx.stats["truncated_chunks"] = False

        async def work(f):
            async with sem:
                prev = None if reprocess_all else (existing.get(f.path) or {}).get("content_hash")
                return await asyncio.to_thread(process_file, root, f.path, prev, rules, cfg, resolver, roles)

        for i in range(0, len(files), batch):
            results = await asyncio.gather(*[work(f) for f in files[i:i + batch]])
            for res in results:
                tag = res[0]
                if tag == "unchanged":
                    counts["unchanged"] += 1
                elif tag == "skip":
                    counts["skipped"] += 1
                    skipped[res[2]] = skipped.get(res[2], 0) + 1
                    if res[1] in existing:  # became un-indexable (e.g. now too large): drop stale rows
                        ctx.mutated = True
                        await store.delete_files(ctx.repo_id, [res[1]])
                else:
                    _, record, symbols, deps, chunks = res
                    prior = (existing.get(record.path) or {}).get("chunk_count", 0) if not reprocess_all else 0
                    if chunk_total - prior + len(chunks) > self.s.max_chunks:
                        ctx.stats["truncated_chunks"] = True
                        skipped["chunk_limit"] = skipped.get("chunk_limit", 0) + 1
                        ctx.mutated = True
                        await store.delete_files(ctx.repo_id, [record.path])
                        continue
                    ctx.mutated = True
                    await store.save_file(ctx.repo_id, record, symbols, deps, chunks)
                    counts["updated" if record.path in existing else "new"] += 1
                    chunk_total += len(chunks) - prior
                    new_chunks += len(chunks)
                    n_symbols += len(symbols)
                    secret_files += 1 if record.secret_count else 0
            await tr.advance("parse", min(1.0, (i + batch) / len(files)),
                             f"{min(i + batch, len(files))}/{len(files)} files")
        ctx.stats.update(files_new=counts["new"], files_updated=counts["updated"], files_unchanged=counts["unchanged"],
                         files_indexed=counts["new"] + counts["updated"] + counts["unchanged"], files_deleted=len(removed),
                         files_skipped=skipped, chunks_new=new_chunks, symbols_new=n_symbols,
                         files_with_secrets_redacted=secret_files)
        # Every file now matches this fingerprint, so a cancelled/crashed run can resume at the embed step
        # instead of reprocessing (and re-embedding) everything.
        saved = {**(ctx.repo.get("settings") or {}), "index_fingerprint": fingerprint, "filters": rules.to_dict(),
                 "chunking": cfg.to_dict()}
        await store.update_repository(ctx.repo_id, settings=saved)
        ctx.repo["settings"] = saved
        await tr.done("parse", f"{counts['new'] + counts['updated']} files parsed, {counts['unchanged']} unchanged, "
                               f"{new_chunks} new chunks")

    # ------------------------------------------------------------------ embed
    async def _embed(self, ctx: _Ctx) -> None:
        tr, store = ctx.tracker, self.store
        await tr.begin("embed", "Generating embeddings")
        await store.reset_failed_embeddings(ctx.repo_id)
        before = await store.chunk_counts(ctx.repo_id)
        pending_total = before["total"] - before["embedded"]
        done = failed = batches = splits = 0
        page = max(1, self.s.embed_batch_size) * 4
        t0 = time.monotonic()
        if pending_total == 0:
            await tr.done("embed", "All chunks already embedded")
        else:
            while True:
                rows = await store.pending_embeddings(ctx.repo_id, page)
                if not rows:
                    break

                async def persist(indices, vecs, rows=rows):  # save each batch the moment it succeeds
                    nonlocal done
                    await store.save_embeddings([(rows[i]["id"], v) for i, v in zip(indices, vecs)], self.embedder.model)
                    done += len(indices)
                    await tr.advance("embed", min(1.0, (done + failed) / pending_total), f"{done + failed}/{pending_total} chunks")

                vectors, st = await embed_texts(
                    self.embedder, [r["text"] for r in rows], batch_size=self.s.embed_batch_size,
                    concurrency=self.s.embed_concurrency, max_chars=self.s.embed_max_chars,
                    cancel_check=lambda: tr.check_cancel(force=True), on_batch=persist)
                bad = [r["id"] for r, v in zip(rows, vectors) if v is None]
                if bad:
                    await store.mark_embedding_failed(bad)
                failed += len(bad)
                batches += st.batches
                splits += st.split_retries
                await tr.advance("embed", min(1.0, (done + failed) / pending_total), f"{done + failed}/{pending_total} chunks")
            detail = f"{done} chunks embedded" + (f", {failed} failed" if failed else "")
            await tr.done("embed", detail)
        if pending_total and failed / pending_total > 0.5:
            raise IndexingFailed(f"Most chunks could not be embedded ({failed} of {pending_total}). "
                                 "Check your embedding provider settings and API key, then re-index.")
        ctx.stats["embedding"] = {"provider": self.embedder.name, "model": self.embedder.model, "embedded": done,
                                  "failed": failed, "batches": batches, "split_retries": splits,
                                  "seconds": round(time.monotonic() - t0, 2)}
        if failed:
            ctx.stats["warnings"] = [f"{failed} chunks could not be embedded and are only searchable by keyword."]

    # ------------------------------------------------------------------ optional LLM summary
    async def _enrich(self, ctx: _Ctx, analysis: dict, arch: dict, files: list[dict]) -> dict | None:
        llm = self.llm
        if not llm or not getattr(llm, "generative", False):
            return None
        try:
            known = {f["path"] for f in files}
            wanted = list(dict.fromkeys((analysis.get("docs") or [])[:2] + (analysis.get("entry_points") or [])[:4]
                                        + [m["path"] for m in arch.get("most_imported", [])[:4]]))
            rows = await self.store.chunks_for_paths(ctx.repo_id, wanted, 14)
            chunks = [SimpleNamespace(id="", language=None, **r) for r in rows]
            light = {**ctx.repo, "analysis": analysis,
                     "architecture": {"edges": [{"from": e["from"], "to": e["to"]} for e in arch["edges"][:15]]}}
            system, messages = build_analysis_prompt(light, chunks)
            comp = await asyncio.wait_for(
                llm.complete(messages, system=system, max_tokens=1500, temperature=0.1, json_mode=True), timeout=90)
            obj = extract_json(comp.text)
            if not obj:
                return None
            out = validate_ai_analysis(obj, known)
            out["model"] = getattr(llm, "model", "")
            out["tokens"] = {"input": comp.usage.input_tokens, "output": comp.usage.output_tokens}
            return out
        except IndexingCancelled:
            raise
        except Exception as exc:  # a missing summary must never fail indexing
            logger.warning("architecture summary skipped: %s", type(exc).__name__)
            ctx.stats["llm_enrichment"] = f"skipped ({type(exc).__name__})"
            return None
