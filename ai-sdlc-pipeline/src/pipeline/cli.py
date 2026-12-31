from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path

import typer

from .runner import PipelineRunner
from .settings import Settings
from .tools import GateToolingError

app = typer.Typer(no_args_is_help=True, add_completion=False)


def _workspace_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _settings(
    mode: str | None,
    github_repo: str | None,
    base_ref: str | None,
    github_remote_url: str | None,
    required_check: list[str] | None,
    ci_timeout_seconds: int | None,
    ci_poll_seconds: int | None,
) -> Settings:
    settings = Settings.from_env()
    mode_value = mode or settings.mode
    if mode_value not in {"local", "github-pr"}:
        raise typer.BadParameter("mode must be 'local' or 'github-pr'")
    checks = [
        item.strip()
        for item in (required_check if required_check is not None else settings.required_checks)
        if item.strip()
    ]
    return replace(
        settings,
        mode=mode_value,
        github_repo=github_repo or settings.github_repo,
        base_ref=base_ref or settings.base_ref,
        github_remote_url=github_remote_url or settings.github_remote_url,
        required_checks=checks or settings.required_checks,
        ci_timeout_seconds=ci_timeout_seconds if ci_timeout_seconds is not None else settings.ci_timeout_seconds,
        ci_poll_seconds=ci_poll_seconds if ci_poll_seconds is not None else settings.ci_poll_seconds,
    )


def _runner(
    target_repo: Path,
    mode: str | None,
    github_repo: str | None,
    base_ref: str | None,
    github_remote_url: str | None,
    required_check: list[str] | None,
    ci_timeout_seconds: int | None,
    ci_poll_seconds: int | None,
) -> PipelineRunner:
    return PipelineRunner(
        workspace_root=_workspace_root(),
        target_repo=target_repo,
        settings=_settings(
            mode,
            github_repo,
            base_ref,
            github_remote_url,
            required_check,
            ci_timeout_seconds,
            ci_poll_seconds,
        ),
    )


@app.command()
def run(
    intent: str = typer.Option(..., "--intent"),
    target_repo: Path = typer.Option(..., "--target-repo"),
    scenario: str | None = typer.Option(None, "--scenario"),
    auto_approve: bool = typer.Option(False, "--auto-approve"),
    mode: str | None = typer.Option(None, "--mode"),
    github_repo: str | None = typer.Option(None, "--github-repo"),
    base_ref: str | None = typer.Option(None, "--base-ref"),
    github_remote_url: str | None = typer.Option(None, "--github-remote-url"),
    required_check: list[str] | None = typer.Option(None, "--required-check"),
    ci_timeout_seconds: int | None = typer.Option(None, "--ci-timeout-seconds"),
    ci_poll_seconds: int | None = typer.Option(None, "--ci-poll-seconds"),
    repair_budget: int | None = typer.Option(None, "--repair-budget"),
) -> None:
    settings = _settings(
        mode,
        github_repo,
        base_ref,
        github_remote_url,
        required_check,
        ci_timeout_seconds,
        ci_poll_seconds,
    )
    if repair_budget is not None:
        settings = replace(settings, repair_budget=repair_budget)
    runner = PipelineRunner(workspace_root=_workspace_root(), target_repo=target_repo, settings=settings)
    try:
        state = runner.build_state(intent=intent, scenario=scenario, auto_approve=auto_approve)
    except GateToolingError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    result = runner.run_pipeline(state)
    typer.echo(result.model_dump_json(indent=2))


@app.command()
def resume_review(
    run_id: str = typer.Option(..., "--run-id"),
    approved: bool = typer.Option(..., "--approved"),
    reason: str | None = typer.Option(None, "--reason"),
    target_repo: Path = typer.Option(..., "--target-repo"),
    mode: str | None = typer.Option(None, "--mode"),
    github_repo: str | None = typer.Option(None, "--github-repo"),
    base_ref: str | None = typer.Option(None, "--base-ref"),
    github_remote_url: str | None = typer.Option(None, "--github-remote-url"),
    required_check: list[str] | None = typer.Option(None, "--required-check"),
    ci_timeout_seconds: int | None = typer.Option(None, "--ci-timeout-seconds"),
    ci_poll_seconds: int | None = typer.Option(None, "--ci-poll-seconds"),
) -> None:
    runner = _runner(
        target_repo,
        mode,
        github_repo,
        base_ref,
        github_remote_url,
        required_check,
        ci_timeout_seconds,
        ci_poll_seconds,
    )
    state = runner.resume_review(run_id, approved=approved, reason=reason)
    typer.echo(state.model_dump_json(indent=2))


@app.command()
def resume_spec(
    run_id: str = typer.Option(..., "--run-id"),
    clarification: str = typer.Option(..., "--clarification"),
    target_repo: Path = typer.Option(..., "--target-repo"),
    mode: str | None = typer.Option(None, "--mode"),
    github_repo: str | None = typer.Option(None, "--github-repo"),
    base_ref: str | None = typer.Option(None, "--base-ref"),
    github_remote_url: str | None = typer.Option(None, "--github-remote-url"),
    required_check: list[str] | None = typer.Option(None, "--required-check"),
    ci_timeout_seconds: int | None = typer.Option(None, "--ci-timeout-seconds"),
    ci_poll_seconds: int | None = typer.Option(None, "--ci-poll-seconds"),
) -> None:
    """Provide a human clarification for a paused specification candidate."""
    runner = _runner(
        target_repo,
        mode,
        github_repo,
        base_ref,
        github_remote_url,
        required_check,
        ci_timeout_seconds,
        ci_poll_seconds,
    )
    state = runner.resume_spec(run_id, clarification=clarification)
    typer.echo(state.model_dump_json(indent=2))


@app.command("retry-stage")
def retry_stage(
    run_id: str = typer.Option(..., "--run-id"),
    stage: str = typer.Option(..., "--stage"),
    target_repo: Path = typer.Option(..., "--target-repo"),
    reason: str | None = typer.Option(None, "--reason"),
    mode: str | None = typer.Option(None, "--mode"),
    github_repo: str | None = typer.Option(None, "--github-repo"),
    base_ref: str | None = typer.Option(None, "--base-ref"),
    github_remote_url: str | None = typer.Option(None, "--github-remote-url"),
    required_check: list[str] | None = typer.Option(None, "--required-check"),
    ci_timeout_seconds: int | None = typer.Option(None, "--ci-timeout-seconds"),
    ci_poll_seconds: int | None = typer.Option(None, "--ci-poll-seconds"),
) -> None:
    runner = _runner(
        target_repo,
        mode,
        github_repo,
        base_ref,
        github_remote_url,
        required_check,
        ci_timeout_seconds,
        ci_poll_seconds,
    )
    state = runner.retry_stage(run_id, stage=stage, reason=reason)
    typer.echo(state.model_dump_json(indent=2))


@app.command()
def resume(
    run_id: str = typer.Option(..., "--run-id"),
    target_repo: Path = typer.Option(..., "--target-repo"),
    mode: str | None = typer.Option(None, "--mode"),
    github_repo: str | None = typer.Option(None, "--github-repo"),
    base_ref: str | None = typer.Option(None, "--base-ref"),
    github_remote_url: str | None = typer.Option(None, "--github-remote-url"),
    required_check: list[str] | None = typer.Option(None, "--required-check"),
    ci_timeout_seconds: int | None = typer.Option(None, "--ci-timeout-seconds"),
    ci_poll_seconds: int | None = typer.Option(None, "--ci-poll-seconds"),
) -> None:
    """Resume an interrupted run from its last persisted checkpoint."""
    runner = _runner(
        target_repo,
        mode,
        github_repo,
        base_ref,
        github_remote_url,
        required_check,
        ci_timeout_seconds,
        ci_poll_seconds,
    )
    state = runner.resume_run(run_id)
    typer.echo(state.model_dump_json(indent=2))


@app.command()
def status(
    run_id: str = typer.Option(..., "--run-id"),
    target_repo: Path = typer.Option(..., "--target-repo"),
    mode: str | None = typer.Option(None, "--mode"),
) -> None:
    runner = _runner(target_repo, mode, None, None, None, None, None, None)
    state = runner.status(run_id)
    typer.echo(state.model_dump_json(indent=2) if state else "{}")


@app.command()
def inspect(
    run_id: str = typer.Option(..., "--run-id"),
    target_repo: Path = typer.Option(..., "--target-repo"),
    mode: str | None = typer.Option(None, "--mode"),
) -> None:
    runner = _runner(target_repo, mode, None, None, None, None, None, None)
    typer.echo(json.dumps(runner.inspect(run_id), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    app()
