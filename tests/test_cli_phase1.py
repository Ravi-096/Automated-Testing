"""CLI skeleton tests for Phase 1."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from webtest.cli import app

runner = CliRunner()


def test_cli_help_lists_all_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in ("crawl", "generate", "run", "report", "all", "replay", "baseline"):
        assert cmd in result.stdout


def test_baseline_help_lists_update() -> None:
    result = runner.invoke(app, ["baseline", "--help"])
    assert result.exit_code == 0
    assert "update" in result.stdout


def test_phase1_commands_validate_config(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    db_file = tmp_path / "webtest.db"
    cfg_file.write_text(
        f"base_url: http://localhost:3000\nstorage:\n  sqlite_path: {db_file}\n",
        encoding="utf-8",
    )

    result = runner.invoke(app, ["report", "--config", str(cfg_file)])
    assert result.exit_code == 2
    assert db_file.exists()

    baseline_res = runner.invoke(app, ["baseline", "update", "--config", str(cfg_file)])
    assert baseline_res.exit_code == 2

