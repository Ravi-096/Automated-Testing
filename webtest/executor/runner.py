"""Multiprocessing test runner orchestrating isolated Playwright worker processes."""

from __future__ import annotations

import multiprocessing
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

from webtest.config import WebTestConfig, compute_config_hash
from webtest.executor.worker import execute_case_single_pass
from webtest.model.schema import CaseResult, RunResult, TestCase


def _partition_cases(cases: list[TestCase], num_chunks: int) -> list[list[TestCase]]:
    chunks: list[list[TestCase]] = [[] for _ in range(num_chunks)]
    for idx, case in enumerate(cases):
        chunks[idx % num_chunks].append(case)
    return [c for c in chunks if c]


def _worker_execute_chunk(
    cases: list[TestCase],
    config: WebTestConfig,
    run_id: str,
    artifacts_root_str: str,
    browser_name: str,
    use_retries: bool,
) -> RunResult:
    """Worker process entry point: owns one Playwright instance and returns a RunResult."""
    started_at = datetime.now(UTC)
    t0 = time.monotonic()
    artifacts_root = Path(artifacts_root_str)
    results: list[CaseResult] = []

    with sync_playwright() as pw:
        browser_type = getattr(pw, browser_name)
        browser = browser_type.launch(headless=config.execution.headless)
        try:
            for case in cases:
                if use_retries:
                    from webtest.analyzer.flaky import execute_case_with_retries

                    results.append(
                        execute_case_with_retries(browser, case, config, artifacts_root)
                    )
                else:
                    results.append(
                        execute_case_single_pass(browser, case, config, artifacts_root)
                    )
        finally:
            browser.close()

    return RunResult(
        run_id=run_id,
        started_at=started_at,
        duration=round(time.monotonic() - t0, 4),
        target_url=config.base_url,
        config_hash=compute_config_hash(config),
        results=results,
    )


class TestRunner:
    """Coordinates parallel multiprocessing Playwright execution across cases."""

    def __init__(self, config: WebTestConfig, use_retries: bool = True) -> None:
        self.config = config
        self.use_retries = use_retries

    def run(
        self,
        cases: list[TestCase],
        *,
        run_id: str | None = None,
        dry_run: bool = False,
    ) -> RunResult:
        """Execute TestCases across worker processes and return a merged RunResult."""
        started_at = datetime.now(UTC)
        t0 = time.monotonic()
        effective_run_id = run_id or f"run-{started_at.strftime('%Y%m%d-%H%M%S')}"
        cfg_hash = compute_config_hash(self.config)

        if dry_run:
            skipped = [
                CaseResult(
                    case_id=c.id,
                    status="skipped",
                    duration=0.0,
                    error_summary="Dry run (browser execution skipped)",
                )
                for c in cases
            ]
            return RunResult(
                run_id=effective_run_id,
                started_at=started_at,
                duration=round(time.monotonic() - t0, 4),
                target_url=self.config.base_url,
                config_hash=cfg_hash,
                results=skipped,
            )

        if not cases:
            return RunResult(
                run_id=effective_run_id,
                started_at=started_at,
                duration=0.0,
                target_url=self.config.base_url,
                config_hash=cfg_hash,
                results=[],
            )

        artifacts_root = Path(self.config.storage.output_dir) / "artifacts" / effective_run_id
        artifacts_root.mkdir(parents=True, exist_ok=True)
        browser_name = self.config.execution.browsers[0]
        worker_count = min(self.config.execution.parallelism, len(cases))
        chunks = _partition_cases(cases, worker_count)

        mp_ctx = multiprocessing.get_context("spawn")
        worker_results: list[RunResult] = []
        with ProcessPoolExecutor(max_workers=worker_count, mp_context=mp_ctx) as pool:
            futures = [
                pool.submit(
                    _worker_execute_chunk,
                    chunk,
                    self.config,
                    effective_run_id,
                    str(artifacts_root),
                    browser_name,
                    self.use_retries,
                )
                for chunk in chunks
            ]
            for fut in futures:
                worker_results.append(fut.result())

        by_id: dict[str, CaseResult] = {}
        for wr in worker_results:
            for res in wr.results:
                by_id[res.case_id] = res

        ordered_results = [by_id[c.id] for c in cases if c.id in by_id]
        return RunResult(
            run_id=effective_run_id,
            started_at=started_at,
            duration=round(time.monotonic() - t0, 4),
            target_url=self.config.base_url,
            config_hash=cfg_hash,
            results=ordered_results,
        )

