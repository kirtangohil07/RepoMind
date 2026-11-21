"""Input validation/cleaning shared by services (the API layer adds pydantic on top)."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime

from repomind_common.errors import NotFound, ValidationFailed

_GLOB_OK = re.compile(r"^[\w.*?\[\]/@+\-!{},]{1,120}$")
_DIR_OK = re.compile(r"^[\w.@+\-/]{1,120}$")


def parse_uuid(value: object, what: str = "resource") -> str:
    """Return a canonical UUID string or raise NotFound (so malformed ids never reach SQL casts)."""
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        raise NotFound(f"{what.capitalize()} not found.") from None


def clean_path(path: object, *, max_len: int = 1000) -> str:
    """Normalise a repository-relative path from user input."""
    if not isinstance(path, str) or not path.strip():
        raise ValidationFailed("A file path is required.")
    p = path.replace("\\", "/").strip().lstrip("/")
    if "\x00" in p or len(p) > max_len:
        raise ValidationFailed("Invalid file path.")
    if any(seg == ".." for seg in p.split("/")):
        raise ValidationFailed("Invalid file path.")
    return p


def clean_filter_overrides(raw: object) -> dict:
    """Keep only valid manual-mode filter settings; silently drop everything else."""
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    if isinstance(raw.get("ignored_dirs"), list):
        dirs = [str(d).strip().strip("/") for d in raw["ignored_dirs"][:100]]
        out["ignored_dirs"] = [d for d in dirs if d and _DIR_OK.match(d) and ".." not in d]
    for key in ("ignored_globs", "include_globs"):
        if isinstance(raw.get(key), list):
            out[key] = [str(g).strip() for g in raw[key][:100] if _GLOB_OK.match(str(g).strip())]
    v = raw.get("max_file_size_kb")
    if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 4096:
        out["max_file_size_kb"] = v
    return out


def clean_chunk_overrides(raw: object) -> dict:
    if not isinstance(raw, dict):
        return {}
    ranges = {"max_chars": (300, 8000), "min_chars": (0, 2000), "overlap_lines": (0, 20), "max_chunks_per_file": (1, 2000)}
    out: dict = {}
    for k, (lo, hi) in ranges.items():
        v = raw.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi:
            out[k] = v
    if isinstance(raw.get("redact"), bool):
        out["redact"] = raw["redact"]
    return out


def clean_settings(raw: object) -> dict:
    """User-supplied manual-mode settings -> sanitised {filters, chunking} (only keys that were provided)."""
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    if "filters" in raw:
        out["filters"] = clean_filter_overrides(raw["filters"])
    if "chunking" in raw:
        out["chunking"] = clean_chunk_overrides(raw["chunking"])
    return out


def jsonable(value):
    """Recursively convert datetimes/UUIDs so results are plain JSON."""
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value
