"""Reproducible dependency provisioning + isolation helpers (P0-4).

In docker mode the sandbox runs against a bare image without the target repo's
dependencies. ``SandboxBuilder.ensure_deps`` builds an isolated venv inside the
mounted sandbox; the install step is the ONLY step granted network access, while
tests and scanners always run with the network denied. In process mode it is a
no-op (the host interpreter already carries the editable install's dependencies).
"""

from __future__ import annotations

import hashlib
import tomllib
from pathlib import Path

from .contracts import ToolReport
from .settings import DEFAULT_GATES_IMAGE, Settings
from .tools import ToolRunner

VENV_PYTHON = ".venv/bin/python"
VENV_PIP = ".venv/bin/pip"
DEPENDENCY_STAMP = ".venv/.pipeline-dependencies.sha256"
TEST_EXTRA_NAMES = ("test", "tests", "testing", "dev")
# The adequacy gate measures coverage with the target's own interpreter, so the
# runner has to exist in this virtualenv whatever the target declares.
COVERAGE_REQUIREMENTS = ("pytest", "pytest-cov")
GATES_IMAGE_BUILD_COMMAND = (
    f"docker build -t {DEFAULT_GATES_IMAGE} ai-sdlc-pipeline/docker/gates"
)


class DependencyProvisionError(RuntimeError):
    """The isolated test environment could not be prepared."""


class SandboxBuilder:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _requirements_file(self, sandbox: Path) -> Path | None:
        for name in ("requirements.txt", "requirements-dev.txt"):
            if (sandbox / name).exists():
                return sandbox / name
        return None

    def has_dependencies(self, sandbox: Path) -> bool:
        return (sandbox / "pyproject.toml").exists() or self._requirements_file(sandbox) is not None

    def _editable_target(self, pyproject: Path) -> str:
        """Select a declared test/development extra when the project provides one."""
        try:
            payload = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            # Let pip report malformed or unsupported project metadata in its
            # normal build log; parsing here exists only to select an extra.
            return "."
        project = payload.get("project")
        if not isinstance(project, dict):
            return "."
        optional = project.get("optional-dependencies")
        if not isinstance(optional, dict):
            return "."
        for extra in TEST_EXTRA_NAMES:
            dependencies = optional.get(extra)
            if isinstance(dependencies, list) and dependencies:
                return f".[{extra}]"
        return "."

    def _install_command(self, sandbox: Path, index_args: list[str]) -> list[str]:
        pyproject = sandbox / "pyproject.toml"
        if pyproject.exists():
            return [
                VENV_PIP,
                "install",
                *index_args,
                "-e",
                self._editable_target(pyproject),
                *COVERAGE_REQUIREMENTS,
            ]
        requirements = self._requirements_file(sandbox)
        assert requirements is not None  # guarded by has_dependencies
        return [
            VENV_PIP,
            "install",
            *index_args,
            "-r",
            requirements.name,
            *COVERAGE_REQUIREMENTS,
        ]

    def _dependency_fingerprint(self, sandbox: Path, install: list[str]) -> str:
        digest = hashlib.sha256()
        digest.update(self.settings.docker_image.encode("utf-8"))
        digest.update(b"\0")
        digest.update("\0".join(install).encode("utf-8"))
        for name in ("pyproject.toml", "requirements.txt", "requirements-dev.txt"):
            manifest = sandbox / name
            if not manifest.exists():
                continue
            digest.update(b"\0")
            digest.update(name.encode("utf-8"))
            digest.update(b"\0")
            digest.update(manifest.read_bytes())
        return digest.hexdigest()

    def _raise_provision_error(self, action: str, report: ToolReport) -> None:
        location = f" See {report.report_path}." if report.report_path else ""
        hint = ""
        if not report.available and self.settings.docker_image == DEFAULT_GATES_IMAGE:
            hint = f" Build the gate image from the repository root: {GATES_IMAGE_BUILD_COMMAND}"
        raise DependencyProvisionError(
            f"Sandbox dependency {action} failed with exit code {report.exit_code}.{location}{hint}"
        )

    def ensure_deps(self, sandbox: Path, artifacts_path: Path, mode: str) -> str | None:
        """Provision an isolated venv in docker mode; return the in-container python.

        Returns ``None`` when no venv was prepared (process mode, disabled, or no
        dependency manifest), in which case callers fall back to the default
        interpreter.
        """
        if not self.settings.sandbox_build_deps or mode != "docker":
            return None
        if not self.has_dependencies(sandbox):
            return None
        index_args: list[str] = []
        if self.settings.pip_index_url:
            index_args = ["--index-url", self.settings.pip_index_url]
        install = self._install_command(sandbox, index_args)
        fingerprint = self._dependency_fingerprint(sandbox, install)
        stamp = sandbox / DEPENDENCY_STAMP
        venv_ready = (sandbox / ".venv" / "pyvenv.cfg").is_file()
        if venv_ready and stamp.is_file() and stamp.read_text(encoding="utf-8").strip() == fingerprint:
            return VENV_PYTHON
        runner = ToolRunner(
            sandbox_path=sandbox,
            artifacts_path=artifacts_path,
            mode=mode,
            docker_image=self.settings.docker_image,
            timeout_seconds=self.settings.command_timeout_seconds,
            docker_cpus=self.settings.docker_cpus,
            docker_memory=self.settings.docker_memory,
            docker_pids_limit=self.settings.docker_pids_limit,
        )
        if not venv_ready:
            created = runner.run(
                "venv-create",
                ["python", "-m", "venv", ".venv"],
                "venv-create.log",
                allow_network=False,
            )
            if not created.passed:
                self._raise_provision_error("virtualenv creation", created)
        # The install step is the only place network access is granted.
        installed = runner.run("pip-install", install, "pip-install.log", allow_network=True)
        if not installed.passed:
            self._raise_provision_error("installation", installed)
        stamp.write_text(f"{fingerprint}\n", encoding="utf-8")
        return VENV_PYTHON
