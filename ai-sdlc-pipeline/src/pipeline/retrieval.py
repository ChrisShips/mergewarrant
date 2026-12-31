"""Multi-language symbol index and dependency-free code retrieval (P0-3).

The Python path keeps the precise ``ast`` index used by plan grounding. Other
languages get a lightweight regex symbol scan. ``CodeRetriever`` ranks source
files against a query with a small self-contained BM25 implementation so the
coding agent receives the most relevant code within a byte budget, instead of
the previous "plan files + every test" heuristic.
"""

from __future__ import annotations

import ast
import math
import re
from collections import Counter
from pathlib import Path

from .contracts import IndexEntry, Plan
from .utils import iter_python_files, parse_python_file, read_text

LANGUAGE_BY_SUFFIX: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".html": "html",
    ".go": "go",
    ".java": "java",
    ".rb": "ruby",
    ".rs": "rust",
    ".php": "php",
    ".kt": "kotlin",
    ".cs": "csharp",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".hpp": "cpp",
}

IGNORE_DIRS = {
    ".pipeline",
    ".pipeline-artifacts",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "build",
    ".egg-info",
}

# Per-language regex symbol patterns: (kind, compiled-pattern with one capture group).
_REGEX_PATTERNS: dict[str, list[tuple[str, re.Pattern[str]]]] = {
    "html": [
        ("element", re.compile(r"\bid=[\"']([^\"']+)[\"']")),
    ],
    "javascript": [
        ("function", re.compile(r"\bfunction\s+([A-Za-z_$][\w$]*)")),
        ("class", re.compile(r"\bclass\s+([A-Za-z_$][\w$]*)")),
        ("function", re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>")),
    ],
    "go": [
        ("function", re.compile(r"\bfunc\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\(")),
        ("type", re.compile(r"\btype\s+([A-Za-z_]\w*)\s+(?:struct|interface)\b")),
    ],
    "java": [
        ("class", re.compile(r"\b(?:class|interface|enum)\s+([A-Za-z_]\w*)")),
        ("method", re.compile(r"\b(?:public|private|protected|static|final|\s)+[\w<>\[\],\s]+\s+([A-Za-z_]\w*)\s*\([^)]*\)\s*\{")),
    ],
    "ruby": [
        ("function", re.compile(r"\bdef\s+([A-Za-z_][\w?!]*)")),
        ("class", re.compile(r"\bclass\s+([A-Za-z_]\w*)")),
        ("module", re.compile(r"\bmodule\s+([A-Za-z_]\w*)")),
    ],
    "rust": [
        ("function", re.compile(r"\bfn\s+([A-Za-z_]\w*)")),
        ("type", re.compile(r"\b(?:struct|enum|trait)\s+([A-Za-z_]\w*)")),
    ],
    "php": [
        ("function", re.compile(r"\bfunction\s+([A-Za-z_]\w*)")),
        ("class", re.compile(r"\b(?:class|interface|trait)\s+([A-Za-z_]\w*)")),
    ],
    "kotlin": [
        ("function", re.compile(r"\bfun\s+([A-Za-z_]\w*)")),
        ("class", re.compile(r"\b(?:class|interface|object)\s+([A-Za-z_]\w*)")),
    ],
    "csharp": [
        ("class", re.compile(r"\b(?:class|interface|struct|enum)\s+([A-Za-z_]\w*)")),
    ],
    "c": [
        ("function", re.compile(r"^[A-Za-z_][\w\s\*]*?\b([A-Za-z_]\w*)\s*\([^;{]*\)\s*\{")),
    ],
}
_REGEX_PATTERNS["typescript"] = _REGEX_PATTERNS["javascript"] + [
    ("type", re.compile(r"\b(?:interface|type|enum)\s+([A-Za-z_$][\w$]*)")),
]
_REGEX_PATTERNS["cpp"] = _REGEX_PATTERNS["c"] + [
    ("class", re.compile(r"\b(?:class|struct)\s+([A-Za-z_]\w*)")),
]

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]+")
# CJK text has no whitespace boundaries, so ``_TOKEN_RE`` alone yields nothing
# for a Chinese intent and BM25 would score every file 0.
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]+")
_MAX_FILE_BYTES = 2_000_000


def _is_ignored(rel: Path) -> bool:
    return any(part in IGNORE_DIRS or part.endswith(".egg-info") for part in rel.parts)


def iter_source_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in LANGUAGE_BY_SUFFIX:
            continue
        rel = path.relative_to(root)
        if _is_ignored(rel):
            continue
        try:
            if path.stat().st_size > _MAX_FILE_BYTES:
                continue
        except OSError:
            continue
        files.append(path)
    return sorted(files)


def _python_symbols(path: Path, rel: str) -> list[IndexEntry]:
    try:
        tree = parse_python_file(path)
    except (SyntaxError, ValueError):
        return []
    entries: list[IndexEntry] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            entries.append(IndexEntry(file=rel, symbol=node.name, kind="function", line=node.lineno, language="python"))
        elif isinstance(node, ast.ClassDef):
            entries.append(IndexEntry(file=rel, symbol=node.name, kind="class", line=node.lineno, language="python"))
    return entries


def _regex_symbols(text: str, rel: str, language: str) -> list[IndexEntry]:
    patterns = _REGEX_PATTERNS.get(language)
    if not patterns:
        return []
    entries: list[IndexEntry] = []
    seen: set[tuple[str, int]] = set()
    for lineno, line in enumerate(text.splitlines(), start=1):
        for kind, pattern in patterns:
            match = pattern.search(line)
            if not match:
                continue
            symbol = match.group(1)
            key = (symbol, lineno)
            if key in seen:
                continue
            seen.add(key)
            entries.append(IndexEntry(file=rel, symbol=symbol, kind=kind, line=lineno, language=language))
    return entries


def build_symbol_index(repo_path: Path) -> list[IndexEntry]:
    """Index Python precisely via ``ast`` and other languages via regex."""
    entries: list[IndexEntry] = []
    # Python: keep ast precision (preserves plan-grounding behaviour).
    for path in iter_python_files(repo_path):
        rel = str(path.relative_to(repo_path)).replace("\\", "/")
        entries.extend(_python_symbols(path, rel))
    # Other languages: regex scan.
    for path in iter_source_files(repo_path):
        language = LANGUAGE_BY_SUFFIX.get(path.suffix)
        if language is None or language == "python":
            continue
        rel = str(path.relative_to(repo_path)).replace("\\", "/")
        try:
            text = read_text(path)
        except (OSError, UnicodeDecodeError):
            continue
        entries.extend(_regex_symbols(text, rel, language))
    return entries


def _tokenize(text: str) -> list[str]:
    tokens = [tok.lower() for tok in _TOKEN_RE.findall(text)]
    # Index CJK character bigrams (the usual segmenter-free approximation) so
    # Chinese queries rank documents instead of scoring everything at zero.
    for run in _CJK_RE.findall(text):
        if len(run) == 1:
            tokens.append(run)
            continue
        tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


# Context handed to a model is line-numbered so hunk headers can cite real line
# numbers instead of being counted by hand, and any file that does not fit the
# budget says so in-band. A silent truncation reads to the model as "the file
# ends here", which produces diffs against a file that does not exist.
_TRUNCATION_NOTICE = (
    "[... CONTEXT TRUNCATED: lines 1-{shown} of {total} shown; lines {omitted_from}-{total} "
    "are NOT included. This file does NOT end here. Do not write hunks against the omitted "
    "region, and do not append content that may already exist below ...]"
)
_OMITTED_NOTICE = (
    "[... CONTEXT OMITTED: this file has {total} lines and none are shown (context budget "
    "exhausted). Do not write hunks against it ...]"
)
# A filler file needs room for more than the truncation notice to be worth a slot.
_MIN_FILLER_CHARS = 400


def render_numbered_source(text: str, limit: int | None = None) -> tuple[str, bool]:
    """Render ``text`` with a ``NNN| `` gutter, capped at ``limit`` characters.

    Returns ``(rendered, truncated)``. Line terminators are preserved verbatim
    -- a model asked to reproduce exact preimage lines must not be shown CRLF
    content normalised to LF. Truncation happens on line boundaries and is
    always announced in-band, so a model reading the result can tell the
    difference between "the file ends here" and "the rest was not shown".
    """
    raw = text.splitlines(keepends=True)
    total = len(raw)
    if total == 0:
        return "", False
    width = len(str(total))
    rendered = [f"{number:>{width}}| {line}" for number, line in enumerate(raw, 1)]
    full = "".join(rendered)
    if limit is None or len(full) <= limit:
        return full, False

    # Reserve worst-case room for the notice so appending it cannot overflow.
    reserve = len(_TRUNCATION_NOTICE.format(shown=total, omitted_from=total, total=total)) + 1
    kept: list[str] = []
    used = 0
    for entry in rendered:
        if used + len(entry) > limit - reserve:
            break
        kept.append(entry)
        used += len(entry)
    if not kept:
        return _OMITTED_NOTICE.format(total=total), True
    notice = _TRUNCATION_NOTICE.format(
        shown=len(kept), omitted_from=len(kept) + 1, total=total
    )
    separator = "" if kept[-1].endswith(("\n", "\r")) else "\n"
    return "".join(kept) + separator + notice, True


class CodeRetriever:
    """Dependency-free BM25 retrieval over the repository's source files."""

    def __init__(self, repo_path: Path, k1: float = 1.5, b: float = 0.75) -> None:
        self.repo_path = repo_path
        self.k1 = k1
        self.b = b
        self._docs: list[str] = []  # relative paths
        self._text: dict[str, str] = {}
        self._tokens: dict[str, Counter[str]] = {}
        self._lengths: dict[str, int] = {}
        self._df: Counter[str] = Counter()
        self._avgdl = 0.0
        self._build()

    def _build(self) -> None:
        for path in iter_source_files(self.repo_path):
            rel = str(path.relative_to(self.repo_path)).replace("\\", "/")
            try:
                text = read_text(path)
            except (OSError, UnicodeDecodeError):
                continue
            tokens = _tokenize(text)
            counts = Counter(tokens)
            self._docs.append(rel)
            self._text[rel] = text
            self._tokens[rel] = counts
            self._lengths[rel] = len(tokens)
            for term in counts:
                self._df[term] += 1
        if self._docs:
            self._avgdl = sum(self._lengths.values()) / len(self._docs)

    def _idf(self, term: str) -> float:
        n = len(self._docs)
        df = self._df.get(term, 0)
        return math.log(1 + (n - df + 0.5) / (df + 0.5))

    def _score(self, rel: str, query_terms: list[str]) -> float:
        counts = self._tokens[rel]
        dl = self._lengths[rel] or 1
        score = 0.0
        for term in query_terms:
            tf = counts.get(term, 0)
            if tf == 0:
                continue
            idf = self._idf(term)
            denom = tf + self.k1 * (1 - self.b + self.b * dl / (self._avgdl or 1))
            score += idf * (tf * (self.k1 + 1)) / denom
        return score

    def retrieve(
        self,
        query: str,
        plan: Plan | None = None,
        budget_bytes: int = 20000,
        per_file_bytes: int = 8000,
        *,
        include_unscored: bool = False,
    ) -> dict[str, str]:
        """Return ``{relative_path: line-numbered content}`` for relevant files.

        Files named by the plan are mandatory grounding: they are never dropped
        and never silently shortened. They share the budget by max-min fair
        allocation, so a large plan file listed last still gets a real share
        instead of whatever the earlier files happened to leave behind, and
        ``per_file_bytes`` does not apply to them. If they still cannot all fit
        whole, each shortened file carries an explicit in-band notice naming the
        lines that were omitted. Remaining budget is filled by BM25-ranked
        files, which are capped at ``per_file_bytes``.

        ``budget_bytes`` governs the rendered payload -- the line-number gutter
        and any truncation notice count against it -- because that is what the
        model is actually charged for.

        With ``include_unscored`` the budget is also filled with files the
        query does not match, in BM25 order and then repository path order.
        Callers that need a guaranteed floor of real code (the spec stage has
        no plan to anchor on yet) use it so an unmatched query still yields
        context instead of nothing.
        """
        if not self._docs or budget_bytes <= 0:
            # A non-positive budget disables retrieval outright; it must not
            # degrade into a set of "nothing shown" notices.
            return {}
        query_terms = _tokenize(query)
        plan_files = [rel for rel in self._plan_files(plan) if rel in self._text]

        selected: dict[str, str] = {}
        remaining = budget_bytes
        for rel, limit in self._allocate_plan_budget(plan_files, budget_bytes).items():
            rendered, _ = render_numbered_source(self._text[rel], limit)
            selected[rel] = rendered
            remaining -= len(rendered)

        ranked = sorted(self._docs, key=lambda rel: self._score(rel, query_terms), reverse=True)
        for rel in ranked:
            if remaining <= 0:
                break
            if rel in selected:
                continue
            if not include_unscored and self._score(rel, query_terms) <= 0:
                continue
            limit = min(per_file_bytes, remaining)
            if limit < _MIN_FILLER_CHARS:
                break
            rendered, _ = render_numbered_source(self._text[rel], limit)
            if not rendered:
                continue
            selected[rel] = rendered
            remaining -= len(rendered)
        return selected

    def _allocate_plan_budget(self, plan_files: list[str], budget: int) -> dict[str, int]:
        """Split ``budget`` across plan files, largest-fits-last being fair.

        When everything fits, every file gets its full rendered size. Otherwise
        the budget is shared max-min fairly: files smaller than an equal share
        are satisfied outright and their leftover is redistributed, so only the
        genuinely oversized files are shortened.
        """
        if not plan_files:
            return {}
        sizes = {rel: len(render_numbered_source(self._text[rel])[0]) for rel in plan_files}
        if sum(sizes.values()) <= budget:
            return sizes

        allocation: dict[str, int] = {}
        pending = list(plan_files)
        remaining = budget
        while pending:
            share = remaining // len(pending)
            satisfied = [rel for rel in pending if sizes[rel] <= share]
            if not satisfied:
                for rel in pending:
                    allocation[rel] = share
                break
            for rel in satisfied:
                allocation[rel] = sizes[rel]
                remaining -= sizes[rel]
            pending = [rel for rel in pending if rel not in satisfied]
        return {rel: allocation.get(rel, 0) for rel in plan_files}

    def _plan_files(self, plan: Plan | None) -> list[str]:
        if plan is None:
            return []
        result: list[str] = []
        for task in plan.tasks:
            rel = task.file.replace("\\", "/").strip()
            if rel and rel not in result:
                result.append(rel)
        return result
