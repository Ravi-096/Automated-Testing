"""Optional authentication helper using environment variables and live DOM discovery."""

from __future__ import annotations

import os
from urllib.parse import urljoin

from playwright.sync_api import Page

from webtest.config import WebTestConfig
from webtest.explorer.dom import (
    DERIVE_SELECTOR_JS,
    dismiss_overlays,
    element_matches_denylist_selectors,
    is_element_denylisted,
)


def authenticate(page: Page, config: WebTestConfig) -> bool:
    """Log into the target application if crawl.auth.enabled is True.

    Credentials are read from environment variables configured in crawl.auth.
    Form selectors are derived dynamically from the live DOM (never hardcoded in config).
    """
    auth = config.crawl.auth
    if not auth.enabled:
        return False

    username = os.environ.get(auth.username_env, "").strip()
    password = os.environ.get(auth.password_env, "").strip()
    if not username or not password:
        raise RuntimeError(
            f"Authentication enabled, but env vars {auth.username_env!r} and/or "
            f"{auth.password_env!r} are not set."
        )

    login_url = urljoin(f"{config.base_url}/", auth.login_url.lstrip("/"))
    page.goto(login_url, wait_until=config.crawl.wait_until, timeout=config.crawl.timeout_ms)
    dismiss_overlays(page, config.crawl.denylist)

    discovered = page.evaluate(
        """() => {
            const derive = """
        + DERIVE_SELECTOR_JS
        + """;
            const isVisible = (el) => {
                const style = window.getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden') return false;
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
            };

            const inputs = Array.from(document.querySelectorAll('input')).filter(isVisible);
            const passwordEl = inputs.find(
                (el) => (el.getAttribute('type') || '').toLowerCase() === 'password'
            );

            const scoreUserInput = (el) => {
                const type = (el.getAttribute('type') || 'text').toLowerCase();
                if (type === 'password' || type === 'hidden' || type === 'submit') return -1;
                const name = (el.getAttribute('name') || '').toLowerCase();
                const id = (el.id || '').toLowerCase();
                const ac = (el.getAttribute('autocomplete') || '').toLowerCase();
                if (type === 'email' || ac === 'username' || ac === 'email') return 10;
                if (name.includes('email') || name.includes('user')) return 8;
                if (id.includes('email') || id.includes('user')) return 6;
                if (type === 'text' || type === '') return 3;
                return 0;
            };

            let userEl = null;
            let bestScore = 0;
            for (const el of inputs) {
                const s = scoreUserInput(el);
                if (s > bestScore) {
                    bestScore = s;
                    userEl = el;
                }
            }

            let submitEl = null;
            const form = (passwordEl && passwordEl.closest('form'))
                || (userEl && userEl.closest('form'))
                || document;
            const candidates = Array.from(
                form.querySelectorAll('button[type="submit"], input[type="submit"], button')
            ).filter(isVisible);
            submitEl = candidates.find(
                (el) => (el.getAttribute('type') || '').toLowerCase() === 'submit'
            ) || candidates[0] || null;

            return {
                userSelector: userEl ? derive(userEl) : null,
                passwordSelector: passwordEl ? derive(passwordEl) : null,
                submitSelector: submitEl ? derive(submitEl) : null,
                submitText: submitEl ? (submitEl.innerText || submitEl.value || '').trim() : null,
                submitAria: submitEl ? submitEl.getAttribute('aria-label') : null,
                submitTitle: submitEl ? submitEl.getAttribute('title') : null,
            };
        }"""
    )

    user_sel = discovered.get("userSelector")
    pass_sel = discovered.get("passwordSelector")
    submit_sel = discovered.get("submitSelector")
    if not user_sel or not pass_sel or not submit_sel:
        raise RuntimeError(f"Could not discover login form controls on {login_url}")

    if is_element_denylisted(
        denylist=config.crawl.denylist,
        text=discovered.get("submitText"),
        aria_label=discovered.get("submitAria"),
        title=discovered.get("submitTitle"),
        matched_selector=element_matches_denylist_selectors(
            page, submit_sel, config.crawl.denylist.selectors
        ),
    ):
        raise RuntimeError(f"Login submit control {submit_sel!r} matched denylist")

    before_url = page.url
    page.locator(user_sel).first.fill(username)
    page.locator(pass_sel).first.fill(password)
    page.locator(submit_sel).first.click()
    try:
        page.wait_for_load_state(config.crawl.wait_until, timeout=config.crawl.timeout_ms)
    except Exception:
        page.wait_for_timeout(300)

    # Check if login succeeded (URL moved away from login or password input disappeared)
    password_still_visible = False
    try:
        password_still_visible = page.locator(pass_sel).first.is_visible()
    except Exception:
        password_still_visible = False

    return page.url != before_url or not password_still_visible

