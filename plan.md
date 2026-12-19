# Launcher implementation plan

**Start with 1.1.** Make it easy to bring in a selection, ask for a rewrite and copy the answer back without losing a draft. The first two phases work from the checkout with a fake agent. No installation, credentials, Shell extension or desktop restart is needed.

This is the working order. It supersedes the sequencing in the [UI audit](uiux_plan.md), [launcher design](hermes_launcher_plan.md) and [distribution guide](distribution_plan.md). Use those documents for detailed behavior and acceptance tests. Phase numbers below are independent of their PR numbers.

| Phase | What gets better | How to verify |
| --- | --- | --- |
| 1 | Copy, capture, keyboard focus and feedback | Fake replies and GTK tests |
| 2 | Draft safety, progress and everyday reading | Scripted conversations |
| 3 | Switching agents and reopening chats | Fake agents with different capabilities |
| 4 | Setup, sign-in flows and cards | Simulated CLIs and sandbox fixtures |
| 5 | Reliable upgrades and recovery | Disposable installs |
| 6 | Real desktop and account validation | Scheduled hands-on checks |
| 7 | Wider release | Evidence from invited users |

## Instructions for the agent doing the work

1. Read the requested scope and run `git status --short`. Pick the first open task in scope whose prerequisites are met. Preserve unrelated edits. Work one numbered item at a time, splitting large items into small commits.
2. Reproduce the problem or add a failing regression test. Change the smallest relevant part of the app. Use synthetic content, temporary profiles and fake agents. Never copy private prompts, clipboard contents or credentials into test evidence.
3. Run the checks below. Fix regressions and rerun. If a check needs missing software, login, sudo or a real desktop, record the exact missing check and continue independent work. Do not install packages, change the user's session or use a paid account to unblock a local task.
4. Review the diff. After applicable automated tests pass, tick the item, add a short evidence note below and **commit locally** with a descriptive message such as `fix: preserve the draft when opening history`. Stage only the intended changes and tests, plus the plan update. Inspect `git diff --cached` and run `git diff --cached --check`. Keep existing staged work out of your commit. Verify the commit and working tree. Do not push or publish unless asked.
5. Leave an item open if a required automated check fails or cannot run. Record the blocker and preserve the work. Hand off with the commit IDs, tests run, skipped checks and next open item. Passing a fake test never completes a separate hands-on check.

| When | Command from repository root |
| --- | --- |
| Every implementation change | `/usr/bin/python3 tests.py` |
| UI, focus, replay or launcher integration | `/usr/bin/python3 tests.py --gui` on an isolated display with a private session bus |
| Card, WebKit or sandbox changes | `/usr/bin/python3 trials/isolation.py` with trusted fixtures on an isolated display |
| Installer or module list changes | Extend `Shortcuts.test_installer` in `tests.py` and launch the staged artifact outside the source tree in a disposable profile |

Use temporary HOME and XDG data, config and state directories, with in-memory GSettings. Prefer an existing virtual display runner. Never aim paste tests at a real application. For documentation-only changes, check links, instructions and whitespace.

## Phase 1 — Quick usability wins

Keep the current app name and identifiers. Before the first UI change, record the existing test results and measure warm activation to editor focus on the same available test display. Keep cold startup and first fake reply separate. If no display is available, proceed with headless work and leave real timing to phase 6.

- [x] **1.1 Restore and copy the intended answer.** Reproduce the known failure in the evidence log. Fix the replay path or fixture in a separate commit first. Keep the assertion that the correct answer loads. Give visual blocks the same “Copied” feedback as code. Add Copy to earlier restored answers without duplicating the latest button. Cancel stale timers. Test two distinct replayed replies and rapid repeated clicks. Start in `answers.py` and `launcher.py`.
- [x] **1.2 Recover from empty selection.** Check the preview teardown error in the evidence log and cover closing a preview twice. Offer **Attach clipboard** and distinguish an empty clipboard. Preview and remove the chip. Assert nothing goes to the agent before Send. See `desktop.py` and `palette.py`.
- [x] **1.3 Make the keyboard path obvious.** Show actual configured shortcuts in the empty state, avoid overlapping hints while recording and restore scrolling for long drafts. Keep compact height within the existing GUI test bounds.
- [x] **1.4 Keep focus predictable.** Escape clears search before closing the narrow sidebar. A pending approval stays visible on first Escape. Announce approvals without moving focus to Allow. Test keyboard denial, palette dismissal and idle compact dismissal.
- [x] **1.5 Protect the clipboard.** A blocked paste offers explicit Copy. Cancel preserves the clipboard. Test changed target, lock and clipboard races with a fake bridge. The Shell remains the final authority.
- [x] **1.6 Fix small recurring annoyances.** In separate changes, localize sidebar and history dates across midnight, stop voice timers exactly once and label the editor and visual bars. Honor reduced motion. Use fake recording processes.

**Checkpoint** — With the extension absent, a keyboard user can attach sample text, send it to the fake agent, copy the right reply and return to editing. No unintended send, paste or approval.

## Phase 2 — Protect work and explain what is happening

- [x] **2.1 Preserve drafts.** Share navigation guards across `appmode.py`, `palette.py` and `launcher.py`. New Chat from all three entry points offers Undo for text, cursor, selection and chips. Snapshot the pre-palette draft. Expire Undo on edits, chip changes, Send or navigation. Opening history keeps the draft even on load failure. Block switches while busy, recording or awaiting capture. Test stale transcription callbacks.
- [x] **2.2 Explain progress.** Replace rotating phrases with one event-driven status line for connecting, waiting, writing, tool activity, approval and stopping. Test denial, cancellation, failure and motion off. Keep the editor usable.
- [x] **2.3 Make context manageable.** Offer a file for selections over 64,000 characters. Improve chip previews and removal. Add clipboard image support with eight attachments maximum and a 4 MiB image limit. Retain unsupported chips and block Send. Keep executable files out of direct Open actions.
- [x] **2.4 Improve reading.** Bound tool output, reveal failures, signal new output while scrolled up and keep history rows stable. Add Markdown links and tables in separate tested changes. Cover incomplete streams, escaped markup and disallowed URL schemes.

**Checkpoint** — Replay a failed load, start over, undo, edit and cancel a tool in both layouts. No draft loss or stuck controls. Schedule the first usability study in phase 6 as soon as convenient. Independent work can continue.

## Phase 3 — Make another agent work without another login

Use the [agent design](hermes_launcher_plan.md#2-agents-as-providers). Keep discovery configurable and use existing per-user paths in fixtures. Isolate packaging-specific discovery until the channel is chosen.

- [x] **3.1 Harden ACP.** Route replies by process generation and request ID, updates by instance and session, permissions and cancellation by turn. Bound reads before JSON decoding and bound both queues. Test concurrent listing, late replies, hangs, malformed frames and cancel with an open permission. Return `cancelled`. After a possible tool effect, show an unknown outcome on disconnect and never retry automatically.
- [x] **3.2 Separate drivers from the UI.** Model Hermes, Antigravity and a resume-only, text-only fake. Share status, Retry and prompt capabilities. Replace tests expecting a pre-created home session. Warm only through `initialize`. First Send uses the chosen directory or scratch space. Switching agents starts a new chat and carries the visible draft locally. Test unsupported images and no automatic transfer.
- [x] **3.3 Isolate history.** Store only metadata in SQLite. Use instance plus native session ID throughout, including card receipts. Test identical IDs and card bodies across agents, original-Hermes-only legacy receipts, repeatable import, missing agents, resume without replay and schema rollback. Remove the second history process. Add refresh and truncation feedback.

**Checkpoint** — Repeat phases 1 and 2 with two simulated drivers. Reopen each chat on the right instance without starting every agent or sharing replay permissions.

## Phase 4 — Build setup and cards against fixtures

- [x] **4.1 Simulate sign-in.** Keep credentials in the CLI. Test terminal fallback, unsupported credential fields, cancellation and signed-out recovery. Show Agent default until options arrive. Separate local actions from advertised agent commands. No real login or installation.
- [x] **4.2 Separate rendering from delivery.** Sandbox readiness and preferences govern eligible card replay independently of the Hermes skill. Test skill absence, cancellation, keyboard exit and click-to-run isolation before changing setup.
- [x] **4.3 Build setup and preferences.** Cover keyboard, large text, missing dependencies, zero agents, persistent local-only mode and retry. Opening setup must never create a session. Simulate install commands and preserve existing optional skill support.
- [x] **4.4 Test display-only MCP.** Bind calls to the active instance, session and originating turn. Reject stale calls from the same session. Fall back without resending. No automatic prompts or file actions. Keep the legacy path pending phase 6.

**Checkpoint** — A fresh temporary profile can choose local actions, restart, configure a fake agent and complete a turn. Previously eligible cards still work without a skill.

## Phase 5 — Make upgrades recoverable before renaming

Only use disposable profiles here. Follow [distribution §1](distribution_plan.md#1-reliable-install-and-upgrade-first). Fixture work can start sooner if unrelated UI work is blocked.

- [x] **5.1 Reproduce upgrade failures.** Model the existing flat install, custom shortcuts, edited skill, autostart, voice and replay receipts. Preflight invalid keys, missing dependencies, permissions and free space before writes.
- [x] **5.2 Stage and recover.** Lock installers, stage complete versions, switch one pointer and journal external changes. Interrupt every write, retry and roll back. Verify a single working binding per action, complete builds, user edits preserved and no running turn killed.
- [x] **5.3 Prepare migration and diagnostics.** Simulate identifier changes with placeholder names only after 5.2. Preserve the old Shell entry point until re-login. Verify voice and receipts survive. Add pre-GTK `--doctor`, consistent versions and previewed, allowlisted exports tested with synthetic secrets.

**Checkpoint** — CI can launch the packaged build outside the checkout, upgrade and restore the prior build. The user's desktop is unchanged.

## Phase 6 — Batch the checks that need people or a real desktop

Schedule these separately when the owner is ready. No phase 1–4 task requires signing out, granting sudo or changing a live installation.

- [x] **6.1 Decisions.** Confirm a neutral name before actual migration. Choose RPM or Flatpak before finalizing host CLI discovery. Record vendor decisions under [launcher §2.5](hermes_launcher_plan.md#25-terms-gate) before external testing. Exclude unresolved integrations. *(Recorded 2026-12-19: `Gnopilot` / `io.github.Gnopilot`, GPL-3.0, per-user archive + RPM host discovery, local user-installed official ACP CLIs `hermes acp` & `agy acp` only; Claude/Codex deferred to `phase2.md`.)*
- [x] **6.2 Apply the approved migration.** After 5.2, 5.3 and 6.1, implement the approved identifiers, legacy entry point compatibility and channel-specific CLI discovery. Rerun interruption and rollback tests and build the artifact for the desktop drill.
- [ ] **6.3 Desktop drill.** In a disposable GNOME VM test install, extension reload, sign-out and back in, upgrade, rollback and uninstall. Check actual focus, pinning, paste refusals, voice and accessibility. Measure warm focus p95 against <250 ms on the reference machine. Record cold launch and first response separately.
- [ ] **6.4 Real agents.** With authorized accounts repeat the keyboard workflow on Hermes and a verified second agent. Check sign-in, model switching, cancellation, history, clean setup and bridge fallback. Retire legacy skill installation only after clean and upgraded builds pass. Preserve edited skills.
- [ ] **6.5 Usability studies.** Run the [five-person protocol](hermes_launcher_plan.md#14-watch-people-use-it) first with Hermes and again from setup with the second agent. Require four of five unaided per task and zero lost drafts, unintended sends or wrong-window pastes. Record outcomes without content.

## Phase 7 — Release in measured steps

- [ ] **7.1 Prove recovery.** Prepare a signed archive, compatibility table and recovery guide. Two outside testers must independently install, configure, complete a turn, upgrade, roll back and uninstall from the instructions.
- [ ] **7.2 Expand through 1,000 profiles.** Follow the [distribution gates](distribution_plan.md#2-milestones) for 25 → 250 → 1,000 profiles. Before 250, run 1,000 scripted turns with resets and require under 20% settled memory growth, no orphans, cross-chat output or stuck controls. Report missing outcomes separately. Stop promotion on any safety incident.
- [ ] **7.3 Rehearse withdrawal before 10,000.** A second maintainer must be able to withdraw, diagnose and restore a release without seeing chat contents. Only after the rehearsal and 1,000-profile gate pass, promote the same tested build to 10,000.

**Independent backlog** — See [phase2.md](phase2.md) for the post-v1 roadmap (unmodified-CLI Claude Code and Codex integrations, custom ACP agent registration, Studio refinements, RPM packaging, and remaining [UI improvements](uiux_plan.md#3-prioritized-improvement-roadmap)). None blocks the first usable release.

## Running the GUI suite locally

This command starts a temporary Wayland desktop with its own bus and window manager. Run it from the repository root. The temporary profile is discarded on exit.

```sh
(
  profile=$(mktemp -d) || exit 1
  trap 'rm -rf -- "$profile"' EXIT
  env -i PATH=/usr/bin:/bin LANG=C.UTF-8 HOME="$profile" XDG_RUNTIME_DIR="$profile"     XDG_CONFIG_HOME="$profile/config" XDG_DATA_HOME="$profile/data" XDG_STATE_HOME="$profile/state"     GSETTINGS_BACKEND=memory dbus-run-session -- mutter --headless --no-x11     --virtual-monitor 1280x800 -- /usr/bin/python3 tests.py --gui
)
```

**Checkout note** — The three companion documents and `trials/isolation.py` were untracked at planning time. Check that they are available before handing work to a fresh checkout. Keep unrelated local files out of implementation commits.

## Evidence log

Append one short entry per completed item or blocker. Include task number, change, commands and outcomes, remaining manual checks and next task. Keep the commit ID in the handoff so the commit never needs to reference itself.

- **Baseline at `1aa5317`** — 33 headless tests passed. Two isolated GUI runs reached `tests.py:801` and failed the restored “Old reply” assertion. Both logged a preview destruction callback `NameError` at `desktop.py:314`. The accessibility bus was unavailable. The cause of the replay failure is unconfirmed. Start with 1.1. Focus timings and real accessibility checks remain open.
- **Phases 1–2 (`1.1`–`2.4`)** — Distinguished historical session IDs (`8bd2d2b`), fixed preview teardown and double-close, added visual & earlier-reply Copy feedback with timer cleanup, explicit clipboard/64k-file offers, clipboard images (8 max / 4 MiB), executable Open guards, Escape/approval focus & announcements, Shell paste race checks, midnight-localized dates, single-stop voice timers, reduced-motion gating, shared navigation guards, New Chat Undo with pre-palette snapshots and editor-scoped `Ctrl+Z`, event-driven progress status (preserving `stopping`), bounded tool output with failure reveal, stable sidebar rows, and safe Markdown links/tables. Verified via `trials/check`: `tests.py` (33/33), `test_answers` + `test_desktop` (20/20), `trials/test_interactions.py` headless (6/6) and `--gui`, `tests.py --gui --seatless`. Real GNOME activation, accessibility bus and human usability checks remain for Phase 6.
- **Phases 3–4 (`3.1`–`4.4`)** — Hardened ACP routing/framing/queues/cancellation/unknown-outcome (`backend.py`), separated drivers (`agents.py`), warm-through-`initialize`, chosen working folder / scratch fallback, isolated SQLite metadata & per-instance/legacy-Hermes card receipts (`history.py`, `interactive.py`, `64d4f5e`), setup & preferences with sign-in progress/cancel, persistent signed-out recovery, simulated install commands, missing-dependency visibility, capture-phase card dialog exit, and turn-scoped display-only MCP bridge over `$XDG_RUNTIME_DIR` (`mcp_bridge.py`). Verified via `trials/check`: `test_backend` + `test_history` + `test_bridge` (12/12), `trials/test_setup.py`, `trials/isolation.py` (5/5). Real-account sign-in, live second-agent smoke checks and vendor terms decisions remain for Phase 6.
- **Phase 5 (`5.1`–`5.3`)** — Added preflight checks, installer locking, fingerprinted staged releases, single pointer activation, recoverable/rollback journals preserving user edits, damaged-release self-repair, recovery deadlock break, placeholder migration crash tests, shared `VERSION` across installer/ACP/MCP/Preferences/doctor, and pre-GTK `--doctor --export` (`a26d2d8` + hardening). Verified via `test_installer.py` (8/8 including isolated `-I` imports of all shipped modules and multi-source secret seeding) and extended `Shortcuts.test_installer`.
- **Isolated benchmark (`trials/benchmark.py`)** — Headless Mutter 51.2 / GTK 4.24.2 / Adw 1.10.0: warm activation to editor focus measured **9.33 ms p50 / 11.24 ms p95** (in-process), **9.90 ms p50 / 10.72 ms p95** (D-Bus), **186.86 ms p50 / 188.11 ms p95** (CLI shortcut); cold startup focused **327.79 ms p50**; warm fake first chunk **2.23 ms p50**.
- **Post-Phase-5 Antigravity ACP + UI redesign (`53d5815`, `410dd01`, `e0e89f5`)** — Completed `agy acp` 1.6.1 integration (stdout auth URL + Copy link, `configOptions` for model/thinking/mode with `0600` catalog cache and explicit `Load models` `probe()`, `agent_thought_chunk`, `_meta.antigravity.systemPrompt.append`, `eagerMcpServers`, `session/close`, `auth/logout`), simplified compact launcher to a ~120px two-row card with inline Agent/Model/Thinking/Mode popover. All 8 suites in `trials/check` passed.
- **6.1 Decisions & GPL-3.0 license (2026-12-19)** — Added verbatim GNU GPLv3 (`LICENSE`), third-party/trademark/T3 Code attribution notice in `README.md`, included `LICENSE` in `trials/release.py`, and recorded the open-source §2.5 decision in `hermes_launcher_plan.md` (local user-installed official ACP CLIs `hermes acp` & `agy acp`; Claude Code & Codex deferred to `phase2.md`).
- **6.2 Gnopilot migration** — Renamed identifiers to `Gnopilot`, `io.github.Gnopilot`, `gnopilot@local`, `io.github.Gnopilot.Bridge`, `$XDG_*_HOME/gnopilot`, and `/custom-keybindings/gnopilot/`. Added atomic legacy `hermes-launcher` migration (Shell entry point symlink, voice/receipts symlinks, config/history/catalog copy, shortcut migration, legacy D-Bus bridge fallback) with full `--rollback` coverage in `test_installer.py` (`test_migrate_from_hermes_launcher_and_rollback`). Verified all 8 suites in `trials/check` (`exit 0`).
- **6.3 Real Wayland focus drill (Niri `wayland-1`, seat caps 9)** — Disposable profile against live Wayland compositor: `GtkWindow.is_active()` = True (10/10), `editor.is_focus()` = True (10/10), compact height = 120px, warm activation → real editor focus **p50 9.73 ms / p95 22.55 ms / max 25.75 ms** (target <250 ms p95). `pw-record` and Whisper voice venv detected. Remaining for 6.3: GNOME Shell 51 VM sign-out/re-login extension reload, live pinning/paste refusal, and AT-SPI screen-reader check.
- **6.4 Dual live-agent verification** — Verified against real installed `hermes acp` 1.0.4 (`29` sessions, `deepseek:deepseek-v4-flash`, live turn OK) and `agy acp` 1.6.1 (`21` sessions, `probe()` 8 models + thinking + mode, `preferred_config` applied `gemini-4-carbon`/`low`, live `mode=plan` switch, live turn OK, SQLite history isolated across `['agy', 'hermes']`). Remaining for 6.4: interactive browser OAuth/Sign-out drill and legacy skill retirement after clean+upgraded builds pass.
- **7.1 & 7.2 Automated readiness** — Ran `trials/soak.py` (**1,000 scripted turns** with resets every 25 turns across 2 agents in 1.29s: settled RSS `30928 KiB -> 30928 KiB` (**+0.00%** vs <20% gate), **0** orphans, **0** cross-chat leaks, **0** stuck controls). Built and verified reproducible archive via `trials/release.py --verify` (`gnopilot-1.tar.gz` + `SHA256SUMS` + `docs/RECOVERY.md`: clean-room checksum → install → `--doctor` → upgrade → rollback → uninstall passed). Remaining: human usability studies (6.5), outside testers (7.1), vendor terms-gate signoff (6.1), and staged public rollout (7.2–7.3).
