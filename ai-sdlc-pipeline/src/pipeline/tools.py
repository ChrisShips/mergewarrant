from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path

from .contracts import ToolReport
from .redaction import redact_text


SAFE_ENV_KEYS = {
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "PYTHONPATH",
}

# Docker reports its own startup failures through the container exit code. 125
# is a daemon/runtime error, 126 an entrypoint that cannot be invoked and 127 a
# missing executable. A tool that never started is *unavailable*, not a tool
# that ran and reported defects, so the distinction has to survive into the
# report the quality gates read.
_DOCKER_STARTUP_EXIT_CODES = {125, 126, 127}
_DOCKER_STARTUP_MARKERS = (
    "Error response from daemon",
    "executable file not found",
    "OCI runtime create failed",
    "docker: command not found",
    "Cannot connect to the Docker daemon",
)
_PROBE_TIMEOUT_SECONDS = 60


class ToolRunner:
    def __init__(
        self,
        sandbox_path: Path,
        artifacts_path: Path,
        mode: str = "process",
        docker_image: str = "python:3.12-slim",
        timeout_seconds: int = 300,
        docker_cpus: str = "2",
        docker_memory: str = "2g",
        docker_pids_limit: int = 256,
    ) -> None:
        self.sandbox_path = sandbox_path
        self.artifacts_path = artifacts_path
        self.mode = mode
        self.docker_image = docker_image
        self.timeout_seconds = timeout_seconds
        self.docker_cpus = docker_cpus
        self.docker_memory = docker_memory
        self.docker_pids_limit = docker_pids_limit
        self.artifacts_path.mkdir(parents=True, exist_ok=True)
        self._probe_cache: dict[tuple[str, ...], bool] = {}

    def available(self, executable: str) -> bool:
        """Report whether ``executable`` exists in the execution environment.

        Docker mode used to answer "is the daemon up?", which made every tool
        look available even when the image did not ship it. The probe now runs
        in the same isolation as the tool itself.
        """
        key = ("exe", self.mode, self.docker_image, executable)
        cached = self._probe_cache.get(key)
        if cached is not None:
            return cached
        if self.mode == "docker":
            result = docker_available() and self._probe(
                ["sh", "-c", f"command -v {shlex.quote(executable)} >/dev/null 2>&1"]
            )
        else:
            result = shutil.which(executable) is not None or Path(executable).is_file()
        self._probe_cache[key] = result
        return result

    def module_available(self, interpreter: str, module: str) -> bool:
        """Report whether ``interpreter`` can import ``module``.

        The interpreter that answers must be the one that will run the tool.
        Checking the pipeline host's own modules says nothing about a sandbox
        virtualenv or a container image.
        """
        key = ("mod", self.mode, self.docker_image, interpreter, module)
        cached = self._probe_cache.get(key)
        if cached is not None:
            return cached
        probe = [
            interpreter,
            "-c",
            "import importlib.util, sys; "
            f"sys.exit(0 if importlib.util.find_spec({module!r}) else 1)",
        ]
        if self.mode == "docker":
            result = docker_available() and self._probe(probe)
        else:
            result = (
                shutil.which(interpreter) is not None or Path(interpreter).is_file()
            ) and self._probe(probe)
        self._probe_cache[key] = result
        return result

    def _probe(self, command: list[str]) -> bool:
        """Run a read-only availability check under the same isolation as tools."""
        try:
            proc = subprocess.run(
                self._command(command, allow_network=False),
                cwd=self.sandbox_path if self.mode != "docker" else None,
                capture_output=True,
                text=True,
                timeout=_PROBE_TIMEOUT_SECONDS,
                env=self._safe_env(),
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return proc.returncode == 0

    def run(self, name: str, command: list[str], report_name: str | None = None, allow_network: bool = False) -> ToolReport:
        start = time.perf_counter()
        full_command = self._command(command, allow_network=allow_network)
        executed = True
        try:
            proc = subprocess.run(
                full_command,
                cwd=self.sandbox_path if self.mode != "docker" else None,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                env=self._safe_env(),
            )
            exit_code = proc.returncode
            stdout = redact_text(proc.stdout)
            stderr = redact_text(proc.stderr)
            executed = not self._is_startup_failure(exit_code, stderr)
        except subprocess.TimeoutExpired as exc:
            exit_code = 124
            stdout = redact_text(_timeout_output(exc.stdout))
            stderr = redact_text(
                _timeout_output(exc.stderr) + f"\nTimed out after {self.timeout_seconds}s"
            )
        except OSError as exc:
            # The executable itself could not be launched. That is a missing
            # tool, never evidence about the code under test.
            exit_code = 127
            stdout = ""
            stderr = redact_text(f"{command[0]}: {exc.strerror or exc}")
            executed = False
        duration = round(time.perf_counter() - start, 3)
        report_path = None
        if report_name:
            report = self.artifacts_path / report_name
            report.write_text(
                f"$ {shlex.join(command)}\n\nSTDOUT:\n{stdout}\n\nSTDERR:\n{stderr}\n",
                encoding="utf-8",
            )
            report_path = str(report)
        return ToolReport(
            name=name,
            command=shlex.join(command),
            available=executed,
            passed=executed and exit_code == 0,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_s=duration,
            report_path=report_path,
            findings=[] if exit_code == 0 else [stderr or stdout or f"{name} failed"],
        )

    def _is_startup_failure(self, exit_code: int, stderr: str) -> bool:
        """Detect a tool that never ran, as opposed to one that ran and failed."""
        if self.mode != "docker":
            return False
        if exit_code not in _DOCKER_STARTUP_EXIT_CODES:
            return False
        return any(marker in stderr for marker in _DOCKER_STARTUP_MARKERS)

    def _command(self, command: list[str], allow_network: bool = False) -> list[str]:
        if self.mode != "docker":
            return command
        network = "bridge" if allow_network else "none"
        return [
            "docker",
            "run",
            "--rm",
            "--network",
            network,
            "--cpus",
            self.docker_cpus,
            "--memory",
            self.docker_memory,
            "--pids-limit",
            str(self.docker_pids_limit),
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "-v",
            f"{self.sandbox_path.resolve()}:/workspace",
            "-v",
            f"{self.artifacts_path.resolve()}:/artifacts",
            "-w",
            "/workspace",
            self.docker_image,
            *command,
        ]

    def _safe_env(self) -> dict[str, str]:
        return {key: value for key, value in os.environ.items() if key in SAFE_ENV_KEYS}


class GateToolingError(RuntimeError):
    """Required gate tools are missing from the execution environment.

    This is an environment fault. No patch can fix it, so it must stop the run
    instead of sending the implementation back for rework.
    """


def docker_image_present(image: str) -> bool:
    try:
        proc = subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    proc = subprocess.run(
        ["docker", "version", "--format", "{{.Server.Version}}"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    return proc.returncode == 0


def _timeout_output(value: str | bytes | None) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""
