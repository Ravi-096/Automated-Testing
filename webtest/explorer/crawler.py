"""Playwright headless BFS and SPA crawler building an AppModel."""

from __future__ import annotations

from collections import deque
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin

from playwright.sync_api import Page, sync_playwright

from webtest.config import WebTestConfig, is_url_allowed, matches_denylist_keyword
from webtest.explorer.auth import authenticate
from webtest.explorer.dom import (
    DERIVE_SELECTOR_JS,
    dismiss_overlays,
    element_matches_denylist_selectors,
    get_dom_signature,
    is_element_denylisted,
    normalize_url,
)
from webtest.model.schema import (
    AppModel,
    ElementModel,
    FormField,
    FormModel,
    PageModel,
    TransitionModel,
)


def _extract_page_snapshot(page: Page) -> dict[str, Any]:
    """Extract forms, interactive elements, and links from the live DOM."""
    return dict(
        page.evaluate(
            """() => {
                const derive = """
            + DERIVE_SELECTOR_JS
            + """;

                const isVisible = (el) => {
                    const style = window.getComputedStyle(el);
                    if (style.display === 'none' || style.visibility === 'hidden') return false;
                    const rect = el.getBoundingClientRect();
                    return rect.width > 0 && rect.height > 0;
                };

                const parseIntAttr = (el, attr) => {
                    const raw = el.getAttribute(attr);
                    if (raw === null || raw === '') return null;
                    const num = parseInt(raw, 10);
                    return Number.isNaN(num) ? null : num;
                };

                const forms = Array.from(document.querySelectorAll('form')).map((form) => {
                    const fields = [];
                    const controls = form.querySelectorAll('input, textarea, select');
                    for (const ctrl of controls) {
                        const tag = ctrl.tagName.toLowerCase();
                        const type = tag === 'input'
                            ? (ctrl.getAttribute('type') || 'text').toLowerCase()
                            : tag;
                        if (['hidden', 'submit', 'button', 'reset', 'image'].includes(type)) {
                            continue;
                        }
                        const name = (ctrl.getAttribute('name')
                            || ctrl.id
                            || ctrl.getAttribute('data-testid')
                            || '').trim();
                        if (!name) continue;
                        fields.push({
                            name,
                            type,
                            required: ctrl.hasAttribute('required') || ctrl.required === true,
                            minlength: parseIntAttr(ctrl, 'minlength'),
                            maxlength: parseIntAttr(ctrl, 'maxlength'),
                            min: ctrl.getAttribute('min'),
                            max: ctrl.getAttribute('max'),
                            pattern: ctrl.getAttribute('pattern'),
                            selector: derive(ctrl),
                        });
                    }
                    return {
                        selector: derive(form),
                        action: form.getAttribute('action'),
                        method: (form.getAttribute('method') || 'get').toLowerCase(),
                        fields,
                    };
                });

                const interactiveSelector = [
                    'a[href]',
                    'button',
                    'input[type="submit"]',
                    'input[type="button"]',
                    '[role="button"]',
                    '[role="link"]',
                    '[role="tab"]',
                    '[role="menuitem"]'
                ].join(', ');

                const elements = [];
                const seenSelectors = new Set();
                for (const el of document.querySelectorAll(interactiveSelector)) {
                    if (!isVisible(el)) continue;
                    const sel = derive(el);
                    if (!sel || seenSelectors.has(sel)) continue;
                    seenSelectors.add(sel);

                    const tag = el.tagName.toLowerCase();
                    const explicitRole = (el.getAttribute('role') || '').trim().toLowerCase();
                    let role = explicitRole;
                    if (!role) {
                        if (tag === 'a') role = 'link';
                        else if (tag === 'button' || tag === 'input') role = 'button';
                        else role = tag;
                    }

                    const text = (
                        el.innerText || el.textContent || el.value || ''
                    ).replace(/\\s+/g, ' ').trim();
                    const ariaLabel = el.getAttribute('aria-label');
                    const title = el.getAttribute('title');
                    const href = el.getAttribute('href');
                    const insideForm = Boolean(el.closest('form'));
                    const isSubmit = tag === 'button' && (
                        (el.getAttribute('type') || 'submit').toLowerCase() === 'submit'
                    ) && insideForm;
                    const inputSubmit = tag === 'input' && (
                        (el.getAttribute('type') || '').toLowerCase() === 'submit'
                    );

                    elements.push({
                        role,
                        text,
                        selector: sel,
                        aria_label: ariaLabel,
                        title,
                        href,
                        is_submit: isSubmit || inputSubmit,
                        tag,
                    });
                }

                return {
                    title: document.title || '',
                    forms,
                    elements,
                };
            }"""
        )
    )


class Crawler:
    """BFS + SPA Playwright crawler respecting origin allowlists and denylists."""

    def __init__(self, config: WebTestConfig) -> None:
        self.config = config
        self.allowed_origins = config.allowed_origins()

    def _safe_goto(self, page: Page, url: str) -> None:
        timeout = self.config.crawl.timeout_ms
        try:
            page.goto(url, wait_until=self.config.crawl.wait_until, timeout=timeout)
        except Exception:
            page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            try:
                page.wait_for_load_state("networkidle", timeout=min(3000, timeout))
            except Exception:
                page.wait_for_timeout(200)

    def _is_denylisted(self, page: Page, item: dict[str, Any]) -> bool:
        sel = item["selector"]
        matched_sel = element_matches_denylist_selectors(
            page, sel, self.config.crawl.denylist.selectors
        )
        return is_element_denylisted(
            denylist=self.config.crawl.denylist,
            text=item.get("text"),
            aria_label=item.get("aria_label"),
            title=item.get("title"),
            href=item.get("href"),
            matched_selector=matched_sel,
        )

    def _build_page_artifacts(
        self, page: Page, current_url: str, snapshot: dict[str, Any]
    ) -> tuple[PageModel, list[tuple[str, str]], list[dict[str, Any]]]:
        forms = [
            FormModel(
                selector=f["selector"],
                action=f.get("action"),
                method=f.get("method", "get"),
                fields=[FormField.model_validate(fld) for fld in f.get("fields", [])],
            )
            for f in snapshot.get("forms", [])
        ]

        elements: list[ElementModel] = []
        links: list[str] = []
        seen_links: set[str] = set()
        link_targets: list[tuple[str, str]] = []
        spa_probes: list[dict[str, Any]] = []

        for raw_el in snapshot.get("elements", []):
            if self._is_denylisted(page, raw_el):
                continue

            el_model = ElementModel(
                role=raw_el["role"],
                text=raw_el.get("text", ""),
                selector=raw_el["selector"],
                aria_label=raw_el.get("aria_label"),
                title=raw_el.get("title"),
                href=raw_el.get("href"),
            )
            elements.append(el_model)

            href = raw_el.get("href")
            if href and not href.startswith(("javascript:", "mailto:", "tel:")):
                resolved = normalize_url(urljoin(current_url, href))
                if (
                    is_url_allowed(resolved, self.allowed_origins)
                    and not matches_denylist_keyword(
                        resolved, self.config.crawl.denylist.keywords
                    )
                ):
                    if resolved not in seen_links:
                        seen_links.add(resolved)
                        links.append(resolved)
                    link_targets.append((raw_el["selector"], resolved))
                    if href.startswith("#"):
                        spa_probes.append(raw_el)
                continue

            if not raw_el.get("is_submit") and raw_el["role"] in {
                "button",
                "tab",
                "menuitem",
            }:
                spa_probes.append(raw_el)

        page_model = PageModel(
            url=current_url,
            title=snapshot.get("title", ""),
            forms=forms,
            elements=elements,
            links=links,
        )
        return page_model, link_targets, spa_probes

    def _merge_page_data(self, existing: PageModel, incoming: PageModel) -> PageModel:
        existing_form_sels = {f.selector for f in existing.forms}
        merged_forms = list(existing.forms) + [
            f for f in incoming.forms if f.selector not in existing_form_sels
        ]

        existing_el_sels = {e.selector for e in existing.elements}
        merged_elements = list(existing.elements) + [
            e for e in incoming.elements if e.selector not in existing_el_sels
        ]

        existing_links = set(existing.links)
        merged_links = list(existing.links) + [
            lnk for lnk in incoming.links if lnk not in existing_links
        ]

        return existing.model_copy(
            update={
                "forms": merged_forms,
                "elements": merged_elements,
                "links": merged_links,
            }
        )

    def crawl(self) -> AppModel:
        """Crawl the target app starting at base_url and return an AppModel."""
        start_url = normalize_url(self.config.base_url)
        queue: deque[tuple[str, int]] = deque([(start_url, 0)])
        queued_urls: set[str] = {start_url}
        visited: set[str] = set()
        pages_by_url: dict[str, PageModel] = {}
        transitions: list[TransitionModel] = []
        seen_transitions: set[tuple[str, str, str]] = set()

        def record_transition(from_url: str, action: str, to_url: str) -> None:
            key = (from_url, action, to_url)
            if key not in seen_transitions:
                seen_transitions.add(key)
                transitions.append(
                    TransitionModel(from_url=from_url, action=action, to_url=to_url)
                )

        browser_name = self.config.execution.browsers[0]

        with sync_playwright() as pw:
            browser_type = getattr(pw, browser_name)
            browser = browser_type.launch(headless=self.config.execution.headless)
            context = browser.new_context()
            page = context.new_page()

            try:
                authenticate(page, self.config)

                while queue and len(pages_by_url) < self.config.crawl.max_pages:
                    target_url, depth = queue.popleft()
                    if target_url in visited or depth > self.config.crawl.max_depth:
                        continue
                    if not is_url_allowed(target_url, self.allowed_origins):
                        continue
                    if matches_denylist_keyword(
                        target_url, self.config.crawl.denylist.keywords
                    ):
                        continue

                    try:
                        self._safe_goto(page, target_url)
                    except Exception:
                        visited.add(target_url)
                        continue

                    dismiss_overlays(page, self.config.crawl.denylist)
                    actual_url = normalize_url(page.url)
                    visited.add(target_url)
                    visited.add(actual_url)

                    if not is_url_allowed(actual_url, self.allowed_origins):
                        continue

                    snapshot = _extract_page_snapshot(page)
                    page_model, link_targets, spa_probes = self._build_page_artifacts(
                        page, actual_url, snapshot
                    )
                    if actual_url in pages_by_url:
                        pages_by_url[actual_url] = self._merge_page_data(
                            pages_by_url[actual_url], page_model
                        )
                    else:
                        pages_by_url[actual_url] = page_model

                    if depth < self.config.crawl.max_depth:
                        for sel, dest_url in link_targets:
                            record_transition(actual_url, f"click:{sel}", dest_url)
                            if dest_url not in visited and dest_url not in queued_urls:
                                queue.append((dest_url, depth + 1))
                                queued_urls.add(dest_url)

                        # Probe safe interactive elements for SPA hash/URL/DOM mutations.
                        for probe in spa_probes:
                            if len(pages_by_url) >= self.config.crawl.max_pages:
                                break
                            sel = probe["selector"]
                            if self._is_denylisted(page, probe):
                                continue
                            before_url = normalize_url(page.url)
                            before_sig = get_dom_signature(page)
                            try:
                                loc = page.locator(sel).first
                                if not loc.is_visible():
                                    continue
                                loc.click(timeout=2000)
                                try:
                                    page.wait_for_load_state("networkidle", timeout=1500)
                                except Exception:
                                    page.wait_for_timeout(150)
                            except Exception:
                                continue

                            dismiss_overlays(page, self.config.crawl.denylist)
                            after_url = normalize_url(page.url)
                            after_sig = get_dom_signature(page)

                            if (
                                after_url != before_url
                                and is_url_allowed(after_url, self.allowed_origins)
                                and not matches_denylist_keyword(
                                    after_url, self.config.crawl.denylist.keywords
                                )
                            ):
                                record_transition(before_url, f"click:{sel}", after_url)
                                if after_url not in visited and after_url not in queued_urls:
                                    queue.append((after_url, depth + 1))
                                    queued_urls.add(after_url)
                                # Restore page state before probing next element
                                try:
                                    self._safe_goto(page, actual_url)
                                    dismiss_overlays(page, self.config.crawl.denylist)
                                except Exception:
                                    break
                            elif after_sig != before_sig:
                                record_transition(before_url, f"click:{sel}", before_url)
                                mutated_snapshot = _extract_page_snapshot(page)
                                mutated_model, mutated_links, _ = self._build_page_artifacts(
                                    page, actual_url, mutated_snapshot
                                )
                                pages_by_url[actual_url] = self._merge_page_data(
                                    pages_by_url[actual_url], mutated_model
                                )
                                for m_sel, dest_url in mutated_links:
                                    record_transition(actual_url, f"click:{m_sel}", dest_url)
                                    if dest_url not in visited and dest_url not in queued_urls:
                                        queue.append((dest_url, depth + 1))
                                        queued_urls.add(dest_url)
            finally:
                context.close()
                browser.close()

        model_id = f"crawl-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
        return AppModel(
            model_id=model_id,
            base_url=self.config.base_url,
            pages=list(pages_by_url.values()),
            transitions=transitions,
        )

