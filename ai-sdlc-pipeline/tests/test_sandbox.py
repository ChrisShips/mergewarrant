from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pipeline.tools as tools_mod
from pipeline.contracts import ToolReport
from pipeline.sandbox import DEPENDENCY_STAMP, DependencyProvisionError, SandboxBuilder
from pipeline.settings import Settings
from pipeline.tools import SAFE_ENV_KEYS, ToolRunner
from pipeline.utils import copy_tree, hash_tree, iter_python_files


class ToolRunnerNetworkTests(unittest.TestCase):
    def _runner(self, tmp: str, mode: str) -> ToolRunner:
        return ToolRunner(sandbox_path=Path(tmp), artifacts_path=Path(tmp) / "artifacts", mode=mode)

    def test_docker_denies_network_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cmd = self._runner(tmp, "docker")._command(["python", "-V"])
            self.assertEqual("none", cmd[cmd.index("--network") + 1])

    def test_docker_allows_network_only_when_requested(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cmd = self._runner(tmp, "docker")._command(["pip", "install", "x"], allow_network=True)
            self.assertEqual("bridge", cmd[cmd.index("--network") + 1])

    def test_process_mode_ignores_network_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cmd = self._runner(tmp, "process")._command(["python", "-V"], allow_network=True)
            self.assertEqual(["python", "-V"], cmd)


class CredentialIsolationTests(unittest.TestCase):
    def test_secrets_are_never_in_the_container_env_allowlist(self) -> None:
        for key in ("ZAI_API_KEY", "ANTHROPIC_AUTH_TOKEN", "GITHUB_TOKEN"):
            self.assertNotIn(key, SAFE_ENV_KEYS)


class SandboxBuilderTests(unittest.TestCase):
    def test_process_mode_is_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp) / "sandbox"
            sandbox.mkdir()
            (sandbox / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
            builder = SandboxBuilder(Settings(sandbox_mode="process"))
            self.assertIsNone(builder.ensure_deps(sandbox, sandbox / "artifacts", "process"))

    def test_docker_without_manifest_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp) / "sandbox"
            sandbox.mkdir()
            builder = SandboxBuilder(Settings(sandbox_mode="docker"))
            self.assertIsNone(builder.ensure_deps(sandbox, sandbox / "artifacts", "docker"))

    def test_has_dependencies_detects_manifests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp) / "sandbox"
            sandbox.mkdir()
            builder = SandboxBuilder(Settings())
            self.assertFalse(builder.has_dependencies(sandbox))
            (sandbox / "requirements.txt").write_text("pydantic\n", encoding="utf-8")
            self.assertTrue(builder.has_dependencies(sandbox))

    def test_pyproject_install_selects_declared_dev_extra(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp) / "sandbox"
            sandbox.mkdir()
            (sandbox / "pyproject.toml").write_text(
                """
[project]
name = "target"
version = "0.1.0"

[project.optional-dependencies]
dev = ["pytest", "httpx"]
""".strip(),
                encoding="utf-8",
            )
            builder = SandboxBuilder(Settings(sandbox_mode="docker"))

            self.assertEqual(
                [".venv/bin/pip", "install", "-e", ".[dev]", "pytest", "pytest-cov"],
                builder._install_command(sandbox, []),
            )

    def test_docker_reinstalls_unstamped_venv_then_reuses_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp) / "sandbox"
            sandbox.mkdir()
            (sandbox / "pyproject.toml").write_text(
                """
[project]
name = "target"
version = "0.1.0"

[project.optional-dependencies]
dev = ["pytest", "httpx"]
""".strip(),
                encoding="utf-8",
            )
            venv = sandbox / ".venv"
            venv.mkdir()
            (venv / "pyvenv.cfg").write_text("home = /usr/local/bin\n", encoding="utf-8")
            builder = SandboxBuilder(Settings(sandbox_mode="docker"))
            report = ToolReport(name="pip-install", command="pip install", passed=True, exit_code=0)

            with patch("pipeline.sandbox.ToolRunner.run", return_value=report) as run:
                self.assertEqual(
                    ".venv/bin/python",
                    builder.ensure_deps(sandbox, sandbox / "artifacts", "docker"),
                )
                self.assertEqual(
                    ".venv/bin/python",
                    builder.ensure_deps(sandbox, sandbox / "artifacts", "docker"),
                )

            run.assert_called_once_with(
                "pip-install",
                [".venv/bin/pip", "install", "-e", ".[dev]", "pytest", "pytest-cov"],
                "pip-install.log",
                allow_network=True,
            )
            self.assertTrue((sandbox / DEPENDENCY_STAMP).is_file())

    def test_failed_dependency_install_is_not_treated_as_ready(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp) / "sandbox"
            sandbox.mkdir()
            (sandbox / "pyproject.toml").write_text(
                "[project]\nname = 'target'\nversion = '0.1.0'\n",
                encoding="utf-8",
            )
            venv = sandbox / ".venv"
            venv.mkdir()
            (venv / "pyvenv.cfg").write_text("home = /usr/local/bin\n", encoding="utf-8")
            builder = SandboxBuilder(Settings(sandbox_mode="docker"))
            report = ToolReport(
                name="pip-install",
                command="pip install",
                passed=False,
                exit_code=1,
                report_path=str(sandbox / "artifacts" / "pip-install.log"),
            )

            with patch("pipeline.sandbox.ToolRunner.run", return_value=report):
                with self.assertRaisesRegex(DependencyProvisionError, "installation failed"):
                    builder.ensure_deps(sandbox, sandbox / "artifacts", "docker")

            self.assertFalse((sandbox / DEPENDENCY_STAMP).exists())

    def test_runtime_directories_are_excluded_from_repo_views(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            copied = Path(tmp) / "copied"
            root.mkdir()
            (root / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            dependency = root / ".venv" / "lib" / "site-packages" / "dependency.py"
            dependency.parent.mkdir(parents=True)
            dependency.write_text("VALUE = 'external'\n", encoding="utf-8")
            generated = root / ".pipeline-artifacts" / "generated.py"
            generated.parent.mkdir()
            generated.write_text("VALUE = 'runtime'\n", encoding="utf-8")

            original_hash = hash_tree(root)
            dependency.write_text("VALUE = 'changed'\n", encoding="utf-8")

            self.assertEqual(original_hash, hash_tree(root))
            self.assertEqual([root / "app.py"], iter_python_files(root))
            copy_tree(root, copied)
            self.assertTrue((copied / "app.py").is_file())
            self.assertFalse((copied / ".venv").exists())
            self.assertFalse((copied / ".pipeline-artifacts").exists())


class IsolationResolutionTests(unittest.TestCase):
    def test_process_resolves_to_process(self) -> None:
        self.assertEqual("process", Settings(sandbox_mode="process").effective_sandbox_isolation())

    def test_docker_downgrades_to_process_when_unavailable(self) -> None:
        original = tools_mod.docker_available
        tools_mod.docker_available = lambda: False
        try:
            self.assertEqual("process", Settings(sandbox_mode="docker").effective_sandbox_isolation())
        finally:
            tools_mod.docker_available = original


if __name__ == "__main__":
    unittest.main()


class ToolAvailabilityTests(unittest.TestCase):
    """A tool that never ran must never look like a verdict about the code."""

    def _runner(self, tmp: str, mode: str) -> ToolRunner:
        return ToolRunner(sandbox_path=Path(tmp), artifacts_path=Path(tmp) / "artifacts", mode=mode)

    def test_docker_startup_failure_is_reported_as_unavailable(self) -> None:
        # Verbatim shape of the failure that made run b9861e0af603 report a
        # lint/type defect: the container could not start the command at all.
        stderr = (
            "docker: Error response from daemon: failed to create task for container: "
            "failed to create shim task: OCI runtime create failed: runc create failed: "
            'unable to start container process: error during container init: exec: '
            '"/host/path/.venv/bin/python": stat /host/path/.venv/bin/python: '
            "no such file or directory\n"
        )
        completed = subprocess.CompletedProcess(args=[], returncode=125, stdout="", stderr=stderr)
        with tempfile.TemporaryDirectory() as tmp:
            with patch("pipeline.tools.subprocess.run", return_value=completed):
                report = self._runner(tmp, "docker").run("ruff", ["python", "-m", "ruff"])

        self.assertFalse(report.available)
        self.assertFalse(report.passed)

    def test_tool_exit_code_is_a_real_verdict_when_the_tool_ran(self) -> None:
        completed = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="src/x.py:1:1: F821 undefined name\n", stderr=""
        )
        with tempfile.TemporaryDirectory() as tmp:
            with patch("pipeline.tools.subprocess.run", return_value=completed):
                report = self._runner(tmp, "docker").run("ruff", ["python", "-m", "ruff"])

        self.assertTrue(report.available)
        self.assertFalse(report.passed)

    def test_missing_process_executable_is_unavailable_not_a_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = self._runner(tmp, "process").run(
                "gitleaks", ["pipeline-tool-that-does-not-exist", "detect"]
            )

        self.assertFalse(report.available)
        self.assertFalse(report.passed)
        self.assertEqual(127, report.exit_code)

    def test_docker_availability_probes_the_image_not_just_the_daemon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner = self._runner(tmp, "docker")
            missing = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="")
            with patch("pipeline.tools.docker_available", return_value=True):
                with patch("pipeline.tools.subprocess.run", return_value=missing) as probe:
                    self.assertFalse(runner.available("gitleaks"))

            self.assertTrue(probe.called)
            container_command = probe.call_args.args[0]
            self.assertEqual("docker", container_command[0])
            self.assertIn("command -v gitleaks", " ".join(container_command))

    def test_module_availability_asks_the_interpreter_that_will_run_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner = self._runner(tmp, "docker")
            present = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
            with patch("pipeline.tools.docker_available", return_value=True):
                with patch("pipeline.tools.subprocess.run", return_value=present) as probe:
                    self.assertTrue(runner.module_available(".venv/bin/python", "ruff"))
                    # A repeat lookup is served from cache, not another container.
                    self.assertTrue(runner.module_available(".venv/bin/python", "ruff"))

            self.assertEqual(1, probe.call_count)
            container_command = probe.call_args.args[0]
            self.assertIn(".venv/bin/python", container_command)
            self.assertIn("find_spec('ruff')", " ".join(container_command))

    def test_probe_failure_is_treated_as_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner = self._runner(tmp, "docker")
            with patch("pipeline.tools.docker_available", return_value=True):
                with patch("pipeline.tools.subprocess.run", side_effect=OSError("no docker")):
                    self.assertFalse(runner.available("semgrep"))
