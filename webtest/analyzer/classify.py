"""Result classification logic across execution attempts."""

from __future__ import annotations

from webtest.model.schema import (
    ArtifactRef,
    AttemptRecord,
    CaseResult,
    CaseStatus,
    FailedRequest,
    RunResult,
)


def classify_attempts(attempts: list[AttemptRecord]) -> CaseStatus:
    """Classify overall CaseStatus from recorded AttemptRecord outcomes."""
    if not attempts:
        return "skipped"

    statuses = [a.status for a in attempts]
    if all(s == "skipped" for s in statuses):
        return "skipped"
    if all(s == "passed" for s in statuses):
        return "passed"
    if any(s == "passed" for s in statuses):
        return "flaky"
    if any(s == "error" for s in statuses):
        return "error"
    return "failed"


def summarize_case_result(case_id: str, attempts: list[AttemptRecord]) -> CaseResult:
    """Aggregate AttemptRecords into a single classified CaseResult."""
    status = classify_attempts(attempts)
    total_duration = round(sum(a.duration for a in attempts), 4)

    artifacts: list[ArtifactRef] = []
    seen_art: set[tuple[str, str]] = set()
    console_errors: list[str] = []
    seen_console: set[str] = set()
    failed_requests: list[FailedRequest] = []
    seen_reqs: set[tuple[str, str, int]] = set()

    last_problem: AttemptRecord | None = None
    for att in attempts:
        if att.status in {"failed", "error", "skipped"}:
            last_problem = att
        for art in att.artifacts:
            key = (art.kind, art.path)
            if key not in seen_art:
                seen_art.add(key)
                artifacts.append(art)
        for err in att.console_errors:
            if err not in seen_console:
                seen_console.add(err)
                console_errors.append(err)
        for req in att.failed_requests:
            rkey = (req.url, req.method, req.status)
            if rkey not in seen_reqs:
                seen_reqs.add(rkey)
                failed_requests.append(req)

    error_summary = None
    error_detail = None
    if status != "passed" and last_problem is not None:
        error_summary = last_problem.error_summary
        error_detail = last_problem.error_detail

    return CaseResult(
        case_id=case_id,
        status=status,
        duration=total_duration,
        attempts=attempts,
        error_summary=error_summary,
        error_detail=error_detail,
        artifacts=artifacts,
        console_errors=console_errors,
        failed_requests=failed_requests,
    )


def analyze_run_result(run_result: RunResult) -> RunResult:
    """Re-classify every CaseResult in a RunResult using its recorded attempts."""
    analyzed = [
        summarize_case_result(res.case_id, res.attempts) if res.attempts else res
        for res in run_result.results
    ]
    return run_result.model_copy(update={"results": analyzed})

