# Architecture & Design Decisions

## 1. Parallelism via Multiprocessing
- Playwright's synchronous API binds greenlets/event loops per thread and is not thread-safe across shared contexts.
- The executor uses `multiprocessing` with one Playwright instance per worker process.
- Worker processes return serialized `RunResult` / `CaseResult` objects; only the parent coordinator writes to SQLite to avoid lock contention.

## 2. Live DOM Selector Derivation
- Selectors are never hardcoded in `config.yaml` (including auth form fields and submit buttons).
- During crawling and login, selectors are derived dynamically from the live DOM in priority order:
  1. `data-testid`
  2. `id`
  3. `name`
  4. `role` + accessible name
  5. visible `text`

## 3. Word-Boundary Denylist Matching
- Denylist keywords are matched with regex word boundaries (`\b<keyword>\b`), case-insensitively, against element `text`, `aria-label`, `title`, and `href`.
- Substring matching is intentionally avoided so benign labels (e.g., "display" containing "pay") are not skipped.

## 4. Negative Form Oracle & Retries
- `TestCase.expected.status_code` is optional; `validation_message_visible` and `url_unchanged` capture DOM/navigation expectations.
- Default oracle for negative form cases: stays on the same URL (`url_unchanged=True`), no 5xx responses, no uncaught JS errors.
- Retry count is configured once in `execution.retries` and consumed by the analyzer.

## 5. Missing Baseline Behavior
- If `gates.baseline_path` (`baseline.json`) does not exist during gate evaluation, the new-failure regression check is skipped and explicitly noted in the report instead of failing the gate.
- `webtest baseline update` snapshots the current run's failures into `baseline.json`.

