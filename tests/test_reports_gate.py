"""Unit and integration tests for Phase 6 reports, coverage, baseline, and CI gate."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.fixtures.app_server import FixtureServer
from webtest.cli import app
from webtest.config import GatesConfig
from webtest.model.schema import (
    AppModel,
    ArtifactRef,
    AttemptRecord,
    CaseResult,
    FailedRequest,
    FormField,
    FormModel,
    PageModel,
    RunResult,
    TestCase,
    TestStep,
    TransitionModel,
    export_test_cases_json,
)
from webtest.reports.gate import evaluate_quality_gate, write_baseline_file
from webtest.reports.html import compute_model_coverage, render_html_report
from webtest.reports.junit import build_junit_xml, write_junit_xml


def _sample_model_and_cases() -> tuple[AppModel, list[TestCase]]:
    model = AppModel(
        model_id="m1",
        base_url="http://localhost:3000",
        pages=[
            PageModel(
                url="http://localhost:3000/",
                title="Home",
                forms=[
                    FormModel(
                        selector="#f1",
                        fields=[
                            FormField(name="q", selector="#q"),
                            FormField(name="cat", selector="#cat"),
                        ],
                    )
                ],
            ),
            PageModel(url="http://localhost:3000/about", title="About"),
        ],
        transitions=[
            TransitionModel(
                from_url="http://localhost:3000/",
                action="click:a.about",
                to_url="http://localhost:3000/about",
            ),
            TransitionModel(
                from_url="http://localhost:3000/about",
                action="click:a.home",
                to_url="http://localhost:3000/",
            ),
        ],
    )
    cases = [
        TestCase(
            id="c-form",
            technique="form",
            title="Submit search",
            page="http://localhost:3000/",
            type="positive",
            severity="major",
            steps=[
                TestStep(action="goto", target="http://localhost:3000/"),
                TestStep(action="fill", target="#q", value="hello"),
            ],
            target_form="#f1",
            target_fields=["q"],
        ),
        TestCase(
            id="c-path",
            technique="path",
            title="Walk to about",
            page="http://localhost:3000/",
            type="positive",
            severity="minor",
            steps=[
                TestStep(action="goto", target="http://localhost:3000/"),
                TestStep(action="click", target="a.about"),
            ],
            target_transition=(
                "http://localhost:3000/ -> http://localhost:3000/about [click:a.about]"
            ),
        ),
        TestCase(
            id="c-skip",
            technique="security",
            title="Skipped security case",
            page="http://localhost:3000/",
            type="negative",
            severity="critical",
            steps=[TestStep(action="goto", target="http://localhost:3000/")],
            target_form="#f1",
            target_fields=["cat"],
        ),
    ]
    return model, cases


def test_model_coverage_exact_definitions() -> None:
    model, cases = _sample_model_and_cases()
    run_result = RunResult(
        run_id="run-cov",
        duration=1.0,
        target_url="http://localhost:3000",
        config_hash="sha256:cov",
        results=[
            CaseResult(case_id="c-form", status="passed", duration=0.5),
            CaseResult(case_id="c-path", status="failed", duration=0.5, error_summary="404"),
            CaseResult(case_id="c-skip", status="skipped", duration=0.0),
        ],
    )
    cov = compute_model_coverage(model, cases, run_result)
    assert (cov.page_coverage.covered, cov.page_coverage.total) == (2, 2)
    assert cov.page_coverage.ratio == 1.0
    assert (cov.form_coverage.covered, cov.form_coverage.total) == (1, 1)
    # Only 'q' was covered by an executed case; 'cat' belonged to a skipped case.
    assert (cov.field_coverage.covered, cov.field_coverage.total) == (1, 2)
    assert cov.field_coverage.ratio == 0.5
    assert (cov.transition_coverage.covered, cov.transition_coverage.total) == (1, 2)


def test_quality_gate_missing_baseline_skips_new_failure_check(tmp_path: Path) -> None:
    _, cases = _sample_model_and_cases()
    run_result = RunResult(
        run_id="run-1",
        duration=1.0,
        target_url="http://localhost:3000",
        config_hash="sha256:1",
        results=[
            CaseResult(case_id="c-form", status="passed", duration=0.5),
            CaseResult(case_id="c-path", status="passed", duration=0.5),
        ],
    )
    gates = GatesConfig(
        baseline_path=str(tmp_path / "missing_baseline.json"),
        min_pass_rate=0.8,
        min_page_coverage=0.8,
    )
    ev = evaluate_quality_gate(run_result, cases, gates, page_coverage=1.0)
    assert ev.passed is True
    assert ev.exit_code == 0
    assert ev.baseline_found is False
    assert "skipped" in ev.baseline_note.lower()
    new_fail_check = next(c for c in ev.checks if c.name == "max_new_failures")
    assert new_fail_check.skipped is True


def test_quality_gate_baseline_diff_critical_and_flaky_checks(tmp_path: Path) -> None:
    _, cases = _sample_model_and_cases()
    baseline_path = tmp_path / "baseline.json"

    prev_run = RunResult(
        run_id="run-prev",
        duration=1.0,
        target_url="http://localhost:3000",
        config_hash="sha256:prev",
        results=[CaseResult(case_id="c-path", status="failed", duration=0.5)],
    )
    write_baseline_file(prev_run, baseline_path)

    # Known failure only -> passes new-failure check if pass rate & coverage pass
    curr_ok = RunResult(
        run_id="run-curr",
        duration=1.0,
        target_url="http://localhost:3000",
        config_hash="sha256:curr",
        results=[
            CaseResult(case_id="c-form", status="passed", duration=0.4),
            CaseResult(case_id="c-path", status="failed", duration=0.4),
        ],
    )
    gates = GatesConfig(
        baseline_path=str(baseline_path),
        max_new_failures=0,
        max_critical_failures=0,
        min_pass_rate=0.5,
        min_page_coverage=0.5,
        allow_flaky=False,
    )
    ev_ok = evaluate_quality_gate(curr_ok, cases, gates, page_coverage=1.0)
    assert ev_ok.passed is True

    # New critical failure + flaky case when allow_flaky=False -> fails gate (exit 1)
    curr_fail = RunResult(
        run_id="run-fail",
        duration=1.0,
        target_url="http://localhost:3000",
        config_hash="sha256:fail",
        results=[
            CaseResult(case_id="c-form", status="flaky", duration=0.4),
            CaseResult(case_id="c-skip", status="failed", duration=0.4),
        ],
    )
    ev_fail = evaluate_quality_gate(curr_fail, cases, gates, page_coverage=1.0)
    assert ev_fail.passed is False
    assert ev_fail.exit_code == 1
    assert ev_fail.critical_failures == 1
    assert ev_fail.new_failures == ["c-skip"]


def test_html_report_escapes_untrusted_content_and_links_relative_artifacts(
    tmp_path: Path,
) -> None:
    model, cases = _sample_model_and_cases()
    cases[1] = cases[1].model_copy(
        update={"title": "<script>alert('xss-title')</script>"}
    )
    shot = tmp_path / "artifacts" / "c-path" / "failure.png"
    trace = tmp_path / "artifacts" / "c-path" / "trace.zip"
    shot.parent.mkdir(parents=True, exist_ok=True)
    shot.write_bytes(b"png")
    trace.write_bytes(b"zip")

    run_result = RunResult(
        run_id="run-html",
        duration=2.1,
        target_url="http://localhost:3000",
        config_hash="sha256:html",
        results=[
            CaseResult(case_id="c-form", status="passed", duration=0.8),
            CaseResult(
                case_id="c-path",
                status="failed",
                duration=1.3,
                attempts=[
                    AttemptRecord(
                        attempt=1,
                        status="failed",
                        duration=1.3,
                        error_summary="<img src=x onerror=alert(1)>",
                    )
                ],
                error_summary="<img src=x onerror=alert(1)>",
                error_detail="<script>alert('xss-detail')</script>",
                artifacts=[
                    ArtifactRef(kind="screenshot", path=str(shot)),
                    ArtifactRef(kind="trace", path=str(trace)),
                ],
                console_errors=["<script>console</script>"],
                failed_requests=[
                    FailedRequest(url="http://localhost:3000/broken", status=404)
                ],
            ),
        ],
    )
    cov = compute_model_coverage(model, cases, run_result)
    gate = evaluate_quality_gate(
        run_result,
        cases,
        GatesConfig(baseline_path=str(tmp_path / "missing.json")),
        cov.page_coverage.ratio,
    )
    report_path = render_html_report(
        run_result, cases, cov, gate, tmp_path / "report" / "report.html"
    )
    html_text = report_path.read_text(encoding="utf-8")

    # Autoescape verification
    assert "<script>alert('xss-title')</script>" not in html_text
    assert "<script>alert('xss-detail')</script>" not in html_text
    assert "&lt;script&gt;alert(&#39;xss-title&#39;)&lt;/script&gt;" in html_text
    assert "&lt;img src=x onerror=alert(1)&gt;" in html_text

    # Relative artifact links & replay command & coverage disclaimer
    assert "../artifacts/c-path/failure.png" in html_text
    assert "../artifacts/c-path/trace.zip" in html_text
    assert "webtest replay --case c-path" in html_text
    assert "relative to the discovered application model" in html_text
    assert "not source code coverage" in html_text


def test_junit_xml_structure(tmp_path: Path) -> None:
    _, cases = _sample_model_and_cases()
    run_result = RunResult(
        run_id="run-xml",
        duration=3.0,
        target_url="http://localhost:3000",
        config_hash="sha256:xml",
        results=[
            CaseResult(case_id="c-form", status="passed", duration=1.0),
            CaseResult(
                case_id="c-path",
                status="failed",
                duration=1.0,
                error_summary="404 Not Found",
                error_detail="GET /broken returned 404",
            ),
            CaseResult(
                case_id="c-skip",
                status="skipped",
                duration=0.0,
                error_summary="Dry run",
            ),
        ],
    )
    xml_str = build_junit_xml(run_result, cases)
    root = ET.fromstring(xml_str)
    suite = root.find("testsuite")
    assert suite is not None
    assert suite.attrib["tests"] == "3"
    assert suite.attrib["failures"] == "1"
    assert suite.attrib["skipped"] == "1"

    out_xml = write_junit_xml(run_result, cases, tmp_path / "junit.xml")
    assert out_xml.exists()


def test_cli_report_baseline_and_all_dry_run(
    fixture_app: tuple[str, FixtureServer],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, _ = fixture_app
    db_path = tmp_path / "webtest.db"
    baseline_path = tmp_path / "baseline.json"
    summary_file = tmp_path / "gh_summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))

    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        f"""
base_url: "{base_url}"
crawl:
  max_pages: 4
  max_depth: 1
storage:
  sqlite_path: "{db_path}"
  output_dir: "{tmp_path}"
gates:
  baseline_path: "{baseline_path}"
  max_new_failures: 0
  max_critical_failures: 0
  min_pass_rate: 0.5
  min_page_coverage: 0.5
""",
        encoding="utf-8",
    )

    # 1. webtest report + baseline update using explicit JSON inputs
    cases_path = tmp_path / "cases.json"
    results_path = tmp_path / "results.json"
    cases = [
        TestCase(
            id="c1",
            technique="path",
            title="Home",
            page=f"{base_url}/",
            type="positive",
            severity="minor",
            steps=[TestStep(action="goto", target=f"{base_url}/")],
        ),
        TestCase(
            id="c2",
            technique="path",
            title="Broken",
            page=f"{base_url}/broken-page",
            type="positive",
            severity="major",
            steps=[TestStep(action="goto", target=f"{base_url}/broken-page")],
        ),
    ]
    export_test_cases_json(cases, cases_path)
    run_res = RunResult(
        run_id="r1",
        duration=1.0,
        target_url=base_url,
        config_hash="sha256:r1",
        results=[
            CaseResult(case_id="c1", status="passed", duration=0.5),
            CaseResult(case_id="c2", status="failed", duration=0.5, error_summary="404"),
        ],
    )
    results_path.write_text(run_res.model_dump_json(indent=2), encoding="utf-8")

    runner = CliRunner()
    # Missing baseline -> skips new-failure check -> gate passes (exit 0)
    rep1 = runner.invoke(
        app,
        [
            "report",
            "--config",
            str(cfg_path),
            "--results",
            str(results_path),
            "--cases",
            str(cases_path),
            "--output-dir",
            str(tmp_path / "rep1"),
        ],
    )
    assert rep1.exit_code == 0, rep1.stdout
    assert (tmp_path / "rep1" / "report.html").exists()
    assert (tmp_path / "rep1" / "junit.xml").exists()
    assert (tmp_path / "rep1" / "results.json").exists()
    assert summary_file.exists()
    assert "webtest Summary" in summary_file.read_text(encoding="utf-8")

    # Update baseline with c2, then introduce a new failure c1 -> gate fails (exit 1)
    upd = runner.invoke(
        app,
        ["baseline", "update", "--config", str(cfg_path), "--results", str(results_path)],
    )
    assert upd.exit_code == 0, upd.stdout
    assert json.loads(baseline_path.read_text(encoding="utf-8"))["failed_case_ids"] == ["c2"]

    run_res2 = RunResult(
        run_id="r2",
        duration=1.0,
        target_url=base_url,
        config_hash="sha256:r2",
        results=[
            CaseResult(case_id="c1", status="failed", duration=0.5, error_summary="New fail"),
            CaseResult(case_id="c2", status="failed", duration=0.5, error_summary="404"),
        ],
    )
    results_path.write_text(run_res2.model_dump_json(indent=2), encoding="utf-8")
    rep2 = runner.invoke(
        app,
        [
            "report",
            "--config",
            str(cfg_path),
            "--results",
            str(results_path),
            "--cases",
            str(cases_path),
            "--output-dir",
            str(tmp_path / "rep2"),
        ],
    )
    assert rep2.exit_code == 1

    # 2. webtest all --dry-run runs crawl + generate + dry-run + report
    all_dry = runner.invoke(app, ["all", "--config", str(cfg_path), "--dry-run"])
    assert all_dry.exit_code == 0, all_dry.stdout
    assert (tmp_path / "report" / "report.html").exists()

