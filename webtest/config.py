"""Configuration schema, YAML loader, and crawl safety helpers."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, Field, field_validator

GeneratorName = Literal["form", "boundary", "path", "security", "api", "llm"]
BrowserName = Literal["chromium", "firefox", "webkit"]
WaitUntil = Literal["load", "domcontentloaded", "networkidle", "commit"]


class DenylistConfig(BaseModel):
    """Selectors and word-boundary keywords that must never be triggered."""

    selectors: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)


class AuthConfig(BaseModel):
    """Optional login configuration backed by environment variable names."""

    enabled: bool = False
    login_url: str = "/login"
    username_env: str = "WEBTEST_USERNAME"
    password_env: str = "WEBTEST_PASSWORD"


class CrawlConfig(BaseModel):
    """Crawler bounds, origin allowlist, denylist, and authentication settings."""

    max_pages: int = Field(default=50, ge=1)
    max_depth: int = Field(default=3, ge=0)
    same_origin_allowlist: list[str] = Field(default_factory=list)
    denylist: DenylistConfig = Field(default_factory=DenylistConfig)
    wait_until: WaitUntil = "networkidle"
    timeout_ms: int = Field(default=15000, ge=500)
    auth: AuthConfig = Field(default_factory=AuthConfig)


class GeneratorsConfig(BaseModel):
    """Enabled test case generator plugins."""

    enabled: list[GeneratorName] = Field(
        default_factory=lambda: ["form", "boundary", "path", "security"]
    )


class ExecutionConfig(BaseModel):
    """Playwright test execution and retry settings."""

    browsers: list[BrowserName] = Field(default_factory=lambda: ["chromium"])
    parallelism: int = Field(default=4, ge=1)
    headless: bool = True
    timeout_ms: int = Field(default=15000, ge=500)
    retries: int = Field(default=2, ge=0, le=5)
    trace: bool = True
    screenshot_on_failure: bool = True
    video: bool = False

    @field_validator("browsers")
    @classmethod
    def _ensure_non_empty_browsers(cls, value: list[BrowserName]) -> list[BrowserName]:
        if not value:
            raise ValueError("execution.browsers must contain at least one browser")
        return value


class StorageConfig(BaseModel):
    """Persistence backend configuration."""

    backend: Literal["sqlite"] = "sqlite"
    sqlite_path: str = ".webtest/webtest.db"
    output_dir: str = ".webtest"


class GatesConfig(BaseModel):
    """CI quality gate thresholds."""

    baseline_path: str = "baseline.json"
    max_new_failures: int = Field(default=0, ge=0)
    max_critical_failures: int = Field(default=0, ge=0)
    min_pass_rate: float = Field(default=0.85, ge=0.0, le=1.0)
    min_page_coverage: float = Field(default=0.80, ge=0.0, le=1.0)
    allow_flaky: bool = True


class WebTestConfig(BaseModel):
    """Top-level configuration loaded from config.yaml."""

    base_url: str
    crawl: CrawlConfig = Field(default_factory=CrawlConfig)
    generators: GeneratorsConfig = Field(default_factory=GeneratorsConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    gates: GatesConfig = Field(default_factory=GatesConfig)

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"base_url must be a valid http/https URL, got: {value!r}")
        return value.rstrip("/")

    def allowed_origins(self) -> set[str]:
        """Return normalized scheme://netloc origins allowed for crawling and execution."""
        origins: set[str] = set()
        for raw_url in [self.base_url, *self.crawl.same_origin_allowlist]:
            parsed = urlparse(raw_url)
            if parsed.scheme and parsed.netloc:
                origins.add(f"{parsed.scheme.lower()}://{parsed.netloc.lower()}")
        return origins


def load_config(path: Path | str = "config.yaml") -> WebTestConfig:
    """Load and validate configuration from a YAML file."""
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")
    raw_data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw_data, dict):
        raise ValueError("Config file root must be a YAML mapping")
    return WebTestConfig.model_validate(raw_data)


def compute_config_hash(config: WebTestConfig) -> str:
    """Compute a deterministic SHA-256 hash of the validated configuration."""
    canonical = config.model_dump_json()
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def matches_denylist_keyword(text: str | None, keywords: list[str]) -> bool:
    """Return True if any keyword matches text on word boundaries (case-insensitive)."""
    if not text or not keywords:
        return False
    for keyword in keywords:
        cleaned = keyword.strip()
        if not cleaned:
            continue
        pattern = re.compile(rf"\b{re.escape(cleaned)}\b", re.IGNORECASE)
        if pattern.search(text):
            return True
    return False


def is_url_allowed(url: str, allowed_origins: set[str]) -> bool:
    """Return True if the URL's origin is inside allowed_origins."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return origin in allowed_origins

