# Gnopilot — Phase 2 Roadmap (Post-v1)

Items here do not block the first public Gnopilot release (Hermes + Antigravity over native ACP). Each track is independent and can be implemented and shipped in its own PRs once v1 is validated.

## 1. Claude Code Integration (Unmodified CLI)

Follow T3 Code’s unmodified-CLI route so Gnopilot never collects, stores, or relays `claude.ai` credentials or OAuth tokens.

- **Binary & Sign-in**
  - Invoke the user’s locally installed, unmodified `claude` CLI directly (discovered on `PATH` and `~/.local/bin`, never bundled).
  - Delegate authentication to `claude auth login` (preserving both **Claude subscription** and **Anthropic Console** options) and `claude auth status --json`.
  - Support multiple isolated accounts via `CLAUDE_CONFIG_DIR` (never overriding `HOME`, so system keychains stay intact).
  - Never collect API keys in launcher UI fields, never proxy OAuth callbacks, and never hide/restrict official sign-in methods.
- **Transport (`claude_stream.py`)**
  - Implement a lightweight stream-JSON translator matching Gnopilot’s `backend.py` event contract (`ready`, `thinking`, `text`, `tool`, `approval`, `replay`, `done`, `error`, `catalog`).
  - Map Claude’s models, thinking/effort levels, and modes (`default`, `accept-edits`, `plan`) into the same `Status.config_options` used by the inline composer popover.
  - Keep session history metadata-only in `history-v1.sqlite3` keyed by `(instance, sessionId)` (Claude retains its own transcripts).
- **Acceptance tests**
  - Scripted fake `claude` stream-JSON contract suite covering basic turn, multi-turn, tool approval/denial, cancellation mid-turn, usage-limit error, signed-out recovery, model/effort switching, and `CLAUDE_CONFIG_DIR` isolation.

## 2. Codex Integration (Unmodified CLI)

Use the official unmodified `codex` CLI and avoid any managed OAuth token broker.

- **Binary & Sign-in**
  - Invoke the user’s locally installed `codex` binary; delegate authentication strictly to `codex login` (browser OAuth, device code, or user-configured API key inside `CODEX_HOME`).
  - Support multiple accounts via `CODEX_HOME` isolation.
  - **Explicitly exclude** any launcher-managed ChatGPT OAuth token broker (`CodexManagedProvider` pattern)—Gnopilot must never hold OpenAI OAuth tokens.
- **Transport**
  - Evaluate `codex app-server` vs. a pinned `codex-acp` adapter (if using an npm adapter, detect Node and install pinned exact versions with checksum verification under `$XDG_DATA_HOME/gnopilot/agents/codex/<version>/` only on explicit user action).
  - Map models, reasoning effort (`low` / `medium` / `high` / `xhigh`), and approval modes into `Status.config_options` for the inline popover.
- **Acceptance tests**
  - Contract suite covering turn lifecycle, streaming, reasoning/thinking status, permission allow/deny/cancel, mid-turn disconnect (unknown outcome, no auto-retry), and history isolation alongside Hermes and Antigravity.

## 3. Additional ACP Agents & "Add Agent" Page

- Support registering custom local ACP commands (`path` + literal `args`, no shell evaluation) and optional pinned ACP registry adapters.
- Per-instance non-secret environment additions only (allowlisted; never store credentials in Gnopilot config).
- Require every registered driver to pass the shared ACP contract test suite.

## 4. Studio & Interactive Cards Refinements

- Retire legacy Hermes `generative-ui` skill auto-install once display-only MCP + upgraded builds pass Phase 6.4 (always preserving user-edited skills).
- Expand native `launcher_display` visuals and built-in Studio players (diagrams, plots, step walkthroughs) while keeping the strict ephemeral WebKit + bubblewrap sandbox.

## 5. Remaining UI/UX Backlog

Deferred low-priority polish from [uiux_plan.md](uiux_plan.md#3-prioritized-improvement-roadmap):
- `Tab` command completion, `Page_Up`/`Page_Down` row jumps, matched-substring highlighting, and truncation hint in `/find` palette.
- Additional accessibility refinements discovered during Phase 6.3 AT-SPI / screen-reader testing and Phase 6.5 usability studies.
- RPM packaging spec (`.spec` + COPR/artifact build) alongside the per-user release archive (`trials/release.py`).
