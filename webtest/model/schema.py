"""Pydantic v2 data contracts for AppModel, TestCase, and RunResult."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, TypeAdapter

Technique = Literal["form", "boundary", "path", "security", "api", "llm"]
CaseType = Literal["positive", "negative"]
Severity = Literal["critical", "major", "minor"]
StepAction = Literal["goto", "fill", "click", "select", "press"]
CaseStatus = Literal["passed", "failed", "flaky", "skipped", "error"]
AttemptStatus = Literal["passed", "failed", "skipped", "error"]
ArtifactKind = Literal["screenshot", "trace", "video"]


def _utc_now() -> datetime:
    return datetime.now(UTC)


class FormField(BaseModel):
    """Represents a single form input field discovered on a page."""

    name: str
    type: str = "text"
    required: bool = False
    minlength: int | None = None
    maxlength: int | None = None
    min: str | None = None
    max: str | None = None
    pattern: str | None = None
    selector: str


class FormModel(BaseModel):
    """Represents an HTML or SPA form discovered on a page."""

    selector: str
    action: str | None = None
    method: str = "get"
    fields: list[FormField] = Field(default_factory=list)


class ElementModel(BaseModel):
    """Represents an interactive element discovered on a page."""

    role: str
    text: str = ""
    selector: str
    aria_label: str | None = None
    title: str | None = None
    href: str | None = None


class PageModel(BaseModel):
    """Represents a single discovered URL or SPA route state."""

    url: str
    title: str = ""
    forms: list[FormModel] = Field(default_factory=list)
    elements: list[ElementModel] = Field(default_factory=list)
    links: list[str] = Field(default_factory=list)


class TransitionModel(BaseModel):
    """Represents a directed navigation/state transition between two URLs."""

    from_url: str
    action: str
    to_url: str


class AppModel(BaseModel):
    """Model of the crawled web application."""

    model_id: str
    version: int = 1
    crawled_at: datetime = Field(default_factory=_utc_now)
    base_url: str
    pages: list[PageModel] = Field(default_factory=list)
    transitions: list[TransitionModel] = Field(default_factory=list)


class TestStep(BaseModel):
    """A single Playwright action inside a TestCase."""

    action: StepAction
    target: str
    value: str | None = None
    fallback_role: str | None = None
    fallback_name: str | None = None


class ExpectedOutcome(BaseModel):
    """Expected assertions evaluated after executing a TestCase."""

    visible_text: str | None = None
    not_visible_text: str | None = None
    url: str | None = None
    status_code: int | None = None
    no_console_errors: bool = True
    validation_message_visible: bool | None = None
    url_unchanged: bool | None = None


class TestCase(BaseModel):
    """An auto-generated executable test case."""

    id: str
    technique: Technique
    title: str
    page: str
    type: CaseType
    severity: Severity
    steps: list[TestStep] = Field(min_length=1)
    expected: ExpectedOutcome = Field(default_factory=ExpectedOutcome)
    target_form: str | None = None
    target_fields: list[str] = Field(default_factory=list)
    target_transition: str | None = None


class ArtifactRef(BaseModel):
    """Reference to a generated execution artifact on disk."""

    kind: ArtifactKind
    path: str


class FailedRequest(BaseModel):
    """HTTP response with status >= 400 observed during execution."""

    url: str
    method: str = "GET"
    status: int


class AttemptRecord(BaseModel):
    """Execution details for a single attempt of a TestCase."""

    attempt: int = Field(ge=1)
    status: AttemptStatus
    duration: float = Field(ge=0.0)
    error_summary: str | None = None
    error_detail: str | None = None
    used_fallback_locator: bool = False
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    console_errors: list[str] = Field(default_factory=list)
    failed_requests: list[FailedRequest] = Field(default_factory=list)


class CaseResult(BaseModel):
    """Aggregated outcome for a TestCase across retries."""

    case_id: str
    status: CaseStatus
    duration: float = Field(ge=0.0)
    attempts: list[AttemptRecord] = Field(default_factory=list)
    error_summary: str | None = None
    error_detail: str | None = None
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    console_errors: list[str] = Field(default_factory=list)
    failed_requests: list[FailedRequest] = Field(default_factory=list)


class RunResult(BaseModel):
    """Full output of executing a TestCase suite."""

    run_id: str
    started_at: datetime = Field(default_factory=_utc_now)
    duration: float = Field(ge=0.0)
    target_url: str
    config_hash: str
    results: list[CaseResult] = Field(default_factory=list)


_TEST_CASE_LIST_ADAPTER = TypeAdapter(list[TestCase])


def export_test_cases_json(cases: list[TestCase], path: Path | str | None = None) -> str:
    """Serialize a list of TestCase models to formatted JSON, optionally writing to disk."""
    payload = _TEST_CASE_LIST_ADAPTER.dump_json(cases, indent=2).decode("utf-8")
    if path is not None:
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(payload, encoding="utf-8")
    return payload


def load_test_cases_json(source: Path | str) -> list[TestCase]:
    """Load and validate a list of TestCase models from a file path or JSON string."""
    if isinstance(source, Path) or (
        isinstance(source, str) and not source.lstrip().startswith("[")
    ):
        raw = Path(source).read_text(encoding="utf-8")
    else:
        raw = source
    return _TEST_CASE_LIST_ADAPTER.validate_json(raw)


def export_json_schemas(output_dir: Path | str | None = None) -> dict[str, dict[str, Any]]:
    """Return JSON schemas for AppModel, TestCase, and RunResult, optionally writing them."""
    schemas: dict[str, dict[str, Any]] = {
        "AppModel": AppModel.model_json_schema(),
        "TestCase": TestCase.model_json_schema(),
        "RunResult": RunResult.model_json_schema(),
    }
    if output_dir is not None:
        target = Path(output_dir)
        target.mkdir(parents=True, exist_ok=True)
        for name, schema in schemas.items():
            (target / f"{name}.schema.json").write_text(
                json.dumps(schema, indent=2), encoding="utf-8"
            )
    return schemas

