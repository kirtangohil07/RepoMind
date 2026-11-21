"""Logging that cannot leak secrets: every formatted record (message *and* traceback) is redacted."""

from __future__ import annotations

import logging

from repomind_common.secrets_scan import redact_secrets


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact_secrets(super().format(record))[0]


def configure_logging(level: str = "INFO", service: str = "app") -> None:
    """Replace root handlers with a single redacting stream handler. Safe to call more than once."""
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter(f"%(asctime)s [{service}] %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.addHandler(handler)
    root.setLevel(level.upper() if isinstance(level, str) else level)
