"""Single-case Playwright execution worker with implicit oracles and artifact capture."""

from __future__ import annotations

import re
import time
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Browser, BrowserContext, Locator, Page, Request, Response

from webtest.config import WebTestConfig, is_url_allowed, matches_denylist_keyword
from webtest.explorer.auth import authenticate
from webtest.explorer.dom import dismiss_overlays, normalize_url
from webtest.model.schema import (
    ArtifactRef,
    AttemptRecord,
    CaseResult,
    FailedRequest,
    TestCase,
    TestStep,
)


def _resolve_locator(
    page: Page, step: TestStep, timeout_ms: int, allow_fallback: bool = True
) -> tuple[Locator, bool]:
    """Resolve primary selector, falling back to role/label/text matching before failing."""
    primary = page.locator(step.target).first
    try:
        primary.wait_for(state="visible", timeout=min(timeout_ms, 2500))
        return primary, False
    except Exception:
        if not allow_fallback:
            raise

    fb_timeout = min(timeout_ms, 2000)
    candidates: list[Locator] = []
    if step.fallback_name:
        name_pattern = re.compile(re.escape(step.fallback_name), re.IGNORECASE)
        if step.fallback_role:
            candidates.append(
                page.get_by_role(step.fallback_role, name=name_pattern).first  # type: ignore[arg-type]
            )
        if step.fallback_role in {"textbox", "combobox"} or step.action in {"fill", "select"}:
            candidates.append(page.get_by_label(name_pattern).first)
            candidates.append(page.locator(f'[name="{step.fallback_name}"]').first)
        else:
            candidates.append(page.get_by_text(name_pattern).first)

    for candidate in candidates:
        try:
            candidate.wait_for(state="visible", timeout=fb_timeout)
            return candidate, True
        except Exception:
            continue

    return primary, False


def _execute_step(
    page: Page,
    step: TestStep,
    config: WebTestConfig,
    allow_fallback: bool = True,
) -> bool:
    """Execute one TestStep and return True if a fallback locator was used."""
    timeout = config.execution.timeout_ms
    allowed_origins = config.allowed_origins()

    if step.action == "goto":
        target_url = normalize_url(step.target)
        if not is_url_allowed(target_url, allowed_origins):
            raise RuntimeError(f"Blocked navigation outside allowed origin: {target_url}")
        if matches_denylist_keyword(target_url, config.crawl.denylist.keywords):
            raise RuntimeError(f"Blocked navigation matching denylist keyword: {target_url}")
        try:
            page.goto(target_url, wait_until=config.crawl.wait_until, timeout=timeout)
        except Exception:
            page.goto(target_url, wait_until="domcontentloaded", timeout=timeout)
        dismiss_overlays(page, config.crawl.denylist)
        return False

    locator, used_fallback = _resolve_locator(
        page, step, timeout_ms=timeout, allow_fallback=allow_fallback
    )

    if step.action == "fill":
        locator.fill(step.value or "", timeout=timeout)
    elif step.action == "click":
        locator.click(timeout=timeout)
        try:
            page.wait_for_load_state("networkidle", timeout=min(2000, timeout))
        except Exception:
            page.wait_for_timeout(150)
    elif step.action == "select":
        locator.select_option(step.value or "", timeout=timeout)
    elif step.action == "press":
        locator.press(step.value or "Enter", timeout=timeout)
    else:
        raise ValueError(f"Unsupported step action: {step.action}")

    return used_fallback


def _check_validation_visible(page: Page) -> bool:
    """Return True if native HTML5 validation or visible error/alert elements exist."""
    return bool(
        page.evaluate(
            """() => {
                const invalidNative = Array.from(
                    document.querySelectorAll('input, textarea, select')
                ).some((el) => typeof el.checkValidity === 'function' && !el.checkValidity());
                if (invalidNative) return true;

                const errSelectors = [
                    '[role="alert"]',
                    '[aria-invalid="true"]',
                    '.error',
                    '.invalid-feedback',
                    '.mat-error',
                    '.help-block'
                ];
                for (const sel of errSelectors) {
                    for (const el of document.querySelectorAll(sel)) {
                        const style = window.getComputedStyle(el);
                        const rect = el.getBoundingClientRect();
                        if (
                            style.display !== 'none'
                            && style.visibility !== 'hidden'
                            && rect.width > 0
                            && rect.height > 0
                            && (el.innerText || el.textContent || '').trim().length > 0
                        ) {
                            return true;
                        }
                    }
                }
                return false;
            }"""
        )
    )


def _urls_match(actual: str, expected: str) -> bool:
    a = normalize_url(actual).rstrip("/")
    e = normalize_url(expected).rstrip("/")
    if a == e:
        return True
    pa, pe = urlparse(a), urlparse(e)
    return pa.path == pe.path and pa.fragment == pe.fragment and pa.netloc == pe.netloc


def _evaluate_oracles(
    page: Page,
    case: TestCase,
    config: WebTestConfig,
    initial_url: str,
    last_doc_status: int | None,
    page_errors: list[str],
    console_errors: list[str],
    failed_requests: list[FailedRequest],
) -> tuple[str | None, str | None]:
    """Evaluate implicit and explicit test oracles. Returns (error_summary, error_detail)."""
    allowed_origins = config.allowed_origins()

    # 1. Implicit: uncaught JS errors
    if page_errors:
        return "Uncaught page JavaScript error", "; ".join(page_errors[:5])

    # 2. Implicit: console errors
    if case.expected.no_console_errors and console_errors:
        return "Browser console errors detected", "; ".join(console_errors[:5])

    # 3. Implicit: no 5xx responses anywhere
    server_5xx = [req for req in failed_requests if req.status >= 500]
    if server_5xx:
        first = server_5xx[0]
        return (
            f"HTTP {first.status} server error",
            f"{first.method} {first.url} returned HTTP {first.status}",
        )

    # 4. Implicit: no broken same-origin links/resources
    for req in failed_requests:
        if not is_url_allowed(req.url, allowed_origins):
            continue
        if (
            case.type == "negative"
            and req.method.upper() in {"POST", "PUT", "PATCH"}
            and 400 <= req.status < 500
            and req.status != 404
        ):
            # Expected server-side 4xx rejection on negative form/boundary/security submission.
            continue
        return (
            f"Broken same-origin request (HTTP {req.status})",
            f"{req.method} {req.url} returned HTTP {req.status}",
        )

    # 5. Security non-destructive XSS reflection check
    if case.technique == "security":
        injected_count = page.locator('[data-webtest-xss="1"]').count()
        if injected_count > 0:
            return (
                "Unsanitized HTML/XSS reflection detected",
                "Probe element [data-webtest-xss='1'] was parsed into the live DOM.",
            )

    # 6. Explicit expectations
    exp = case.expected
    if exp.status_code is not None and last_doc_status != exp.status_code:
        return (
            f"Expected status {exp.status_code}, got {last_doc_status}",
            f"Document response status was {last_doc_status}, expected {exp.status_code}.",
        )

    current_url = normalize_url(page.url)
    if exp.url is not None and not _urls_match(current_url, exp.url):
        return (
            "URL mismatch",
            f"Expected URL {exp.url}, got {current_url}.",
        )

    if exp.url_unchanged is True and not _urls_match(current_url, initial_url):
        return (
            "Unexpected navigation on negative test",
            f"Expected to remain on {initial_url}, navigated to {current_url}.",
        )

    if exp.visible_text is not None or exp.not_visible_text is not None:
        body_text = page.locator("body").inner_text()
        if exp.visible_text is not None and exp.visible_text not in body_text:
            return (
                "Expected text not visible",
                f"Text {exp.visible_text!r} was not found on {current_url}.",
            )
        if exp.not_visible_text is not None and exp.not_visible_text in body_text:
            return (
                "Forbidden text visible",
                f"Text {exp.not_visible_text!r} appeared on {current_url}.",
            )

    if exp.validation_message_visible is True and not _check_validation_visible(page):
        return (
            "Expected validation feedback not visible",
            f"No native constraint invalidity or visible error alert found on {current_url}.",
        )

    return None, None


def execute_attempt(
    browser: Browser,
    case: TestCase,
    config: WebTestConfig,
    artifact_dir: Path,
    attempt_num: int = 1,
    allow_fallback: bool = True,
) -> AttemptRecord:
    """Execute one isolated attempt of a TestCase in a fresh browser context."""
    start = time.monotonic()
    attempt_dir = artifact_dir / f"attempt_{attempt_num}"
    attempt_dir.mkdir(parents=True, exist_ok=True)

    context_kwargs: dict[str, object] = {}
    if config.execution.video:
        video_dir = attempt_dir / "video"
        video_dir.mkdir(parents=True, exist_ok=True)
        context_kwargs["record_video_dir"] = str(video_dir)

    context: BrowserContext = browser.new_context(**context_kwargs)  # type: ignore[arg-type]
    page: Page = context.new_page()

    if config.execution.trace:
        context.tracing.start(screenshots=True, snapshots=True, sources=False)

    page_errors: list[str] = []
    console_errors: list[str] = []
    failed_requests: list[FailedRequest] = []
    last_doc_status: int | None = None

    def _on_page_error(exc: object) -> None:
        page_errors.append(str(exc))

    def _on_console(msg: object) -> None:
        msg_type = getattr(msg, "type", "")
        if msg_type == "error":
            text = str(getattr(msg, "text", ""))
            # HTTP failures are already tracked in failed_requests and evaluated separately.
            if text.startswith("Failed to load resource:"):
                return
            console_errors.append(text)

    def _on_response(resp: Response) -> None:
        nonlocal last_doc_status
        req: Request = resp.request
        if req.resource_type == "document":
            last_doc_status = resp.status
        if resp.status >= 400:
            failed_requests.append(
                FailedRequest(url=resp.url, method=req.method, status=resp.status)
            )

    page.on("pageerror", _on_page_error)
    page.on("console", _on_console)
    page.on("response", _on_response)

    artifacts: list[ArtifactRef] = []
    used_fallback_any = False
    status = "passed"
    error_summary: str | None = None
    error_detail: str | None = None

    try:
        if config.crawl.auth.enabled:
            authenticate(page, config)

        initial_url = normalize_url(case.page)
        for idx, step in enumerate(case.steps):
            used_fb = _execute_step(page, step, config, allow_fallback=allow_fallback)
            used_fallback_any = used_fallback_any or used_fb
            if idx == 0 and step.action == "goto":
                initial_url = normalize_url(page.url)

        error_summary, error_detail = _evaluate_oracles(
            page=page,
            case=case,
            config=config,
            initial_url=initial_url,
            last_doc_status=last_doc_status,
            page_errors=page_errors,
            console_errors=console_errors,
            failed_requests=failed_requests,
        )
        if error_summary is not None:
            status = "failed"
    except Exception as exc:
        msg = str(exc)
        is_env_error = any(
            marker in msg
            for marker in (
                "ERR_CONNECTION_REFUSED",
                "ERR_NAME_NOT_RESOLVED",
                "ERR_ADDRESS_UNREACHABLE",
                "Executable doesn't exist",
            )
        )
        status = "error" if is_env_error else "failed"
        error_summary = msg.splitlines()[0][:160]
        error_detail = msg
    finally:
        if status in {"failed", "error"} and config.execution.screenshot_on_failure:
            shot_path = attempt_dir / "failure.png"
            try:
                page.screenshot(path=str(shot_path), full_page=True)
                artifacts.append(ArtifactRef(kind="screenshot", path=str(shot_path)))
            except Exception:
                pass

        if config.execution.trace:
            trace_path = attempt_dir / "trace.zip"
            try:
                context.tracing.stop(path=str(trace_path))
                artifacts.append(ArtifactRef(kind="trace", path=str(trace_path)))
            except Exception:
                pass

        video_obj = page.video
        context.close()
        if config.execution.video and video_obj is not None:
            try:
                vid_path = Path(video_obj.path())
                if vid_path.exists():
                    artifacts.append(ArtifactRef(kind="video", path=str(vid_path)))
            except Exception:
                pass

    duration = round(time.monotonic() - start, 4)
    all_console = list(dict.fromkeys(page_errors + console_errors))
    return AttemptRecord(
        attempt=attempt_num,
        status=status,  # type: ignore[arg-type]
        duration=duration,
        error_summary=error_summary,
        error_detail=error_detail,
        used_fallback_locator=used_fallback_any,
        artifacts=artifacts,
        console_errors=all_console,
        failed_requests=failed_requests,
    )


def execute_case_single_pass(
    browser: Browser,
    case: TestCase,
    config: WebTestConfig,
    artifacts_root: Path,
) -> CaseResult:
    """Execute one TestCase without retries (used in Phase 4 before Phase 5 analyzer)."""
    attempt = execute_attempt(
        browser=browser,
        case=case,
        config=config,
        artifact_dir=artifacts_root / case.id,
        attempt_num=1,
        allow_fallback=True,
    )
    return CaseResult(
        case_id=case.id,
        status=attempt.status,
        duration=attempt.duration,
        attempts=[attempt],
        error_summary=attempt.error_summary,
        error_detail=attempt.error_detail,
        artifacts=attempt.artifacts,
        console_errors=attempt.console_errors,
        failed_requests=attempt.failed_requests,
    )
