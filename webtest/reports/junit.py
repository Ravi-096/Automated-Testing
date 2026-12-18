"""JUnit XML report exporter."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from webtest.model.schema import RunResult, TestCase


def build_junit_xml(run_result: RunResult, cases: list[TestCase]) -> str:
    """Render RunResult as a JUnit XML string."""
    case_map = {c.id: c for c in cases}

    total = len(run_result.results)
    failures = sum(1 for r in run_result.results if r.status == "failed")
    errors = sum(1 for r in run_result.results if r.status == "error")
    skipped = sum(1 for r in run_result.results if r.status == "skipped")

    testsuites = ET.Element("testsuites")
    testsuite = ET.SubElement(
        testsuites,
        "testsuite",
        attrib={
            "name": f"webtest ({run_result.target_url})",
            "tests": str(total),
            "failures": str(failures),
            "errors": str(errors),
            "skipped": str(skipped),
            "time": f"{run_result.duration:.3f}",
            "timestamp": run_result.started_at.isoformat(),
        },
    )

    for res in run_result.results:
        case = case_map.get(res.case_id)
        classname = f"webtest.{case.technique}" if case else "webtest"
        name = f"{res.case_id}: {case.title}" if case else res.case_id

        tc_el = ET.SubElement(
            testsuite,
            "testcase",
            attrib={
                "classname": classname,
                "name": name,
                "time": f"{res.duration:.3f}",
            },
        )

        if res.status == "failed":
            fail_el = ET.SubElement(
                tc_el,
                "failure",
                attrib={"message": res.error_summary or "Test case failed"},
            )
            fail_el.text = res.error_detail or res.error_summary or ""
        elif res.status == "error":
            err_el = ET.SubElement(
                tc_el,
                "error",
                attrib={"message": res.error_summary or "Tool or environment error"},
            )
            err_el.text = res.error_detail or res.error_summary or ""
        elif res.status == "skipped":
            ET.SubElement(
                tc_el,
                "skipped",
                attrib={"message": res.error_summary or "Skipped"},
            )
        elif res.status == "flaky":
            sys_out = ET.SubElement(tc_el, "system-out")
            sys_out.text = (
                f"Flaky: passed after {len(res.attempts)} attempts. "
                f"Initial failure: {res.error_summary or 'n/a'}"
            )

    ET.indent(testsuites, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(
        testsuites, encoding="unicode"
    )


def write_junit_xml(
    run_result: RunResult, cases: list[TestCase], output_path: Path | str
) -> Path:
    """Write JUnit XML report to disk."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_junit_xml(run_result, cases), encoding="utf-8")
    return path

