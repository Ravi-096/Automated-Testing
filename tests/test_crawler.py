"""Integration and unit tests for Phase 2 Explorer (crawler, selectors, auth, CLI)."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright
from typer.testing import CliRunner

from tests.fixtures.app_server import FixtureServer
from webtest.cli import app
from webtest.config import CrawlConfig, DenylistConfig, WebTestConfig
from webtest.explorer.crawler import Crawler
from webtest.explorer.dom import DERIVE_SELECTOR_JS, normalize_url
from webtest.model.schema import AppModel
from webtest.model.store import SQLiteStore


def test_normalize_url_preserves_hash_routes() -> None:
    assert normalize_url("http://localhost:3000/#/login") == "http://localhost:3000/#/login"
    assert normalize_url("http://localhost:3000/spa#/catalog") == "http://localhost:3000/spa#/catalog"
    assert normalize_url("http://localhost:3000/about#section-1") == "http://localhost:3000/about"
    assert normalize_url("http://localhost:3000/#") == "http://localhost:3000/"


def test_live_dom_selector_priority_order() -> None:
    html_content = """
    <html><body>
      <button id="b-id" name="b-name" data-testid="b-testid" aria-label="B Aria">One</button>
      <button id="b-only-id" name="b-name2">Two</button>
      <input type="text" name="only-name" />
      <button aria-label="Accessible Submit">Click</button>
      <div>Plain Div Text</div>
    </body></html>
    """
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html_content)
        selectors = page.evaluate(
            """() => {
                const derive = """
            + DERIVE_SELECTOR_JS
            + """;
                return Array.from(document.body.children).map((el) => derive(el));
            }"""
        )
        browser.close()

    assert selectors[0] == '[data-testid="b-testid"]'
    assert selectors[1] == "#b-only-id"
    assert selectors[2] == 'input[name="only-name"]'
    assert selectors[3] == 'role=button[name="Accessible Submit"]'
    assert selectors[4] == 'text="Plain Div Text"'


def test_crawler_discovers_pages_spa_forms_and_respects_denylist(
    fixture_app: tuple[str, FixtureServer],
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
            wait_until="networkidle",
        ),
    )

    model = Crawler(cfg).crawl()
    urls = {p.url for p in model.pages}

    # Static routes
    assert f"{base_url}/" in urls
    assert f"{base_url}/about" in urls
    assert f"{base_url}/contact" in urls
    assert f"{base_url}/feedback" in urls
    assert f"{base_url}/display-items" in urls  # 'display' must not trigger 'pay'
    assert f"{base_url}/spa" in urls

    # SPA hash routes treated as distinct pages
    assert f"{base_url}/spa#/overview" in urls
    assert f"{base_url}/spa#/catalog" in urls
    assert f"{base_url}/spa#/settings" in urls

    # Denylist and out-of-origin safety
    assert server.denylist_hits == []
    assert f"{base_url}/logout" not in urls
    assert f"{base_url}/delete-account" not in urls
    assert all(u.startswith(base_url) for u in urls)

    # Form extraction & live DOM selectors on /contact
    contact_page = next(p for p in model.pages if p.url == f"{base_url}/contact")
    assert len(contact_page.forms) == 1
    contact_form = contact_page.forms[0]
    assert contact_form.selector == "#contact-form"
    fields_by_name = {f.name: f for f in contact_form.fields}
    assert fields_by_name["email"].selector == '[data-testid="contact-email"]'
    assert fields_by_name["email"].required is True
    assert fields_by_name["email"].maxlength == 80
    assert fields_by_name["age"].selector == "#contact-age"
    assert fields_by_name["age"].min == "18"
    assert fields_by_name["age"].max == "99"
    assert fields_by_name["message"].minlength == 5

    # Transitions include SPA hash route transitions & DOM mutation probe
    transition_pairs = {(t.from_url, t.to_url) for t in model.transitions}
    assert (f"{base_url}/spa", f"{base_url}/spa#/catalog") in transition_pairs
    assert (f"{base_url}/", f"{base_url}/") in transition_pairs


def test_crawler_respects_max_pages(fixture_app: tuple[str, FixtureServer]) -> None:
    base_url, _ = fixture_app
    cfg = WebTestConfig(
        base_url=base_url,
        crawl=CrawlConfig(max_pages=2, max_depth=3),
    )
    model = Crawler(cfg).crawl()
    assert len(model.pages) == 2


def test_crawler_optional_auth_discovers_protected_page(
    fixture_app: tuple[str, FixtureServer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url, _ = fixture_app
    monkeypatch.setenv("TEST_USER_EMAIL", "admin@example.com")
    monkeypatch.setenv("TEST_USER_PASS", "secret123")

    cfg = WebTestConfig.model_validate(
        {
            "base_url": base_url,
            "crawl": {
                "max_pages": 25,
                "max_depth": 3,
                "denylist": {
                    "selectors": ["[data-testid='logout']"],
                    "keywords": ["delete", "logout", "pay"],
                },
                "auth": {
                    "enabled": True,
                    "login_url": "/login",
                    "username_env": "TEST_USER_EMAIL",
                    "password_env": "TEST_USER_PASS",
                },
            },
        }
    )

    model = Crawler(cfg).crawl()
    urls = {p.url for p in model.pages}
    assert f"{base_url}/dashboard" in urls


def test_cli_crawl_saves_json_and_sqlite_version(
    fixture_app: tuple[str, FixtureServer],
    tmp_path: Path,
) -> None:
    base_url, _ = fixture_app
    db_path = tmp_path / "webtest.db"
    out_dir = tmp_path / "out"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        f"""
base_url: "{base_url}"
crawl:
  max_pages: 5
  max_depth: 2
  denylist:
    selectors:
      - "[data-testid='logout']"
    keywords:
      - "delete"
      - "logout"
      - "pay"
storage:
  sqlite_path: "{db_path}"
  output_dir: "{out_dir}"
""",
        encoding="utf-8",
    )

    runner = CliRunner()
    res = runner.invoke(app, ["crawl", "--config", str(cfg_path)])
    assert res.exit_code == 0, res.stdout
    assert "Crawled" in res.stdout

    json_file = out_dir / "app_model_v1.json"
    assert json_file.exists()
    model = AppModel.model_validate_json(json_file.read_text(encoding="utf-8"))
    assert model.version == 1
    assert len(model.pages) >= 2

    store = SQLiteStore(db_path)
    stored = store.get_app_model(version=1)
    assert stored is not None
    assert len(stored.pages) == len(model.pages)

