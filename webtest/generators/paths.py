"""Model-based graph walk generator covering every transition edge at least once."""

from __future__ import annotations

from collections import defaultdict
from urllib.parse import urlparse

from webtest.config import WebTestConfig, matches_denylist_keyword
from webtest.generators.base import BaseGenerator, make_case_id, register_generator
from webtest.model.schema import (
    AppModel,
    ElementModel,
    ExpectedOutcome,
    PageModel,
    TestCase,
    TestStep,
    TransitionModel,
)


def _transition_key(tr: TransitionModel) -> str:
    return f"{tr.from_url} -> {tr.to_url} [{tr.action}]"


def _parse_action(action: str) -> tuple[str, str]:
    if ":" in action:
        verb, target = action.split(":", 1)
        if verb in {"goto", "fill", "click", "select", "press"}:
            return verb, target
    return "click", action


def _find_element_fallback(
    page_by_url: dict[str, PageModel], url: str, selector: str
) -> ElementModel | None:
    page = page_by_url.get(url)
    if page is None:
        return None
    for el in page.elements:
        if el.selector == selector:
            return el
    return None


@register_generator
class PathsGenerator(BaseGenerator):
    """Walks the AppModel transition graph so every discovered edge is exercised."""

    name = "path"

    def generate(self, model: AppModel, config: WebTestConfig) -> list[TestCase]:
        cases: list[TestCase] = []
        page_by_url = {p.url: p for p in model.pages}

        safe_transitions = [
            tr
            for tr in model.transitions
            if not matches_denylist_keyword(tr.to_url, config.crawl.denylist.keywords)
            and not matches_denylist_keyword(tr.action, config.crawl.denylist.keywords)
        ]

        outgoing: dict[str, list[TransitionModel]] = defaultdict(list)
        for tr in safe_transitions:
            outgoing[tr.from_url].append(tr)

        uncovered: set[tuple[str, str, str]] = {
            (tr.from_url, tr.action, tr.to_url) for tr in safe_transitions
        }
        covered_pages: set[str] = set()

        def build_step_for_transition(tr: TransitionModel) -> TestStep:
            verb, target = _parse_action(tr.action)
            el = _find_element_fallback(page_by_url, tr.from_url, target)
            return TestStep(
                action=verb,  # type: ignore[arg-type]
                target=target,
                fallback_role=el.role if el else None,
                fallback_name=(el.text or el.aria_label) if el else None,
            )

        # Prefer starting walks from base_url, then any remaining node with uncovered edges.
        ordered_starts = sorted(
            outgoing.keys(),
            key=lambda u: (0 if u.rstrip("/") == model.base_url.rstrip("/") else 1, u),
        )

        walk_index = 0
        for start_node in ordered_starts:
            while any(
                (tr.from_url, tr.action, tr.to_url) in uncovered
                for tr in outgoing[start_node]
            ):
                walk_index += 1
                current = start_node
                steps: list[TestStep] = [TestStep(action="goto", target=current)]
                walk_edges: list[TransitionModel] = []
                covered_pages.add(current)

                while True:
                    next_tr = next(
                        (
                            tr
                            for tr in outgoing.get(current, [])
                            if (tr.from_url, tr.action, tr.to_url) in uncovered
                        ),
                        None,
                    )
                    if next_tr is None:
                        break
                    uncovered.remove((next_tr.from_url, next_tr.action, next_tr.to_url))
                    steps.append(build_step_for_transition(next_tr))
                    walk_edges.append(next_tr)
                    covered_pages.add(next_tr.to_url)
                    current = next_tr.to_url
                    # Cap individual walk length so one broken route doesn't mask many others.
                    if len(walk_edges) >= 5:
                        break

                final_url = walk_edges[-1].to_url
                edge_keys = [_transition_key(e) for e in walk_edges]
                slug = urlparse(final_url).path or "/"
                cases.append(
                    TestCase(
                        id=make_case_id("path", f"walk-{walk_index}", slug),
                        technique="path",
                        title=f"Navigation walk #{walk_index} ending at {final_url}",
                        page=start_node,
                        type="positive",
                        severity="major",
                        steps=steps,
                        expected=ExpectedOutcome(
                            url=final_url if final_url != start_node else None,
                            no_console_errors=True,
                        ),
                        target_transition=" ; ".join(edge_keys),
                    )
                )

        # Ensure isolated pages (not covered by any transition) still get a smoke visit.
        for page in model.pages:
            if page.url in covered_pages:
                continue
            slug = urlparse(page.url).path or "/"
            cases.append(
                TestCase(
                    id=make_case_id("path", "visit", slug),
                    technique="path",
                    title=f"Smoke visit {page.url}",
                    page=page.url,
                    type="positive",
                    severity="minor",
                    steps=[TestStep(action="goto", target=page.url)],
                    expected=ExpectedOutcome(url=page.url, no_console_errors=True),
                )
            )

        return cases

