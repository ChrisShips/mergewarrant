from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .contracts import PatchProposal
from .policy import extract_changed_files


class PatchError(ValueError):
    """A patch was refused. ``diagnostics`` explains why, in model-actionable terms."""

    def __init__(self, message: str, diagnostics: list[str] | None = None) -> None:
        super().__init__(message)
        self.diagnostics: list[str] = list(diagnostics or [])


_HUNK_HEADER_RE = re.compile(
    r"^@@ -(?P<old_start>\d+)(?:,(?P<old_count>\d+))? "
    r"\+(?P<new_start>\d+)(?:,(?P<new_count>\d+))? @@(?P<suffix>.*)$"
)


def normalize_unified_diff_terminator(diff_text: str) -> str:
    """Give the diff the final newline ``git apply`` requires.

    git reads a patch line by line and refuses a body line that is not
    newline-terminated as ``corrupt patch at line N``. A model that drops the
    final newline therefore gets an otherwise perfect diff rejected, and it
    cannot see the defect in its own output, so re-prompting reproduces it. The
    terminator is pure structure: a file that genuinely lacks a final newline is
    expressed by a ``\\ No newline at end of file`` marker, never by truncating
    the patch, so no path, hunk header, or added/removed line changes here.
    """
    if not diff_text or diff_text.endswith("\n"):
        return diff_text
    return diff_text + "\n"


def _header_path(line: str) -> str | None:
    """Path named by a ``---``/``+++`` header line, prefix and timestamp stripped."""
    value = line[4:].split("\t")[0].strip()
    if not value or value == "/dev/null":
        return value or None
    if value.startswith(("a/", "b/")):
        value = value[2:]
    return value or None


def _starts_file_section(lines: list[str], index: int) -> bool:
    """Report whether ``lines[index]`` opens a new file section of the diff.

    A hunk body is consumed by its declared line counts, so a header that
    over-counts would otherwise swallow the next file's ``---``/``+++`` pair and
    read it as a deleted and an added source line. Correct diffs never reach
    this check -- their counts run out exactly at the boundary -- so it only
    ever recovers a diff whose counts are already wrong.

    Source text can itself start with dashes, so a ``---``/``+++`` pair counts
    as a header only when both sides name the same file (or one is
    ``/dev/null``), which deleted and added content lines do not.
    """
    line = lines[index].rstrip("\r\n")
    if line.startswith("diff --git "):
        return True
    if not line.startswith("--- ") or index + 1 >= len(lines):
        return False
    following = lines[index + 1].rstrip("\r\n")
    if not following.startswith("+++ "):
        return False
    old_path = _header_path(line)
    new_path = _header_path(following)
    if old_path is None or new_path is None:
        return False
    return old_path == new_path or "/dev/null" in {old_path, new_path}


def normalize_unified_diff_line_endings(sandbox_path: Path, diff_text: str) -> str:
    """Drop CRLF endings a model wrote into a diff for LF-only files.

    git matches hunks byte for byte, so a diff formatted with CRLF never applies
    to an LF file even when every line is otherwise correct, and it is refused
    as a plain "patch does not apply" that names no cause. The rewrite happens
    only when the answer is forced: every line of the diff must end CRLF, and
    every file it targets must exist in the sandbox without a CRLF of its own.
    Mixed endings, an unknown target, or a file that really uses CRLF are left
    exactly as they are.
    """
    if "\r\n" not in diff_text:
        return diff_text
    lines = diff_text.splitlines(keepends=True)
    if not lines or not all(line.endswith("\r\n") for line in lines):
        return diff_text
    targets: set[str] = set()
    for line in lines:
        if not line.startswith("+++ "):
            continue
        target = _header_path(line.rstrip("\r\n"))
        if target is not None and target != "/dev/null":
            targets.add(target)
    if not targets:
        return diff_text
    for relative in targets:
        candidate = sandbox_path / relative
        if not candidate.is_file():
            return diff_text
        try:
            if b"\r\n" in candidate.read_bytes():
                return diff_text
        except OSError:
            return diff_text
    return "".join(f"{line[:-2]}\n" for line in lines)


def normalize_unified_diff_hunk_counts(diff_text: str) -> str:
    """Recalculate hunk counts without changing paths, starts, or code lines."""
    lines = diff_text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        header = line.rstrip("\r\n")
        match = _HUNK_HEADER_RE.match(header)
        if match is None:
            continue
        old_count = 0
        new_count = 0
        cursor = index + 1
        while cursor < len(lines):
            candidate = lines[cursor]
            if candidate.startswith("@@ ") or _starts_file_section(lines, cursor):
                break
            if candidate.startswith("\\ No newline at end of file"):
                cursor += 1
                continue
            # A bare empty line is an empty context line; producers emit it
            # without the leading space, and git reads it that way too.
            stripped = candidate.rstrip("\r\n")
            prefix = stripped[:1] if stripped else " "
            if prefix not in {" ", "+", "-"}:
                break
            if prefix in {" ", "-"}:
                old_count += 1
            if prefix in {" ", "+"}:
                new_count += 1
            cursor += 1
        newline = line[len(header) :]
        lines[index] = (
            f"@@ -{match.group('old_start')},{old_count} "
            f"+{match.group('new_start')},{new_count} @@{match.group('suffix')}{newline}"
        )
    return "".join(lines)


_MAX_DIAGNOSTICS = 6
_MAX_SNIPPET_CHARS = 120
_MAX_APPENDED_CONTEXT = 3


def _diff_target_path(header_line: str) -> str | None:
    """Extract the post-image path from a ``+++`` line."""
    target = header_line[4:].split("\t")[0].strip()
    if target == "/dev/null":
        return None
    if target.startswith(("a/", "b/")):
        target = target[2:]
    return target or None


@dataclass
class _Hunk:
    """One parsed hunk, plus the diff line span its body occupies."""

    path: str
    header: str
    old_start: int
    body: list[str] = field(default_factory=list)
    end_index: int = 0
    has_no_newline_marker: bool = False

    def preimage(self) -> list[str]:
        """The lines this hunk expects to find in the file, in order."""
        return [line[1:] for line in self.body if line[:1] in {" ", "-"}]


def _parse_hunks(diff_text: str) -> list[_Hunk]:
    """Return every hunk of ``diff_text`` with the span its body occupies.

    Hunk bodies are consumed by the line counts in their header, the way git
    reads them. Scanning for ``---``/``+++`` instead would swallow a deleted or
    added source line that happens to start with dashes or plus signs.
    """
    hunks: list[_Hunk] = []
    path: str | None = None
    current: _Hunk | None = None
    old_left = 0
    new_left = 0
    raw_lines = diff_text.splitlines()
    for index, raw in enumerate(raw_lines):
        if current is not None and _starts_file_section(raw_lines, index):
            # The header over-counted. Stop rather than read the next file's
            # ``---``/``+++`` pair as a deleted and an added source line.
            current = None
            old_left = new_left = 0
        if current is not None and (old_left > 0 or new_left > 0):
            # Inside a hunk: a bare empty line is an empty context line, which
            # older diff producers emit without the leading space.
            line = " " if raw == "" else raw
            prefix = line[:1]
            if prefix == "-":
                old_left -= 1
            elif prefix == "+":
                new_left -= 1
            elif prefix == " ":
                old_left -= 1
                new_left -= 1
            elif line.startswith("\\ "):
                current.has_no_newline_marker = True
                current.end_index = index + 1
                continue
            else:
                current = None  # malformed hunk; stop trusting its body
                continue
            current.body.append(line)
            current.end_index = index + 1
            continue

        current = None
        old_left = new_left = 0
        match = _HUNK_HEADER_RE.match(raw)
        if match is not None:
            if path is None:
                continue
            current = _Hunk(
                path=path,
                header=raw,
                old_start=int(match.group("old_start")),
                end_index=index + 1,
            )
            old_left = int(match.group("old_count") or 1)
            new_left = int(match.group("new_count") or 1)
            hunks.append(current)
            continue
        if raw.startswith("diff --git "):
            path = None
        elif raw.startswith("+++ "):
            path = _diff_target_path(raw)
    return hunks


def _snippet(line: str) -> str:
    text = line if len(line) <= _MAX_SNIPPET_CHARS else line[:_MAX_SNIPPET_CHARS] + "…"
    return repr(text)


def _following_preview(file_lines: list[str], index: int) -> str:
    """Show the lines a hunk must pick up as trailing context, blanks included."""
    return ", ".join(_snippet(line) for line in file_lines[index : index + 3])


def _best_anchor(preimage: list[str], file_lines: list[str]) -> tuple[int, int]:
    """Longest run of preimage lines that matches the file, and where it starts."""
    best_start = 0
    best_len = -1
    for start in range(len(file_lines)):
        matched = 0
        while (
            matched < len(preimage)
            and start + matched < len(file_lines)
            and file_lines[start + matched] == preimage[matched]
        ):
            matched += 1
        if matched > best_len:
            best_start, best_len = start, matched
            if matched == len(preimage):
                break
    return best_start, max(best_len, 0)


def _mismatch_finding(path: str, header: str, preimage: list[str], file_lines: list[str]) -> str:
    start, matched = _best_anchor(preimage, file_lines)
    if matched == 0:
        return (
            f"{path} hunk '{header}': no context line matches the file. Its first expected line is "
            f"{_snippet(preimage[0])}. Re-read the file and rewrite the hunk against its current contents."
        )
    actual_index = start + matched
    if actual_index >= len(file_lines):
        return (
            f"{path} hunk '{header}': context matches from line {start + 1} but then runs past end of "
            f"file ({len(file_lines)} lines). Shorten the hunk to the lines that exist."
        )
    return (
        f"{path} hunk '{header}': context matches from line {start + 1} for {matched} line(s), then "
        f"diverges. The hunk expects {_snippet(preimage[matched])} but line {actual_index + 1} is "
        f"{_snippet(file_lines[actual_index])}. Re-read the file and rewrite the hunk against its "
        "current contents."
    )


def _read_file_lines(target: Path) -> list[str] | None:
    try:
        content = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    lines = content.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def diagnose_unified_diff(sandbox_path: Path, diff_text: str) -> list[str]:
    """Explain deterministically why a diff cannot apply to the sandbox.

    ``git apply`` names only the first rejected hunk and never says what is
    wrong with it, so an unmodified retry tends to reproduce the same defect.
    Every finding here is derived from the sandbox file itself: no guessing, no
    change to the patch, and no effect on any gate. Blocking defects are
    reported first because a stale line number alone never rejects a patch.
    """
    blocking: list[str] = []
    stale_line_numbers: list[str] = []
    earlier_additions: dict[str, set[str]] = {}
    for hunk in _parse_hunks(diff_text):
        path, header, old_start, body = hunk.path, hunk.header, hunk.old_start, hunk.body
        preimage = hunk.preimage()
        if not preimage:
            continue
        target = sandbox_path / path
        if not target.is_file():
            blocking.append(f"{path}: the diff targets a path that is not a file in the sandbox.")
            continue
        file_lines = _read_file_lines(target)
        if file_lines is None:
            blocking.append(f"{path}: the diff targets a file that cannot be read as UTF-8 text.")
            continue

        window = len(file_lines) - len(preimage) + 1
        positions = [
            index
            for index in range(max(window, 0))
            if file_lines[index : index + len(preimage)] == preimage
        ]
        if not positions:
            _, matched = _best_anchor(preimage, file_lines)
            divergent = preimage[matched] if matched < len(preimage) else None
            if divergent is not None and divergent in earlier_additions.get(path, set()):
                blocking.append(
                    f"{path} hunk '{header}' expects {_snippet(divergent)}, which is introduced by "
                    "an earlier hunk in the same diff rather than present in the original file. "
                    "Every hunk preimage is matched against the same original file; combine the "
                    "overlapping edits or rewrite the later hunk with original context."
                )
            else:
                blocking.append(_mismatch_finding(path, header, preimage, file_lines))
            earlier_additions.setdefault(path, set()).update(
                line[1:] for line in body if line[:1] == "+"
            )
            continue

        start = min(positions, key=lambda index: abs(index + 1 - old_start))
        last_preimage_line = start + len(preimage)
        trailing_context = 0
        for line in reversed(body):
            if line[:1] != " ":
                break
            trailing_context += 1
        if trailing_context == 0 and last_preimage_line < len(file_lines):
            blocking.append(
                f"{path} hunk '{header}' ends with a changed line and carries no trailing context, "
                f"but its context stops at line {last_preimage_line} of {len(file_lines)}. git accepts "
                "a hunk without trailing context only when the hunk reaches end of file, so it rejects "
                "this one even though the surrounding lines match. Append the real following line(s) as "
                f"context, starting with: {_following_preview(file_lines, last_preimage_line)}"
            )
        elif start + 1 != old_start:
            stale_line_numbers.append(f"{path} '{header}' really starts at line {start + 1}")
        earlier_additions.setdefault(path, set()).update(
            line[1:] for line in body if line[:1] == "+"
        )

    findings = blocking[:_MAX_DIAGNOSTICS]
    if stale_line_numbers and len(findings) < _MAX_DIAGNOSTICS:
        shown = "; ".join(stale_line_numbers[:3])
        findings.append(
            f"{len(stale_line_numbers)} hunk(s) declare a start line that does not match the file "
            f"({shown}). git can still locate them by context, but use the current file's real line "
            "numbers."
        )
    return findings


def _unique_anchor(preimage: list[str], file_lines: list[str]) -> int | None:
    """Index where ``preimage`` sits, but only when it sits in exactly one place."""
    found: int | None = None
    for index in range(max(len(file_lines) - len(preimage) + 1, 0)):
        if file_lines[index : index + len(preimage)] != preimage:
            continue
        if found is not None:
            return None  # ambiguous: refuse to guess which site was meant
        found = index
    return found


def complete_unified_diff_trailing_context(sandbox_path: Path, diff_text: str) -> str:
    """Give hunks the trailing context git needs, copied from the sandbox file.

    Models routinely end a hunk on a changed line. git accepts that only when
    the hunk reaches end of file, so it rejects an otherwise correct patch, and
    telling the model to append context does not reliably get it done. The
    missing lines are not a judgement call: when a hunk's preimage occurs
    exactly once in the file, the lines that follow it are known exactly, so
    they are copied in verbatim as context.

    Only context is added. Paths, hunk start lines, and every added or removed
    line stay untouched, so the patch keeps exactly the effect the model
    proposed and still faces path checks, ``git apply``, policy, and the tests.
    A hunk is left alone whenever the answer is not forced: no preimage, a
    preimage that is missing or matches more than once, a hunk that genuinely
    reaches end of file, or no room before the next hunk in the same file.
    """
    hunks = _parse_hunks(diff_text)
    if not hunks:
        return diff_text

    files: dict[str, list[str] | None] = {}
    anchors: list[int | None] = []
    for hunk in hunks:
        if hunk.path not in files:
            target = sandbox_path / hunk.path
            files[hunk.path] = _read_file_lines(target) if target.is_file() else None
        file_lines = files[hunk.path]
        preimage = hunk.preimage()
        anchors.append(
            _unique_anchor(preimage, file_lines)
            if preimage and file_lines is not None
            else None
        )

    additions: dict[int, list[str]] = {}
    for position, hunk in enumerate(hunks):
        anchor = anchors[position]
        file_lines = files[hunk.path]
        if anchor is None or file_lines is None or not hunk.body:
            continue
        if hunk.has_no_newline_marker or hunk.body[-1][:1] == " ":
            continue  # already ends on context, or ends at a no-newline boundary
        end = anchor + len(hunk.preimage())
        room = len(file_lines) - end
        for later in range(position + 1, len(hunks)):
            if hunks[later].path != hunk.path:
                continue
            later_anchor = anchors[later]
            if later_anchor is not None:
                # Never grow one hunk into the region the next one claims.
                room = min(room, later_anchor - end)
            break
        if room <= 0:
            continue  # the hunk really does reach end of file
        additions[hunk.end_index] = [
            " " + file_lines[end + offset]
            for offset in range(min(room, _MAX_APPENDED_CONTEXT))
        ]

    if not additions:
        return diff_text

    lines = diff_text.splitlines()
    rebuilt: list[str] = []
    for index, line in enumerate(lines):
        if index in additions:
            rebuilt.extend(additions[index])
        rebuilt.append(line)
    rebuilt.extend(additions.get(len(lines), []))
    completed = "\n".join(rebuilt) + ("\n" if diff_text.endswith("\n") else "")
    # The added context changes the line counts the header declares.
    return normalize_unified_diff_hunk_counts(completed)


def validate_patch(proposal: PatchProposal, sandbox_path: Path) -> list[str]:
    diff = proposal.unified_diff.strip()
    if not diff:
        raise PatchError("Patch proposal is empty.")
    files = proposal.files_changed or extract_changed_files(diff)
    if not files:
        raise PatchError("Patch proposal does not name changed files.")
    for file_name in files:
        path = Path(file_name)
        if not file_name or path.is_absolute() or ":" in file_name or ".." in path.parts:
            raise PatchError(f"Unsafe patch path: {file_name}")
        target = (sandbox_path / path).resolve()
        try:
            target.relative_to(sandbox_path.resolve())
        except ValueError as exc:
            raise PatchError(f"Patch path escapes sandbox: {file_name}") from exc
        if target.exists() and target.is_symlink():
            raise PatchError(f"Patch target is a symlink: {file_name}")
    return sorted(set(files))


def apply_unified_diff(sandbox_path: Path, proposal: PatchProposal) -> list[str]:
    files = validate_patch(proposal, sandbox_path)
    # git refuses an unterminated final line outright, so guarantee the
    # terminator here as well: every caller reaches git through this function.
    diff_text = normalize_unified_diff_terminator(proposal.unified_diff)
    _git_apply(sandbox_path, diff_text, check=True)
    _git_apply(sandbox_path, diff_text, check=False)
    return files


def _git_apply(sandbox_path: Path, diff_text: str, check: bool) -> None:
    args = ["git", "apply", "--whitespace=nowarn"]
    cwd = sandbox_path.resolve()
    root_probe = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    if root_probe.returncode == 0:
        git_root = Path(root_probe.stdout.strip()).resolve()
        try:
            sandbox_rel = cwd.relative_to(git_root)
        except ValueError as exc:
            raise PatchError("Sandbox does not resolve inside its reported git worktree.") from exc
        cwd = git_root
        if sandbox_rel != Path("."):
            # `git apply` invoked from a tracked subdirectory may otherwise
            # return success while silently skipping paths such as `src/**`.
            args.append(f"--directory={sandbox_rel.as_posix()}")
    if check:
        args.append("--check")
    proc = subprocess.run(
        args,
        cwd=cwd,
        input=diff_text,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip()
        # git names the first rejected hunk but not the defect in it; diagnose
        # against the sandbox so the repair loop can feed back something the
        # coding agent can act on instead of retrying the same diff.
        raise PatchError(
            f"git apply {'--check' if check else ''} failed: {detail}",
            diagnostics=diagnose_unified_diff(sandbox_path, diff_text),
        )
