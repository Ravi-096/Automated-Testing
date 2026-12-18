"""Live DOM inspection, selector derivation, overlay dismissal, and denylist checks."""

from __future__ import annotations

from urllib.parse import urldefrag, urljoin, urlparse

from playwright.sync_api import Page

from webtest.config import DenylistConfig, matches_denylist_keyword

# JavaScript executed inside the browser to derive a selector in strict priority order:
# 1. data-testid
# 2. id
# 3. name
# 4. role + accessible name
# 5. text
DERIVE_SELECTOR_JS = """
(el) => {
  if (!el || el.nodeType !== 1) return '';

  const escAttr = (val) => String(val).replace(/\\\\/g, '\\\\\\\\').replace(/"/g, '\\\\"');
  const isSimpleId = (id) => /^[A-Za-z_][A-Za-z0-9_-]*$/.test(id);

  const testId = el.getAttribute('data-testid');
  if (testId && testId.trim()) {
    return `[data-testid="${escAttr(testId.trim())}"]`;
  }

  if (el.id && el.id.trim()) {
    const id = el.id.trim();
    return isSimpleId(id) ? `#${id}` : `[id="${escAttr(id)}"]`;
  }

  const name = el.getAttribute('name');
  if (name && name.trim()) {
    const tag = el.tagName.toLowerCase();
    return `${tag}[name="${escAttr(name.trim())}"]`;
  }

  const implicitRole = () => {
    const explicit = el.getAttribute('role');
    if (explicit && explicit.trim()) return explicit.trim().toLowerCase();
    const tag = el.tagName.toLowerCase();
    if (tag === 'button') return 'button';
    if (tag === 'a' && el.hasAttribute('href')) return 'link';
    if (tag === 'input') {
      const type = (el.getAttribute('type') || 'text').toLowerCase();
      if (['button', 'submit', 'reset'].includes(type)) return 'button';
      if (type === 'checkbox') return 'checkbox';
      if (type === 'radio') return 'radio';
      return 'textbox';
    }
    if (tag === 'select') return 'combobox';
    if (tag === 'textarea') return 'textbox';
    return '';
  };

  const accessibleName = () => {
    const aria = el.getAttribute('aria-label');
    if (aria && aria.trim()) return aria.trim();
    if (el.id) {
      const lbl = document.querySelector(`label[for="${escAttr(el.id)}"]`);
      if (lbl && lbl.innerText && lbl.innerText.trim()) return lbl.innerText.trim();
    }
    const title = el.getAttribute('title');
    if (title && title.trim()) return title.trim();
    const val = (el.tagName.toLowerCase() === 'input' && el.value) ? el.value.trim() : '';
    if (val) return val;
    const txt = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
    return txt;
  };

  const role = implicitRole();
  const accName = accessibleName();
  if (role && accName) {
    return `role=${role}[name="${escAttr(accName.slice(0, 80))}"]`;
  }

  const rawText = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
  if (rawText) {
    return `text="${escAttr(rawText.slice(0, 80))}"`;
  }

  const tag = el.tagName.toLowerCase();
  const siblings = Array.from(el.parentElement ? el.parentElement.children : [el])
    .filter((sib) => sib.tagName === el.tagName);
  const idx = siblings.indexOf(el) + 1;
  return `${tag}:nth-of-type(${Math.max(idx, 1)})`;
}
"""

_DISMISS_LABELS = (
    "dismiss",
    "close",
    "accept",
    "agree",
    "got it",
    "ok",
    "skip",
    "no thanks",
    "understand",
    "×",
    "✕",
)


def normalize_url(url: str, base_url: str | None = None) -> str:
    """Normalize a URL while preserving SPA hash routes (e.g. /#/login)."""
    resolved = urljoin(base_url, url) if base_url else url
    parsed = urlparse(resolved)
    fragment = parsed.fragment
    if fragment.startswith("/") or fragment.startswith("!/"):
        return resolved
    clean_url, _ = urldefrag(resolved)
    return clean_url


def is_element_denylisted(
    *,
    denylist: DenylistConfig,
    text: str | None = None,
    aria_label: str | None = None,
    title: str | None = None,
    href: str | None = None,
    matched_selector: bool = False,
) -> bool:
    """Return True if an element matches any denylist selector or word-boundary keyword."""
    if matched_selector:
        return True
    for candidate in (text, aria_label, title, href):
        if matches_denylist_keyword(candidate, denylist.keywords):
            return True
    return False


def element_matches_denylist_selectors(
    page: Page, selector: str, denylist_selectors: list[str]
) -> bool:
    """Check in the live DOM whether the target element matches any denylist CSS selector."""
    if not denylist_selectors:
        return False
    try:
        loc = page.locator(selector).first
        if loc.count() == 0:
            return False
        return bool(
            loc.evaluate(
                """(el, selectors) => selectors.some((sel) => {
                    try { return el.matches(sel) || Boolean(el.closest(sel)); }
                    catch (e) { return false; }
                })""",
                denylist_selectors,
            )
        )
    except Exception:
        return False


def dismiss_overlays(page: Page, denylist: DenylistConfig) -> int:
    """Attempt to dismiss visible welcome banners, cookie consents, or modal overlays."""
    dismissed = 0
    overlay_candidates = page.evaluate(
        """(dismissWords) => {
            const containerSelectors = [
                '[role="dialog"]',
                '[aria-modal="true"]',
                '.modal',
                '.modal-backdrop',
                '.cookie-banner',
                '.welcome-banner',
                'mat-dialog-container',
                'cdk-overlay-container',
                '[class*="consent" i]',
                '[class*="banner" i]',
                '[id*="welcome" i]',
                '[id*="cookie" i]'
            ];

            const isVisible = (el) => {
                const style = window.getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden'
                    || parseFloat(style.opacity) === 0) {
                    return false;
                }
                const rect = el.getBoundingClientRect();
                return rect.width > 0 && rect.height > 0;
            };

            const derive = """
        + DERIVE_SELECTOR_JS
        + """;
            const seen = new Set();
            const results = [];

            for (const cSel of containerSelectors) {
                for (const container of document.querySelectorAll(cSel)) {
                    if (!isVisible(container)) continue;
                    const buttons = container.querySelectorAll('button, a, [role="button"]');
                    for (const btn of buttons) {
                        if (!isVisible(btn)) continue;
                        const text = (btn.innerText || btn.textContent || '').trim();
                        const aria = (btn.getAttribute('aria-label') || '').trim();
                        const title = (btn.getAttribute('title') || '').trim();
                        const href = btn.getAttribute('href') || '';
                        const combined = `${text} ${aria} ${title}`.toLowerCase();
                        if (!dismissWords.some((w) => combined.includes(w))) continue;
                        const sel = derive(btn);
                        if (!sel || seen.has(sel)) continue;
                        seen.add(sel);
                        results.push({
                            selector: sel,
                            text,
                            aria_label: aria || null,
                            title: title || null,
                            href: href || null
                        });
                    }
                }
            }
            return results;
        }""",
        list(_DISMISS_LABELS),
    )

    for item in overlay_candidates:
        sel = item["selector"]
        if is_element_denylisted(
            denylist=denylist,
            text=item.get("text"),
            aria_label=item.get("aria_label"),
            title=item.get("title"),
            href=item.get("href"),
            matched_selector=element_matches_denylist_selectors(
                page, sel, denylist.selectors
            ),
        ):
            continue
        try:
            loc = page.locator(sel).first
            if loc.is_visible():
                loc.click(timeout=2000)
                page.wait_for_timeout(150)
                dismissed += 1
        except Exception:
            continue

    return dismissed


def get_dom_signature(page: Page) -> str:
    """Compute a lightweight signature of the current visible DOM structure and text."""
    return str(
        page.evaluate(
            """() => {
                const body = document.body;
                if (!body) return '';
                const text = (body.innerText || '').replace(/\\s+/g, ' ').trim();
                const elemCount = body.querySelectorAll('*').length;
                const formCount = body.querySelectorAll('form').length;
                const linkCount = body.querySelectorAll('a[href]').length;
                const snippet = text.slice(0, 500);
                return `${elemCount}:${formCount}:${linkCount}:${snippet}:${text.length}`;
            }"""
        )
    )

