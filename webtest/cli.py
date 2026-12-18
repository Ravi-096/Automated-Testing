"""Typer CLI entry point for webtest."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer

from webtest.config import WebTestConfig, compute_config_hash, load_config
from webtest.executor.runner import TestRunner
from webtest.explorer.crawler import Crawler
from webtest.generators import generate_test_suite
from webtest.model.schema import (
    AppModel,
    RunResult,
    TestCase,
    export_test_cases_json,
    load_test_cases_json,
)
from webtest.model.store import StorageBackend, create_store
from webtest.reports.gate import evaluate_quality_gate, write_baseline_file
from webtest.reports.html import (
    compute_model_coverage,
    render_html_report,
    render_markdown_summary,
)
from webtest.reports.junit import write_junit_xml

app = typer.Typer(
    name="webtest",
    help="Automated web application modeling, test generation, execution, and reporting.",
    no_args_is_help=True,
)
baseline_app = typer.Typer(
    name="baseline",
    help="Manage failure baseline snapshots for CI quality gates.",
    no_args_is_help=True,
)
app.add_typer(baseline_app, name="baseline")

ConfigOption = Annotated[
    Path,
    typer.Option("--config", "-c", help="Path to webtest YAML configuration file."),
]


def _load_runtime(config_path: Path) -> tuple[WebTestConfig, str, StorageBackend]:
    config = load_config(config_path)
    cfg_hash = compute_config_hash(config)
    store = create_store(config.storage)
    return config, cfg_hash, store


@app.command()
def crawl(
    config: ConfigOption = Path("config.yaml"),
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Path to write AppModel JSON.")
    ] = None,
) -> None:
    """Crawl the target web application and build an AppModel."""
    cfg, _, store = _load_runtime(config)
    model = Crawler(cfg).crawl()
    version = store.save_app_model(model)
    versioned_model = model.model_copy(update={"version": version})

    out_dir = Path(cfg.storage.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    default_json = out_dir / f"app_model_v{version}.json"
    latest_json = out_dir / "app_model.json"
    payload = versioned_model.model_dump_json(indent=2)

    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(payload, encoding="utf-8")
        written_path = output
    else:
        default_json.write_text(payload, encoding="utf-8")
        latest_json.write_text(payload, encoding="utf-8")
        written_path = default_json

    typer.echo(
        f"Crawled {len(versioned_model.pages)} pages, "
        f"{len(versioned_model.transitions)} transitions "
        f"(version {version}) -> {written_path}"
    )


@app.command()
def generate(
    config: ConfigOption = Path("config.yaml"),
    model: Annotated[
        Path | None, typer.Option("--model", "-m", help="Path to input AppModel JSON.")
    ] = None,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Path to write TestCase JSON list.")
    ] = None,
) -> None:
    """Generate test cases from an AppModel."""
    cfg, _, store = _load_runtime(config)
    if model is not None:
        if not model.exists():
            typer.echo(f"AppModel file not found: {model}", err=True)
            raise typer.Exit(code=2)
        app_model = AppModel.model_validate_json(model.read_text(encoding="utf-8"))
    else:
        loaded = store.get_app_model()
        if loaded is None:
            typer.echo("No AppModel found in storage. Run 'webtest crawl' first.", err=True)
            raise typer.Exit(code=2)
        app_model = loaded

    cases = generate_test_suite(app_model, cfg)
    suite_id = f"suite-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
    store.save_test_cases(suite_id, cases, model_version=app_model.version)

    out_path = output or (Path(cfg.storage.output_dir) / "test_cases.json")
    export_test_cases_json(cases, out_path)
    typer.echo(f"Generated {len(cases)} test cases -> {out_path}")


@app.command()
def run(
    config: ConfigOption = Path("config.yaml"),
    cases: Annotated[
        Path | None, typer.Option("--cases", help="Path to input TestCase JSON list.")
    ] = None,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Path to write RunResult JSON.")
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Validate and plan execution without launching browsers."),
    ] = False,
) -> None:
    """Execute generated test cases against the target web application."""
    cfg, _, store = _load_runtime(config)
    if cases is not None:
        if not cases.exists():
            typer.echo(f"TestCase file not found: {cases}", err=True)
            raise typer.Exit(code=2)
        test_cases = load_test_cases_json(cases)
    else:
        test_cases = store.get_test_cases()
        if not test_cases:
            typer.echo("No test cases found in storage. Run 'webtest generate' first.", err=True)
            raise typer.Exit(code=2)

    result = TestRunner(cfg, use_retries=True).run(test_cases, dry_run=dry_run)
    if not dry_run:
        store.save_run_result(result)

    out_path = output or (Path(cfg.storage.output_dir) / "results.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(result.model_dump_json(indent=2), encoding="utf-8")

    counts = {
        status: sum(1 for r in result.results if r.status == status)
        for status in ("passed", "failed", "flaky", "skipped", "error")
    }
    typer.echo(
        f"Executed {len(result.results)} cases "
        f"(passed={counts['passed']}, failed={counts['failed']}, "
        f"flaky={counts['flaky']}, skipped={counts['skipped']}, "
        f"error={counts['error']}) -> {out_path}"
    )


def _emit_reports(
    cfg: WebTestConfig,
    run_result: RunResult,
    test_cases: list[TestCase],
    app_model: AppModel | None,
    out_dir: Path,
) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    coverage = compute_model_coverage(app_model, test_cases, run_result)
    gate = evaluate_quality_gate(
        run_result=run_result,
        cases=test_cases,
        gates=cfg.gates,
        page_coverage=coverage.page_coverage.ratio,
    )

    html_path = render_html_report(
        run_result=run_result,
        cases=test_cases,
        coverage=coverage,
        gate=gate,
        output_path=out_dir / "report.html",
    )
    junit_path = write_junit_xml(run_result, test_cases, out_dir / "junit.xml")
    json_path = out_dir / "results.json"
    json_path.write_text(run_result.model_dump_json(indent=2), encoding="utf-8")

    md_summary = render_markdown_summary(run_result, coverage, gate)
    (out_dir / "summary.md").write_text(md_summary, encoding="utf-8")
    step_summary_env = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary_env:
        with Path(step_summary_env).open("a", encoding="utf-8") as fh:
            fh.write(md_summary)

    typer.echo(
        f"Report written -> {html_path}, {junit_path}, {json_path} | "
        f"Gate={'PASSED' if gate.passed else 'FAILED'} (exit={gate.exit_code})"
    )
    return gate.exit_code


@app.command()
def report(
    config: ConfigOption = Path("config.yaml"),
    results: Annotated[
        Path | None, typer.Option("--results", "-r", help="Path to RunResult JSON.")
    ] = None,
    cases: Annotated[
        Path | None, typer.Option("--cases", help="Path to TestCase JSON list.")
    ] = None,
    model: Annotated[
        Path | None, typer.Option("--model", "-m", help="Path to AppModel JSON.")
    ] = None,
    output_dir: Annotated[
        Path | None, typer.Option("--output-dir", "-o", help="Directory for report outputs.")
    ] = None,
) -> None:
    """Generate HTML/JUnit/JSON reports and evaluate quality gates."""
    cfg, _, store = _load_runtime(config)

    if results is not None:
        if not results.exists():
            typer.echo(f"RunResult file not found: {results}", err=True)
            raise typer.Exit(code=2)
        run_result = RunResult.model_validate_json(results.read_text(encoding="utf-8"))
    else:
        loaded_run = store.get_run_result()
        if loaded_run is None:
            typer.echo("No RunResult found in storage. Run 'webtest run' first.", err=True)
            raise typer.Exit(code=2)
        run_result = loaded_run

    if cases is not None:
        if not cases.exists():
            typer.echo(f"TestCase file not found: {cases}", err=True)
            raise typer.Exit(code=2)
        test_cases = load_test_cases_json(cases)
    else:
        test_cases = store.get_test_cases()

    if model is not None:
        if not model.exists():
            typer.echo(f"AppModel file not found: {model}", err=True)
            raise typer.Exit(code=2)
        app_model: AppModel | None = AppModel.model_validate_json(model.read_text(encoding="utf-8"))
    else:
        app_model = store.get_app_model()

    out_dir = output_dir or (Path(cfg.storage.output_dir) / "report")
    exit_code = _emit_reports(cfg, run_result, test_cases, app_model, out_dir)
    if exit_code != 0:
        raise typer.Exit(code=exit_code)


@app.command("all")
def run_all(
    config: ConfigOption = Path("config.yaml"),
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Crawl and generate cases without executing browsers."),
    ] = False,
    output_dir: Annotated[
        Path | None, typer.Option("--output-dir", "-o", help="Directory for report outputs.")
    ] = None,
) -> None:
    """Run the full pipeline: crawl -> generate -> run -> report."""
    cfg, _, store = _load_runtime(config)

    raw_model = Crawler(cfg).crawl()
    version = store.save_app_model(raw_model)
    app_model = raw_model.model_copy(update={"version": version})

    base_out = Path(cfg.storage.output_dir)
    base_out.mkdir(parents=True, exist_ok=True)
    (base_out / f"app_model_v{version}.json").write_text(
        app_model.model_dump_json(indent=2), encoding="utf-8"
    )
    (base_out / "app_model.json").write_text(
        app_model.model_dump_json(indent=2), encoding="utf-8"
    )

    test_cases = generate_test_suite(app_model, cfg)
    suite_id = f"suite-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
    store.save_test_cases(suite_id, test_cases, model_version=version)
    export_test_cases_json(test_cases, base_out / "test_cases.json")

    run_result = TestRunner(cfg, use_retries=True).run(test_cases, dry_run=dry_run)
    if not dry_run:
        store.save_run_result(run_result)

    report_dir = output_dir or (base_out / "report")
    exit_code = _emit_reports(cfg, run_result, test_cases, app_model, report_dir)
    if not dry_run and exit_code != 0:
        raise typer.Exit(code=exit_code)


@app.command()
def replay(
    case: Annotated[str, typer.Option("--case", help="ID of the TestCase to replay.")],
    config: ConfigOption = Path("config.yaml"),
    cases: Annotated[
        Path | None, typer.Option("--cases", help="Path to TestCase JSON list.")
    ] = None,
) -> None:
    """Replay a single test case by ID."""
    cfg, _, store = _load_runtime(config)
    if cases is not None:
        if not cases.exists():
            typer.echo(f"TestCase file not found: {cases}", err=True)
            raise typer.Exit(code=2)
        all_cases = load_test_cases_json(cases)
    else:
        all_cases = store.get_test_cases()

    target = next((c for c in all_cases if c.id == case), None)
    if target is None:
        typer.echo(f"TestCase {case!r} not found.", err=True)
        raise typer.Exit(code=2)

    run_result = TestRunner(cfg, use_retries=True).run([target])
    case_res = run_result.results[0]
    typer.echo(
        f"Replay {case_res.case_id}: status={case_res.status}, "
        f"attempts={len(case_res.attempts)}, duration={case_res.duration}s"
    )
    if case_res.error_summary:
        typer.echo(f"Error: {case_res.error_summary}")
    if case_res.status in {"failed", "error"}:
        raise typer.Exit(code=1 if case_res.status == "failed" else 2)


@baseline_app.command("update")
def baseline_update(
    config: ConfigOption = Path("config.yaml"),
    results: Annotated[
        Path | None, typer.Option("--results", "-r", help="Path to RunResult JSON.")
    ] = None,
    baseline: Annotated[
        Path | None, typer.Option("--baseline", "-b", help="Path to baseline.json.")
    ] = None,
) -> None:
    """Update baseline.json with failures from a RunResult."""
    cfg, _, store = _load_runtime(config)
    if results is not None:
        if not results.exists():
            typer.echo(f"RunResult file not found: {results}", err=True)
            raise typer.Exit(code=2)
        run_result = RunResult.model_validate_json(results.read_text(encoding="utf-8"))
    else:
        loaded = store.get_run_result()
        if loaded is None:
            typer.echo("No RunResult found in storage. Run 'webtest run' first.", err=True)
            raise typer.Exit(code=2)
        run_result = loaded

    target_path = baseline or Path(cfg.gates.baseline_path)
    written = write_baseline_file(run_result, target_path)
    typer.echo(f"Updated baseline -> {written}")


if __name__ == "__main__":
    app()

