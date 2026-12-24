# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- First local CLI for Yuketang objective homework: login, course selection,
  planning, decoding, pluggable solvers, guarded submission and reconciliation.
- Outline-hash font decoder with an independently generated Noto Sans SC index.
- SQLite append-only ledger, content-addressed evidence blobs, and last-chance
  confirmation workflow.
- Manual answer sheet solver and OpenAI-compatible multimodal solver with a
  versioned untrusted-data prompt.
- Read-only `sync` reconciliation and an append-only attempt/outcome ledger.
- `--json` output on every command and stable exit codes for held/unknown states.
- Phase 0 generic agent handoff for solvers without an API key: `agent next`
  exports a self-contained objective-task packet (sanitized `task.json`, prompt,
  answer template and local images), `agent submit` strictly validates the
  untrusted `answer.json` and only stores proposals, `agent list` inspects local
  tasks, and tasks expire when the problem set or fingerprints change or when the
  task's bounded TTL (`--expires-hours`, default 24 h) passes.
- Missing agent confidence is preserved as unknown (low-confidence gate) instead
  of defaulting to 1.0; hand-written manual sheets keep their old omission default
  while explicit `null` now also means unknown.
