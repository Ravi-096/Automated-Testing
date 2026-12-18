"""Quality gate evaluation and baseline management for CI integration."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from webtest.config import GatesConfig
from webtest.model.schema import RunResult, TestCase


class GateCheckResult(BaseModel):
    """Outcome of a single quality gate threshold check."""

    name: str
    passed: bool
    skipped: bool = False
    actual: str
    threshold: str
    message: str


class GateEvaluation(BaseModel):
    """Aggregated quality gate evaluation result."""

    passed: bool
    exit_code: int
    baseline_found: bool
    baseline_note: str
    total_cases: int
    executed_cases: int
    passed_cases: int
    failed_cases: int
    flaky_cases: int
    error_cases: int
    skipped_cases: int
    critical_failures: int
    new_failures: list[str] = Field(default_factory=list)
    pass_rate: float
    page_coverage: float
    checks: list[GateCheckResult] = Field(default_factory=list)


def load_baseline_failures(baseline_path: Path | str) -> tuple[bool, set[str]]:
    """Load known failing case IDs from baseline.json if it exists."""
    path = Path(baseline_path)
    if not path.exists():
        return False, set()
    raw = json.loads(path.read_text(encoding="utf-8"))
    failed_ids = set(raw.get("failed_case_ids", []))
    return True, failed_ids


def write_baseline_file(run_result: RunResult, baseline_path: Path | str) -> Path:
    """Snapshot current failed/error case IDs into baseline.json."""
    path = Path(baseline_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    failed_ids = sorted(
        res.case_id for res in run_result.results if res.status in {"failed", "error"}
    )
    payload = {
        "updated_at": datetime.now(UTC).isoformat(),
        "run_id": run_result.run_id,
        "target_url": run_result.target_url,
        "failed_case_ids": failed_ids,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def evaluate_quality_gate(
    run_result: RunResult,
    cases: list[TestCase],
    gates: GatesConfig,
    page_coverage: float,
) -> GateEvaluation:
    """Evaluate RunResult against configured CI quality gates."""
    case_map = {c.id: c for c in cases}

    total_cases = len(run_result.results)
    passed_cases = sum(1 for r in run_result.results if r.status == "passed")
    failed_cases = sum(1 for r in run_result.results if r.status == "failed")
    flaky_cases = sum(1 for r in run_result.results if r.status == "flaky")
    error_cases = sum(1 for r in run_result.results if r.status == "error")
    skipped_cases = sum(1 for r in run_result.results if r.status == "skipped")
    executed_cases = total_cases - skipped_cases

    effective_passed = passed_cases + (flaky_cases if gates.allow_flaky else 0)
    pass_rate = (effective_passed / executed_cases) if executed_cases > 0 else 0.0

    failing_results = [r for r in run_result.results if r.status in {"failed", "error"}]
    critical_failures = sum(
        1
        for r in failing_results
        if (case := case_map.get(r.case_id)) is not None and case.severity == "critical"
    )

    baseline_found, baseline_ids = load_baseline_failures(gates.baseline_path)
    if baseline_found:
        new_failures = sorted(
            r.case_id for r in failing_results if r.case_id not in baseline_ids
        )
        baseline_note = f"Compared against baseline at {gates.baseline_path}."
    else:
        new_failures = []
        baseline_note = (
            f"Baseline file '{gates.baseline_path}' not found; "
            "new-failure regression check was skipped."
        )

    checks: list[GateCheckResult] = []

    if baseline_found:
        checks.append(
            GateCheckResult(
                name="max_new_failures",
                passed=len(new_failures) <= gates.max_new_failures,
                actual=str(len(new_failures)),
                threshold=f"<= {gates.max_new_failures}",
                message=f"{len(new_failures)} new failures vs baseline",
            )
        )
    else:
        checks.append(
            GateCheckResult(
                name="max_new_failures",
                passed=True,
                skipped=True,
                actual="skipped",
                threshold=f"<= {gates.max_new_failures}",
                message=baseline_note,
            )
        )

    checks.append(
        GateCheckResult(
            name="max_critical_failures",
            passed=critical_failures <= gates.max_critical_failures,
            actual=str(critical_failures),
            threshold=f"<= {gates.max_critical_failures}",
            message=f"{critical_failures} critical failures",
        )
    )

    checks.append(
        GateCheckResult(
            name="min_pass_rate",
            passed=pass_rate >= gates.min_pass_rate,
            actual=f"{pass_rate:.2%}",
            threshold=f">= {gates.min_pass_rate:.2%}",
            message=f"Pass rate {pass_rate:.2%}",
        )
    )

    checks.append(
        GateCheckResult(
            name="min_page_coverage",
            passed=page_coverage >= gates.min_page_coverage,
            actual=f"{page_coverage:.2%}",
            threshold=f">= {gates.min_page_coverage:.2%}",
            message=f"Discovered-model page coverage {page_coverage:.2%}",
        )
    )

    checks.append(
        GateCheckResult(
            name="allow_flaky",
            passed=gates.allow_flaky or flaky_cases == 0,
            actual=str(flaky_cases),
            threshold="any" if gates.allow_flaky else "0",
            message=f"{flaky_cases} flaky cases (allow_flaky={gates.allow_flaky})",
        )
    )

    all_passed = all(c.passed for c in checks)
    return GateEvaluation(
        passed=all_passed,
        exit_code=0 if all_passed else 1,
        baseline_found=baseline_found,
        baseline_note=baseline_note,
        total_cases=total_cases,
        executed_cases=executed_cases,
        passed_cases=passed_cases,
        failed_cases=failed_cases,
        flaky_cases=flaky_cases,
        error_cases=error_cases,
        skipped_cases=skipped_cases,
        critical_failures=critical_failures,
        new_failures=new_failures,
        pass_rate=round(pass_rate, 4),
        page_coverage=round(page_coverage, 4),
        checks=checks,
    )

