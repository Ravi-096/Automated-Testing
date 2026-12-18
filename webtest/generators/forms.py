"""Form test case generator (valid input, empty required, wrong formats)."""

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
from webtest.model.schema import AppModel, ExpectedOutcome, FormField, TestCase


def _wrong_format_value(field: FormField) -> str | None:
    ftype = field.type.lower()
    if ftype == "email":
        return "not-an-email"
    if ftype == "url":
        return "not-a-valid-url"
    if ftype in {"number", "range"}:
        return "-999999"
    if field.pattern:
        return "@@@invalid!!!"
    return None


@register_generator
class FormsGenerator(BaseGenerator):
    """Generates positive and negative test cases for discovered HTML/SPA forms."""

    name = "form"

    def generate(self, model: AppModel, config: WebTestConfig) -> list[TestCase]:
        cases: list[TestCase] = []

        for page in model.pages:
            page_slug = urlparse(page.url).path or "/"
            for form in page.forms:
                if not form.fields:
                    continue

                # 1. Positive valid submission
                cases.append(
                    TestCase(
                        id=make_case_id("form", page_slug, form.selector, "valid"),
                        technique="form",
                        title=f"Submit valid form {form.selector} on {page_slug}",
                        page=page.url,
                        type="positive",
                        severity="major",
                        steps=build_form_steps(page, form, config),
                        expected=ExpectedOutcome(no_console_errors=True),
                        target_form=form.selector,
                        target_fields=[f.name for f in form.fields],
                    )
                )

                # 2. Empty required field cases
                for field in form.fields:
                    if not field.required:
                        continue
                    override_val = "" if is_text_like_field(field) else None
                    cases.append(
                        TestCase(
                            id=make_case_id(
                                "form", page_slug, form.selector, field.name, "empty"
                            ),
                            technique="form",
                            title=(
                                f"Reject empty required field '{field.name}' "
                                f"in {form.selector} on {page_slug}"
                            ),
                            page=page.url,
                            type="negative",
                            severity="major",
                            steps=build_form_steps(
                                page, form, config, overrides={field.name: override_val}
                            ),
                            expected=ExpectedOutcome(
                                status_code=None,
                                url_unchanged=True,
                                validation_message_visible=True,
                                no_console_errors=True,
                            ),
                            target_form=form.selector,
                            target_fields=[field.name],
                        )
                    )

                # 3. Wrong format cases (email, number, url, pattern)
                for field in form.fields:
                    bad_val = _wrong_format_value(field)
                    if bad_val is None:
                        continue
                    cases.append(
                        TestCase(
                            id=make_case_id(
                                "form", page_slug, form.selector, field.name, "format"
                            ),
                            technique="form",
                            title=(
                                f"Reject invalid format for '{field.name}' "
                                f"({field.type}) in {form.selector} on {page_slug}"
                            ),
                            page=page.url,
                            type="negative",
                            severity="major",
                            steps=build_form_steps(
                                page, form, config, overrides={field.name: bad_val}
                            ),
                            expected=ExpectedOutcome(
                                status_code=None,
                                url_unchanged=True,
                                validation_message_visible=True,
                                no_console_errors=True,
                            ),
                            target_form=form.selector,
                            target_fields=[field.name],
                        )
                    )

        return cases

