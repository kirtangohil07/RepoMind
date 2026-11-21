"""Language / file-type tables shared by the filter, parser and analyzer."""

from __future__ import annotations

from pathlib import PurePosixPath

EXTENSION_LANGUAGE: dict[str, str] = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "tsx",
    ".go": "go", ".rs": "rust", ".java": "java", ".kt": "kotlin", ".kts": "kotlin",
    ".rb": "ruby", ".php": "php", ".cs": "csharp", ".swift": "swift", ".scala": "scala",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".hpp": "cpp",
    ".sh": "shell", ".bash": "shell", ".zsh": "shell",
    ".sql": "sql", ".html": "html", ".css": "css", ".scss": "scss", ".vue": "vue",
    ".svelte": "svelte", ".lua": "lua", ".dart": "dart", ".ex": "elixir", ".exs": "elixir",
}

# Config / docs / data: indexed as text, not parsed for symbols.
TEXT_EXTENSION_LANGUAGE: dict[str, str] = {
    ".md": "markdown", ".mdx": "markdown", ".rst": "rst", ".txt": "text",
    ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".ini": "ini",
    ".cfg": "ini", ".xml": "xml", ".gradle": "gradle", ".tf": "terraform",
    ".proto": "protobuf", ".graphql": "graphql", ".env": "env",
}

SPECIAL_FILENAMES: dict[str, str] = {
    "dockerfile": "dockerfile", "makefile": "makefile", "gemfile": "ruby",
    "rakefile": "ruby", "procfile": "text", "jenkinsfile": "groovy",
}

BINARY_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".avif", ".tiff", ".psd",
    ".pdf", ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".jar", ".war",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".o", ".a", ".class", ".pyc", ".pyo", ".wasm",
    ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp3", ".mp4", ".mov", ".avi", ".wav",
    ".ogg", ".webm", ".sqlite", ".db", ".pickle", ".pkl", ".npy", ".parquet", ".onnx", ".pt",
})


def detect_language(path: str) -> str | None:
    """Return a language for any indexable file, or None."""
    p = PurePosixPath(path.replace("\\", "/"))
    name = p.name.lower()
    if name in SPECIAL_FILENAMES:
        return SPECIAL_FILENAMES[name]
    if name.startswith(".env"):
        return "env"
    suffix = p.suffix.lower()
    return EXTENSION_LANGUAGE.get(suffix) or TEXT_EXTENSION_LANGUAGE.get(suffix)


def is_source_language(language: str | None) -> bool:
    return bool(language) and language in set(EXTENSION_LANGUAGE.values())
