"""Unit tests for Pydantic schemas, JSON export, and configuration loading."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from webtest.config import (
    compute_config_hash,
    is_url_allowed,
    load_config,
    matches_denylist_keyword,
)
from webtest.model.schema import (
    AppModel,
    ArtifactRef,
    AttemptRecord,
    CaseResult,
    ElementModel,
    ExpectedOutcome,
    FailedRequest,
    FormField,
    FormModel,
    PageModel,
    RunResult,
    TestCase,
    TestStep,
    TransitionModel,
    export_json_schemas,
    export_test_cases_json,
    load_test_cases_json,
)


def test_app_model_roundtrip_json() -> None:
    model = AppModel(
        model_id="crawl-001",
        base_url="http://localhost:3000",
        pages=[
            PageModel(
                url="http://localhost:3000/#/login",
                title="Login",
                forms=[
                    FormModel(
                        selector="form#login",
                        action="/rest/user/login",
                        method="post",
                        fields=[
                            FormField(
                                name="email",
                                type="email",
                                required=True,
                                maxlength=120,
                                selector="[data-testid='email']",
                            )
                        ],
                    )
                ],
                elements=[
                    ElementModel(
                        role="button",
                        text="Log in",
                        selector="#loginButton",
                    )
                ],
                links=["http://localhost:3000/#/register"],
            )
        ],
        transitions=[
            TransitionModel(
                from_url="http://localhost:3000/#/",
                action="click:a[href='#/login']",
                to_url="http://localhost:3000/#/login",
            )
        ],
    )

    raw_json = model.model_dump_json()
    restored = AppModel.model_validate_json(raw_json)
    assert restored.model_id == "crawl-001"
    assert restored.pages[0].forms[0].fields[0].required is True
    assert restored.transitions[0].to_url == "http://localhost:3000/#/login"


def test_test_case_schema_and_file_roundtrip(tmp_path: Path) -> None:
    case = TestCase(
        id="form-login-neg-01",
        technique="form",
        title="Reject empty email",
        page="http://localhost:3000/#/login",
        type="negative",
        severity="major",
        steps=[
            TestStep(action="goto", target="http://localhost:3000/#/login"),
            TestStep(action="click", target="#loginButton"),
        ],
        expected=ExpectedOutcome(
            status_code=None,
            validation_message_visible=True,
            url_unchanged=True,
            no_console_errors=True,
        ),
        target_form="form#login",
        target_fields=["email"],
    )

    out_file = tmp_path / "cases.json"
    export_test_cases_json([case], out_file)
    loaded = load_test_cases_json(out_file)
    assert len(loaded) == 1
    assert loaded[0].expected.status_code is None
    assert loaded[0].expected.validation_message_visible is True
    assert loaded[0].expected.url_unchanged is True


def test_test_case_rejects_empty_steps_and_invalid_technique() -> None:
    with pytest.raises(ValidationError):
        TestCase(
            id="bad-1",
            technique="unknown",  # type: ignore[arg-type]
            title="Invalid",
            page="http://localhost:3000",
            type="positive",
            severity="minor",
            steps=[],
        )


def test_run_result_roundtrip_and_schema_export(tmp_path: Path) -> None:
    result = RunResult(
        run_id="run-001",
        duration=2.5,
        target_url="http://localhost:3000",
        config_hash="sha256:abc123",
        results=[
            CaseResult(
                case_id="case-1",
                status="flaky",
                duration=2.5,
                attempts=[
                    AttemptRecord(
                        attempt=1,
                        status="failed",
                        duration=1.4,
                        error_summary="Timeout waiting for selector",
                        artifacts=[ArtifactRef(kind="screenshot", path="artifacts/c1.png")],
                        console_errors=["TypeError: undefined"],
                        failed_requests=[
                            FailedRequest(url="http://localhost:3000/api", status=500)
                        ],
                    ),
                    AttemptRecord(
                        attempt=2,
                        status="passed",
                        duration=1.1,
                        used_fallback_locator=True,
                    ),
                ],
                artifacts=[ArtifactRef(kind="screenshot", path="artifacts/c1.png")],
                console_errors=["TypeError: undefined"],
                failed_requests=[FailedRequest(url="http://localhost:3000/api", status=500)],
            )
        ],
    )

    restored = RunResult.model_validate_json(result.model_dump_json())
    assert restored.results[0].status == "flaky"
    assert len(restored.results[0].attempts) == 2
    assert restored.results[0].attempts[1].used_fallback_locator is True

    schemas = export_json_schemas(tmp_path / "schemas")
    assert set(schemas.keys()) == {"AppModel", "TestCase", "RunResult"}
    assert (tmp_path / "schemas" / "AppModel.schema.json").exists()
    parsed = json.loads((tmp_path / "schemas" / "TestCase.schema.json").read_text(encoding="utf-8"))
    assert "properties" in parsed


def test_load_default_config_yaml() -> None:
    cfg = load_config("config.yaml")
    assert cfg.base_url == "http://localhost:3000"
    assert cfg.execution.retries == 2
    assert cfg.execution.parallelism == 4
    assert "form" in cfg.generators.enabled
    assert cfg.allowed_origins() == {"http://localhost:3000"}

    h1 = compute_config_hash(cfg)
    h2 = compute_config_hash(cfg)
    assert h1 == h2
    assert h1.startswith("sha256:")


def test_config_validation_errors(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "missing.yaml")

    bad_cfg = tmp_path / "bad.yaml"
    bad_cfg.write_text("base_url: ftp://example.com\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(bad_cfg)

    empty_browsers = tmp_path / "browsers.yaml"
    empty_browsers.write_text(
        "base_url: http://localhost:3000\nexecution:\n  browsers: []\n", encoding="utf-8"
    )
    with pytest.raises(ValidationError):
        load_config(empty_browsers)


def test_denylist_word_boundary_matching() -> None:
    keywords = ["delete", "pay", "logout", "sign out"]
    assert matches_denylist_keyword("Delete account", keywords) is True
    assert matches_denylist_keyword("Click to PAY now", keywords) is True
    assert matches_denylist_keyword("Sign Out", keywords) is True
    assert matches_denylist_keyword("/api/logout", keywords) is True

    # Must NOT match substrings inside unrelated words
    assert matches_denylist_keyword("Display products", keywords) is False
    assert matches_denylist_keyword("Repayment schedule", keywords) is False
    assert matches_denylist_keyword(None, keywords) is False


def test_is_url_allowed() -> None:
    allowed = {"http://localhost:3000"}
    assert is_url_allowed("http://localhost:3000/#/login", allowed) is True
    assert is_url_allowed("http://localhost:3000/api/items", allowed) is True
    assert is_url_allowed("https://localhost:3000/", allowed) is False
    assert is_url_allowed("http://evil.example.com/", allowed) is False
    assert is_url_allowed("javascript:void(0)", allowed) is False

