"""Records passed between the pipeline and the store, plus step definitions and fingerprinting."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

# Bump when parser/chunker/graph logic changes in a way that invalidates stored indexes.
INDEX_SCHEMA_VERSION = 1

# (key, label shown in the UI, progress weight)
STEPS: list[tuple[str, str, int]] = [
    ("validate", "Repository found", 4),
    ("download", "Repository downloaded", 14),
    ("scan", "Files analyzed", 10),
    ("parse", "Code parsed and chunked", 30),
    ("embed", "Embeddings generated", 30),
    ("architecture", "Architecture analyzed", 8),
    ("finalize", "Repository indexed", 4),
]
SCAN_STAGE_STEPS = ("validate", "download", "scan")

STATUS_READY = "ready"


@dataclass
class FileRecord:
    path: str
    language: str | None
    size_bytes: int
    content_hash: str
    line_count: int
    parser: str
    secret_count: int = 0
    role: str | None = None
    content: str = ""
    imports: list[str] = field(default_factory=list)  # resolved repo-internal files
    is_source: bool = True


@dataclass
class SymbolRecord:
    name: str
    kind: str
    signature: str
    start_line: int
    end_line: int
    qualified_name: str
    parent: str | None = None  # qualified name of the parent symbol
    doc: str = ""
    meta: dict = field(default_factory=dict)


@dataclass
class DepRecord:
    target_name: str  # resolved repo path when internal, else the raw module specifier
    dependency_type: str = "import"
    line: int = 0
    internal: bool = False


def make_fingerprint(rules, chunk_cfg, embedder) -> str:
    """Identifies everything that affects index *content*. If it changes, files are re-processed."""
    payload = {
        "v": INDEX_SCHEMA_VERSION,
        "rules": rules.to_dict(),
        "chunk": {k: v for k, v in chunk_cfg.to_dict().items() if k != "max_chunks_per_file"} | {
            "max_chunks_per_file": chunk_cfg.max_chunks_per_file},
        "embedder": [getattr(embedder, "name", ""), getattr(embedder, "model", ""), getattr(embedder, "dim", 0)],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:32]
