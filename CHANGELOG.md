# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Browser auto-detection and resilient startup (ADR 0010):
  `YT_HW_BROWSER_CHANNEL` now defaults to `auto`, resolving in order
  installed Chrome → Edge → system Chromium → Playwright-bundled Chromium and
  failing with actionable install/channel hints; explicit `chrome`/`msedge`
  only use the installed browser and `chromium` only uses the bundled build.
  `login` and `free open` check for a visible Linux desktop
  (`DISPLAY`/`WAYLAND_DISPLAY`) before launching; unwritable `YT_HW_HOME` now
  fails fast with a `YT_HW_HOME` hint, and `doctor` gained additive fields
  (`state_dir_writable`, `state_dir_error`, `browser_channel_requested`,
  `browser_channel_resolved`, `browser_executable`, `browser_version`,
  `playwright_chromium_available`, `playwright_chromium_path`, `display`,
  `wayland_display`, `profile_lock`) plus an unwritable-home report; visible
  user copy and the shared-profile lock hint now say "浏览器", and README,
  CLI/architecture/development/free-mode docs and skills describe fallback
  order, explicit channels and desktop prerequisites.
- Free-mode navigation, readiness and targeting improvements: element refs
  are allocated monotonically per session and stale refs fail immediately;
  `free click --text` clicks a visible-text/clickable-name target;
  `free wait --ready` waits for `document.readyState` complete with no visible
  loading overlay; `snapshot` adds `ready`/`ready_state`/`document_state`/
  `loading`/`ready_hint`/`canvas_count`/`canvas_detected`/`canvas_hint` and,
  with `--grep`, `text_hits`/`grep_hint`; actions return `url_before`/
  `url_after`/`navigated`/`page_changed`/`new_tabs`/`active_tab`/
  `active_tab_id`/`active_frame_id`/`frame_count` plus
  `frame_reset`/`frame_navigated`/`refs_hint`; `frames` reports `depth` and
  `frame` accepts a unique name/URL fragment; CLI snapshot rendering and the
  free-mode docs/skill contract were updated.
- CI and Linux smoke coverage: `.github/workflows/ci.yml` runs
  ruff format/check, mypy, import-linter and pytest on
  ubuntu/windows/macos × Python 3.12/3.13 with `uv sync --locked`, plus a
  Linux job that installs Playwright Chromium and runs the offline
  `scripts/linux-smoke.sh` and real-browser tests under `xvfb-run`.
  `scripts/linux-smoke.sh` uses temporary directories and a local fixture
  only; it checks `doctor --json` (writable/explicit-chromium/read-only
  home), structured unwritable-home failures and a driver-level snapshot.
- Free mode discovery: the `yt-hw-free` skill can now be loaded to assess a task
  when default CLI/library commands cannot cover real-time page work. The Agent
  may proactively explain free mode and its risks (no policy gate/confirmation/
  reconciliation, direct actions, shared login profile, human-run verification)
  and ask for explicit authorization; it must not open a session or operate
  pages before the user clearly agrees. README and docs aligned.
- Free mode M3/M4 plus follow-up fixes:
  `snapshot` now accepts `--selector`, `--grep`, `--max-chars` and
  `--max-elements` (echoed in `filters`, counted by `grep_matches`, with
  selector/grep only hashed in the journal); it also exposes
  `frame_visible`/`frame_in_viewport` and visible-only `needs_human` /
  `attention` signals (verification, login, risk control) with a pause hint.
  Pointer-clickable card bodies are now separate `clickable` refs even when
  they contain small controls; anonymous controls no longer borrow a whole
  card's text when their ancestor is a clickable candidate or contains other
  candidates, and menu triggers are reported as `菜单` with
  `role: "button"` and `haspopup: true`. Top-level URL changes from inside a
  nested frame reset the active frame to `f0` and add
  `frame_reset`/`frame_reset_hint`; skill, CLI contract and docs updated.
- Free mode M1/M2 snapshot and navigation improvements:
  `snapshot` now recognizes text-bearing `cursor:pointer` containers (for
  example course cards and role-less tabs) as `clickable` elements, labels
  anonymous icon buttons from their nearest visible ancestor text when that
  ancestor is not itself clickable, and
  reports `selected`/`expanded` ARIA state; it also carries `tab_id`,
  `frame_id`, `frame_url` and `frame_count`, with a `frames_hint` when iframes
  exist. Added `yt-hw free tabs|tab` (session tab registry `t1`…, explicit
  switching, `new_tabs`/`new_tabs_hint` on responses that discover new pages)
  and `yt-hw free frames|frame` (active frame targeting for snapshot/eval/ref
  actions, `f0` main plus iframe metadata including `in_viewport`/`visible`).
  New tabs and iframes are surfaced explicitly but never auto-switch or
  auto-dump; frame/tab switches are journaled as summaries. Original primitives
  remain backward compatible.
- Free mode MVP (ADR 0008): a separate page-execution plane.
  `yt-hw free open|close|status` manages a visible Chrome session that reuses
  the default login profile (`YT_HW_HOME/chrome-profile`, revised by ADR 0009)
  instead of creating a second `free-profile`; `snapshot`, `shot`, `click`,
  `fill`, `type`, `press`, `scroll`, `wait`, `goto` and `eval` are generic page
  primitives with JSON envelopes; the broker is a single-threaded loopback
  control server with a per-session token. Every driver call is appended to
  `YT_HW_HOME/free/sessions/<id>/journal.jsonl` with content digests instead of
  typed text/eval source and with query-free URLs; screenshots are
  content-addressed inside the session directory. Free mode has **no** policy
  gate, confirmation, attempt ledger, retry or automatic reconciliation and
  never writes the default `state.db`; an import-linter contract forbids it from
  importing the application layer or policy rules. Both modes now acquire a
  cross-process `chrome-profile.lock` in `BrowserSession`; a live owner produces
  an actionable `ProfileInUseError`/`FreeModeError` conflict hint in either
  direction, stale locks are reclaimed by PID liveness, and default/free cannot
  drive the shared profile at the same time. Added the bundled `yt-hw-free`
  skill + CLI contract and [docs/free-mode.md](docs/free-mode.md) (ADR 0009
  records the shared-login decision and accepted trade-offs). The draft ADR 0008
  design is now implemented; the old `free-profile/` directory is no longer
  used.
- P0 subjective read-only preparation: `yt-hw subjective questions --json` lists
  open subjective questions with `allow_results`, resolved stem links, local
  images, fingerprint and remaining attempts, without creating proposals or
  submissions.
- `yt-hw subjective preview --answers FILE`: validates a fingerprint-bound local
  answer sheet (plain text, sanitized HTML and local attachments), computes an
  answer hash and writes a self-contained HTML preview under `previews/`.
  No upload, proposal, confirmation or submission is created.
- P1 subjective proposal/approval/single-submit workflow:
  `yt-hw subjective propose --solver agent|manual --answers FILE` snapshots
  attachments into immutable blobs and writes a READY `kind=subjective`
  `AnswerProposal` with a fingerprint-bound `answer_hash`;
  `yt-hw subjective list` is offline; `yt-hw subjective approve ID` is an
  interactive **user** action that records only a hash-bound `Confirmation`;
  `yt-hw subjective submit ID` re-GETs state, pre-writes the attempt, POSTs
  once, and reconciles into `submitted`/`graded`/`not_applied`/`unknown`.
  Ambiguous POST results are never retried; `sync` reconciles them read-only.
- P2 OSS attachment upload: decrypts the short-lived exercise attachment STS
  token, uploads confirmed blobs with a minimal OSS PutObject signer (no browser
  cookies), builds the web client's `oSubject.attachments.filelist` shape and
  submits the subjective `problem_apply` answer object. Added `cryptography`.
- Subjective snapshots retain `status`, `submit_time`, `my_answer.content` and
  attachment `filelist`; new `submitted`/`graded` statuses avoid treating
  `is_right` as a grade for subjective questions.

### Fixed

- Subjective `problem_apply` now nests `content`, `time` and `oSubject` under
  the top-level `answer` object like the web client. The previous flattened
  body made Yuketang return HTTP 500 after a successful attachment upload.
  Added contract and unit regressions, including attachment-only submissions
  with empty text.

### Changed

- After showing the exact proposal summary and risks and receiving the user's
  explicit final authorization, an Agent may now run
  `yt-hw subjective approve <id> --yes --json` and
  `yt-hw subjective submit <id> --json`. The bundled `yt-hw-homework` skill,
  README and docs describe this authorized workflow. There is still no auto
  mode; interactive confirmation remains the default and `--yes` without the
  user's authorization is forbidden.
- Added explicit `yt-hw sync --release <attempt_id> [--yes] [--json]` for
  user-verified subjective `unknown` attempts that are still `open` and were
  not accepted with a 2xx response. It re-GETs first, records `not_applied`
  with a manual-review note when appropriate, never resends, and leaves
  automatic `sync` reconciliation conservative. `Outcome` gained an optional
  `note` field for manual reconciliation audit.

## [0.2.0] - 2026-12-25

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
- v0.2 review loop: exercise `data.font` TTFs and stem/option images are planned
  from memory-only source URLs, fetched through the shared cookie-free,
  role-allowlisted, budgeted public-resource downloader, and archived as
  content-addressed blobs (schema/tables keep only host, fingerprint, status and
  blob metadata). Archived fonts decode `xuetangx-com-encrypted-font` spans in
  stems and options; missing/undecodable fonts or unavailable images fail closed
  to explicit placeholders and error codes. `LIBRARY_EXERCISE_VERSION` bumps to
  `library-exercises-v2`; `library review` reports decoded text/image status and
  `library export` copies ready exercise images into `practice/media/` with
  relative links and no signed URLs.
- Offline active recall: `library recall` returns only due, keyed questions with
  no official key or personal history; `--review-id ... --answer ...` grades
  locally against archived official alternatives (judgement aliases, option
  text/keys, ordered blanks, observed case-sensitivity) and appends deterministic
  spaced-repetition attempts (wrong: 10 min retry; correct streak: 1/3/7/14/30/
  60/90 days). `--reveal` explicitly shows the official evidence without logging
  an attempt. `library history` exposes immutable observation snapshots and
  recall attempts; `--wrong-only` filters both. All state lives in dedicated
  `library_recall_attempts` tables, never homework attempts/proposals or submit
  paths.
- SQLite schema v4 forward migration (v3 data preserved): adds decoded text/
  image-reference columns to current exercise problems plus
  `library_exercise_assets`, append-only `library_exercise_snapshots` and
  append-only `library_recall_attempts` (triggers reject UPDATE/DELETE).
  Snapshots are deterministic semantic observations: unchanged resyncs do not
  duplicate, while personal-history/status changes append a new snapshot and
  keep prior observations intact.
- Synthetic v0.2 parser/rules/repository/migration/service/CLI tests cover font
  decoding and fail-closed markers, image download isolation/retry, shared
  budgets, URL-secret absence across DB/blobs/reports/exports, append-only
  guards, recall grading/scheduling, hidden-answer queue output and immutable
  wrong-question history. Updated README, library/CLI/architecture/development
  docs, the bundled `yt-hw-library` skill contract, and ADR 0007.
- Observed exercise-font URLs rotate an opaque filename token on each response
  and can pair with a different glyph mapping/ciphertext. Exercise font identity
  remains the complete URL fingerprint: changed URLs are fetched and decoded
  with that response's font rather than reusing a cached font by host/role.
  Read-only validation showed that reusing an old font can silently produce
  valid-looking wrong text, so reuse is limited to identical source
  fingerprints. `reused_assets` now counts both material and practice resources,
  matching the combined `downloaded_assets`/`downloaded_bytes` accounting.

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
