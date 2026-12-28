# Changelog

All notable changes to `codex-collab` will be documented in this file.

## [1.0.5] - 2026-12-28

### Added
- **Default independent Gemini plan review & core-conclusion cross-validation**:
  - `build_task_prompt()` and `run_task()` now inject **`同时独立审查 Gemini 的方案，并对 Gemini 的核心结论做交叉验证（指出成立/存疑/反例）`** by default (`DEFAULT_PLAN_REVIEW = True`) across both initial and follow-up turns, and require an explicit 4th summary section reporting `成立 / 存疑 / 反例` with code/test evidence.
  - Added `planReview` boolean field to `run-task` JSON output, optional `--no-plan-review` CLI opt-out flag, and `CODEX_COLLAB_PLAN_REVIEW` environment variable support.
  - Updated `rules/AGENTS.md`, `skills/codex-collab/SKILL.md` prompt templates, `plugin.json`, and `README.md` so Antigravity provides Gemini's plan summary & core conclusions to Codex and audits cross-validation findings during closed-loop verification.

## [1.0.4] - 2026-12-19

### Fixed
- **Prevent `codex.exe` subprocess leak on initialization failure**: Wrapped `AppServerClient.__init__()` startup and `_initialize()` in exception cleanup (`self.close()`), made `close()` idempotent with fast termination/kill+reap on failed startup, and isolated per-attempt reader threads and buffers so hung subprocesses never linger or hold SQLite locks.
- **Rich diagnostic context on RPC timeouts**: `TimeoutError` in `AppServerClient._read_message()` and `request()` (as well as unexpected EOF `RuntimeError`) now includes waited duration, `codex_exe` path, child `pid`, process status (`running` / `exited(rc)`), and thread-safe `stderr` tail output.
- **Configurable startup timeout & clean-and-retry resilience**: Increased default `app-server` startup/initialize timeout from hardcoded `30s` (`20s` in `doctor`) to `60s` (`DEFAULT_STARTUP_TIMEOUT = 60.0`) with automatic cleanup-and-retry (`DEFAULT_STARTUP_RETRIES = 1`) to ride out transient SQLite WAL replay or `.sqlite-maintenance.lock` contention when VSCode and Codex Desktop run concurrently. Added `--startup-timeout` / `--startup-retries` CLI flags and `CODEX_COLLAB_STARTUP_TIMEOUT` / `CODEX_COLLAB_STARTUP_RETRIES` env vars.

## [1.0.3] - 2026-12-17

### Changed
- **Default Codex test-runner model & reasoning effort (`GPT-6.3-Astra` + `High`)**:
  - `codex_bridge.py` (`run-task`) now explicitly defaults to **`gpt-6.3-astra`** (`GPT-6.3-Astra`) and **`high`** (`高`) reasoning effort across `app-server` startup overrides (`-c model=... -c model_reasoning_effort=...`), `thread/start`, `thread/resume`, and `turn/start`, ensuring consistent behavior regardless of local `~/.codex/config.toml` settings.
  - Added `--model` CLI flag (env `CODEX_COLLAB_MODEL`) and friendly Chinese/English alias normalization (`"6.3 Astra"` -> `"gpt-6.3-astra"`, `"高"` -> `"high"`, `"超高"` -> `"xhigh"`, `"inherit"` -> defer to `config.toml`).
  - Enriched `run-task` output JSON with `model` and `reasoningEffort`, and `doctor` output with `defaultModel`, `defaultReasoningEffort`, and `defaultModelAvailable`.
  - Updated `rules/AGENTS.md`, `skills/codex-collab/SKILL.md`, and `README.md` templates to reflect `gpt-6.3-astra` + `high` defaults.

## [1.0.2] - 2026-12-16

### Added
- **Single-conversation continuity for derived test tasks (`--task-key` & automatic conversation binding)**:
  - Persists `(workspace, task_key / conversation / latest) -> threadId` bindings inside `<CODEX_HOME>/.antigravity-codex-collab-sessions.sqlite` (zero workspace pollution) **before** `turn/start`, ensuring even interrupted or timed-out runs stay bound to the same Codex thread on follow-up derived calls.
  - Added `--task-key <KEY>` (and `CODEX_COLLAB_TASK_KEY`), `--reuse-latest`, `--new-thread`, and `codex-bridge list-sessions [--workspace <DIR>]`.
  - Automatic fallback to ambient Antigravity conversation IDs (`ANTIGRAVITY_ROOT_CONVERSATION_ID` / `ANTIGRAVITY_CONVERSATION_ID`) so derived bug-fix regressions (`run-tests`), supplemental test rounds (`supplement-tests`), and subagent follow-ups stay in the same Codex conversation even if `--reuse-thread` is omitted.
  - Self-healing fallback when a previously bound thread was deleted in Codex Desktop (logs a non-fatal warning, starts a fresh thread, and updates the binding).
  - Enriched `run-task` JSON output with `threadReused`, `threadResolution`, and `taskKey`, and added follow-up continuity prompt framing when resuming an existing task thread.
- **Agent continuity rules**: Added Rule #5 in `rules/AGENTS.md` and Section `3.5` in `skills/codex-collab/SKILL.md` requiring all derived turns of a test task to share a single Codex conversation.

## [1.0.1] - 2026-12-16

### Fixed
- **Prevent premature interruption of long-running Codex test tasks**: Removed the hardcoded 600-second wall-clock cutoff in `AppServerClient.run_turn()` (`--timeout` now defaults to `0`, waiting until `turn/completed` as long as Codex remains active).
- **Structured timeout recovery**: Catch `TurnTimeoutError` inside `run_task()` and return structured JSON (`ok: false`, `exitCode: 124`, `turnStatus: "timedOut"`, preserving `threadId`, `filesChanged`, and `commandsExecuted`) instead of aborting with an unhandled traceback so callers can immediately resume via `--reuse-thread`.

### Changed
- **Activity-based idle watchdog (`--idle-timeout`)**: Added `--idle-timeout` (default `1800` seconds = 30 minutes of complete silence), automatically reset whenever any JSON-RPC event or streaming delta arrives from `codex app-server`.
- **Live progress heartbeats on `stderr` (`--quiet` to disable)**: Emit timestamped `[codex-bridge HH:MM:SS]` progress lines to `stderr` for commands, file changes, agent updates, and periodic waiting heartbeats while keeping `stdout` strictly pure JSON.
- **Hardened Agent waiting rules**: Updated `rules/AGENTS.md` and `skills/codex-collab/SKILL.md` to forbid killing or bypassing background `codex_bridge.py` tasks before natural completion.
- **Clean release builds**: Updated `scripts/build_packages.py` to prune older versioned archives in `releases/` before generating new artifacts.

## [1.0.0] - 2026-12-16

### Added
- **On-demand Antigravity Plugin (`#codex`)**: Trigger-gated rules (`rules/AGENTS.md`) and progressive-disclosure skill (`skills/codex-collab/SKILL.md`) with zero hardcoded machine paths.
- **Cross-Platform Codex Bridge (`codex_bridge.py` / `codex-bridge`)**:
  - Pure Python 3.10+ standard-library implementation supporting **Windows**, **macOS**, and **Linux**.
  - Interactive `codex app-server --stdio` JSON-RPC v2 workflow (`project/list`, `project/create`, `thread/start`, `thread/resume`, `thread/name/set`, `thread/metadata/update`, `turn/start`) so delegated test runs appear natively in Codex Desktop.
  - Exact project name and exact root-path matching to avoid matching parent/drive-root projects accidentally.
  - Automatic OS-specific Codex binary discovery, system proxy detection (Windows Registry & macOS `scutil --proxy` with `NO_PROXY` loopback guard), and Windows MXC sandbox enablement.
  - Read-only `doctor` diagnostic subcommand and `--version` flag.
- **Database Schema & RPC Fault Tolerance**:
  - Validates `.codex-global-state.sqlite` `settings(scope, key, value)` schema and JSON container types before syncing; gracefully degrades with non-fatal warnings if future Codex updates alter internal SQLite layouts.
  - Non-fatal handling for optional metadata RPCs (`thread/name/set`, `thread/metadata/update`).
- **Pre-Packaged Distribution Artifacts (`releases/`)**:
  - Offline plugin + installer archive (`codex-collab-plugin-v1.0.0.zip`), standalone executable zipapp (`codex-bridge.pyz`), universal Python wheel (`codex_collab-1.0.0-py3-none-any.whl`), source tarball (`codex_collab-1.0.0.tar.gz`), and `SHA256SUMS.txt`.

### Compatibility Matrix
- **Python**: `>= 3.10` (standard library only, no third-party dependencies).
- **OpenAI Codex CLI / Desktop**: Verified on `0.177.x` – `0.178.x` (`app-server --stdio` experimental JSON-RPC v2).
- **Operating Systems**: Windows 10/11, macOS (Apple Silicon & Intel), Linux.
