# Launcher plan — one desktop front end, any agent

**Direction** — Install the launcher alone and choose a supported agent. Start with Hermes and Antigravity over ACP. Add Codex and Claude independently as their integration routes are verified. Each CLI owns sign-in. Local actions work without an agent.

**Order** — Follow §3. Begin [installer recovery](distribution_plan.md#1-reliable-install-and-upgrade-first) alongside everyday usability. Finish recovery before migrating identifiers. The [UI audit](uiux_plan.md) supplies interaction details and regression tests. Each PR keeps `tests.py` and `tests.py --gui` green.

---

## 1. Everyday usability first

**Goal** — Someone working in another app can bring a selection in, ask for a rewrite, check the answer and get back to work without losing a draft or wondering what was sent. Keyboard alone, no Shell extension required.

### 1.1 Protect unfinished work

Share snapshot and navigation guards across `appmode.py`, `palette.py` and `launcher.py`. Capture text, cursor, selection direction and chips. When the palette is open use `saved_draft` for the editor state, even for Ctrl+N or a sidebar click. Leave startup and internal replay resets separate.

- **New Chat** from the sidebar, palette or Ctrl+N starts immediately. For nonempty drafts or chips show “Draft cleared · Undo”. Restore the snapshot and editor focus in the new chat. Expire Undo on the first edit, attachment change, send, navigation or agent change.
- **Open history** preserves the draft and chips without a cleared notice, including on load failure.
- **Switch agent** opens a fresh chat with the draft visible for review. Name the destination. Mark unsupported chips and block Send before clearing anything. Only explicit Send transfers content.
- **While busy, recording or awaiting capture/transcription** block all three actions with a reason. Discard stale callbacks by generation.

**Accept** — Exercise each New Chat entry with selected text and an attachment, including an open palette. Test typing before Undo, failed restore, switching to a text-only agent and delayed dictation in both layouts. No lost drafts, overwritten edits or cross-chat input.

### 1.2 The next three workflows

| User task | Change | Pass condition |
| --- | --- | --- |
| Attach the right context | When selection capture finds nothing (`desktop.py` `selection`), put an **Attach clipboard** button in the notice instead of asking for `/clipboard`. Over 64,000 characters, offer to attach as a file. | Chip can be previewed or removed; nothing reaches the agent before Send. |
| Stay oriented during a request | Replace the rotating phrases (`WORKING` in `launcher.py`) with labels derived from ACP events: connecting, waiting for the agent, writing (message chunks), running a tool (`tool_call`), awaiting your approval (`request_permission`), stopping. | With motion off, the user can say what is happening and what to do next, deny a request and keep typing without a retry. |
| Reuse an answer | Give visuals and replayed answers individual Copy buttons with “Copied” feedback. | Complete the workflow without the extension. Blocked paste offers explicit Copy. Cancel leaves the clipboard untouched. A changed target never receives text. |

### 1.3 Speed and discoverability

- **Latency.** Measure warm activation → focused input before changing anything. Target p95 under 250 ms on the reference machine. Track cold launch and first agent response separately.
- **Discoverability.** An empty-state line naming the launcher shortcut and the selection/screen capture shortcuts. It names local actions only, because slash commands will come from the agent (PR 4).

### 1.4 Watch people use it

Five people unfamiliar with the controls, a real agent, no cheat sheet. Record completion, time, requests for help and where they hesitated; keep content private. Threshold: four of five unaided per task, zero lost drafts, unintended sends or wrong-window pastes. Run it once after PR 1 with Hermes and again after PR 5 with a non-Hermes agent, starting from the setup window.

---

## 2. Agents as providers

### 2.1 Where the code stands

- `backend.py` speaks ACP v1 over stdio and accepts a custom `command`. It supports only one outstanding request: `request()` overwrites `self.pending`, and replies whose id is not the latest serial are dropped. Sign-in, model switching and listing next to a turn all need several requests in flight.
- `palette.py` starts a second `Hermes(...)` instance (`self.index`) only to list sessions.
- Every session runs in `Path.home()`.
- Permissions map decisions to the agent’s own `optionId` by `kind`. Cancel answers open permission requests with `reject_once`; ACP requires the `cancelled` outcome. Five seconds after a cancel the process is killed.
- Image attachments are sent regardless of `promptCapabilities`.

Hermes-only today:
- the default command and its error strings
- `CARD_HINT`/`LEGACY_HINT` (`interactive.py`), which tell the model to load the `generative-ui` skill with Hermes’s `skill_view`
- the `generative-ui` skill installed into `~/.hermes/skills`
- `VISUAL_HINT` (`answers.py`), labelled as a Hermes preference; the fake ACP server in `tests.py` splits prompts on that label
- `/context`, `/tools`, `/compress`, `/help` (`palette.py` `HERMES_COMMANDS`) and `/skills` (`actions.py`, reads Hermes’s home)
- Recent chats from Hermes’s `session/list`
- the uninstall message and `web-chain/`

Both installed agents, probed with `initialize`:

| Agent | Command | Reports |
| --- | --- | --- |
| Hermes 1.0.4 | `hermes acp` | `loadSession`, list/resume/fork, image prompts; auth `deepseek` (configured credentials) and `hermes-setup` (type `terminal`, args `--setup`) |
| Antigravity ACP 1.6.1 | `agy acp` | `loadSession`, list/load/resume/close/fork, image/audio/embedded context, MCP over HTTP; auth `oauth-personal`, `gemini-api-key`, `agent-platform`, plus `terminal-login` (args `--login`) **only when the client sends `clientCapabilities.auth.terminal: true`** |

The README still names Hermes 0.19; the compatibility table (PR 2) records tested ranges.

### 2.2 What to borrow from T3 Code

T3 Code is MIT-licensed. Its ideas and schemas may be reused with attribution; its name and branding may not. Studied at commit `ec823bd6`. Worth porting, scaled down:

1. **Driver → instance → session.** A driver describes one kind of agent: command, docs URL, install recipe, supported version range, timeouts. An instance is a configured account with its own environment additions. A session is one conversation. Route by instance, so two accounts of one agent can coexist later.
2. **One status object drives the UI.** Per instance:
   - `installed`, `version`
   - `status` (ready, warning, error, disabled), `message`
   - `auth` (authenticated, unauthenticated or unknown, plus a label)
   - `models`, `commands`
   - `setup` (`can_install`, `can_authenticate`, `docs_url`)
   - `sessions` (`can_list`, `can_load`, `can_resume`)
   - `prompt` (image, audio, embedded context)

   The UI reads capabilities, never agent names.
3. **Lifecycle and routing (PR 2).** Passive checks and warm-up stop after version discovery and `initialize`. Never open a session, start MCP, run hooks or initiate login during a probe. First Send creates the session with its chosen instance, scratch or user-selected directory and available bridge configuration. Load and resume use the recorded directory. Keep one foreground turn while allowing concurrent metadata requests.
   - Keep at most one idle process per instance. Match by instance ID, command and non-secret environment additions. Close the previous warm process on switch.
   - Match replies and timeouts by process generation and request ID. Reject stale generations before routing updates and replay by instance and native session ID. Bind permissions and the cancel watchdog to the active turn, independent of the latest RPC serial.
   - Bound both queues and line reads before decoding JSON, using measured long-chat budgets. On overflow or disconnect after dispatch, surface an unknown outcome if completion is uncertain. Never resend automatically, reuse a grant or present ordinary safe retry after possible tool effects. Distinguish slow tools from lost connections.
4. **CLI-owned credentials.** The launcher never collects, stores or forwards secrets. Offer only methods that keep credentials and callback codes in the agent, browser or terminal.
   - **Agent-type methods:** send `authenticate(methodId)`. Without a display some agents fail with `-32603` (“No browser is available here”); offer the terminal method instead.
   - **Terminal methods** — After any active turn ends, stop ACP and launch the verified CLI command and method arguments in a visible terminal. Advertise `clientCapabilities.auth.terminal` only when supported. Restart and initialize afterwards. If authentication remains unknown, offer explicit verification in a scratch session with a warning that the agent may retain it. Never require this to open setup.
   - **Field-only or `env_var` methods** are unsupported. Offer CLI setup or a supported terminal alternative. Never prompt for a key, populate credential variables or send these methods to `authenticate`.
   - **Signed out:** treat `-32000` on any request (new, load, resume, prompt) as “sign-in required”.
   - **Claude, if wrapped directly:** use the unmodified `claude auth login` and `claude auth status --json`.
   - **Don’t copy:** T3’s managed ChatGPT token broker, the one place T3 holds OAuth tokens itself.
5. **A small auth state machine.**
   - Show progress and cancellation for agent-managed browser, device and terminal flows. Enter codes only in the agent or browser.
   - Phases: idle, starting, waiting, verifying, succeeded, failed, cancelled.
6. **Models and modes from `configOptions`.**
   - Read them from `session/new` and keep them current with `config_option_update`.
   - Switch with `session/set_config_option`. `session/set_model`/`set_mode` are fallbacks and unstable in ACP.
   - Apply a saved choice only once options are advertised. Skip choices the agent no longer offers, and never send “Default” as an ID.
7. **Slash commands from `available_commands_update`**, kept separate from local launcher actions.
8. **Permissions.**
   - Keep mapping decisions to `optionId` by kind, preferring `allow_once`.
   - On cancel, answer open requests with the `cancelled` outcome.
   - Never auto-answer to emulate a mode the agent lacks. Every request stays declinable.
9. **A launcher MCP server for app features.** See 2.6.
10. **Environment.** Preserve desktop session, display, keyring and SSH socket access. Filter activation tokens, `G_APPLICATION_ID`, `HERMES_*` and credential variables. Allow only documented non-secret instance additions. Resolve Node and adapter paths during setup because GNOME may lack the interactive shell PATH.
11. **One contract suite for every driver.**
    - A scripted fake ACP agent covers: basic turn, multi-turn, idle, interrupt (with a pending permission, which must answer `cancelled`), permission round trip, turn failure, usage-limit failure, crash mid-turn, hung handshake (which must time out), malformed frames and `-32000` mid-session.
    - Every driver passes in CI. Interleave listing with streaming and cancellation, restart with late replies outstanding, overflow each queue, send oversized frames and disconnect after tool execution. Assert no stale output, reused approvals, automatic retries or stuck controls.
    - An opt-in live smoke test per real agent runs only on a developer machine.

Avoid: agent-specific branches in the generic ACP path, advertising features the agent lacks, health probes that open sessions, `npx` at every start, and T3’s scale (single files of 14–18k lines).

### 2.3 Agents

| Agent | Transport | Sign-in (owned by the agent) | Notes |
| --- | --- | --- | --- |
| Hermes | `hermes acp` | Configured credentials, or `hermes acp --setup` in a terminal | Keeps skills, `/context`, `/tools`, `/compress`, `/skills` and `web-chain`. Hermes 1.0.4 advertises `configOptions` from `session/new`, so its model chip works like any other agent’s. |
| Antigravity | `agy acp` | Agent-managed browser or terminal login | External availability depends on §2.5. |
| Codex | `codex-acp` adapter | `codex login` in the CLI | Start with the adapter. Verify the route before external testing. |
| Claude Code | Separate integration decision in §2.5 | Unmodified CLI sign-in | Evaluate the adapter locally. Keep the translator independent of the registry. |
| Others | ACP registry or a local command (path + literal args, no shell) | Per agent | “Add agent” page, later. |

**Adapter runtime.** `codex-acp` and `claude-agent-acp` are npm packages and need Node. Install pinned exact versions into `$XDG_DATA_HOME/<app>/agents/<id>/<version>/` with a receipt and checksum, as T3 does, and start them by absolute path. The setup window detects Node, shows the required version and links to installing it. It does not install Node itself.

Hermes’s own model providers, including its ChatGPT `openai-codex` login and `anthropic` OAuth, stay inside Hermes’s setup. The launcher does not offer them, because there Hermes itself holds the tokens.

### 2.4 Chats across agents

- **Index.** A local SQLite index stores only instance ID, native session ID, title, working directory and update time. Agents keep transcripts. Recent chats reads the index without starting agents. Remove the second Hermes process. Version the schema and preserve a recoverable pre-upgrade copy. An older build must ignore incompatible data or use a compatible snapshot without overwriting newer data.
- **Identity.** Use `(instance_id, native_session_id)` for sidebar selection, refresh, restore, updates and replay. Namespace completed-card receipts by instance and hash the session ID and body together. Honor legacy flat receipts only for the original Hermes instance. Write receipts only after successful live turns.
- **Working directory.** Default new chats to launcher scratch space. Use a file’s directory only by explicit choice.
- **Resume by capability.** Prefer `session/load` for replay. For resume-only sessions show “Earlier messages are unavailable here (kept by <agent>)”. With neither capability show metadata and **Start new chat**.
- **Agent selection.** Show an agent badge and keep each chat bound to its original instance. Apply §1.1 on switches.
- **Missing agents.**
  - Signed out: the chat shows “Sign in to continue” with a button to that sign-in step.
  - Uninstalled or removed: the title stays with **Reinstall** or **Start new chat**. Transcripts live with the agent, so nothing beyond the title can be shown.
  - Session deleted on the agent’s side: the chat shows “No longer available” and can be removed from the list.
- **Import.** Import external Hermes sessions once available, deferring when absent. Repeat safely by composite key and preserve chosen directories. **Refresh from agents** lists only running or explicitly selected instances advertising list support.
- **Commands.** Hermes-only commands disappear for other agents, and the README says so.

### 2.5 Terms gate

Anthropic’s [legal and compliance page](https://code.claude.com/docs/en/legal-and-compliance) says:
- An end user may sign in to the unmodified Claude Code binary with their own subscription, including where a product hosts Claude Code.
- Third parties may not offer claude.ai login themselves, or collect, store, relay or intermediate claude.ai credentials or usage.
- Developers building on the Agent SDK should use API keys.
- Running Claude Code in a product requires the Commercial Terms, and none of its sign-in methods may be removed or restricted.
- Naming and branding are restricted.

Record the permitted route and date for each integration before including it in any external test or public build. These are open questions for the owner.

| Vendor | Question | Who asks / channel | Recommendation |
| --- | --- | --- | --- |
| Anthropic | May setup offer installation? | Owner via Anthropic sales | Keep the installer disabled pending confirmation. |
| Anthropic | Does subscription sign-in through `claude-agent-acp` (Agent SDK) qualify as using the unmodified binary? | Owner, same channel | Evaluate the unmodified CLI with a stream-JSON translator if the adapter route is unclear. Verify that route independently before release. |
| OpenAI | Is ChatGPT sign-in via `codex-acp` permitted? | Owner via OpenAI support | Verify the exact adapter and CLI route. |
| Google | Is third-party use of `oauth-personal` permitted? | Owner via Antigravity support | Verify the exact browser or terminal route. |
| Hermes | Which launcher integration and distribution routes are permitted? | Owner via project license and documentation | Record the supported CLI route. |

Exclude unresolved integrations from external builds. Never assume an API-key fallback resolves the question. Preserve all required sign-in methods, link to vendor terms and use a neutral product name.

**Recorded open-source decision (2026-12-19):** Gnopilot (`io.github.Gnopilot`, GPL-3.0) is distributed solely as local open-source desktop code with no hosted service, no bundled vendor binaries, and no credential/token handling. Included v1 integrations are limited to user-installed official ACP CLIs (`hermes acp`, `agy acp`). Unmodified-CLI Claude Code and Codex integrations are deferred to [phase2.md](phase2.md).

### 2.6 Launcher MCP bridge

Start with display-only visuals and cards. Supply the bridge via `mcpServers` at session creation, load or resume when supported. File operations require explicit user action outside the renderer.

- **Process.** `mcp_bridge.py` is a separate, GTK-free stdio program; the launcher’s `Adw.Application` can’t double as an MCP server. It relays to the running launcher over its D-Bus name. Use stdio for the first supported drivers.
- **Threat model.** A per-session token in the bridge’s environment does not stop the user’s other processes, which can read `/proc/<pid>/environ` and call the session bus. Hermes also forwards MCP server definitions, env included, to its gateway. So:
  - Require a matching instance, session and fresh turn identifier on every call. Bind it when the request originates and invalidate it on cancel, completion or restart. A static session environment token cannot establish turn identity. Disable bridge delivery where per-turn binding cannot be verified.
  - Render inert results. Keep WebKit isolated and cards click-to-run. Cards never send prompts or execute files.
  - Rotate session tokens on restart and never persist them.
- **Failure.** If unavailable before dispatch, omit the bridge. After dispatch continue with plain output if possible, otherwise follow §2.2 unknown-outcome handling. Never resubmit the prompt.
- **Renderer.** Before PR 5, remove skill checks from sandbox probing and `Card.start()`. Enabled preferences and sandbox readiness govern rendering of eligible cards. Delivery separately requires the legacy Hermes skill or a working bridge. Keep existing skill delivery until clean-install and upgrade tests pass. Then retire its hint and installation, preserving edited files via `.launcher-checksums`. Keep the neutral visual hint as a fallback.

### 2.7 Setup window

Setup runs in the app window. The shortcut resumes incomplete setup unless the user chose local-only mode. Passive setup uses §2.2 probes only.

1. **Welcome** — one screen.
2. **Shortcut** — the main entry point, so it comes early: capture it, then “Press it now to try.”
3. **Agents** — Show only available integrations under §2.5. Present each agent’s status and supported steps.
   - **Install**, with **Show command**
   - **Sign in** (nothing opens until pressed)
   - **Continue in browser or terminal** for codes and credentials
   - **Other ways to sign in** when supported by the CLI

   **Set up all** runs the steps for every selected agent in turn. The user can set up several agents.
4. **Default agent and model** — Show “Agent default” until `configOptions` arrive from a real session or explicit verification. Never create a session solely to populate this page.
5. **Try it** (optional) — one real request. The page says it will use the agent’s quota.

**Failure states**

| Situation | Behaviour |
| --- | --- |
| Install fails, times out or there is no network | The step shows the error, **Retry** and **Show command**. |
| Cancel at any step | Keep completed steps and offer persistent **Use local actions**. The shortcut then opens the launcher. Resume setup from preferences. |
| Node is missing for an adapter | The step names the required version and links to installing it. |
| No terminal emulator found (Ptyxis, then GNOME Terminal, then `xdg-terminal-exec`) | The step shows the command to run manually. |
| Sign-in needs a browser and there is no display | Offer the terminal method. |
| Zero agents ready | The launcher still opens. Local actions (`=`, `/open`, `/find`, capture) work. The composer reads “No agent set up · Set up”; Enter keeps the draft and opens setup. |

**Installs.** Show the vendor’s exact command. Run it only after the user presses Install, in a visible terminal with a timeout; never run a downloaded script silently. Check the installed version against the driver’s supported range. Updates go through whatever installed the agent, or stay manual.

**In chat.** A missing or signed-out agent shows a banner whose **Set up** button opens that agent’s step. A composer chip shows the active agent and model.

**Accept** — Test keyboard, screen reader and large text. A clean account can use local actions after restart or reach a working chat with each offered agent using published steps.

---

## 3. Pull requests, in order

| PR | Scope | Accept when |
| --- | --- | --- |
| 0 | **Baseline and naming.** Record warm focus, cold launch and first response. Inventory identifiers and choose a neutral name without changing installed paths. | Baseline reproducible. Naming can proceed alongside PR 1. |
| 1 | **Usability** (section 1.1–1.3). New Chat Undo, draft-preserving history, event-derived status labels, copy feedback, clipboard fallback, empty-state hints. Measure latency first. | Hermes checks pass against baseline. Test agent switching in PR 2 and the visible chip in PR 4. |
| 1a | **Recoverable installation.** Complete distribution §1 under existing identifiers. | Legacy, interruption, recovery and installed-artifact tests pass. |
| 1b | **Identifier migration.** Follow distribution §1 after 1a and name selection. Keep the old entry point through Shell reload. Retain `hermes-html` as an alias and migrate the `.hermes` CSS class. | Upgrade, interrupted retry, re-login and rollback preserve settings, shortcuts, voice and receipts. |
| 2 | **Agent core.** Implement §2.2 lifecycle, status, compatibility table and contract suite for Hermes, Antigravity and a resume-only fake with no images or commands. Select via hidden preference. Hide non-Hermes history until PR 3. Use neutral strings and visual hints, with skill hints only for legacy Hermes. | Repeat the keyboard workflow on a second real agent. Exercise unsupported field auth with terminal fallback, blocked image Send and concurrent RPC fault cases. |
| 3 | **Chat index and renderer separation.** Implement §2.4 and split renderer readiness from delivery per §2.6. | Two instances with identical session IDs and card bodies cannot share receipts. Repeat import, test rollback, missing agents and replay without a skill. |
| 4 | **CLI sign-in, model chip and commands.** Implement §2.2 and test pinned Codex adapters locally. | Supported drivers sign in without launcher credential fields. Test signed-out recovery, default model and missing commands. |
| 5 | **Setup window.** Install the launcher alone. Preserve existing optional skill delivery. | Clean-account and local-only flows pass. Repeat §1.4 with a verified second agent. |
| 6 | **Display-only bridge.** Test with a fake MCP client and two real drivers. | Reject wrong-session, cancelled and previous-turn calls within the same session. Verify fallback without duplicate sends and replay across skill retirement. |
| 7a | **Optional Claude integration.** Evaluate the adapter or `claude_stream.py` translator independently under §2.5. | Driver contracts and all required sign-in methods pass before inclusion. |
| 7b | **Optional Add agent page.** Pin registry versions and verify checksums. | A verified registry agent installs and runs independently of 7a. |

---

## Open decisions

| Decision | Recommendation | Needed by |
| --- | --- | --- |
| Product name | Neutral name containing no vendor mark | Before PR 1b |
| Packaging channel: RPM, or Flatpak, which needs `flatpak-spawn --host` to start host CLIs | Per-user archive first. Decide RPM vs Flatpak before PR 2, because it shapes environment and PATH discovery. | PR 2 |
| Codex transport | ACP adapter first. Consider a native adapter only for demonstrated gaps. | PR 4 |
| Claude in public builds | Exclude until the owner records a permitted route. | PR 7a |
| Local storage | Metadata and replay receipts only. Agents retain transcripts. | PR 3 |
