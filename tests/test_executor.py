"""Integration and unit tests for Phase 4 parallel Playwright executor."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from typer.testing import CliRunner

from tests.fixtures.app_server import FixtureServer
from webtest.cli import app
from webtest.config import (
    CrawlConfig,
    DenylistConfig,
    ExecutionConfig,
    GeneratorsConfig,
    StorageConfig,
    WebTestConfig,
)
from webtest.executor.runner import TestRunner
from webtest.explorer.crawler import Crawler
from webtest.generators import generate_test_suite
from webtest.model.schema import (
    ExpectedOutcome,
    RunResult,
    TestCase,
    TestStep,
    export_test_cases_json,
)
from webtest.model.store import SQLiteStore


def test_executor_detects_broken_page_500_and_buggy_form_and_captures_artifacts(
    fixture_app: tuple[str, FixtureServer],
    tmp_path: Path,
) -> None:
    base_url, server = fixture_app
    server.denylist_hits.clear()

    cfg = WebTestConfig(
        base_url=base_url,
        crawl=CrawlConfig(
            max_pages=25,
            max_depth=3,
            denylist=DenylistConfig(
                selectors=["[data-testid='logout']"],
                keywords=["delete", "logout", "pay"],
            ),
        ),
        generators=GeneratorsConfig(enabled=["form", "path"]),
        execution=ExecutionConfig(
            parallelism=2,
            headless=True,
            retries=0,
            trace=True,
            screenshot_on_failure=True,
            video=False,
        ),
        storage=StorageConfig(
            sqlite_path=str(tmp_path / "webtest.db"),
            output_dir=str(tmp_path),
        ),
    )

    model = Crawler(cfg).crawl()
    cases = generate_test_suite(model, cfg)
    assert len(cases) > 0

    run_result = TestRunner(cfg).run(cases)
    assert len(run_result.results) == len(cases)
    assert server.denylist_hits == []

    by_id = {r.case_id: r for r in run_result.results}

    # Intentionally broken page (/broken-page -> 404) must fail
    broken_cases = [
        c
        for c in cases
        if "/broken-page" in (c.target_transition or "") or "/broken-page" in c.page
    ]
    assert broken_cases
    assert any(by_id[c.id].status == "failed" for c in broken_cases)

    # Server error page (/server-error -> 500) must fail
    err500_cases = [
        c
        for c in cases
        if "/server-error" in (c.target_transition or "") or "/server-error" in c.page
    ]
    assert err500_cases
    assert any(by_id[c.id].status == "failed" for c in err500_cases)

    # Buggy /feedback form (500 on valid POST) must fail and capture failure artifacts
    feedback_positive = [
        c for c in cases if "/feedback" in c.page and c.technique == "form" and c.type == "positive"
    ]
    assert feedback_positive
    for fc in feedback_positive:
        res = by_id[fc.id]
        assert res.status == "failed"
        assert any(req.status == 500 for req in res.failed_requests)
        artifact_kinds = {a.kind for a in res.artifacts}
        assert "screenshot" in artifact_kinds
        assert "trace" in artifact_kinds
        for art in res.artifacts:
            assert Path(art.path).exists()

    # Valid /contact form submission must pass
    valid_contact = [
        c for c in cases if "/contact" in c.page and c.technique == "form" and c.type == "positive"
    ]
    assert valid_contact
    assert by_id[valid_contact[0].id].status == "passed"


def test_executor_dry_run_skips_execution(tmp_path: Path) -> None:
    cfg = WebTestConfig(
        base_url="http://127.0.0.1:9999",
        storage=StorageConfig(sqlite_path=str(tmp_path / "webtest.db"), output_dir=str(tmp_path)),
    )
    case = TestCase(
        id="dry-1",
        technique="path",
        title="Dry run case",
        page="http://127.0.0.1:9999/",
        type="positive",
        severity="minor",
        steps=[TestStep(action="goto", target="http://127.0.0.1:9999/")],
    )
    result = TestRunner(cfg).run([case], dry_run=True)
    assert len(result.results) == 1
    assert result.results[0].status == "skipped"


def test_executor_catches_uncaught_js_error_and_records_video(tmp_path: Path) -> None:
    class _JsErrHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/ok":
                body = b"<html><body><h1>OK</h1></body></html>"
            else:
                body = (
                    b"<html><body><h1>Boom</h1>"
                    b"<script>throw new Error('Uncaught boom');</script></body></html>"
                )
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _JsErrHandler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"

    try:
        cfg = WebTestConfig(
            base_url=base_url,
            execution=ExecutionConfig(
                parallelism=1,
                headless=True,
                trace=True,
                screenshot_on_failure=True,
                video=True,
            ),
            storage=StorageConfig(
                sqlite_path=str(tmp_path / "webtest.db"),
                output_dir=str(tmp_path),
            ),
        )
        cases = [
            TestCase(
                id="js-fail",
                technique="path",
                title="Page with uncaught JS error",
                page=f"{base_url}/err",
                type="positive",
                severity="critical",
                steps=[TestStep(action="goto", target=f"{base_url}/err")],
                expected=ExpectedOutcome(no_console_errors=True),
            ),
            TestCase(
                id="js-ok",
                technique="path",
                title="Clean page",
                page=f"{base_url}/ok",
                type="positive",
                severity="minor",
                steps=[TestStep(action="goto", target=f"{base_url}/ok")],
                expected=ExpectedOutcome(no_console_errors=True),
            ),
        ]

        result = TestRunner(cfg).run(cases)
        by_id = {r.case_id: r for r in result.results}
        assert by_id["js-fail"].status == "failed"
        assert any("Uncaught boom" in err for err in by_id["js-fail"].console_errors)
        assert {a.kind for a in by_id["js-fail"].artifacts} == {"screenshot", "trace", "video"}
        assert by_id["js-ok"].status == "passed"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def test_cli_run_and_dry_run_save_results(
    fixture_app: tuple[str, FixtureServer],
    tmp_path: Path,
) -> None:
    base_url, _ = fixture_app
    db_path = tmp_path / "webtest.db"
    cases_path = tmp_path / "cases.json"
    results_path = tmp_path / "results.json"
    cfg_path = tmp_path / "config.yaml"

    cfg_path.write_text(
        f"""
base_url: "{base_url}"
execution:
  parallelism: 2
  headless: true
storage:
  sqlite_path: "{db_path}"
  output_dir: "{tmp_path}"
""",
        encoding="utf-8",
    )

    cases = [
        TestCase(
            id="smoke-home",
            technique="path",
            title="Visit home",
            page=f"{base_url}/",
            type="positive",
            severity="minor",
            steps=[TestStep(action="goto", target=f"{base_url}/")],
        ),
        TestCase(
            id="smoke-broken",
            technique="path",
            title="Visit broken page",
            page=f"{base_url}/broken-page",
            type="positive",
            severity="major",
            steps=[TestStep(action="goto", target=f"{base_url}/broken-page")],
        ),
    ]
    export_test_cases_json(cases, cases_path)

    runner = CliRunner()
    dry_res = runner.invoke(
        app,
        ["run", "--config", str(cfg_path), "--cases", str(cases_path), "--dry-run"],
    )
    assert dry_res.exit_code == 0, dry_res.stdout
    assert "skipped=2" in dry_res.stdout

    real_res = runner.invoke(
        app,
        [
            "run",
            "--config",
            str(cfg_path),
            "--cases",
            str(cases_path),
            "--output",
            str(results_path),
        ],
    )
    assert real_res.exit_code == 0, real_res.stdout
    assert "passed=1, failed=1" in real_res.stdout
    assert results_path.exists()

    parsed = RunResult.model_validate_json(results_path.read_text(encoding="utf-8"))
    assert len(parsed.results) == 2

    store = SQLiteStore(db_path)
    stored = store.get_run_result(parsed.run_id)
    assert stored is not None
    assert len(stored.results) == 2

