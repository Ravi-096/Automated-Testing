"""Unit tests for SQLiteStore and StorageBackend contract."""

from __future__ import annotations

from pathlib import Path

from webtest.config import StorageConfig
from webtest.model.schema import (
    AppModel,
    CaseResult,
    PageModel,
    RunResult,
    TestCase,
    TestStep,
)
from webtest.model.store import SQLiteStore, StorageBackend, create_store


def test_sqlite_store_protocol_and_versioned_app_models(tmp_path: Path) -> None:
    db_path = tmp_path / "webtest.db"
    store = create_store(StorageConfig(sqlite_path=str(db_path)))
    assert isinstance(store, SQLiteStore)
    assert isinstance(store, StorageBackend)

    m1 = AppModel(
        model_id="crawl-1",
        base_url="http://localhost:3000",
        pages=[PageModel(url="http://localhost:3000/", title="Home")],
    )
    m2 = AppModel(
        model_id="crawl-2",
        base_url="http://localhost:3000",
        pages=[
            PageModel(url="http://localhost:3000/", title="Home"),
            PageModel(url="http://localhost:3000/#/about", title="About"),
        ],
    )

    v1 = store.save_app_model(m1)
    v2 = store.save_app_model(m2)
    assert v1 == 1
    assert v2 == 2

    latest = store.get_app_model()
    assert latest is not None
    assert latest.version == 2
    assert len(latest.pages) == 2

    fetched_v1 = store.get_app_model(version=1)
    assert fetched_v1 is not None
    assert fetched_v1.version == 1
    assert len(fetched_v1.pages) == 1

    versions = store.list_app_model_versions()
    assert [row["version"] for row in versions] == [2, 1]


def test_sqlite_store_test_cases_and_runs(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "webtest.db")
    cases = [
        TestCase(
            id="case-1",
            technique="path",
            title="Visit home",
            page="http://localhost:3000/",
            type="positive",
            severity="minor",
            steps=[TestStep(action="goto", target="http://localhost:3000/")],
        )
    ]

    store.save_test_cases("suite-1", cases, model_version=1)
    loaded_cases = store.get_test_cases("suite-1")
    assert len(loaded_cases) == 1
    assert loaded_cases[0].id == "case-1"
    assert store.get_test_cases()[0].id == "case-1"

    run = RunResult(
        run_id="run-1",
        duration=1.25,
        target_url="http://localhost:3000",
        config_hash="sha256:test",
        results=[CaseResult(case_id="case-1", status="passed", duration=1.25)],
    )
    store.save_run_result(run)

    loaded_run = store.get_run_result("run-1")
    assert loaded_run is not None
    assert loaded_run.results[0].status == "passed"
    assert store.get_run_result() is not None
    assert len(store.list_runs()) == 1

