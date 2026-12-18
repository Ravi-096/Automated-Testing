"""Unit and integration tests for Phase 5 Analyzer (retries, classification, locator fallback)."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from typer.testing import CliRunner

from tests.fixtures.app_server import FixtureServer
from webtest.analyzer.classify import analyze_run_result, classify_attempts, summarize_case_result
from webtest.analyzer.flaky import retry_and_classify
from webtest.cli import app
from webtest.config import ExecutionConfig, StorageConfig, WebTestConfig
from webtest.executor.runner import TestRunner
from webtest.model.schema import (
    ArtifactRef,
    AttemptRecord,
    CaseResult,
    ExpectedOutcome,
    RunResult,
    TestCase,
    TestStep,
    export_test_cases_json,
)


def _att(num: int, status: str, summary: str | None = None) -> AttemptRecord:
    return AttemptRecord(
        attempt=num,
        status=status,  # type: ignore[arg-type]
        duration=0.5,
        error_summary=summary,
        artifacts=[ArtifactRef(kind="trace", path=f"a/t{num}.zip")],
    )


def test_classify_attempts_covers_all_statuses() -> None:
    assert classify_attempts([]) == "skipped"
    assert classify_attempts([_att(1, "skipped")]) == "skipped"
    assert classify_attempts([_att(1, "passed")]) == "passed"
    assert classify_attempts([_att(1, "failed"), _att(2, "failed"), _att(3, "failed")]) == "failed"
    assert classify_attempts([_att(1, "failed", "boom"), _att(2, "passed")]) == "flaky"
    assert classify_attempts([_att(1, "error", "refused"), _att(2, "error", "refused")]) == "error"
    assert classify_attempts([_att(1, "error", "glitch"), _att(2, "passed")]) == "flaky"


def test_retry_and_classify_respects_retry_budget() -> None:
    calls_pass: list[int] = []
    res_pass = retry_and_classify(
        "c-pass",
        retries=2,
        run_attempt_fn=lambda n: (calls_pass.append(n), _att(n, "passed"))[1],
    )
    assert res_pass.status == "passed"
    assert calls_pass == [1]

    calls_fail: list[int] = []
    res_fail = retry_and_classify(
        "c-fail",
        retries=2,
        run_attempt_fn=lambda n: (calls_fail.append(n), _att(n, "failed", f"err {n}"))[1],
    )
    assert res_fail.status == "failed"
    assert calls_fail == [1, 2, 3]
    assert res_fail.error_summary == "err 3"
    assert len(res_fail.artifacts) == 3

    calls_flaky: list[int] = []
    res_flaky = retry_and_classify(
        "c-flaky",
        retries=2,
        run_attempt_fn=lambda n: (
            calls_flaky.append(n),
            _att(n, "failed", "transient") if n == 1 else _att(n, "passed"),
        )[1],
    )
    assert res_flaky.status == "flaky"
    assert calls_flaky == [1, 2]
    assert res_flaky.error_summary == "transient"


def test_analyze_run_result_reclassifies_cases() -> None:
    raw = RunResult(
        run_id="r1",
        duration=1.5,
        target_url="http://localhost:3000",
        config_hash="sha256:x",
        results=[
            CaseResult(
                case_id="c1",
                status="failed",
                duration=1.5,
                attempts=[_att(1, "failed", "blip"), _att(2, "passed")],
            )
        ],
    )
    analyzed = analyze_run_result(raw)
    assert analyzed.results[0].status == "flaky"
    assert summarize_case_result("c1", [_att(1, "passed")]).status == "passed"


def test_live_flaky_retry_and_classification(tmp_path: Path) -> None:
    request_count = {"n": 0}

    class _FlakyHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            request_count["n"] += 1
            if request_count["n"] == 1:
                status = 500
                body = b"<html><body><h1>Transient 500</h1></body></html>"
            else:
                status = 200
                body = b"<html><body><h1>Recovered OK</h1></body></html>"
            self.send_response(status)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _FlakyHandler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"

    try:
        cfg = WebTestConfig(
            base_url=base_url,
            execution=ExecutionConfig(parallelism=1, headless=True, retries=2, trace=True),
            storage=StorageConfig(
                sqlite_path=str(tmp_path / "db.sqlite"),
                output_dir=str(tmp_path),
            ),
        )
        case = TestCase(
            id="flaky-1",
            technique="path",
            title="Transient 500 then 200",
            page=f"{base_url}/",
            type="positive",
            severity="major",
            steps=[TestStep(action="goto", target=f"{base_url}/")],
            expected=ExpectedOutcome(visible_text="Recovered OK"),
        )
        res = TestRunner(cfg, use_retries=True).run([case])
        assert res.results[0].status == "flaky"
        assert [a.status for a in res.results[0].attempts] == ["failed", "passed"]
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def test_live_locator_fallback_and_replay_cli(
    fixture_app: tuple[str, FixtureServer],
    tmp_path: Path,
) -> None:
    base_url, _ = fixture_app
    cfg = WebTestConfig(
        base_url=base_url,
        execution=ExecutionConfig(parallelism=1, headless=True, retries=1, timeout_ms=4000),
        storage=StorageConfig(sqlite_path=str(tmp_path / "db.sqlite"), output_dir=str(tmp_path)),
    )

    fallback_case = TestCase(
        id="fallback-contact",
        technique="form",
        title="Fallback locators rescue stale CSS selectors",
        page=f"{base_url}/contact",
        type="positive",
        severity="major",
        steps=[
            TestStep(action="goto", target=f"{base_url}/contact"),
            TestStep(
                action="fill",
                target='[data-testid="stale-email-selector"]',
                value="fallback@example.com",
                fallback_role="textbox",
                fallback_name="email",
            ),
            TestStep(
                action="fill",
                target="#contact-message",
                value="Testing locator fallback",
            ),
            TestStep(
                action="click",
                target='[data-testid="stale-submit-selector"]',
                fallback_role="button",
                fallback_name="Send Message",
            ),
        ],
        expected=ExpectedOutcome(visible_text="Thank you, fallback@example.com"),
    )
    failing_case = TestCase(
        id="fail-broken",
        technique="path",
        title="Broken page",
        page=f"{base_url}/broken-page",
        type="positive",
        severity="major",
        steps=[TestStep(action="goto", target=f"{base_url}/broken-page")],
    )

    res = TestRunner(cfg, use_retries=True).run([fallback_case])
    assert res.results[0].status == "passed"
    assert res.results[0].attempts[0].used_fallback_locator is True

    # Verify CLI replay command
    cases_file = tmp_path / "cases.json"
    cfg_file = tmp_path / "config.yaml"
    export_test_cases_json([fallback_case, failing_case], cases_file)
    cfg_file.write_text(
        f"""
base_url: "{base_url}"
execution:
  parallelism: 1
  retries: 1
storage:
  sqlite_path: "{tmp_path / 'db.sqlite'}"
  output_dir: "{tmp_path}"
""",
        encoding="utf-8",
    )

    runner = CliRunner()
    ok = runner.invoke(
        app,
        [
            "replay",
            "--case",
            "fallback-contact",
            "--config",
            str(cfg_file),
            "--cases",
            str(cases_file),
        ],
    )
    assert ok.exit_code == 0, ok.stdout
    assert "status=passed" in ok.stdout

    fail = runner.invoke(
        app,
        [
            "replay",
            "--case",
            "fail-broken",
            "--config",
            str(cfg_file),
            "--cases",
            str(cases_file),
        ],
    )
    assert fail.exit_code == 1
    assert "attempts=2" in fail.stdout

    missing = runner.invoke(
        app,
        [
            "replay",
            "--case",
            "does-not-exist",
            "--config",
            str(cfg_file),
            "--cases",
            str(cases_file),
        ],
    )
    assert missing.exit_code == 2
