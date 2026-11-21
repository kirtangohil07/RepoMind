"""Secret detection and redaction. Used before text is stored or sent to an AI provider."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

REDACTED = "[REDACTED_SECRET]"

# (name, regex). Group "secret" (when present) is the part that gets redacted.
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private_key", re.compile(
        r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)")),
    ("aws_access_key", re.compile(r"\b(?P<secret>(?:AKIA|ASIA)[0-9A-Z]{16})\b")),
    ("github_token", re.compile(r"\b(?P<secret>gh[pousr]_[A-Za-z0-9]{30,})\b")),
    ("github_pat", re.compile(r"\b(?P<secret>github_pat_[A-Za-z0-9_]{40,})\b")),
    ("slack_token", re.compile(r"\b(?P<secret>xox[abprs]-[A-Za-z0-9-]{10,})\b")),
    ("openai_key", re.compile(r"\b(?P<secret>sk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,})\b")),
    ("google_api_key", re.compile(r"\b(?P<secret>AIza[0-9A-Za-z_-]{35})\b")),
    ("stripe_key", re.compile(r"\b(?P<secret>[sr]k_live_[0-9A-Za-z]{16,})\b")),
    ("jwt", re.compile(r"\b(?P<secret>eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})\b")),
    ("url_credentials", re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/:@]+:(?P<secret>[^\s/@]{3,})@")),
    # key = "value" assignments with suspicious names
    ("generic_assignment", re.compile(
        r"""(?ix)\b(?:[a-z0-9_.-]*(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key)[a-z0-9_.-]*)
        \s*[:=]\s*['"](?P<secret>[^'"\s]{8,})['"]""")),
]

_PLACEHOLDER = re.compile(
    r"(?i)^(?:x{3,}|\*{3,}|\.{3,}|<.*>|\$\{.*\}|%\(.*\)s|your[_-]|changeme|example|placeholder|dummy|test|none|null|todo|secret|password|process\.env|os\.environ|\{\{)")

SECRET_FILENAMES = frozenset({
    ".env", ".env.local", ".env.production", ".env.development", ".env.staging", ".env.test",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".npmrc", ".pypirc", ".netrc",
    "credentials", "credentials.json", "service-account.json", "secrets.yml", "secrets.yaml",
})
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks")
SAFE_ENV_TEMPLATES = (".env.example", ".env.sample", ".env.template", ".env.dist", ".env.defaults")


@dataclass(frozen=True)
class SecretFinding:
    kind: str
    start: int
    end: int
    line: int


def is_secret_file(path: str) -> bool:
    """Files that normally hold real credentials. Templates like .env.example are safe."""
    name = PurePosixPath(path.replace("\\", "/")).name.lower()
    if name in SAFE_ENV_TEMPLATES:
        return False
    if name in SECRET_FILENAMES or name.endswith(SECRET_SUFFIXES):
        return True
    return name.startswith(".env.") and name not in SAFE_ENV_TEMPLATES


def _is_placeholder(value: str) -> bool:
    return bool(_PLACEHOLDER.match(value))


def find_secrets(text: str) -> list[SecretFinding]:
    findings: list[SecretFinding] = []
    for kind, pattern in _PATTERNS:
        for m in pattern.finditer(text):
            start, end = (m.start("secret"), m.end("secret")) if "secret" in pattern.groupindex and m.group("secret") else (m.start(), m.end())
            if kind in ("generic_assignment", "url_credentials") and _is_placeholder(text[start:end]):
                continue
            findings.append(SecretFinding(kind, start, end, text.count("\n", 0, start) + 1))
    findings.sort(key=lambda f: (f.start, f.end))
    return findings


def redact_secrets(text: str, *, preserve_lines: bool = False) -> tuple[str, list[SecretFinding]]:
    """Replace every detected secret value; returns (clean_text, findings).

    ``preserve_lines`` keeps the original line count (multi-line secrets such as private keys
    are replaced by the marker plus the same number of newlines) so line numbers stay valid.
    """
    findings = find_secrets(text)
    if not findings:
        return text, []
    out: list[str] = []
    cursor = 0
    for f in findings:
        if f.start < cursor:  # overlapping match, already covered
            continue
        out.append(text[cursor:f.start])
        out.append(REDACTED + ("\n" * text.count("\n", f.start, f.end) if preserve_lines else ""))
        cursor = f.end
    out.append(text[cursor:])
    return "".join(out), findings
