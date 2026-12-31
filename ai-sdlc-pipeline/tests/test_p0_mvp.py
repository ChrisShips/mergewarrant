from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline.adapters.glm import GLMAdapter
from pipeline.adapters.local import (
    LocalLLMAdapter,
    LocalScannerAdapter,
    _parse_junit,
    _parse_pip_audit_findings,
    _is_pagination_intent,
    _parse_osv_findings,
    _parse_semgrep_findings,
    build_model_adapters,
)
from pipeline.adapters.qwen import QwenAdapter, QwenError
from pipeline.artifacts import ArtifactStore
from pipeline.contracts import (
    AcceptanceCriterion,
    PatchProposal,
    Plan,
    Spec,
    Task,
    ToolReport,
)
from pipeline.patches import PatchError, normalize_unified_diff_hunk_counts, validate_patch
from pipeline.policy import PolicyConfig, PolicyEngine
from pipeline.settings import Settings
from pipeline.storage import SQLiteLedger
from pipeline.tools import GateToolingError, ToolRunner
from pipeline.utils import validate_outbound_http_url


class GLMAdapterTests(unittest.TestCase):
    def test_anthropic_transport_records_schema_valid_call(self) -> None:
        def transport(prompt: str, settings: Settings):
            self.assertEqual("anthropic", settings.glm_protocol)
            self.assertIn("Return exactly one JSON object", prompt)
            self.assertIn("later hunk must never depend on text added by an earlier hunk", prompt)
            self.assertIn("regenerate the complete diff against code_context", prompt)
            return (
                '{"unified_diff":"diff --git a/tests/test_demo.py b/tests/test_demo.py\\n--- a/tests/test_demo.py\\n+++ b/tests/test_demo.py\\n@@ -0,0 +1 @@\\n+def test_demo(): pass\\n","files_changed":["tests/test_demo.py"],"tests_to_run":["python -m pytest"],"rationale":"demo"}',
                {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30},
            )

        adapter = GLMAdapter(
            Settings(glm_api_key="key", glm_protocol="anthropic", glm_max_retries=0),
            transport=transport,
        )
        proposal = adapter.propose_patch(
            Path("."),
            "add test",
            spec=_spec(),
            plan=_plan(),
        )

        self.assertEqual(["tests/test_demo.py"], proposal.files_changed)
        self.assertEqual(1, len(adapter.call_records))
        self.assertTrue(adapter.call_records[0].schema_valid)
        self.assertEqual(30, adapter.call_records[0].total_tokens)

    def test_openai_custom_base_url_is_exposed_to_transport(self) -> None:
        seen = {}

        def transport(prompt: str, settings: Settings):
            seen["base_url"] = settings.effective_glm_base_url
            return ('{"goal":"demo","acceptance_criteria":[{"id":"AC-1","statement":"works","testable":true}]}', {})

        adapter = GLMAdapter(
            Settings(
                glm_api_key="key",
                glm_protocol="openai",
                glm_base_url="https://example.test/v1",
                glm_max_retries=0,
            ),
            transport=transport,
        )

        spec = adapter.generate_spec("demo")

        self.assertEqual("demo", spec.goal)
        self.assertEqual("https://example.test/v1", seen["base_url"])

    def test_spec_prompt_includes_repository_grounding_and_redacts_sensitive_intent(self) -> None:
        def transport(prompt: str, settings: Settings):
            self.assertIn('"repository_index"', prompt)
            self.assertIn("src/demo.py", prompt)
            self.assertIn("maps_to_test must never be only a test file path", prompt)
            self.assertIn("test maintenance belongs in the implementation plan", prompt)
            self.assertIn("[REDACTED]", prompt)
            self.assertNotIn("secret-value", prompt)
            return (
                '{"goal":"demo","acceptance_criteria":[{"id":"AC-1","statement":"demo works","testable":true,"maps_to_test":"test_demo"}],"confidence":0.9}',
                {},
            )

        adapter = GLMAdapter(
            Settings(glm_api_key="key", glm_max_retries=0),
            transport=transport,
        )
        from pipeline.contracts import IndexEntry

        spec = adapter.generate_spec(
            "token=secret-value",
            index=[IndexEntry(file="src/demo.py", symbol="demo", kind="function", line=1)],
            scenario="demo",
        )

        self.assertEqual("test_demo", spec.acceptance_criteria[0].maps_to_test)
        self.assertEqual(0.9, spec.confidence)


class QwenAdapterTests(unittest.TestCase):
    """Qwen3.8-Max via Alibaba Bailian's OpenAI-compatible endpoint."""

    def test_openai_transport_records_qwen_provider_and_default_bailian_endpoint(self) -> None:
        seen = {}

        def transport(prompt: str, settings: Settings):
            seen["base_url"] = settings.effective_qwen_base_url
            self.assertIn("Return exactly one JSON object", prompt)
            return (
                '{"unified_diff":"diff --git a/tests/test_demo.py b/tests/test_demo.py\\n--- a/tests/test_demo.py\\n+++ b/tests/test_demo.py\\n@@ -0,0 +1 @@\\n+def test_demo(): pass\\n","files_changed":["tests/test_demo.py"],"tests_to_run":["python -m pytest"],"rationale":"demo"}',
                {"input_tokens": 11, "output_tokens": 22, "total_tokens": 33},
            )

        adapter = QwenAdapter(
            Settings(qwen_api_key="key", qwen_max_retries=0),
            transport=transport,
        )
        proposal = adapter.propose_patch(Path("."), "add test", spec=_spec(), plan=_plan())

        self.assertEqual(["tests/test_demo.py"], proposal.files_changed)
        self.assertEqual("https://dashscope.aliyuncs.com/compatible-mode/v1", seen["base_url"])
        record = adapter.call_records[0]
        self.assertEqual("qwen", record.provider)
        self.assertEqual("openai", record.protocol)
        self.assertEqual("qwen3.8-max", record.model)
        self.assertTrue(record.schema_valid)
        self.assertEqual(33, record.total_tokens)

    def test_request_body_targets_compatible_mode_and_disables_default_qwen_thinking(self) -> None:
        default = QwenAdapter(Settings(qwen_api_key="key"))
        explicit = QwenAdapter(Settings(qwen_api_key="key", qwen_enable_thinking=False))
        opted_in = QwenAdapter(Settings(qwen_api_key="key", qwen_enable_thinking=True))
        alternate_model = QwenAdapter(Settings(qwen_api_key="key", qwen_model="qwen3-max"))

        self.assertIs(False, default._openai_body("hi")["enable_thinking"])
        self.assertIs(False, explicit._openai_body("hi")["enable_thinking"])
        self.assertIs(True, opted_in._openai_body("hi")["enable_thinking"])
        self.assertNotIn("enable_thinking", alternate_model._openai_body("hi"))
        self.assertEqual("qwen3.8-max", default._openai_body("hi")["model"])
        self.assertEqual(8192, default._openai_body("hi")["max_tokens"])
        self.assertEqual("openai", default.endpoint().protocol)

    def test_workspace_base_url_override_is_honored(self) -> None:
        settings = Settings(
            qwen_api_key="key",
            qwen_base_url="https://ws-id.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/",
        )

        self.assertEqual(
            "https://ws-id.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
            settings.effective_qwen_base_url,
        )

    def test_cross_origin_redirect_is_rejected_before_forwarding_bearer_token(self) -> None:
        seen: dict[str, str | None] = {}

        class RedirectingOpener:
            def __init__(self, handler: object) -> None:
                self.handler = handler

            def open(self, request: object, timeout: float) -> object:
                seen["authorization"] = request.get_header("Authorization")  # type: ignore[attr-defined]
                seen["initial_url"] = request.full_url  # type: ignore[attr-defined]
                self.handler.redirect_request(  # type: ignore[attr-defined]
                    request,
                    None,
                    302,
                    "Found",
                    {},
                    "http://127.0.0.1:8001/capture",
                )
                raise AssertionError("Cross-origin redirect should have been rejected.")

        adapter = QwenAdapter(
            Settings(
                qwen_api_key="test-token",
                qwen_base_url="http://127.0.0.1:8000/compatible-mode/v1",
                qwen_timeout_seconds=2,
            )
        )
        with patch(
            "pipeline.utils.urllib.request.build_opener",
            side_effect=lambda handler: RedirectingOpener(handler),
        ):
            with self.assertRaisesRegex(ValueError, "configured origin"):
                adapter._send_openai("demo")

        self.assertEqual("Bearer test-token", seen["authorization"])
        self.assertEqual(
            "http://127.0.0.1:8000/compatible-mode/v1/chat/completions",
            seen["initial_url"],
        )

    def test_missing_credential_fails_instead_of_returning_a_patch(self) -> None:
        adapter = QwenAdapter(Settings(qwen_api_key=None, qwen_max_retries=0))

        with self.assertRaisesRegex(QwenError, "DASHSCOPE_API_KEY"):
            adapter.propose_patch(Path("."), "add test", spec=_spec(), plan=_plan())

    def test_dashscope_style_key_in_intent_is_redacted_before_transmission(self) -> None:
        def transport(prompt: str, settings: Settings):
            self.assertNotIn("sk-abcdefghijklmnop0123", prompt)
            self.assertIn("[REDACTED]", prompt)
            return ('{"goal":"demo","acceptance_criteria":[{"id":"AC-1","statement":"ok","testable":true}]}', {})

        adapter = QwenAdapter(Settings(qwen_api_key="key", qwen_max_retries=0), transport=transport)

        self.assertEqual("demo", adapter.generate_spec("key=sk-abcdefghijklmnop0123").goal)  # gitleaks:allow

    def test_schema_validation_is_retried_inside_the_structured_call_budget(self) -> None:
        responses = iter(
            [
                '{"goal":"demo","acceptance_criteria":[{"id":"AC-1","statement":"ok","testable":true}],"confidence":"high"}',
                '{"goal":"demo","acceptance_criteria":[{"id":"AC-1","statement":"ok","testable":true}],"confidence":0.9}',
            ]
        )

        def transport(_prompt: str, _settings: Settings):
            return next(responses), {}

        adapter = QwenAdapter(
            Settings(qwen_api_key="key", qwen_max_retries=1),
            transport=transport,
        )

        spec = adapter.generate_spec("demo")

        self.assertEqual(0.9, spec.confidence)
        self.assertEqual(1, len(adapter.call_records))
        self.assertEqual(2, adapter.call_records[0].attempts)
        self.assertTrue(adapter.call_records[0].schema_valid)

    def test_prompt_uses_the_pydantic_json_schema_instead_of_a_shape_hint(self) -> None:
        def transport(prompt: str, _settings: Settings):
            payload = json.loads(prompt[prompt.find("{") :])
            plan_schema = payload["schema"]
            self.assertEqual(
                {
                    "AC-1": "tests/test_service.py::AppTests::test_example",
                },
                payload["required_acceptance_test_mappings"],
            )
            self.assertIn("copy each value exactly", prompt)
            self.assertIn("Preserve paths, dots, class/suite prefixes and '::' separators", prompt)
            self.assertIn(
                "never rewrite 'tests/test_service.py::AppTests::test_example'",
                prompt,
            )
            self.assertIn("must never become only 'test_example'", prompt)
            self.assertEqual("array", plan_schema["properties"]["test_plan"]["type"])
            self.assertEqual(
                ["small", "medium", "large"],
                plan_schema["properties"]["blast_radius"]["enum"],
            )
            return (
                '{"tasks":[],"test_plan":["python -m unittest"],"blast_radius":"small",'
                '"acceptance_criteria_coverage":{}}',
                {},
            )

        adapter = QwenAdapter(
            Settings(qwen_api_key="key", qwen_max_retries=0),
            transport=transport,
        )
        spec = Spec(
            goal="demo",
            acceptance_criteria=[
                AcceptanceCriterion(
                    id="AC-1",
                    statement="demo works",
                    testable=True,
                    maps_to_test="tests/test_service.py::AppTests::test_example",
                )
            ],
        )

        plan = adapter.generate_plan("demo", spec, [])

        self.assertEqual(["python -m unittest"], plan.test_plan)
        self.assertEqual("small", plan.blast_radius)


class CodingAgentSelectionTests(unittest.TestCase):
    def test_qwen_patch_selects_qwen_for_both_llm_and_coding_agent(self) -> None:
        llm, coding_agent = build_model_adapters(
            Settings(coding_agent="qwen_patch", qwen_api_key="key")
        )

        self.assertIsInstance(llm, QwenAdapter)
        self.assertIs(llm, coding_agent)

    def test_glm_patch_still_selects_glm(self) -> None:
        llm, coding_agent = build_model_adapters(
            Settings(coding_agent="glm_patch", glm_api_key="key")
        )

        self.assertIsInstance(llm, GLMAdapter)
        self.assertIs(llm, coding_agent)

    def test_missing_credential_falls_back_offline_without_a_coding_agent(self) -> None:
        llm, coding_agent = build_model_adapters(Settings(coding_agent="qwen_patch", qwen_api_key=None))

        self.assertIsInstance(llm, LocalLLMAdapter)
        self.assertIsNone(coding_agent)

    def test_active_model_reports_the_provider_actually_in_use(self) -> None:
        self.assertEqual(
            "qwen3.8-max",
            Settings(coding_agent="qwen_patch", qwen_api_key="key").active_model,
        )
        self.assertEqual("glm-5.2", Settings(coding_agent="glm_patch", glm_api_key="key").active_model)
        self.assertEqual("local-offline", Settings(coding_agent="qwen_patch").active_model)
        self.assertEqual(
            "DASHSCOPE_API_KEY",
            Settings(coding_agent="qwen_patch").coding_agent_credential_hint,
        )


class PolicyAndPatchTests(unittest.TestCase):
    def test_normalizes_hunk_counts_without_changing_patch_content(self) -> None:
        malformed = (
            "diff --git a/src/app.py b/src/app.py\n"
            "--- a/src/app.py\n"
            "+++ b/src/app.py\n"
            "@@ -5,9 +5,18 @@ def demo():\n"
            " context\n"
            "-old\n"
            "+new\n"
            "+extra\n"
        )

        normalized = normalize_unified_diff_hunk_counts(malformed)

        self.assertIn("@@ -5,2 +5,3 @@ def demo():", normalized)
        self.assertIn(" context\n-old\n+new\n+extra\n", normalized)

    def test_policy_accepts_default_src_and_tests_paths(self) -> None:
        proposal = PatchProposal(
            unified_diff="diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-old\n+new\n",
            files_changed=["src/app.py"],
        )
        decision = PolicyEngine(PolicyConfig(version="v1")).evaluate_patch(proposal)

        self.assertTrue(decision.allowed)
        self.assertEqual("v1", decision.policy_version)

    def test_policy_rejects_blocked_paths(self) -> None:
        proposal = PatchProposal(
            unified_diff="diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n@@ -1 +1 @@\n-a\n+b\n",
            files_changed=[".github/workflows/ci.yml"],
        )
        decision = PolicyEngine(PolicyConfig(version="v1")).evaluate_patch(proposal)

        self.assertFalse(decision.allowed)
        self.assertTrue(any("blocked" in item for item in decision.violations))

    def test_patch_validation_rejects_path_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proposal = PatchProposal(unified_diff="diff", files_changed=["../escape.py"])
            with self.assertRaises(PatchError):
                validate_patch(proposal, Path(tmp))


class StaticToolContractTests(unittest.TestCase):
    def test_ruff_uses_stable_baseline_when_target_has_no_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pyproject.toml").write_text(
                "[project]\nname='demo'\n[tool.ruff]\nline-length=100\n",
                encoding="utf-8",
            )

            commands = dict(LocalScannerAdapter()._static_tool_commands(root, "python"))

            self.assertIn("--select", commands["ruff"])
            self.assertIn("E4,E7,E9,F", commands["ruff"])

    def test_ruff_respects_an_explicit_target_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pyproject.toml").write_text(
                "[tool.ruff.lint]\nselect=['F']\n",
                encoding="utf-8",
            )

            commands = dict(LocalScannerAdapter()._static_tool_commands(root, "python"))

            self.assertNotIn("--select", commands["ruff"])

    def test_gate_tools_run_under_the_sandbox_interpreter_not_the_host(self) -> None:
        # Passing the pipeline host's own sys.executable into a container names
        # a path the container does not have; run b9861e0af603 died that way.
        with tempfile.TemporaryDirectory() as tmp:
            commands = dict(
                LocalScannerAdapter()._static_tool_commands(Path(tmp), ".venv/bin/python")
            )

            for tool in ("ruff", "mypy", "pip-audit"):
                self.assertEqual(".venv/bin/python", commands[tool][0], msg=tool)
                self.assertNotIn(sys.executable, commands[tool], msg=tool)

    def test_pip_audit_targets_the_sandbox_project_and_writable_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            commands = dict(LocalScannerAdapter()._static_tool_commands(Path(tmp), "python"))

            self.assertEqual(".", commands["pip-audit"][-1])
            self.assertIn(".pipeline-artifacts/pip-audit-cache", commands["pip-audit"])

    def test_container_scans_use_image_tools_and_no_network_sources(self) -> None:
        # Containers run with --network none: a registry ruleset or an advisory
        # API would make every scan "unavailable" however complete the image is.
        with tempfile.TemporaryDirectory() as tmp:
            commands = dict(
                LocalScannerAdapter()._static_tool_commands(
                    Path(tmp), ".venv/bin/python", docker=True, image_tools={"ruff", "mypy"}
                )
            )

        self.assertEqual("ruff", commands["ruff"][0])
        self.assertEqual(
            ["mypy", "--python-executable", ".venv/bin/python", "src"], commands["mypy"]
        )
        self.assertNotIn("auto", commands["semgrep"])
        self.assertIn("/opt/gates/semgrep.yml", commands["semgrep"])
        self.assertEqual(["gates-osv-scan"], commands["osv-scanner"])
        self.assertNotIn("pip-audit", commands)

    def test_osv_json_distinguishes_vulnerabilities_from_tool_errors(self) -> None:
        findings = _parse_osv_findings(
            json.dumps(
                {
                    "results": [
                        {
                            "packages": [
                                {
                                    "package": {"name": "demo", "version": "1.0"},
                                    "vulnerabilities": [
                                        {"id": "GHSA-demo", "summary": "Remote code execution."}
                                    ],
                                }
                            ]
                        }
                    ]
                }
            )
        )

        self.assertEqual(["demo 1.0: GHSA-demo; Remote code execution."], findings)
        self.assertEqual([], _parse_osv_findings('{"results": []}'))
        self.assertIsNone(_parse_osv_findings("no offline database"))

    def test_docker_requires_complete_scans_unless_explicitly_relaxed(self) -> None:
        self.assertTrue(Settings(sandbox_mode="docker").real_tools_required)
        self.assertFalse(Settings(sandbox_mode="process").real_tools_required)
        self.assertFalse(
            Settings(sandbox_mode="docker", require_real_tools=False).real_tools_required
        )
        self.assertTrue(
            Settings(sandbox_mode="process", require_real_tools=True).real_tools_required
        )

    def test_preflight_names_the_build_command_when_the_gate_image_is_missing(self) -> None:
        with (
            patch.object(Settings, "effective_sandbox_isolation", return_value="docker"),
            patch("pipeline.adapters.local.docker_image_present", return_value=False),
            self.assertRaisesRegex(GateToolingError, "docker build -t mergewarrant-gates:local"),
        ):
            LocalScannerAdapter(Settings(sandbox_mode="docker")).preflight()

    def test_losing_docker_does_not_silently_relax_the_gate(self) -> None:
        with (
            patch.object(Settings, "effective_sandbox_isolation", return_value="process"),
            patch("pipeline.adapters.local.ToolRunner.available", return_value=False),
            patch("pipeline.adapters.local.ToolRunner.module_available", return_value=True),
            self.assertRaisesRegex(GateToolingError, "Docker is not running"),
        ):
            LocalScannerAdapter(Settings(sandbox_mode="docker")).preflight()

    def test_preflight_leaves_an_explicit_process_sandbox_alone(self) -> None:
        with patch("pipeline.adapters.local.ToolRunner.available", return_value=False) as probe:
            LocalScannerAdapter(Settings(sandbox_mode="process")).preflight()

        probe.assert_not_called()

    def _static_report_with_tool_startup_failure(
        self, settings: Settings
    ) -> tuple[object, list[str]]:
        """Run the static gate where every tool starts but the container does not."""
        startup_failure = ToolReport(
            name="tool",
            command="tool",
            available=False,
            passed=False,
            exit_code=125,
            stderr="docker: Error response from daemon: executable file not found in $PATH",
        )
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp)
            (sandbox / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
            with patch.object(LocalScannerAdapter, "_tool_available", return_value=True):
                with patch("pipeline.adapters.local.ToolRunner.run", return_value=startup_failure):
                    with patch(
                        "pipeline.adapters.local.SandboxBuilder.ensure_deps", return_value=None
                    ):
                        report = LocalScannerAdapter(settings).run_static_checks(sandbox)
        return report, report.unavailable_tools

    def test_a_tool_that_never_started_is_not_a_lint_type_or_secret_verdict(self) -> None:
        # Run b9861e0af603 rejected implement for "Lint or syntax verification
        # failed" and reported a docker daemon error as a leaked secret, while
        # ruff, mypy and gitleaks had in fact never executed.
        report, unavailable = self._static_report_with_tool_startup_failure(
            Settings(sandbox_mode="process", require_real_tools=False)
        )

        self.assertTrue(report.lint_ok)
        self.assertTrue(report.type_ok)
        self.assertEqual([], report.secret_findings)
        self.assertEqual([], report.sast_findings)
        for tool in ("ruff", "mypy", "semgrep", "pip-audit", "gitleaks"):
            self.assertTrue(
                any(entry.startswith(f"{tool}: ") for entry in unavailable),
                msg=f"{tool} not recorded as unavailable: {unavailable}",
            )

    def test_require_real_tools_rejects_the_scan_without_inventing_findings(self) -> None:
        report, unavailable = self._static_report_with_tool_startup_failure(
            Settings(sandbox_mode="process", require_real_tools=True)
        )

        self.assertFalse(report.lint_ok)
        self.assertFalse(report.type_ok)
        self.assertEqual([], report.secret_findings)
        self.assertTrue(any("gitleaks" in entry for entry in report.sast_findings))
        self.assertTrue(all("execution failed" in entry for entry in unavailable))

    def test_semgrep_json_findings_are_gated_even_when_the_cli_exits_zero(self) -> None:
        findings = _parse_semgrep_findings(
            json.dumps(
                {
                    "results": [
                        {
                            "check_id": "python.lang.security.audit.eval-detected",
                            "path": "src/app.py",
                            "start": {"line": 7},
                            "extra": {"message": "Avoid eval."},
                        }
                    ],
                    "errors": [],
                }
            )
        )

        self.assertEqual(
            ["src/app.py:7: python.lang.security.audit.eval-detected: Avoid eval."],
            findings,
        )
        self.assertIsNone(_parse_semgrep_findings('{"results": [], "errors": ["timeout"]}'))

    def test_pip_audit_json_distinguishes_vulnerabilities_from_tool_errors(self) -> None:
        findings = _parse_pip_audit_findings(
            json.dumps(
                {
                    "dependencies": [
                        {
                            "name": "demo",
                            "version": "1.0",
                            "vulns": [{"id": "CVE-2026-0001", "fix_versions": ["1.1"]}],
                        }
                    ]
                }
            )
        )

        self.assertEqual(["demo 1.0: CVE-2026-0001; fix versions: 1.1"], findings)
        self.assertIsNone(_parse_pip_audit_findings("dependency resolution failed"))

    def test_tool_execution_errors_are_unavailable_and_only_gate_in_strict_mode(self) -> None:
        report = ToolReport(
            name="semgrep",
            command="semgrep --json .",
            passed=False,
            exit_code=2,
            stderr="configuration failed",
        )
        unavailable: list[str] = []
        findings: list[str] = []

        LocalScannerAdapter(Settings(require_real_tools=False))._record_tool_execution_failure(
            "semgrep",
            report,
            unavailable,
            findings,
        )

        self.assertEqual([], findings)
        self.assertIn("execution failed (exit=2)", unavailable[0])

        strict_findings: list[str] = []
        LocalScannerAdapter(Settings(require_real_tools=True))._record_tool_execution_failure(
            "semgrep",
            report,
            [],
            strict_findings,
        )
        self.assertIn("execution failed (exit=2)", strict_findings[0])

    def test_junit_parser_rejects_entity_expansion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "junit.xml"
            report.write_text(
                """<!DOCTYPE testsuite [<!ENTITY payload \"expanded\">]>
<testsuite tests=\"1\">
  <testcase classname=\"demo\" name=\"test_entity\">
    <failure message=\"&payload;\" />
  </testcase>
</testsuite>
""",
                encoding="utf-8",
            )

            result = _parse_junit(report)

        self.assertEqual(1, result["failed"])
        self.assertEqual([f"invalid junit: {report}"], result["failures"])


class OutboundUrlValidationTests(unittest.TestCase):
    def test_https_url_must_remain_under_configured_origin_and_base_path(self) -> None:
        url = "https://example.test/compatible-mode/v1/chat/completions"

        self.assertEqual(
            url,
            validate_outbound_http_url(
                url,
                allowed_base="https://example.test/compatible-mode/v1",
            ),
        )
        with self.assertRaisesRegex(ValueError, "configured origin"):
            validate_outbound_http_url(
                "https://attacker.test/chat/completions",
                allowed_base="https://example.test/compatible-mode/v1",
            )
        with self.assertRaisesRegex(ValueError, "base path"):
            validate_outbound_http_url(
                "https://example.test/other/chat/completions",
                allowed_base="https://example.test/compatible-mode/v1",
            )

    def test_non_http_schemes_credentials_and_external_plain_http_are_rejected(self) -> None:
        rejected = (
            "file:///etc/passwd",
            "https://user:secret@example.test/v1",
            "http://example.test/v1",
        )

        for url in rejected:
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_outbound_http_url(url, allow_loopback_http=True)

        self.assertEqual(
            "http://127.0.0.1:8000/v1",
            validate_outbound_http_url(
                "http://127.0.0.1:8000/v1",
                allow_loopback_http=True,
            ),
        )

    def test_encoded_traversal_and_ambiguous_paths_are_rejected(self) -> None:
        for url in (
            "https://example.test/v1/../admin",
            "https://example.test/v1/%2e%2e/admin",
            "https://example.test/v1/%252e%252e/admin",
            "https://example.test/v1\\admin",
            "https://example.test/v1/%25/admin",
            "https://example.test/v1/%0aadmin",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_outbound_http_url(
                    url,
                    allowed_base="https://example.test/v1",
                )


class OfflineTemplateTests(unittest.TestCase):
    def test_offline_template_only_claims_task_list_pagination(self) -> None:
        for intent in ("给任务列表接口加分页", "Add pagination to list tasks"):
            with self.subTest(intent=intent):
                self.assertTrue(_is_pagination_intent(intent))
        # Each of these was once answered with the task template and merged.
        for intent in (
            "给笔记列表接口加分页参数 limit/offset",
            "Add pagination to list notes",
            "Remove pagination from list tasks",
            "Limit task titles to 200 characters",
        ):
            with self.subTest(intent=intent):
                self.assertFalse(_is_pagination_intent(intent))


class ArtifactAndToolTests(unittest.TestCase):
    def test_artifact_store_redacts_and_ledger_round_trips_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = ArtifactStore(root / "artifacts")
            manifest = store.write_json("run1", "payload.json", {"token": "secret-value", "ok": True})
            ledger = SQLiteLedger(root / "ledger.sqlite3")
            ledger.save_artifact_manifest("run1", manifest)

            loaded = ledger.load_artifact_manifest("run1")
            self.assertIsNotNone(loaded)
            self.assertEqual("payload.json", loaded["artifacts"][0]["name"])
            content = (root / "artifacts" / loaded["artifacts"][0]["path"]).read_text()
            self.assertIn("[REDACTED]", content)

    def test_docker_tool_runner_uses_restricted_flags_and_safe_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner = ToolRunner(
                sandbox_path=Path(tmp),
                artifacts_path=Path(tmp) / "artifacts",
                mode="docker",
                docker_image="python:3.12-slim",
            )

            command = runner._command(["python", "-V"])
            env = runner._safe_env()

            self.assertIn("--network", command)
            self.assertIn("none", command)
            self.assertIn("--cap-drop", command)
            self.assertIn("no-new-privileges", command)
            self.assertNotIn("ZAI_API_KEY", env)
            self.assertNotIn("DASHSCOPE_API_KEY", env)
            self.assertNotIn("ANTHROPIC_API_KEY", env)


def _spec():
    from pipeline.contracts import AcceptanceCriterion, Spec

    return Spec(
        goal="demo",
        acceptance_criteria=[AcceptanceCriterion(id="AC-1", statement="works", testable=True)],
    )


def _plan():
    from pipeline.contracts import Plan, Task

    return Plan(
        tasks=[Task(file="tests/test_demo.py", symbol="test_demo", change_type="test", why="demo")]
    )


class PatchContextContractTests(unittest.TestCase):
    """The patch prompt must explain the context format it actually ships.

    Run 2b474437240c asked the model for "real line numbers" while handing it
    unnumbered text, and silently cut the last plan file mid-file.
    """

    _SPEC = Spec(
        goal="demo",
        acceptance_criteria=[
            AcceptanceCriterion(
                id="AC-1",
                statement="demo works",
                testable=True,
                maps_to_test="tests/test_service.py::AppTests::test_example",
            )
        ],
    )
    _PLAN = Plan(
        tasks=[Task(file="src/a.py", symbol="thing", change_type="modify", why="x")],
        test_plan=["python -m unittest"],
    )
    _RESPONSE = (
        '{"unified_diff":"","files_changed":[],"tests_to_run":[],"rationale":"none"}'
    )

    def _adapter(self, transport):
        return QwenAdapter(Settings(qwen_api_key="key", qwen_max_retries=0), transport=transport)

    def test_prompt_documents_the_gutter_and_the_truncation_marker(self) -> None:
        seen: dict[str, object] = {}

        def transport(prompt: str, _settings: Settings):
            seen["payload"] = json.loads(prompt[prompt.find("{") :])
            self.assertIn("'NNN| ' gutter giving its real line number", prompt)
            self.assertIn("never copy the gutter", prompt)
            self.assertIn("CONTEXT TRUNCATED", prompt)
            self.assertIn("never treat the last shown", prompt)
            self.assertIn("never append a definition that may already exist", prompt)
            return (self._RESPONSE, {})

        self._adapter(transport).propose_patch(
            Path("/nonexistent"),
            "demo",
            self._SPEC,
            self._PLAN,
            retrieved={"src/a.py": "1| value = 1"},
        )

        payload = seen["payload"]
        assert isinstance(payload, dict)
        self.assertEqual({"src/a.py": "1| value = 1"}, payload["code_context"])

    def test_fallback_context_is_line_numbered_like_the_retriever(self) -> None:
        seen: dict[str, object] = {}

        def transport(prompt: str, _settings: Settings):
            seen["payload"] = json.loads(prompt[prompt.find("{") :])
            return (self._RESPONSE, {})

        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp)
            (sandbox / "src").mkdir()
            (sandbox / "src" / "a.py").write_text("value = 1\nother = 2\n", encoding="utf-8")

            # No `retrieved`: the adapter falls back to reading the sandbox.
            self._adapter(transport).propose_patch(sandbox, "demo", self._SPEC, self._PLAN)

        payload = seen["payload"]
        assert isinstance(payload, dict)
        context = payload["code_context"]
        assert isinstance(context, dict)
        self.assertEqual(["1| value = 1", "2| other = 2"], context["src/a.py"].splitlines())



if __name__ == "__main__":
    unittest.main()
