# Joint review of the launcher plans

**Recommendation** — Keep the [launcher plan](hermes_launcher_plan.md) as the product direction. Use the [UI audit](uiux_plan.md) for specific interactions and regression cases. Split the [distribution plan](distribution_plan.md) into engineering prerequisites and release operations. The prerequisites start now. Wider rollout can wait.

The strongest first milestone is the keyboard-only selection → rewrite → copy workflow on Hermes, with drafts intact and no extension required. The next milestone is the same workflow on a second real agent, including cancellation and reopening a chat. These two demonstrations test the product and the abstraction separately.

## Resolve before turning the PR table into a schedule

### 1. Separate naming from migration

[Launcher PR 0](hermes_launcher_plan.md#3-pull-requests-in-order) requires an installer fixture that [distribution §1](distribution_plan.md#1-reliable-install-and-upgrade-first) schedules after the agent work. The [installer](../../setup#L65) can write the skill before validating the key, copies into the live tree and has an explicit module list. A new module can pass source tests and be absent from the installed app.

Choose a name early if ready. Keep usability work moving under existing identifiers. Before changing identifiers on disk, capture a legacy install, preflight writes, stage a complete build and test recovery. Include the old extension still running, a custom shortcut, an edited skill, autostart and an interrupted migration. Verify one working shortcut after retry and rollback. Test the installed artifact whenever a module is added. Keep the old entry point usable until activation succeeds.

### 2. Specify what happens to unfinished work by action

[Launcher §1.1](hermes_launcher_plan.md#11-protect-unfinished-work) groups four reset paths under a single Undo test. [Open chat](../../gnopilot/appmode.py#L279) and [restore](../../gnopilot/palette.py#L426) already preserve text, selection and chips. Applying New Chat semantics to restore would regress that behavior.

| Action | Recommended behavior | Regression case |
| --- | --- | --- |
| New Chat from sidebar, palette or Ctrl+N | Clear once and offer Undo. Snapshot the pre-palette draft. | Undo restores cursor, selection, chips and focus. Typing first must never lose the new text. |
| Open a recent chat | Preserve the draft without a cleared notice. | Failed load leaves the draft recoverable. |
| Switch agent | Start a new chat, show the destination and retain the draft for review. | An unsupported image stays visible and blocks Send until resolved. No automatic transfer to the agent. |
| Busy or recording | Block a switch with a visible reason. | No late dictation or capture lands in another chat. |

Keep Copy as the extension-free completion path. Drop [P1.4](uiux_plan.md#p14--semantic-notices-safe-keyboard-approvals--smarter-paste-confirmation)'s automatic clipboard replacement for blocked targets. [Today](../../gnopilot/desktop.py#L600) the user confirms before clipboard replacement. Offer an explicit Copy action when paste is unavailable. Test Cancel, changed target, lock and changed clipboard independently.

### 3. Define the agent lifecycle before adding drivers

[Launcher §§2.2, 2.6 and 2.7](hermes_launcher_plan.md#2-agents-as-providers) put model discovery at session creation, default model selection in setup and session creation on first Send. [Warm-up](../../gnopilot/backend.py#L121) currently creates a home-directory session. Move initialize-only warm-up into the core work. Setup can offer Agent default until options arrive, or reuse options from an explicit sign-in verification. Opening setup or checking health should never create a conversation.

A request map alone leaves [incoming events](../../gnopilot/backend.py#L255) coupled to one pending method. Route replies by process generation and request ID, updates by instance and session, and permissions by active turn. Allow concurrent metadata requests while keeping one foreground turn. Bring bounded reads, queue limits and disconnect handling forward from the 250-install milestone. Keep the long stress run as a release gate.

**Proof** — Interleave listing and streaming, cancel with approval open, deliver late replies after restart and disconnect just after a tool. No stale output, reused grant, automatic retry or stuck controls. Distinguish an unknown outcome from a confirmed failure.

### 4. Make the local index a precise exception to the older UI non-goal

[UI §4](uiux_plan.md#explicit-non-goals) assumes Hermes owns all history. [Launcher §2.4](hermes_launcher_plan.md#24-chats-across-agents) needs a local metadata index. Keep transcripts with agents. With neither replay nor stored messages, a “read-only chat” can show only metadata and a Start new chat action. Resume-only sessions should say earlier messages are unavailable here.

Use the pair of instance ID and native session ID throughout. [Sidebar selection and updates](../../gnopilot/appmode.py#L269), [restore](../../gnopilot/palette.py#L442) and [card replay receipts](../../gnopilot/interactive.py#L75) currently rely on the session ID alone. Test two agents returning the same ID and identical card content. A receipt from one must never qualify the other. Scope legacy receipts to the original Hermes instance. Make import repeatable, preserve existing working directories and defer import when Hermes is absent. Test opening the prior build after an index upgrade.

### 5. Decide what the launcher can promise about credentials

[Launcher §2.2](hermes_launcher_plan.md#22-what-to-borrow-from-t3-code) promises the launcher never handles tokens while proposing credential fields passed through the environment. PR 4 repeats that promise. Prefer CLI-owned sign-in for the first release. Mark field-only methods unsupported until a separate handling policy exists. Test the fake driver's unsupported state and terminal fallback.

The [terms table](hermes_launcher_plan.md#25-terms-gate) proposes both preserving every Claude sign-in method and falling back to API-key-only access for unresolved agents. Keep an unresolved integration out of public builds until an allowed route is recorded. Apply the decision before external testing of that integration. Separate the registry, Claude translator and subscription support so none blocks a release of already verified drivers. This review evaluates internal consistency and makes no vendor eligibility determination.

### 6. Keep the card renderer independent of the delivery mechanism

[Setup PR 5 and bridge PR 6](hermes_launcher_plan.md#3-pull-requests-in-order) leave a transition where a clean install lacks the skill that [CardHost](../../gnopilot/interactive.py#L42) uses to start its sandbox check. Split sandbox readiness from the agent's ability to supply cards. Keep the existing Hermes path while supported, show an accurate unavailable state otherwise, and retire it only after a clean-install and upgrade test. Preserve edited skill files.

Start the bridge with display-only results. Keep the WebView isolated, retain click-to-run and require explicit user action for files. Define a fallback for bridge startup failure without resending a prompt. Test a late call from the previous turn in the same session, alongside wrong-session and cancelled-turn cases. A session token alone cannot distinguish consecutive turns.

### 7. Give rollout gates a denominator

[Distribution §2–3](distribution_plan.md#2-milestones) requires observed rates with voluntary local exports. At 250 profiles, 225 reports with 223 successes pass 99% among reports while 25 outcomes remain unknown. The reported rate describes respondents. Launch counts alone cannot establish how many unreported launches occurred.

Define an invited cohort, one upgrade outcome per profile per build and a fixed observation window. Record missing reports separately and publish counts alongside rates. Collect previewed summaries from consenting testers. Split focused-input readiness, agent initialization and a successful real turn. A local-only install can pass the first and be ineligible for the other two. Keep warm p95 independent of the 60-second upgrade check. Give the 1,000-profile ring explicit success thresholds as well as sample counts.

## How to use the UI audit when drafting plan.md

| Milestone | Pull forward | Leave for later |
| --- | --- | --- |
| Baseline and Hermes workflow | Measure warm focus before changes. Combine §1 with P0.1 copy and clipboard feedback, P0.3 approval and search focus, P0.5 labels and motion, P0.7 voice timer and P1.4 non-stealing approval controls. Run the five-person study. | P0.4 layout can ship independently. Avoid hardcoded model tooltips and a second progress system. |
| Agent core and second real agent | Decide the packaging constraints on CLI discovery. Reuse the status object for P0.7 retry, setup and doctor. Gate P1.3 images before clearing the composer. | Additional adapters, model-specific UI and new attachment types. |
| History and setup | Combine P0.2 local times and stable rows with P2.2 refresh and truncation. Fold P0.6 preferences into capability-driven setup. Give Cancel a persistent local-only exit so shortcuts still work with zero agents. Repeat the study with a second agent. | Cosmetic sidebar changes and palette ranking. |
| Wider testing | Run the installed build in GNOME, check recovery and diagnostics, and exercise missing-agent and extension-free paths. Include keyboard, large text and high contrast throughout. | P1.1 richer Markdown, P1.2 extended dictation, P1.5 and P2.4 Studio work can ship independently once their dependencies are stable. |

Keep the [UI verification gates](uiux_plan.md#recommended-phased-order) for relevant changes. Add installed-build tests and driver fault tests where source-level GUI tests cannot establish recovery or isolation. Preserve the original usability thresholds and release stop conditions.

**Scope** — Static review against the current checkout. No live agent probes, vendor terms verification, usability sessions or release drills were performed.
