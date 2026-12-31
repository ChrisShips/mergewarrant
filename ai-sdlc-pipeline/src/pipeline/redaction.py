from __future__ import annotations

import re
from typing import Any


# A pattern may keep a readable prefix by naming it ``keep``; everything the
# pattern matches outside that group is replaced. Token-shaped patterns have no
# ``keep`` group precisely because the whole match IS the secret -- capturing it
# would re-emit the credential next to the ``[REDACTED]`` marker.
SECRET_PATTERNS = [
    re.compile(r"(?i)(?P<keep>bearer\s+)[a-z0-9._\-]{16,}"),
    re.compile(r"(?i)(?:github|ghp|gho|ghu|ghs|ghr)_[a-z0-9_]{16,}"),
    re.compile(r"(?i)sk-[a-z0-9_\-]{16,}"),  # OpenAI-compatible, incl. Bailian/DashScope keys
    re.compile(r"(?i)zai_[a-z0-9_\-]{16,}"),
    re.compile(r"(?i)(?P<keep>(?:api[_-]?key|token|secret|password)\s*[:=]\s*[\"']?)[^\"'\s]+"),
]


def redact_text(text: str) -> str:
    redacted = text
    for pattern in SECRET_PATTERNS:
        if "keep" in pattern.groupindex:
            redacted = pattern.sub(lambda match: f"{match.group('keep')}[REDACTED]", redacted)
        else:
            redacted = pattern.sub("[REDACTED]", redacted)
    return redacted


def redact_obj(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact_obj(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_obj(item) for item in value)
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if _looks_sensitive(str(key)) else redact_obj(item)
            for key, item in value.items()
        }
    return value


def _looks_sensitive(key: str) -> bool:
    return bool(re.search(r"(?i)(token|secret|password|api[_-]?key|authorization)", key))
