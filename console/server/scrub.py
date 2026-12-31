from __future__ import annotations

from pathlib import Path
from typing import Any

from pipeline.redaction import _looks_sensitive, redact_text

# ``pipeline.redaction`` masks credentials, which is the risk that matters for
# the pipeline's own artifacts on disk. The console has a second exposure the
# pipeline does not: it is meant to be screenshared and screenshotted, so
# absolute filesystem paths (``evidence_path``, ``target_repo``, ``sandbox_path``)
# would leak the operator's home directory and machine layout to whoever is
# watching. We collapse those here rather than in ``pipeline.redaction`` because
# the pipeline needs the real paths to keep working.

WORKSPACE_TOKEN = "<workspace>"
HOME_TOKEN = "~"


class Scrubber:
    """Applies credential redaction, then collapses local filesystem paths."""

    def __init__(self, workspace_root: Path) -> None:
        # Longest first: the workspace root usually lives under the home
        # directory, and substituting home first would leave a half-rewritten
        # path such as ``~/projects/...`` that never matches the workspace.
        self._replacements = sorted(
            {
                str(workspace_root.resolve()): WORKSPACE_TOKEN,
                str(Path.home().resolve()): HOME_TOKEN,
            }.items(),
            key=lambda item: len(item[0]),
            reverse=True,
        )

    def text(self, value: str) -> str:
        cleaned = redact_text(value)
        for needle, token in self._replacements:
            cleaned = cleaned.replace(needle, token)
        return cleaned

    def obj(self, value: Any) -> Any:
        """Redact credentials and rewrite paths across the whole tree."""
        return self._walk(value)

    def _walk(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self._walk(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self._walk(item) for item in value)
        if isinstance(value, dict):
            return {
                key: "[REDACTED]" if self._must_mask(key, item) else self._walk(item)
                for key, item in value.items()
            }
        return value

    @staticmethod
    def _must_mask(key: Any, value: Any) -> bool:
        """Mask sensitive-looking keys, but never numeric telemetry.

        ``pipeline.redaction._looks_sensitive`` matches on the substring
        ``token``, which is correct for ``auth_token`` and wrong for
        ``token_usage``: masking the latter replaced a dict of counters with a
        string, and a non-empty string then read as "cost tracking is on" to
        every consumer downstream. A credential is always a string, so numeric
        payloads under a sensitive-looking key are kept.
        """
        if not _looks_sensitive(str(key)):
            return False
        return not _is_numeric_payload(value)


def _is_numeric_payload(value: Any) -> bool:
    """True for numbers, and for containers holding only numbers."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, dict):
        return all(_is_numeric_payload(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return all(_is_numeric_payload(item) for item in value)
    return False
