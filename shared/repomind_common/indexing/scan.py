"""Repository scanning: decide which files are indexable (shared by indexing and manual-mode previews)."""

from __future__ import annotations

import os
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from repomind_common.analyzer import ENTRY_NAMES, MANIFESTS
from repomind_common.chunker import ChunkConfig, chunk_file
from repomind_common.ast_parser import parse_file
from repomind_common.ignore import IgnoreRules, looks_binary
from repomind_common.languages import detect_language, is_source_language
from repomind_common.secrets_scan import redact_secrets


@dataclass
class ScannedFile:
    path: str
    size: int
    language: str | None


@dataclass
class ScanResult:
    included: list[ScannedFile] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)
    skipped_samples: dict[str, list[str]] = field(default_factory=dict)
    total_files: int = 0
    total_bytes: int = 0
    dropped_over_limit: int = 0
    ignored_dirs: list[str] = field(default_factory=list)
    ignored_dir_files: dict[str, int] = field(default_factory=dict)  # only filled when counting is requested


def priority(path: str) -> tuple[int, int, str]:
    """Lower sorts first: entry points / manifests / README, then source, then everything else."""
    p = PurePosixPath(path)
    name = p.name
    lang = detect_language(path)
    if name in MANIFESTS or name in ENTRY_NAMES or name.lower().startswith("readme"):
        tier = 0
    elif is_source_language(lang):
        tier = 1
    else:
        tier = 2
    return (tier, len(p.parts), path)


def _count_files(path: str, cap: int) -> int:
    """Number of files under ``path`` (never following symlinks), stopping at ``cap`` so huge trees stay cheap."""
    n = 0
    for _, _, files in os.walk(path, followlinks=False):
        n += len(files)
        if n >= cap:
            return cap
    return n


def scan_repository(root: Path, rules: IgnoreRules, *, max_files: int, sample_per_reason: int = 8,
                    count_ignored_dirs: bool = False, count_cap: int = 20_000) -> ScanResult:
    """Walk ``root`` (never following symlinks) and classify every file.

    Ignored directories are normally pruned without being read. ``count_ignored_dirs`` (used by the manual-mode
    preview) additionally counts the files inside them, bounded by ``count_cap``, so users can see what a filter removes."""
    root = root.resolve()
    result = ScanResult()
    skipped: Counter[str] = Counter()
    samples: dict[str, list[str]] = defaultdict(list)
    included: list[ScannedFile] = []

    def skip(reason: str, rel: str) -> None:
        skipped[reason] += 1
        if len(samples[reason]) < sample_per_reason:
            samples[reason].append(rel)

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        kept = []
        for d in sorted(dirnames):
            full = os.path.join(dirpath, d)
            if os.path.islink(full):
                continue
            if rules.should_skip_dir(d):
                rel_dir = os.path.relpath(full, root).replace("\\", "/")
                if len(result.ignored_dirs) < 50:
                    result.ignored_dirs.append(rel_dir)
                if count_ignored_dirs:
                    n = _count_files(full, count_cap)
                    result.ignored_dir_files[rel_dir] = n
                    result.total_files += n
                    skipped["ignored_dir"] += n
                    if n and len(samples["ignored_dir"]) < sample_per_reason:
                        samples["ignored_dir"].append(rel_dir + "/")
                continue
            kept.append(d)
        dirnames[:] = kept
        for fname in sorted(filenames):
            full = Path(dirpath) / fname
            rel = full.relative_to(root).as_posix()
            result.total_files += 1
            if full.is_symlink():
                skip("symlink", rel)
                continue
            try:
                size = full.stat().st_size
            except OSError:
                skip("unreadable", rel)
                continue
            result.total_bytes += size
            reason = rules.skip_reason(rel, size)
            if reason:
                skip(reason, rel)
            else:
                included.append(ScannedFile(rel, size, detect_language(rel)))

    if len(included) > max_files:
        included.sort(key=lambda f: priority(f.path))
        result.dropped_over_limit = len(included) - max_files
        for f in included[max_files:]:
            skip("over_file_limit", f.path)
        included = included[:max_files]
    included.sort(key=lambda f: f.path)
    result.included = included
    result.skipped = dict(skipped)
    result.skipped_samples = dict(samples)
    return result


def preview_filtering(root: Path, rules: IgnoreRules, *, max_files: int, list_limit: int = 2000) -> dict:
    """Manual mode, step 2: what would be indexed with these filters?"""
    scan = scan_repository(root, rules, max_files=max_files, count_ignored_dirs=True)
    langs: Counter[str] = Counter(f.language or "other" for f in scan.included)
    return {
        "total_files": scan.total_files, "included": len(scan.included), "excluded": scan.skipped,
        "excluded_samples": scan.skipped_samples, "ignored_dirs": scan.ignored_dirs,
        "ignored_dir_files": scan.ignored_dir_files, "languages": dict(langs.most_common()), "included_bytes": sum(f.size for f in scan.included),
        "files": [{"path": f.path, "size": f.size, "language": f.language} for f in scan.included[:list_limit]],
        "truncated_list": len(scan.included) > list_limit, "dropped_over_limit": scan.dropped_over_limit,
        "rules": rules.to_dict(),
    }


def preview_chunking(root: Path, rules: IgnoreRules, cfg: ChunkConfig, *, max_files: int, sample_files: int = 40) -> dict:
    """Manual mode, step 3: chunk a deterministic sample and extrapolate totals."""
    scan = scan_repository(root, rules, max_files=max_files)
    ranked = sorted(scan.included, key=lambda f: priority(f.path))
    step = max(1, len(ranked) // max(1, sample_files))
    sample = ranked[::step][:sample_files]
    sizes: list[int] = []
    examples: list[dict] = []
    chunks_in_sample = 0
    sampled_bytes = 0
    for f in sample:
        try:
            raw = (root / f.path).read_bytes()
        except OSError:
            continue
        if looks_binary(raw[:8000]):
            continue
        text = raw.decode("utf-8", errors="replace")
        if cfg.redact:
            text, _ = redact_secrets(text, preserve_lines=True)
        parsed = parse_file(f.path, text)
        cs = chunk_file(f.path, text, f.language, parsed, ChunkConfig(**{**cfg.to_dict(), "redact": False}))
        chunks_in_sample += len(cs)
        sampled_bytes += f.size
        sizes += [len(c.content) for c in cs]
        for c in cs[:2]:
            if len(examples) < 8:
                examples.append({"file": f.path, "symbol": c.symbol, "kind": c.symbol_kind,
                                 "start_line": c.start_line, "end_line": c.end_line, "chars": len(c.content)})
    total_bytes = sum(f.size for f in scan.included)
    ratio = (total_bytes / sampled_bytes) if sampled_bytes else 0
    est_chunks = int(chunks_in_sample * ratio) if sampled_bytes else 0
    avg = round(sum(sizes) / len(sizes), 1) if sizes else 0
    return {
        "files_in_scope": len(scan.included), "files_sampled": len(sample), "chunks_in_sample": chunks_in_sample,
        "avg_chunk_chars": avg, "max_chunk_chars": max(sizes) if sizes else 0,
        "estimated_total_chunks": est_chunks, "estimated_embedding_tokens": int(est_chunks * avg / 4),
        "examples": examples, "config": cfg.to_dict(),
    }
