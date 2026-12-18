"""Non-destructive input sanitization and error-resilience test case generator."""

from __future__ import annotations

from urllib.parse import urlparse

from webtest.config import WebTestConfig
from webtest.generators.base import (
    BaseGenerator,
    build_form_steps,
    is_text_like_field,
    make_case_id,
    register_generator,
)
from webtest.model.schema import AppModel, ExpectedOutcome, TestCase

# Safe, non-destructive probe strings used purely to verify sanitization and 5xx resilience.
_SAFE_PROBES: list[tuple[str, str, str | None]] = [
    ("xss-reflection", '<span data-webtest-xss="1">wt_xss_probe</span>', None),
    ("sql-metachar", "test' OR '1'='1; --", "SQL syntax"),
    ("path-traversal", "../../etc/passwd", "root:x:0:0:"),
]


@register_generator
class SecurityGenerator(BaseGenerator):
    """Generates safe, non-destructive sanitization and server-resilience tests."""

    name = "security"

    def generate(self, model: AppModel, config: WebTestConfig) -> list[TestCase]:
        cases: list[TestCase] = []

        for page in model.pages:
            page_slug = urlparse(page.url).path or "/"
            for form in page.forms:
                if not form.fields:
                    continue
                for field in form.fields:
                    if not is_text_like_field(field) or field.type.lower() == "password":
                        continue
                    for probe_name, payload, forbidden_text in _SAFE_PROBES:
                        cases.append(
                            TestCase(
                                id=make_case_id(
                                    "security", page_slug, form.selector, field.name, probe_name
                                ),
                                technique="security",
                                title=(
                                    f"Sanitize {probe_name} input in '{field.name}' "
                                    f"on {page_slug}"
                                ),
                                page=page.url,
                                type="negative",
                                severity="critical",
                                steps=build_form_steps(
                                    page, form, config, overrides={field.name: payload}
                                ),
                                expected=ExpectedOutcome(
                                    status_code=None,
                                    not_visible_text=forbidden_text,
                                    no_console_errors=True,
                                ),
                                target_form=form.selector,
                                target_fields=[field.name],
                            )
                        )

        return cases

