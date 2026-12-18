"""Boundary value test case generator (min/max/maxlength, overflow, unicode, whitespace)."""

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
from webtest.model.schema import AppModel, CaseType, ExpectedOutcome, FormField, TestCase


def _parse_num(raw: str | None) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _fmt_num(val: float) -> str:
    return str(int(val)) if val.is_integer() else f"{val:.2f}"


def _build_length_or_value_cases(field: FormField) -> list[tuple[str, str, CaseType, bool]]:
    """Return list of (label, value, case_type, url_unchanged) boundary vectors for a field."""
    vectors: list[tuple[str, str, CaseType, bool]] = []
    ftype = field.type.lower()

    if ftype in {"number", "range"}:
        low = _parse_num(field.min)
        high = _parse_num(field.max)
        if low is not None:
            vectors.append(("below-min", _fmt_num(low - 1), "negative", True))
            vectors.append(("exact-min", _fmt_num(low), "positive", False))
        if high is not None:
            vectors.append(("exact-max", _fmt_num(high), "positive", False))
            vectors.append(("above-max", _fmt_num(high + 1), "negative", True))
        return vectors

    if not is_text_like_field(field):
        return vectors

    if field.minlength is not None and field.minlength > 0:
        if field.minlength > 1:
            vectors.append(("below-minlen", "a" * (field.minlength - 1), "negative", True))
        vectors.append(("exact-minlen", "a" * field.minlength, "positive", False))

    if field.maxlength is not None and field.maxlength > 0:
        vectors.append(("exact-maxlen", "a" * field.maxlength, "positive", False))
        vectors.append(("overflow-maxlen", "a" * (field.maxlength + 25), "negative", True))
    else:
        vectors.append(("overflow-512", "A" * 512, "positive", False))

    if ftype in {"text", "search", "textarea"}:
        unicode_val = "Tëst Üñîçødé 日本語"
        if field.maxlength and len(unicode_val) > field.maxlength:
            unicode_val = unicode_val[: field.maxlength]
        vectors.append(("unicode", unicode_val, "positive", False))

    if field.required:
        vectors.append(("whitespace-only", "   ", "negative", True))

    return vectors


@register_generator
class BoundaryGenerator(BaseGenerator):
    """Generates boundary value and edge-case inputs for discovered form fields."""

    name = "boundary"

    def generate(self, model: AppModel, config: WebTestConfig) -> list[TestCase]:
        cases: list[TestCase] = []

        for page in model.pages:
            page_slug = urlparse(page.url).path or "/"
            for form in page.forms:
                if not form.fields:
                    continue
                for field in form.fields:
                    for label, val, case_type, url_unchanged in _build_length_or_value_cases(field):
                        expected = (
                            ExpectedOutcome(
                                status_code=None,
                                url_unchanged=True,
                                no_console_errors=True,
                            )
                            if url_unchanged
                            else ExpectedOutcome(no_console_errors=True)
                        )
                        cases.append(
                            TestCase(
                                id=make_case_id(
                                    "boundary", page_slug, form.selector, field.name, label
                                ),
                                technique="boundary",
                                title=(
                                    f"Boundary {label} for '{field.name}' "
                                    f"in {form.selector} on {page_slug}"
                                ),
                                page=page.url,
                                type=case_type,
                                severity="minor" if case_type == "positive" else "major",
                                steps=build_form_steps(
                                    page, form, config, overrides={field.name: val}
                                ),
                                expected=expected,
                                target_form=form.selector,
                                target_fields=[field.name],
                            )
                        )

        return cases

