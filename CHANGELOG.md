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
- Read-only course-library domain (M1/M2): `yt-hw library sync` refreshes the
  current dynamic course sign and chapter tree via GET, preserves groups and
  unknown/variable node fields, archives attachment materials and `studentCards`
  originals, and records typed resources with explicit ready/failed/deferred
  status. It has a separate GET-only gateway with no submission surface.
- Bounded public-resource archiving: pooled cookie-free HTTP client, role-scoped
  HTTPS host allowlists validated on every redirect, streamed size limits,
  global per-sync byte/resource budgets, atomic content-addressed blobs and
  reuse across signed-URL churn. Embedded course media is deferred to M4 and
  never fetched as a video; temporary signed URLs are excluded from persisted
  records and outputs.
- Offline `library list`, `extract`, `search` and `export`: PPTX DrawingML text
  by presentation order, bounded best-effort legacy PPT compound-file extraction,
  recursive online-card text with page locators, substring search, and fresh-
  directory exports with manifest, originals, page covers/images, readable
  `text.md`/`slides.json`, hash-verified paths and no remote URLs. Offline
  commands never launch Chrome.
- SQLite schema v2 (forward migration from v1 preserving existing tables/data)
  adds `library_courses`, `library_chapters`, `library_nodes`,
  `library_materials`, `library_assets`, `library_documents` and
  `library_syncs`. Newly fetched assets/content invalidate stale derived text.
- Bundled `yt-hw-library` Agent skill, exportable with
  `yt-hw skill path --name yt-hw-library` /
  `yt-hw skill export <skills-dir> --name yt-hw-library`; the default skill
  remains `yt-hw-homework`. README, architecture, development guide and
  ADR 0005 document the read-only boundaries and verification.
- `YT_HW_LIBRARY_*` limits for per-file bytes, per-sync bytes/resources and
  HTTP timeout, with strict validation.
- Read-only traditional-exercise archive (M3): `library sync` fetches each
  `leaf_type=6` exercise list with a GET-only request, stores the raw response
  as a content-addressed blob, and classifies official answer evidence by
  explicit problem type, revealed state and attempt counts. `user.answer` /
  `user.answers` are the only official fields; `my_answer` / `my_answers` stay
  in separate personal history. Correct keys, exhausted-and-revealed keys,
  explicit missing/unsupported statuses and malformed payloads are distinct.
  The observed `count=-1` unlimited-attempt marker maps to `max_attempts=null`
  and cannot prove finite quota exhaustion.
- Offline `library practice` and `library review` commands: list archived
  exercises, filter by exercise/type/keyword/only-with-key, and show official
  keys separately from personal history. Keyword lookup excludes personal
  attempts. Neither command launches Chrome or exposes a submit path.
- SQLite schema v3 forward migration adds `library_exercises`,
  `library_exercise_problems` and append-only `library_answer_evidence`
  (UPDATE/DELETE rejected by triggers), retaining v1/v2 data. Evidence IDs bind
  exercise/problem/status/key/extractor version; personal-history-only changes
  or resyncs do not rewrite existing evidence.
- `library export` now writes `practice/review.json` and `practice/review.md`
  when archived exercises exist, with a `manifest.practice` reference. Official
  keys and `attempt_history` are separate fields; raw practice responses,
  signed URLs, legacy-exam keys and embedded-card answers are not exported.
  Bounded HTML previews replace encrypted-font spans with `[动态字体]` and
  images with `[图片]` without downloading/decoding them in M3.
- Synthetic M3 rule/fixture/parser/repository/service/CLI tests, updated
  `yt-hw-library` skill contract, README, architecture/development docs and
  ADR 0006. Legacy exams remain explicitly out of scope pending a separate ADR
  and authorization boundary.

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
