"""Retry orchestration for failed or errored test cases."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from playwright.sync_api import Browser

from webtest.analyzer.classify import summarize_case_result
from webtest.config import WebTestConfig
from webtest.executor.worker import execute_attempt
from webtest.model.schema import AttemptRecord, CaseResult, TestCase


def retry_and_classify(
    case_id: str,
    retries: int,
    run_attempt_fn: Callable[[int], AttemptRecord],
) -> CaseResult:
    """Run attempt 1 and retry up to `retries` times if it does not pass."""
    attempts: list[AttemptRecord] = []
    max_attempts = 1 + max(0, retries)

    for attempt_num in range(1, max_attempts + 1):
        record = run_attempt_fn(attempt_num)
        attempts.append(record)
        if record.status in {"passed", "skipped"}:
            break

    return summarize_case_result(case_id, attempts)


def execute_case_with_retries(
    browser: Browser,
    case: TestCase,
    config: WebTestConfig,
    artifacts_root: Path,
) -> CaseResult:
    """Execute a TestCase with up to `config.execution.retries` retries on failure."""
    case_artifact_dir = artifacts_root / case.id
    return retry_and_classify(
        case_id=case.id,
        retries=config.execution.retries,
        run_attempt_fn=lambda attempt_num: execute_attempt(
            browser=browser,
            case=case,
            config=config,
            artifact_dir=case_artifact_dir,
            attempt_num=attempt_num,
            allow_fallback=True,
        ),
    )

