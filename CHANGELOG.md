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
- `yt-hw questions --json`: GET-refreshed Open objective questions with stems,
  options, local image paths, fingerprints and remaining attempts; no proposals
  or submissions are created.
- `--solver agent`: stateless strict answer sheet for an Agent window that
  drives the CLI itself. Fingerprint-bound answers, per-question failures,
  explicit/unknown confidence handling and refusals, reusing every existing
  policy and submission gate.
- `skills/yt-hw-homework/SKILL.md` and its CLI contract reference: a portable
  Agent Skills workflow for OpenCode / DSH-style agent windows, with no task
  store, vendor driver or provider-specific API.
- The Agent skill is bundled in wheels as well as sdists, and can be located
  or exported offline with `yt-hw skill path` and
  `yt-hw skill export <skills-dir>` (existing targets are never overwritten).

### Fixed

- Documented the existing distinction between run-level `errors` and
  per-question `FAILED`/`REFUSED` proposals (`kind=skipped` / `not_ready`,
  which do not change the exit code). `RunAction` now carries
  `proposal_status`, `failure_reason` and `validation_issues`, and the run
  summary reports skipped/unsubmitted counts so an `exit 0` cannot hide
  unsent questions.
- README install instructions now point at the real GitHub repository and
  show how to put the `yt-hw` console script on PATH with `uv tool install`
  or `pipx`, matching the bare `yt-hw` calls used by the Agent skill.
