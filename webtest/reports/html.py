"""Model coverage computation, Jinja2 HTML report rendering, and Markdown summary."""

from __future__ import annotations

import os
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader
from pydantic import BaseModel

from webtest.explorer.dom import normalize_url
from webtest.model.schema import AppModel, CaseResult, RunResult, TestCase
from webtest.reports.gate import GateEvaluation

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


class CoverageMetric(BaseModel):
    """Covered vs discovered count and ratio for a model dimension."""

    covered: int
    total: int
    ratio: float


class ModelCoverage(BaseModel):
    """Coverage metrics relative to the discovered AppModel."""

    page_coverage: CoverageMetric
    form_coverage: CoverageMetric
    field_coverage: CoverageMetric
    transition_coverage: CoverageMetric


def _metric(covered: int, total: int) -> CoverageMetric:
    ratio = (covered / total) if total > 0 else 1.0
    return CoverageMetric(covered=covered, total=total, ratio=round(ratio, 4))


def compute_model_coverage(
    model: AppModel | None,
    cases: list[TestCase],
    run_result: RunResult,
) -> ModelCoverage:
    """Compute exact model-relative coverage metrics for executed test cases."""
    executed_ids = {r.case_id for r in run_result.results if r.status != "skipped"}
    executed_cases = [c for c in cases if c.id in executed_ids]

    covered_pages: set[str] = set()
    covered_forms: set[tuple[str, str]] = set()
    covered_fields: set[tuple[str, str, str]] = set()
    covered_transitions: set[str] = set()

    for case in executed_cases:
        norm_page = normalize_url(case.page)
        covered_pages.add(norm_page)
        for step in case.steps:
            if step.action == "goto":
                covered_pages.add(normalize_url(step.target))

        if case.target_form:
            covered_forms.add((norm_page, case.target_form))
            for field_name in case.target_fields:
                covered_fields.add((norm_page, case.target_form, field_name))

        if case.target_transition:
            for item in case.target_transition.split(" ; "):
                cleaned = item.strip()
                if cleaned:
                    covered_transitions.add(cleaned)
                    if " -> " in cleaned and " [" in cleaned:
                        dest = cleaned.split(" -> ", 1)[1].rsplit(" [", 1)[0].strip()
                        covered_pages.add(normalize_url(dest))

    if model is None:
        all_pages = {normalize_url(c.page) for c in cases}
        all_forms = {
            (normalize_url(c.page), c.target_form) for c in cases if c.target_form
        }
        all_fields = {
            (normalize_url(c.page), c.target_form, f)
            for c in cases
            if c.target_form
            for f in c.target_fields
        }
        all_transitions = {
            item.strip()
            for c in cases
            if c.target_transition
            for item in c.target_transition.split(" ; ")
            if item.strip()
        }
    else:
        all_pages = {normalize_url(p.url) for p in model.pages}
        all_forms = {(normalize_url(p.url), f.selector) for p in model.pages for f in p.forms}
        all_fields = {
            (normalize_url(p.url), f.selector, fld.name)
            for p in model.pages
            for f in p.forms
            for fld in f.fields
        }
        all_transitions = {
            f"{tr.from_url} -> {tr.to_url} [{tr.action}]" for tr in model.transitions
        }

    return ModelCoverage(
        page_coverage=_metric(len(covered_pages & all_pages), len(all_pages)),
        form_coverage=_metric(len(covered_forms & all_forms), len(all_forms)),
        field_coverage=_metric(len(covered_fields & all_fields), len(all_fields)),
        transition_coverage=_metric(
            len(covered_transitions & all_transitions), len(all_transitions)
        ),
    )


def _compute_breakdowns(
    run_result: RunResult, cases: list[TestCase]
) -> dict[str, list[dict[str, Any]]]:
    case_map = {c.id: c for c in cases}
    status_counts = Counter(r.status for r in run_result.results)

    by_technique: dict[str, Counter[str]] = defaultdict(Counter)
    by_severity: dict[str, Counter[str]] = defaultdict(Counter)
    by_page: dict[str, Counter[str]] = defaultdict(Counter)

    for res in run_result.results:
        case = case_map.get(res.case_id)
        tech = case.technique if case else "unknown"
        sev = case.severity if case else "unknown"
        page = case.page if case else "unknown"
        by_technique[tech][res.status] += 1
        by_severity[sev][res.status] += 1
        by_page[page][res.status] += 1

    def to_rows(grouped: dict[str, Counter[str]]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for key in sorted(grouped):
            cnt = grouped[key]
            total = sum(cnt.values())
            rows.append(
                {
                    "name": key,
                    "total": total,
                    "passed": cnt["passed"],
                    "failed": cnt["failed"],
                    "flaky": cnt["flaky"],
                    "error": cnt["error"],
                    "skipped": cnt["skipped"],
                }
            )
        return rows

    return {
        "status": [
            {"name": s, "count": status_counts.get(s, 0)}
            for s in ("passed", "failed", "flaky", "error", "skipped")
        ],
        "technique": to_rows(by_technique),
        "severity": to_rows(by_severity),
        "page": to_rows(by_page),
    }


def _relative_artifact_path(raw_path: str, report_dir: Path) -> str:
    try:
        return os.path.relpath(Path(raw_path).resolve(), report_dir.resolve())
    except Exception:
        return raw_path


def _build_case_cards(
    run_result: RunResult, cases: list[TestCase], report_dir: Path
) -> list[dict[str, Any]]:
    case_map = {c.id: c for c in cases}
    cards: list[dict[str, Any]] = []

    for res in run_result.results:
        case = case_map.get(res.case_id)
        artifacts = [
            {"kind": a.kind, "rel_path": _relative_artifact_path(a.path, report_dir)}
            for a in res.artifacts
        ]
        screenshots = [a["rel_path"] for a in artifacts if a["kind"] == "screenshot"]
        traces = [a["rel_path"] for a in artifacts if a["kind"] == "trace"]
        videos = [a["rel_path"] for a in artifacts if a["kind"] == "video"]

        expected_summary: list[str] = []
        if case is not None:
            exp = case.expected
            if exp.url is not None:
                expected_summary.append(f"url == {exp.url}")
            if exp.url_unchanged is True:
                expected_summary.append("url_unchanged == true")
            if exp.status_code is not None:
                expected_summary.append(f"status_code == {exp.status_code}")
            if exp.visible_text is not None:
                expected_summary.append(f"visible_text contains {exp.visible_text!r}")
            if exp.not_visible_text is not None:
                expected_summary.append(f"not_visible_text excludes {exp.not_visible_text!r}")
            if exp.validation_message_visible is True:
                expected_summary.append("validation_message_visible == true")
            if exp.no_console_errors:
                expected_summary.append("no_console_errors == true")

        cards.append(
            {
                "case_id": res.case_id,
                "title": case.title if case else res.case_id,
                "technique": case.technique if case else "unknown",
                "type": case.type if case else "positive",
                "severity": case.severity if case else "minor",
                "page": case.page if case else "",
                "status": res.status,
                "duration": res.duration,
                "steps": [s.model_dump() for s in case.steps] if case else [],
                "expected_summary": expected_summary or ["implicit oracles only"],
                "error_summary": res.error_summary,
                "error_detail": res.error_detail,
                "screenshots": screenshots,
                "traces": traces,
                "videos": videos,
                "console_errors": res.console_errors,
                "failed_requests": [r.model_dump() for r in res.failed_requests],
                "attempts": [a.model_dump() for a in res.attempts],
                "replay_cmd": f"webtest replay --case {res.case_id}",
            }
        )

    return cards


def render_html_report(
    run_result: RunResult,
    cases: list[TestCase],
    coverage: ModelCoverage,
    gate: GateEvaluation,
    output_path: Path | str,
) -> Path:
    """Render a self-contained HTML report with Jinja2 autoescape explicitly enabled."""
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    env = Environment(
        loader=FileSystemLoader(str(_TEMPLATES_DIR)),
        autoescape=True,
    )
    template = env.get_template("report.html.j2")

    cards = _build_case_cards(run_result, cases, out_path.parent)
    attention_cards = [
        c for c in cards if c["status"] in {"failed", "error", "flaky"}
    ]
    breakdowns = _compute_breakdowns(run_result, cases)

    rendered = template.render(
        run=run_result,
        gate=gate,
        coverage=coverage,
        breakdowns=breakdowns,
        attention_cards=attention_cards,
        all_cards=cards,
    )
    out_path.write_text(rendered, encoding="utf-8")
    return out_path


def render_markdown_summary(
    run_result: RunResult,
    coverage: ModelCoverage,
    gate: GateEvaluation,
) -> str:
    """Render a Markdown summary suitable for GitHub Actions $GITHUB_STEP_SUMMARY."""
    gate_label = "PASSED" if gate.passed else "FAILED"
    lines = [
        f"## webtest Summary — Gate **{gate_label}**",
        "",
        f"- **Target**: `{run_result.target_url}`",
        f"- **Run ID**: `{run_result.run_id}` | **Duration**: `{run_result.duration:.2f}s`",
        (
            f"- **Results**: `{gate.passed_cases}` passed, `{gate.failed_cases}` failed, "
            f"`{gate.flaky_cases}` flaky, `{gate.error_cases}` error, "
            f"`{gate.skipped_cases}` skipped"
        ),
        (
            f"- **Discovered-Model Coverage**: Pages `{coverage.page_coverage.ratio:.1%}` "
            f"({coverage.page_coverage.covered}/{coverage.page_coverage.total}), "
            f"Forms `{coverage.form_coverage.ratio:.1%}`, "
            f"Fields `{coverage.field_coverage.ratio:.1%}`, "
            f"Transitions `{coverage.transition_coverage.ratio:.1%}`"
        ),
        f"- **Baseline**: {gate.baseline_note}",
        "",
        "| Gate Check | Status | Actual | Threshold |",
        "|---|---|---|---|",
    ]
    for chk in gate.checks:
        icon = "SKIPPED" if chk.skipped else ("PASS" if chk.passed else "FAIL")
        lines.append(f"| `{chk.name}` | {icon} | `{chk.actual}` | `{chk.threshold}` |")

    failing: list[CaseResult] = [
        r for r in run_result.results if r.status in {"failed", "error"}
    ]
    if failing:
        lines.extend(["", "### Failures", ""])
        for item in failing[:15]:
            lines.append(f"- `{item.case_id}` ({item.status}): {item.error_summary or 'n/a'}")

    lines.extend(
        [
            "",
            "_Note: Coverage metrics are relative to the discovered AppModel, not code coverage._",
        ]
    )
    return "\n".join(lines) + "\n"

