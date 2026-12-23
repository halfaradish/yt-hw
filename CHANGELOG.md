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
