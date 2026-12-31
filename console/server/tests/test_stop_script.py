"""Exercise stop.sh against disposable processes, never the real Console."""

from __future__ import annotations

from contextlib import ExitStack
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import unittest


REPO = Path(__file__).resolve().parents[3]
VITE = REPO / "console/web/node_modules/.bin/vite"


@unittest.skipUnless(sys.platform == "darwin", "The launcher supports macOS only")
class StopScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile

        self.temp = tempfile.TemporaryDirectory(prefix="console stop test ")
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name).resolve()
        self.processes: list[subprocess.Popen] = []
        self.addCleanup(self.stop_fixtures)
        shutil.copy2(REPO / "stop.sh", self.workspace / "stop.sh")
        shutil.copy2(REPO / "start-console.command", self.workspace / "start-console.command")
        self.env = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "HOME", "TMPDIR", "LANG", "LC_ALL"}
        }
        self.env.update(CONSOLE_NO_BROWSER="1", CONSOLE_ACTIONS_ENABLED="0")
        with ExitStack() as stack:
            sockets = [stack.enter_context(socket.socket()) for _ in range(3)]
            for item in sockets:
                item.bind(("127.0.0.1", 0))
            self.ports = [item.getsockname()[1] for item in sockets]
        for key, port in zip(
            ("CONSOLE_BACKEND_PORT", "CONSOLE_FRONTEND_PORT", "CONSOLE_TOY_SERVICE_PORT"),
            self.ports,
        ):
            self.env[key] = str(port)

        for package in ("console", "console/server", "toy-service/src/toy_service"):
            directory = self.workspace / package
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "__init__.py").touch()
        (self.workspace / "console/server/main.py").write_text(
            'from fastapi import FastAPI\napp = FastAPI()\n'
            '@app.get("/api/health")\ndef health(): return {"ok": True}\n'
        )
        (self.workspace / "toy-service/src/toy_service/api.py").write_text(
            'from fastapi import FastAPI\ndef create_app():\n'
            '    app = FastAPI()\n    @app.get("/health")\n'
            '    def health(): return {"ok": True}\n    return app\n'
        )
        self.web = self.workspace / "console/web"
        self.web.mkdir()
        (self.web / "index.html").write_text("<!doctype html><title>Stop fixture</title>")
        (self.web / "node_modules").symlink_to(REPO / "console/web/node_modules", target_is_directory=True)
        python_bin = self.workspace / "ai-sdlc-pipeline/.venv/bin/python"
        python_bin.parent.mkdir(parents=True)
        python_bin.write_text(f'#!/bin/bash\nexec {shlex.quote(sys.executable)} "$@"\n')
        python_bin.chmod(0o755)

        # Runtime data must survive stopping services.
        self.evidence = self.workspace / ".pipeline/artifacts/keep.txt"
        self.evidence.parent.mkdir(parents=True)
        self.evidence.write_text("preserve evidence")

    def stop_fixtures(self) -> None:
        for process in self.processes:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
        for process in self.processes:
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=3)

    def spawn(self, command: list[str], cwd: Path | None = None) -> subprocess.Popen:
        process = subprocess.Popen(
            command,
            cwd=cwd or self.workspace,
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.processes.append(process)
        return process

    def listening(self, port: int) -> bool:
        with socket.socket() as connection:
            connection.settimeout(0.1)
            return connection.connect_ex(("127.0.0.1", port)) == 0

    def wait_for_ports(self, ports: list[int]) -> None:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if all(self.listening(port) for port in ports):
                return
            time.sleep(0.1)
        self.fail("Disposable fixture services failed to bind their ports")

    def run_stop(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        # Run from outside the project, so discovery must use the script's path.
        return subprocess.run(
            ["/bin/bash", str(self.workspace / "stop.sh"), *args],
            cwd="/private/tmp",
            env=env or self.env,
            text=True,
            capture_output=True,
            timeout=30,
        )

    def test_launcher_shutdown_dry_run_and_repeat(self) -> None:
        if not VITE.exists() or shutil.which("node") is None:
            self.skipTest("Install console/web dependencies to test the three-service launcher")
        launcher = self.spawn(["/bin/bash", "./start-console.command"])
        self.wait_for_ports(self.ports)
        # Let the launcher's normal readiness checks finish before stopping it.
        time.sleep(1)
        preview = self.run_stop("--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertIn(f"启动器 PID {launcher.pid}", preview.stdout)
        self.assertIsNone(launcher.poll())
        self.assertTrue(all(self.listening(port) for port in self.ports))

        stopped = self.run_stop()
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertEqual(launcher.wait(timeout=5), 130)
        self.assertTrue(all(not self.listening(port) for port in self.ports))
        self.assertEqual(self.evidence.read_text(), "preserve evidence")
        again = self.run_stop()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("没有需要停止", again.stdout)

    def test_standalone_service_and_unrelated_listener(self) -> None:
        api = self.spawn([
            sys.executable, "-m", "uvicorn", "console.server.main:app",
            "--host", "127.0.0.1", "--port", str(self.ports[0]),
        ])
        unrelated = self.spawn([
            sys.executable, "-m", "http.server", str(self.ports[1]), "--bind", "127.0.0.1",
        ], cwd=self.web)
        self.wait_for_ports(self.ports[:2])
        result = self.run_stop()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("跳过", result.stderr)
        api.wait(timeout=5)
        self.assertFalse(self.listening(self.ports[0]))
        self.assertIsNone(unrelated.poll())
        self.assertTrue(self.listening(self.ports[1]))

    def test_other_checkout_and_invalid_ports_are_preserved(self) -> None:
        other = self.workspace / "other checkout"
        (other / "console/server").mkdir(parents=True)
        shutil.copytree(self.workspace / "console/server", other / "console/server", dirs_exist_ok=True)
        (other / "console/__init__.py").touch()
        unrelated = self.spawn([
            sys.executable, "-m", "uvicorn", "console.server.main:app",
            "--host", "127.0.0.1", "--port", str(self.ports[0]),
        ], cwd=other)
        self.wait_for_ports(self.ports[:1])
        result = self.run_stop()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("跳过", result.stderr)
        self.assertIsNone(unrelated.poll())
        for port in ("0", "65536", "invalid", self.env["CONSOLE_FRONTEND_PORT"]):
            with self.subTest(port=port):
                result = self.run_stop(env={**self.env, "CONSOLE_BACKEND_PORT": port})
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIsNone(unrelated.poll())
