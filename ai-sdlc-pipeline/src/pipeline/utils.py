from __future__ import annotations

import ast
import difflib
import hashlib
import ipaddress
import shutil
import sys
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


RUNTIME_PATH_PARTS = {
    ".mypy_cache",
    ".pipeline",
    ".pipeline-artifacts",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
}


def _is_runtime_path(path: Path) -> bool:
    return any(part in RUNTIME_PATH_PARTS for part in path.parts)


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def copy_tree(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(
        src,
        dst,
        ignore=shutil.ignore_patterns(*RUNTIME_PATH_PARTS),
    )


def hash_tree(root: Path) -> str:
    digest = hashlib.sha256()
    for file_path in sorted(
        p
        for p in root.rglob("*")
        if p.is_file() and not _is_runtime_path(p.relative_to(root))
    ):
        relative = file_path.relative_to(root)
        digest.update(str(relative).replace("\\", "/").encode("utf-8"))
        digest.update(b"\0")
        digest.update(file_path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def unified_diff(before: str, after: str, fromfile: str, tofile: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=fromfile,
            tofile=tofile,
        )
    )


def parse_python_file(path: Path) -> ast.AST:
    return ast.parse(read_text(path), filename=str(path))


@contextmanager
def import_path(*paths: Path) -> Iterator[None]:
    original = list(sys.path)
    try:
        for path in reversed(paths):
            sys.path.insert(0, str(path))
        yield
    finally:
        sys.path[:] = original


@contextmanager
def clear_module_cache(prefixes: tuple[str, ...]) -> Iterator[None]:
    cached = {name: module for name, module in sys.modules.items() if name.startswith(prefixes)}
    for name in cached:
        sys.modules.pop(name, None)
    try:
        yield
    finally:
        for name in list(sys.modules):
            if name.startswith(prefixes):
                sys.modules.pop(name, None)
        sys.modules.update(cached)


def iter_python_files(root: Path) -> list[Path]:
    return sorted(
        p
        for p in root.rglob("*.py")
        if not _is_runtime_path(p.relative_to(root))
    )


def ensure_relative_path(path: str | Path) -> str:
    return str(Path(path).as_posix())


def validate_outbound_http_url(
    url: str,
    *,
    allowed_base: str | None = None,
    allow_loopback_http: bool = False,
) -> str:
    """Reject non-HTTP schemes and keep a derived URL under its configured origin/path."""

    parsed = _split_outbound_http_url(url, allow_loopback_http=allow_loopback_http)
    if allowed_base is None:
        return url

    base = _split_outbound_http_url(
        allowed_base,
        allow_loopback_http=allow_loopback_http,
        is_base=True,
    )
    if _url_origin(parsed) != _url_origin(base):
        raise ValueError("Outbound URL does not match its configured origin.")
    path = _decoded_outbound_path(parsed.path)
    base_path = _decoded_outbound_path(base.path).rstrip("/")
    if base_path and path != base_path and not path.startswith(f"{base_path}/"):
        raise ValueError("Outbound URL escapes its configured base path.")
    return url


def open_validated_http_request(
    request: urllib.request.Request,
    *,
    allowed_base: str,
    timeout_seconds: float,
    allow_loopback_http: bool = False,
) -> Any:
    """Open one request while constraining its initial URL and every redirect."""

    validate_outbound_http_url(
        request.full_url,
        allowed_base=allowed_base,
        allow_loopback_http=allow_loopback_http,
    )
    opener = urllib.request.build_opener(
        _ValidatedRedirectHandler(
            allowed_base=allowed_base,
            allow_loopback_http=allow_loopback_http,
        )
    )
    return opener.open(request, timeout=timeout_seconds)


class _ValidatedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Allow redirects only inside the credential-bearing request's configured base."""

    def __init__(self, *, allowed_base: str, allow_loopback_http: bool) -> None:
        super().__init__()
        self.allowed_base = validate_outbound_http_url(
            allowed_base,
            allow_loopback_http=allow_loopback_http,
        )
        self.allow_loopback_http = allow_loopback_http

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        validate_outbound_http_url(
            newurl,
            allowed_base=self.allowed_base,
            allow_loopback_http=self.allow_loopback_http,
        )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _split_outbound_http_url(
    url: str,
    *,
    allow_loopback_http: bool,
    is_base: bool = False,
) -> urllib.parse.SplitResult:
    if not url or url != url.strip():
        raise ValueError("Outbound URL must be a non-empty value without surrounding whitespace.")
    if any(ord(char) < 32 or ord(char) == 127 for char in url):
        raise ValueError("Outbound URL must not contain control characters.")
    try:
        parsed = urllib.parse.urlsplit(url)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("Outbound URL is malformed.") from exc
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Outbound URL must not contain embedded credentials.")
    if not parsed.hostname:
        raise ValueError("Outbound URL must contain a hostname.")
    if parsed.fragment:
        raise ValueError("Outbound URL must not contain a fragment.")
    if is_base and parsed.query:
        raise ValueError("Outbound base URL must not contain a query string.")
    _decoded_outbound_path(parsed.path)
    if parsed.scheme == "https":
        return parsed
    if (
        parsed.scheme == "http"
        and allow_loopback_http
        and _is_loopback_host(parsed.hostname)
    ):
        return parsed
    raise ValueError("Outbound URL must use HTTPS (HTTP is allowed only for loopback tests).")


def _decoded_outbound_path(path: str) -> str:
    """Decode path escapes and reject ambiguous traversal or separator forms."""

    decoded = path
    for _ in range(4):
        try:
            next_value = urllib.parse.unquote(decoded, errors="strict")
        except UnicodeDecodeError as exc:
            raise ValueError("Outbound URL path contains invalid encoding.") from exc
        if next_value == decoded:
            break
        decoded = next_value
    if "%" in decoded:
        raise ValueError("Outbound URL path contains ambiguous percent encoding.")
    if any(ord(char) < 32 or ord(char) == 127 for char in decoded):
        raise ValueError("Outbound URL path must not contain control characters.")
    if "\\" in decoded:
        raise ValueError("Outbound URL path must not contain backslashes.")
    if any(segment in {".", ".."} for segment in decoded.split("/")):
        raise ValueError("Outbound URL path must not contain dot segments.")
    return decoded


def _url_origin(parsed: urllib.parse.SplitResult) -> tuple[str, str, int]:
    default_port = 443 if parsed.scheme == "https" else 80
    return parsed.scheme, parsed.hostname or "", parsed.port or default_port


def _is_loopback_host(hostname: str) -> bool:
    if hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False
