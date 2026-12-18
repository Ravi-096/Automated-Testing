"""Base class, plugin registry, shared form helpers, and deduplication for generators."""

from __future__ import annotations

import hashlib
import re
from abc import ABC, abstractmethod
from typing import ClassVar

from webtest.config import GeneratorName, WebTestConfig, matches_denylist_keyword
from webtest.model.schema import (
    AppModel,
    ElementModel,
    FormField,
    FormModel,
    PageModel,
    TestCase,
    TestStep,
)

_GENERATOR_REGISTRY: dict[str, type[BaseGenerator]] = {}

_SUBMIT_HINTS = ("submit", "send", "save", "login", "sign in", "register", "search", "go", "post")


def register_generator(cls: type[BaseGenerator]) -> type[BaseGenerator]:
    """Class decorator registering a generator plugin by its `name`."""
    name = getattr(cls, "name", "")
    if not name:
        raise ValueError(f"Generator class {cls.__name__} must define a non-empty `name`")
    _GENERATOR_REGISTRY[name] = cls
    return cls


class BaseGenerator(ABC):
    """Abstract base class for all TestCase generator plugins."""

    name: ClassVar[GeneratorName]

    @abstractmethod
    def generate(self, model: AppModel, config: WebTestConfig) -> list[TestCase]:
        """Generate TestCase instances from the discovered AppModel."""


def get_generator(name: str) -> BaseGenerator:
    """Instantiate a registered generator by plugin name."""
    if name not in _GENERATOR_REGISTRY:
        available = ", ".join(sorted(_GENERATOR_REGISTRY))
        raise KeyError(f"Unknown generator {name!r}. Registered: {available}")
    return _GENERATOR_REGISTRY[name]()


def list_registered_generators() -> list[str]:
    """Return sorted names of all registered generator plugins."""
    return sorted(_GENERATOR_REGISTRY.keys())


def make_case_id(prefix: str, *parts: str) -> str:
    """Create a readable, deterministic TestCase ID."""
    raw = "|".join([prefix, *parts])
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    slug_parts = [re.sub(r"[^a-z0-9]+", "-", p.lower()).strip("-") for p in parts if p]
    slug = "-".join(s for s in slug_parts if s)[:40].strip("-")
    return f"{prefix}-{slug}-{digest}" if slug else f"{prefix}-{digest}"


def is_text_like_field(field: FormField) -> bool:
    """Return True if the form field accepts free-form text via Playwright fill."""
    return field.type.lower() in {
        "text",
        "email",
        "password",
        "search",
        "tel",
        "url",
        "textarea",
    }


def valid_value_for_field(field: FormField) -> str:
    """Generate a valid baseline input value honoring field type and constraints."""
    ftype = field.type.lower()
    if ftype == "email":
        base = "tester@example.com"
        return base[: field.maxlength] if field.maxlength and field.maxlength < len(base) else base

    if ftype == "url":
        base = "https://example.com"
        return base[: field.maxlength] if field.maxlength and field.maxlength < len(base) else base

    if ftype in {"number", "range"}:
        low = _parse_float(field.min)
        high = _parse_float(field.max)
        if low is not None and high is not None and low <= high:
            if low.is_integer() and high.is_integer():
                return str((int(low) + int(high)) // 2)
            val = (low + high) / 2
            return str(int(val)) if val.is_integer() else f"{val:.2f}"
        if low is not None:
            return str(int(low)) if low.is_integer() else str(low)
        if high is not None:
            return str(int(high)) if high.is_integer() else str(high)
        return "25"

    if ftype == "tel":
        return "5550101234"

    if ftype == "date":
        return "2026-01-15"

    if ftype == "password":
        val = "ValidPass123!"
        if field.minlength and len(val) < field.minlength:
            val = val + ("a" * (field.minlength - len(val)))
        if field.maxlength and len(val) > field.maxlength:
            val = val[: field.maxlength]
        return val

    val = "Valid test input"
    if field.minlength and len(val) < field.minlength:
        val = val + ("x" * (field.minlength - len(val)))
    if field.maxlength and len(val) > field.maxlength:
        val = val[: max(1, field.maxlength)]
    return val


def _parse_float(raw: str | None) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def find_submit_element(page: PageModel, config: WebTestConfig) -> ElementModel | None:
    """Find a safe non-denylisted submit button element on the page."""
    buttons = [
        el
        for el in page.elements
        if el.role == "button"
        and not matches_denylist_keyword(el.text, config.crawl.denylist.keywords)
        and not matches_denylist_keyword(el.aria_label, config.crawl.denylist.keywords)
    ]
    for el in buttons:
        text_lower = (el.text or "").lower()
        if any(hint in text_lower for hint in _SUBMIT_HINTS):
            return el
    return buttons[0] if buttons else None


def build_submit_step(page: PageModel, form: FormModel, config: WebTestConfig) -> TestStep:
    """Build a submit step for a form using discovered buttons or Enter fallback."""
    submit_el = find_submit_element(page, config)
    if submit_el is not None:
        return TestStep(
            action="click",
            target=submit_el.selector,
            fallback_role=submit_el.role,
            fallback_name=submit_el.text or submit_el.aria_label,
        )
    if form.fields:
        return TestStep(action="press", target=form.fields[-1].selector, value="Enter")
    return TestStep(action="click", target=f"{form.selector} button[type='submit']")


def build_form_steps(
    page: PageModel,
    form: FormModel,
    config: WebTestConfig,
    overrides: dict[str, str | None] | None = None,
) -> list[TestStep]:
    """Construct goto + fill/click/select + submit steps for a form."""
    overrides = overrides or {}
    steps: list[TestStep] = [TestStep(action="goto", target=page.url)]

    for field in form.fields:
        if field.name in overrides:
            val = overrides[field.name]
            if val is None:
                continue
        else:
            val = valid_value_for_field(field)

        ftype = field.type.lower()
        if ftype in {"checkbox", "radio"}:
            steps.append(TestStep(action="click", target=field.selector))
        elif ftype == "select":
            steps.append(TestStep(action="select", target=field.selector, value=val))
        else:
            steps.append(
                TestStep(
                    action="fill",
                    target=field.selector,
                    value=val,
                    fallback_role="textbox",
                    fallback_name=field.name,
                )
            )

    steps.append(build_submit_step(page, form, config))
    return steps


def deduplicate_cases(cases: list[TestCase]) -> list[TestCase]:
    """Remove duplicate TestCases with identical technique, page, type, and step sequence."""
    seen: set[tuple[object, ...]] = set()
    unique: list[TestCase] = []
    for case in cases:
        sig = (
            case.technique,
            case.page,
            case.type,
            tuple((step.action, step.target, step.value) for step in case.steps),
        )
        if sig in seen:
            continue
        seen.add(sig)
        unique.append(case)
    return unique


def generate_test_suite(model: AppModel, config: WebTestConfig) -> list[TestCase]:
    """Run all enabled generators against an AppModel and return deduplicated TestCases."""
    all_cases: list[TestCase] = []
    for name in config.generators.enabled:
        generator = get_generator(name)
        all_cases.extend(generator.generate(model, config))
    return deduplicate_cases(all_cases)

