"""Storage interface and SQLite backend for models, test suites, and run results."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from webtest.config import StorageConfig
from webtest.model.schema import (
    AppModel,
    RunResult,
    TestCase,
    export_test_cases_json,
    load_test_cases_json,
)


@runtime_checkable
class StorageBackend(Protocol):
    """Abstract storage contract so SQLite can be swapped for Postgres later."""

    def save_app_model(self, model: AppModel) -> int:
        """Persist an AppModel and return its assigned integer version."""

    def get_app_model(self, version: int | None = None) -> AppModel | None:
        """Fetch an AppModel by version, or the latest version when omitted."""

    def list_app_model_versions(self) -> list[dict[str, Any]]:
        """List stored AppModel versions ordered newest first."""

    def save_test_cases(
        self, suite_id: str, cases: list[TestCase], model_version: int | None = None
    ) -> None:
        """Persist a generated TestCase suite."""

    def get_test_cases(self, suite_id: str | None = None) -> list[TestCase]:
        """Load a TestCase suite by ID, or the latest suite when omitted."""

    def save_run_result(self, run_result: RunResult) -> None:
        """Persist a RunResult."""

    def get_run_result(self, run_id: str | None = None) -> RunResult | None:
        """Fetch a RunResult by run_id, or the latest run when omitted."""

    def list_runs(self) -> list[dict[str, Any]]:
        """List stored runs ordered newest first."""


class SQLiteStore:
    """SQLite implementation of StorageBackend.

    Designed for parent-process-only writes when parallel workers run via multiprocessing.
    """

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS app_models (
                    version INTEGER PRIMARY KEY AUTOINCREMENT,
                    model_id TEXT NOT NULL,
                    base_url TEXT NOT NULL,
                    crawled_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS test_suites (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    suite_id TEXT UNIQUE NOT NULL,
                    model_version INTEGER,
                    created_at TEXT NOT NULL,
                    case_count INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS run_results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT UNIQUE NOT NULL,
                    started_at TEXT NOT NULL,
                    duration REAL NOT NULL,
                    target_url TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                """
            )

    def save_app_model(self, model: AppModel) -> int:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO app_models (model_id, base_url, crawled_at, payload_json)
                VALUES (?, ?, ?, ?)
                """,
                (
                    model.model_id,
                    model.base_url,
                    model.crawled_at.isoformat(),
                    model.model_dump_json(),
                ),
            )
            version = int(cursor.lastrowid or 1)
            versioned_model = model.model_copy(update={"version": version})
            conn.execute(
                "UPDATE app_models SET payload_json = ? WHERE version = ?",
                (versioned_model.model_dump_json(), version),
            )
            return version

    def get_app_model(self, version: int | None = None) -> AppModel | None:
        with self._connect() as conn:
            if version is None:
                row = conn.execute(
                    "SELECT payload_json FROM app_models ORDER BY version DESC LIMIT 1"
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT payload_json FROM app_models WHERE version = ?",
                    (version,),
                ).fetchone()
            if row is None:
                return None
            return AppModel.model_validate_json(row["payload_json"])

    def list_app_model_versions(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT version, model_id, base_url, crawled_at
                FROM app_models
                ORDER BY version DESC
                """
            ).fetchall()
            return [dict(row) for row in rows]

    def save_test_cases(
        self, suite_id: str, cases: list[TestCase], model_version: int | None = None
    ) -> None:
        payload = export_test_cases_json(cases)
        created_at = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO test_suites (
                    suite_id, model_version, created_at, case_count, payload_json
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(suite_id) DO UPDATE SET
                    model_version = excluded.model_version,
                    created_at = excluded.created_at,
                    case_count = excluded.case_count,
                    payload_json = excluded.payload_json
                """,
                (suite_id, model_version, created_at, len(cases), payload),
            )

    def get_test_cases(self, suite_id: str | None = None) -> list[TestCase]:
        with self._connect() as conn:
            if suite_id is None:
                row = conn.execute(
                    "SELECT payload_json FROM test_suites ORDER BY id DESC LIMIT 1"
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT payload_json FROM test_suites WHERE suite_id = ?",
                    (suite_id,),
                ).fetchone()
            if row is None:
                return []
            return load_test_cases_json(row["payload_json"])

    def save_run_result(self, run_result: RunResult) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO run_results (
                    run_id, started_at, duration, target_url, config_hash, payload_json
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    started_at = excluded.started_at,
                    duration = excluded.duration,
                    target_url = excluded.target_url,
                    config_hash = excluded.config_hash,
                    payload_json = excluded.payload_json
                """,
                (
                    run_result.run_id,
                    run_result.started_at.isoformat(),
                    run_result.duration,
                    run_result.target_url,
                    run_result.config_hash,
                    run_result.model_dump_json(),
                ),
            )

    def get_run_result(self, run_id: str | None = None) -> RunResult | None:
        with self._connect() as conn:
            if run_id is None:
                row = conn.execute(
                    "SELECT payload_json FROM run_results ORDER BY id DESC LIMIT 1"
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT payload_json FROM run_results WHERE run_id = ?",
                    (run_id,),
                ).fetchone()
            if row is None:
                return None
            return RunResult.model_validate_json(row["payload_json"])

    def list_runs(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT run_id, started_at, duration, target_url, config_hash
                FROM run_results
                ORDER BY id DESC
                """
            ).fetchall()
            return [dict(row) for row in rows]


def create_store(config: StorageConfig) -> StorageBackend:
    """Instantiate the configured StorageBackend."""
    if config.backend == "sqlite":
        return SQLiteStore(config.sqlite_path)
    raise ValueError(f"Unsupported storage backend: {config.backend}")

