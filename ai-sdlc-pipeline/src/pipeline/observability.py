from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Any, Iterator

_tracer: Any | None = None

try:
    from opentelemetry import trace as _otel  # type: ignore[import-not-found]

    _tracer = _otel.get_tracer("ai-sdlc-pipeline")
except Exception:
    pass


@contextmanager
def span(name: str, **attrs: object) -> Iterator[None]:
    start = time.perf_counter()
    if _tracer:
        with _tracer.start_as_current_span(name) as active_span:
            for key, value in attrs.items():
                active_span.set_attribute(key, str(value))
            try:
                yield
            finally:
                active_span.set_attribute("latency_s", round(time.perf_counter() - start, 3))
    else:
        yield
