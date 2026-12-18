"""Unit and integration tests for Phase 3 TestCase generators."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from tests.fixtures.app_server import FixtureServer
from webtest.cli import app
from webtest.config import CrawlConfig, DenylistConfig, GeneratorsConfig, WebTestConfig
from webtest.explorer.crawler import Crawler
from webtest.generators import (
    deduplicate_cases,
    generate_test_suite,
    get_generator,
    list_registered_generators,
)
from webtest.model.schema import (
    AppModel,
    ElementModel,
    FormField,
    FormModel,
    PageModel,
    TestCase,
    TestStep,
    TransitionModel,
    load_test_cases_json,
)
from webtest.model.store import SQLiteStore


def _sample_fixture_model(base_url: str = "http://localhost:3000") -> AppModel:
    return AppModel(
        model_id="fixture-model",
        base_url=base_url,
        pages=[
            PageModel(
                url=f"{base_url}/",
                title="Home",
                elements=[
                    ElementModel(
                        role="link",
                        text="Contact",
                        selector='[data-testid="nav-contact"]',
                    ),
                    ElementModel(
                        role="link",
                        text="About",
                        selector='[data-testid="nav-about"]',
                    ),
                ],
                links=[f"{base_url}/contact", f"{base_url}/about"],
            ),
            PageModel(
                url=f"{base_url}/contact",
                title="Contact",
                forms=[
                    FormModel(
                        selector="#contact-form",
                        action="/contact",
                        method="post",
                        fields=[
                            FormField(
                                name="email",
                                type="email",
                                required=True,
                                maxlength=80,
                                selector='[data-testid="contact-email"]',
                            ),
                            FormField(
                                name="age",
                                type="number",
                                required=False,
                                min="18",
                                max="99",
                                selector="#contact-age",
                            ),
                            FormField(
                                name="website",
                                type="url",
                                required=False,
                                selector="#contact-url",
                            ),
                            FormField(
                                name="message",
                                type="text",
                                required=True,
                                minlength=5,
                                maxlength=200,
                                pattern="[A-Za-z0-9 ]+",
                                selector="#contact-message",
                            ),
                        ],
                    )
                ],
                elements=[
                    ElementModel(
                        role="button",
                        text="Send Message",
                        selector='[data-testid="contact-submit"]',
                    )
                ],
                links=[f"{base_url}/"],
            ),
            PageModel(
                url=f"{base_url}/about",
                title="About",
                links=[f"{base_url}/"],
            ),
            PageModel(
                url=f"{base_url}/isolated",
                title="Isolated",
            ),
        ],
        transitions=[
            TransitionModel(
                from_url=f"{base_url}/",
                action='click:[data-testid="nav-contact"]',
                to_url=f"{base_url}/contact",
            ),
            TransitionModel(
                from_url=f"{base_url}/contact",
                action='click:[data-testid="back-home"]',
                to_url=f"{base_url}/",
            ),
            TransitionModel(
                from_url=f"{base_url}/",
                action='click:[data-testid="nav-about"]',
                to_url=f"{base_url}/about",
            ),
        ],
    )


def test_registry_contains_all_builtin_and_stub_generators() -> None:
    registered = list_registered_generators()
    assert set(registered) == {"api", "boundary", "form", "llm", "path", "security"}
    cfg = WebTestConfig(base_url="http://localhost:3000")
    model = _sample_fixture_model()
    assert get_generator("api").generate(model, cfg) == []
    assert get_generator("llm").generate(model, cfg) == []


def test_forms_generator_covers_valid_required_and_formats() -> None:
    cfg = WebTestConfig(base_url="http://localhost:3000")
    model = _sample_fixture_model()
    cases = get_generator("form").generate(model, cfg)

    positives = [c for c in cases if c.type == "positive"]
    negatives = [c for c in cases if c.type == "negative"]
    assert len(positives) == 1
    assert any("empty required field 'email'" in c.title for c in negatives)
    assert any("empty required field 'message'" in c.title for c in negatives)
    assert any("invalid format for 'email'" in c.title for c in negatives)
    assert any("invalid format for 'age'" in c.title for c in negatives)
    assert any("invalid format for 'website'" in c.title for c in negatives)
    assert any("invalid format for 'message'" in c.title for c in negatives)

    for neg in negatives:
        assert neg.expected.status_code is None
        assert neg.expected.url_unchanged is True
        assert neg.expected.validation_message_visible is True
        assert neg.expected.no_console_errors is True


def test_boundary_generator_covers_min_max_length_unicode_and_whitespace() -> None:
    cfg = WebTestConfig(base_url="http://localhost:3000")
    model = _sample_fixture_model()
    cases = get_generator("boundary").generate(model, cfg)
    titles = " | ".join(c.title for c in cases)

    assert "below-minlen" in titles
    assert "exact-minlen" in titles
    assert "exact-maxlen" in titles
    assert "overflow-maxlen" in titles
    assert "below-min " in titles
    assert "exact-min " in titles
    assert "exact-max " in titles
    assert "above-max " in titles
    assert "unicode" in titles
    assert "whitespace-only" in titles


def test_paths_generator_covers_every_transition_edge_and_isolated_pages() -> None:
    cfg = WebTestConfig(base_url="http://localhost:3000")
    model = _sample_fixture_model()
    cases = get_generator("path").generate(model, cfg)

    combined_transitions = " ; ".join(c.target_transition or "" for c in cases)
    for tr in model.transitions:
        assert f"{tr.from_url} -> {tr.to_url} [{tr.action}]" in combined_transitions

    # Isolated page gets a smoke visit
    assert any(c.page == "http://localhost:3000/isolated" for c in cases)


def test_security_generator_emits_safe_non_destructive_probes() -> None:
    cfg = WebTestConfig(base_url="http://localhost:3000")
    model = _sample_fixture_model()
    cases = get_generator("security").generate(model, cfg)

    assert len(cases) > 0
    titles = " | ".join(c.title for c in cases)
    assert "xss-reflection" in titles
    assert "sql-metachar" in titles
    assert "path-traversal" in titles

    for case in cases:
        assert case.severity == "critical"
        assert case.type == "negative"
        assert case.expected.no_console_errors is True
        for step in case.steps:
            if step.value:
                assert "<script" not in step.value.lower()


def test_deduplicate_cases_removes_identical_step_sequences() -> None:
    step = TestStep(action="goto", target="http://localhost:3000/")
    c1 = TestCase(
        id="c1",
        technique="path",
        title="Visit 1",
        page="http://localhost:3000/",
        type="positive",
        severity="minor",
        steps=[step],
    )
    c2 = c1.model_copy(update={"id": "c2", "title": "Visit 2"})
    c3 = c1.model_copy(
        update={
            "id": "c3",
            "steps": [TestStep(action="goto", target="http://localhost:3000/about")],
        }
    )

    deduped = deduplicate_cases([c1, c2, c3])
    assert [c.id for c in deduped] == ["c1", "c3"]


def test_generate_from_live_fixture_crawl_and_cli(
    fixture_app: tuple[str, FixtureServer],
    tmp_path: Path,
) -> None:
    base_url, _ = fixture_app
    cfg = WebTestConfig(
        base_url=base_url,
        crawl=CrawlConfig(
            max_pages=20,
            max_depth=3,
            denylist=DenylistConfig(
                selectors=["[data-testid='logout']"],
                keywords=["delete", "logout", "pay"],
            ),
        ),
        generators=GeneratorsConfig(enabled=["form", "boundary", "path", "security"]),
    )

    model = Crawler(cfg).crawl()
    cases = generate_test_suite(model, cfg)
    techniques = {c.technique for c in cases}
    assert techniques == {"form", "boundary", "path", "security"}
    assert len({c.id for c in cases}) == len(cases)

    # CLI generate from saved AppModel JSON
    model_file = tmp_path / "model.json"
    model_file.write_text(model.model_dump_json(indent=2), encoding="utf-8")
    db_path = tmp_path / "webtest.db"
    out_cases = tmp_path / "cases.json"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        f"""
base_url: "{base_url}"
storage:
  sqlite_path: "{db_path}"
  output_dir: "{tmp_path}"
""",
        encoding="utf-8",
    )

    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "generate",
            "--config",
            str(cfg_path),
            "--model",
            str(model_file),
            "--output",
            str(out_cases),
        ],
    )
    assert res.exit_code == 0, res.stdout
    assert out_cases.exists()
    loaded = load_test_cases_json(out_cases)
    assert len(loaded) == len(cases)

    store = SQLiteStore(db_path)
    assert len(store.get_test_cases()) == len(cases)

