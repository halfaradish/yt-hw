# AGENTS.md

This file is public project context for maintainers and coding agents.

## Ground rules

- Read `README.md`, `docs/architecture.md`, and the nearest module before editing.
- Keep the dependency direction enforced by `.importlinter`:
  `interfaces -> bootstrap -> adapters -> application -> domain`.
  Domain and application never import platform DTOs, HTTP clients or databases.
- Never hardcode course, classroom, school, SKU, leaf or problem IDs, cookies,
  tokens or answers from a real account. Those values only come from the logged-in
  session or local user configuration.
- Keep user-visible CLI copy in Chinese; machine-readable IDs, JSON keys and
  log event names in English.
- No network in the default test suite. Real-session tests must be marked `live`.
- Do not commit real homework, browser profiles, databases, answer sheets,
  credentials or other personal data.
- Preserve the safety invariants in `docs/architecture.md`; in particular, never
  auto-resubmit an ambiguous non-idempotent submission.

## Checks

```powershell
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest
uv run lint-imports
```
