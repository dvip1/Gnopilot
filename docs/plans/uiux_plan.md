# Hermes Launcher — UI/UX Architecture & Improvement Plan

> Grounded audit and prioritized UI/UX roadmap for **Hermes Launcher** (`/home/dvip/Projects/linux_agent`), targeting **GTK 4.24**, **Libadwaita 1.10**, **GNOME 51 (Wayland)**, optional **GNOME Shell extension**, and **WebKitGTK 6.0 / bwrap Studio 2** interactive cards.

> This audit describes the original Hermes implementation. Follow the [launcher roadmap](hermes_launcher_plan.md#3-pull-requests-in-order) for sequencing and [distribution plan](distribution_plan.md) for release gates. P0–P2 group findings by priority. See §4 for when to implement them.
---

## 1. Summary & Core UX Principles

Hermes Launcher has a disciplined, cohesive architecture: a single widget tree (`self.root`) that shifts between a compact Copilot-triggered launcher (`launcher.py`) and a resizable three-pane App Window (`appmode.py`), native GTK visual renderers (`answers.py`), an expressive state-driven companion (`companion.py`), and a strictly confined click-to-run WebKitGTK sandbox (`interactive.py`, `card_web.py`).

The friction points identified in this audit are concrete seams between modes, GTK4/Wayland focus and timer edge cases, missing micro-feedback, Markdown/tool formatting gaps, and reduced-motion/accessibility leaks. Addressing them systematically will make Hermes Launcher feel unmistakably GNOME-native, predictable, and calm without expanding its footprint.

### Core UX Principles
1. **Zero-friction keyboard speed:** Toggle, capture, slash commands, copy, paste, and mode switching should stay keyboard-first without hijacking sub-controls, silently dropping input, or accidentally approving actions.
2. **Calm, honest state:** Users should immediately know what Hermes is doing (connecting, thinking, running tools, transcribing voice, starting sandbox, or offline) without visual noise or misleading defaults.
3. **One GNOME-native visual language:** Align with Libadwaita 1.10 adaptive patterns (`Adw.PreferencesDialog`, `Adw.OverlaySplitView`, system accent colors, high-contrast tokens, and complete reduced-motion compliance across both GTK and WebKit).
4. **Progressive disclosure over clutter:** Preserve the compact launcher's tight welcome height (`155–280 px`, verified by `tests.py:606, 873`), reserving richer inspection and history browsing for popovers, expanders, and the App Window.
5. **Security boundaries stay intact:** Never weaken Wayland focus/selection/paste consent, safe file-launch allowlists (`EXPORT_TYPES`), non-stealing approval prompts, or the opaque-origin / bwrap / CSP / no-host-bridge WebKit isolation verified by `trials/isolation.py`.

---

## 2. Current Strengths & Observed Friction Points

### 2.1 Launcher & App Mode (`launcher.py`, `appmode.py`, `desktop.py`, `shortcuts.py`)

**Strengths**
- Reparenting `self.root` via `set_app_mode()` (`appmode.py:163-209`) preserves live streams, drafts, attachments, and scroll position across compact, expanded, and fullscreen modes without duplicating state.
- Adaptive `Adw.Breakpoint` rules at `1100sp` and `820sp` (`appmode.py:133-137`) fold sidebars over the conversation on narrow or tiled windows.
- Wayland remap handling in `present_launcher()` (`launcher.py:357-366`) reliably raises minimized or backgrounded App Windows despite global shortcuts lacking Wayland activation tokens.

**Observed Friction Points**
- **Empty "New chat" void in App Mode:** `self.history` sits inside a `Gtk.Overlay` (`launcher.py:462`), and `set_app_mode()` (`appmode.py:199`) sets `self.history.get_parent().set_vexpand(on)`. On `reset()`, `self.history.hide()` hides only the scrolled window (`launcher.py:714`) while its parent `overlay` stays expanded, pushing the composer, starters, and shortcut bar to the very bottom of a blank pane.
- **UTC timestamps & sidebar flicker:** `day()` (`appmode.py:40-52`), `draw_chats()` (`appmode.py:266`), and `/history` in the palette (`palette.py:347`) slice raw ISO UTC strings (`stamp[:10]`, `stamp[11:16]`) instead of converting to local time. Additionally, **both** `submit_prompt()` (`launcher.py:820-822`: `if not self.backend.used: self.sessions = None`) and `touch_session()` (`appmode.py:303-313`) clear `self.sessions = None` on a new chat's first turn, flashing `"Loading conversations…"` over the sidebar; clicking another chat while busy (`appmode.py:284-287`) calls `draw_chats()`, rebuilding up to 80 rows and jumping sidebar scroll.
- **Header bar ordering & window controls:** In `appmode.py:89, 96-98, 123-125`, `fullscreen_button` is packed before `chats_button`, placing the collapsed sidebar toggle inside the header bar instead of at its start edge. Also, `center_bar` hardcodes `show_start_title_buttons=False` (`appmode.py:89`) and only syncs `show_end_title_buttons` with `self.inner` (`appmode.py:119-120`)—it never syncs `show_start_title_buttons` when the left sidebar (`self.app_layout`) is hidden or collapsed (breaking left-aligned window button layouts). App Mode also lacks a visible Preferences button, and compact mode's `.conversation` header (`launcher.py:457-461`) has no New Chat button despite unused `.conversation button` CSS (`launcher.py:71`).
- **Active model ID is unreachable:** `launcher.py:1010` calls `self.hint.set_tooltip_text(value)`, but `self.hint` has `can_target=False` (`launcher.py:499`), so pointer hover never fires and the model ID is never visible.
- **Deprecated Preferences window & opaque switches:** `desktop.py:171` uses deprecated `Adw.PreferencesWindow` instead of `Adw.PreferencesDialog`, doesn't guard `config.save_to_file()` (`desktop.py:181`) against `OSError`/`GLib.Error`, omits subtitles on all 6 switches (`desktop.py:190-198`), leaves `"Allow interactive illustrations"` sensitive when `"Request visual replies"` is off (`interactive.py:48-49` requires both), and gives no status for `card_host.checking` / `card_host.ready` / `skill_file()`.
- **Pinned launcher loses always-on-top on Wayland remap:** Hiding and re-presenting the compact launcher creates a new Wayland `xdg_toplevel`; `present_launcher()` (`launcher.py:357-380`) never re-sends `Pin(True)` to `extension/extension.js`, so `pin_icon` remains checked while Mutter drops `is_above()`.

---

### 2.2 Answers, Markdown, Visuals & Tools (`answers.py`, `launcher.py`)

**Strengths**
- Incremental diffing in `AnswerView.render()` (`answers.py:249-291`) preserves text selection and copy feedback in earlier blocks while streaming.
- Native `Visual` (`answers.py:130-164`) renders inert `hermes-html` tables, bar charts, and numbered steps directly in GTK without WebKit overhead.
- `ToolRun.regroup()` (`answers.py:384-408`) folds consecutive completed tools while keeping active and failed calls visible in place.

**Observed Friction Points**
- **Common Markdown constructs render as raw syntax:** `prose_markup()` (`answers.py:58-73`) handles only headings, `**bold**`, inline `` `code` ``, and flat lists. Italics (`*text*`/`_text_`), links (`[label](https://...)`), blockquotes (`> ...`), horizontal rules (`---`), and standard GFM pipe tables render literally.
- **Silent copy on `Visual` & timer leaks:** `Visual`'s copy button (`answers.py:161-163`) sets the clipboard with zero visual confirmation, unlike `CodeBlock.copy_code()` (`answers.py:182-194`) and `Launcher.copy_button()` (`launcher.py:921-949`). Neither `CodeBlock` nor `copy_button` cancels its 1400 ms `GLib.timeout_add` handle if the widget is destroyed during `reset()`.
- **Missing Copy buttons on earlier replayed turns:** `_flush_replay()` (`launcher.py:962-975`) appends `AnswerView`s without per-turn Copy buttons; only the final turn receives `answer_actions()` on `done`.
- **Unbounded tool output & terse collapsed groups:** `Tool` (`answers.py:356-357`) embeds `self.body` directly inside `Gtk.Expander` with no height-capped `ScrolledWindow`, so large file reads or diffs blow out thread height. Unified diffs (`tool_text`, `answers.py:328-340`) are monochrome, collapsed `ToolRun` headers say only `"Completed N actions"` (`answers.py:403`), and failed tools stay collapsed.
- **Static progress text without spinner:** `start_progress()` (`launcher.py:868-875`) and `PENDING` visual placeholders (`answers.py:283`) show plain text (`"Thinking…"`, `"Preparing visual…"`) with no spinner or visual card frame.

---

### 2.3 Composer, Palette, Voice & Attachments (`launcher.py`, `palette.py`, `desktop.py`)

**Strengths**
- Draft + cursor + selection restoration across `/` palette sessions (`begin_search` / `leave_search`, `palette.py:161-177`) and session replay (`palette.py:426-442`) is clean and reliable.
- Subsequence ranking (`match_score`, `palette.py:44-63`) with recency weighting (`palette.py:187-193`) surfaces frequent actions fast.
- `Ctrl+Enter` direct file attachment from `/find` (`palette.py:451-455`) and live attachment preview popovers (`desktop.py:291-332`) support crisp desktop workflows.

**Observed Friction Points**
- **Hidden composer scrollbar on long drafts:** `entry_scroll` (`launcher.py:496-497`) uses `Gtk.PolicyType.EXTERNAL`, hiding scrollbars completely once prompts exceed 110 px.
- **Broken `[/] actions` pill visibility & overlay overlap risk:** `update_welcome()` (`launcher.py:600`) sets `show_slash = not start and empty and not self.busy and not self.history.get_visible()`, which hides `[/] actions` on both the welcome screen and active chats, yet displays it **while dictating** (`recording=True`) or when only attachments exist. Because `self.hint` (`launcher.py:499`) and `self.slash` (`launcher.py:501-505`) are sibling overlays inside the same `Gtk.Overlay`, showing `self.slash` next to a long hint without reserving trailing space risks text overlap.
- **Voice dictation timer bug, hold-only ergonomics & invisible transcription:**
  - **GLib timer self-removal bug:** In `desktop.py:487-488, 492-495, 502-508`, when the 60 s `record_timer` fires `voice_end()`, `voice_end()` calls `GLib.source_remove(self.record_timer)` on the currently executing source; similarly, when `voice_level()` detects `proc.poll() is not None` and calls `voice_end(discard=True)`, `voice_end()` calls `GLib.source_remove(self.mic_timer)` before `voice_level()` returns `False`, causing GLib double-removal warnings.
  - Dictation is hold-only (`Ctrl+Space`, with `palette.py:484-486` ending recording on either key release), has no clickable mic button, no elapsed/remaining timer toward the 60 s cutoff, no active indicator while Whisper transcribes on CPU (`recording` becomes `False` immediately at `desktop.py:505`), silent no-op if re-triggered while `self.capture` is busy (`desktop.py:470`), and no whitespace padding on `insert_at_cursor()` (`desktop.py:535`).
- **Clipboard image & empty-clipboard defects:** `selection(clipboard=True)` (`desktop.py:406-426`) calls only `read_text_async`; on image-only clipboards GTK4 raises `GLib.Error` in `read_text_finish()`, and on empty clipboards it displays the wrong primary-selection message `"No selection available. Copy text and use /clipboard."` (`desktop.py:416`). Attached files/folders have no quick suggestions (`desktop.py:271-289`), and App Mode's **"In this chat"** panel (`appmode.py:321-361`) makes draft/sent attachments non-interactive, omits `"Open folder"` on mentioned files, and hardcodes `text-x-generic-symbolic` (`appmode.py:356`).
- **Palette roughness:** `ICONS['expand']` (`palette.py:32`) uses `view-fullscreen-symbolic` instead of `focus-windows-symbolic` (used on the actual expand/collapse buttons at `launcher.py:514` and `appmode.py:92`); `navigate()` (`palette.py:300`) uses deprecated `row.get_allocation()`; `notice()` (`palette.py:133-145`) styles errors and confirmations identically; and `palette.py:309-311` blocks even local utilities (`=`, `/open`, `/find`, `/copy`) while Hermes is streaming.

---

### 2.4 Interactive Cards & Studio 2 (`interactive.py`, `card_web.py`, `studio.css`, `studio.js`)

**Strengths**
- Strict defense-in-depth: lazy WebKit import, ephemeral `NetworkSession`, dead proxy, strict `POLICY` (`card_web.py:14-16`), `sandbox="allow-scripts"`, `/proc` bwrap/seccomp/netns verification (`confined()`, `card_web.py:27-65`), isolated `hermes-layout` world, and SHA-256 session completion markers (`CardHost.eligible()`, `interactive.py:75-91`).
- `Card.scroll()` (`interactive.py:159-168`) captures vertical wheel scroll inline so WebViews never trap thread scrolling.

**Observed Friction Points**
- **Blank startup flash & no explicit Stop button:** `Card.start()` (`interactive.py:124-157`) shows a blank 400 px box while bwrap initializes and `srcdoc` loads; once running, there is no Stop button to terminate the WebKit process without hiding the launcher. Error messages in `Card.stop()` (`interactive.py:237`) stay dim gray.
- **Overflow clipping in Expanded window:** `card_web.py:72` injects `html,body{overflow:hidden!important}` across all frames, so even inside the Expanded `Adw.Window` (`interactive.py:198-210`) tall illustrations cannot scroll vertically.
- **Expanded window lacks `Escape` & toolbar actions:** `Adw.Window` (`interactive.py:201`) doesn't close on `Escape` and its `Adw.HeaderBar` has no Restart button.
- **Hardcoded accent & incomplete reduced-motion sync:** `card_web.theme()` (`card_web.py:68-82`) hardcodes blue `#87baff` / `#185abc` instead of using GNOME's system accent color, and does not propagate the launcher's `"Launcher animations" = Off` toggle into `studio.css` or `studio.js`'s SVG SMIL `<animateTransform>` (`studio.js:199, 231, 236`).
- **Studio 2 player DOM thrashing, keyboard & narrow-label issues:** `Sort` (`studio.js:266-269, 287`) overwrites `header.innerHTML` on every playback step (dropping focus/hover on `Edit`); `Hermes.player` (`studio.js:16-66`) lacks `Space`/`ArrowLeft`/`ArrowRight` shortcuts; bubble-sort labels (`studio.js:195`) use a fixed `17 px` font that can collide on 9–10 negative/two-digit numbers at 340 px width.

---

### 2.5 Pip Companion & GNOME Shell Extension (`companion.py`, `extension/extension.js`)

**Strengths**
- Multi-layer SVG Pip with clear state priority (`companion.status`, `companion.py:24-38`), audio-reactive wing/arc levels during dictation, and crisp state labels.
- Drag-over-Pip reveal (`extension.js:65-100`), bottom-anchored palette growth (`extension.js:150-157`), and verified synthetic paste (`extension.js:215-272`) integrate cleanly with GNOME Shell 51 / Wayland.

**Observed Friction Points**
- **Dead-end Paste dialog for blocked apps:** `extension.js:229-233` rejects terminals and password managers *after* the user has already opened the confirmation dialog (`desktop.py:600-655`) and clicked `"Paste answer"`, producing a vague `"Paste cancelled. Answer copied for manual paste."`.
- **Drop-over-Pip handoff lacks in-window target prompt:** Once hovering over top-bar Pip reveals the launcher, `.dropping` (`launcher.py:49-50`) shows only a 2 px outline upon pointer entry, without a clear `"Drop files to attach"` cue.
- **Stale `Pip.perk_timer`:** `Pip.perk()` (`companion.py:166-171`) leaves its 650 ms `GLib.timeout_add` running if `draw_pip()` replaces the `Pip` child during a state change.

---

### 2.6 Keyboard, Accessibility & Error States (`launcher.py`, `desktop.py`, `answers.py`, `backend.py`)

**Observed Friction Points**
- **`CAPTURE`-phase `Escape` hijacks sub-controls:** `launcher.py:434-438, 626-644` intercepts `Escape` before `self.chat_search` (`appmode.py:72`) can clear its query, does not collapse a narrow App Mode sidebar via `focus_editor()`, hides the compact launcher even while a permission prompt (`self.approvals`) is waiting, and destroys an active `<hermes-sort>` card when pressing `Escape` inside its inline edit input (`studio.js:263`).
- **Missing accessible labels:** `self.editor` (`launcher.py:490`) has no `Gtk.AccessibleProperty.LABEL`, `Visual` progress bars (`answers.py:146`) lack accessible labels, and permission cards (`launcher.py:1060-1093`) lack keyboard mnemonics and accessible announcement.
- **CSS transitions bypass reduced motion:** Six `transition:` rules in `launcher.py:31-32, 56-57, 63-64, 105, 118-119, 121` lack the `.motion` guard.
- **Silent offline startup & cached `unavailable` state:** When `hermes` is missing on startup (`backend.py:19-20`), Pip sleeps with no visible explanation until the user attempts a prompt; moreover `backend.py:19, 121` caches `self.hermes` and `self.unavailable` at init, so installing `hermes` without restarting requires re-checking `shutil.which("hermes")`.
- **Low-contrast hairlines in High Contrast mode:** `.hermes` tokens (`launcher.py:22-23`) use low-opacity `alpha(currentColor, .045–.08)` without high-contrast reinforcement.

---

## 3. Prioritized Improvement Roadmap

### P0 — High-Impact, Low-Risk Polish & Friction Fixes

#### P0.1 — Fix Micro-Feedback, Silent UI Gaps & Icon/Allocation Debt
- **Problem:**
  1. `Visual`'s copy button (`answers.py:161-163`) sets the clipboard silently with no `"Copied"` confirmation.
  2. `CodeBlock.copy_code()` (`answers.py:182-194`) and `Launcher.copy_button()` (`launcher.py:921-949`) do not remove their 1400 ms `GLib.timeout_add` timers on `destroy`.
  3. `launcher.py:1010` sets the active model ID as a tooltip on `self.hint`, which has `can_target=False` (`launcher.py:499`) and never receives hover events.
  4. `desktop.py:416` emits `"No selection available. Copy text and use /clipboard."` even when invoked via `/clipboard` (`clipboard=True`).
  5. `launcher.py:600` (`show_slash`) hides `[/] actions` during active chats and welcome screen, yet shows it while `self.recording` is `True`; additionally `self.hint` (`launcher.py:499`) and `self.slash` (`launcher.py:501-505`) share a `Gtk.Overlay` with no overlap guard.
  6. `_flush_replay()` (`launcher.py:962-975`) omits Copy buttons on earlier assistant replies in restored conversations.
  7. `ICONS['expand']` (`palette.py:32`) uses `view-fullscreen-symbolic` instead of `focus-windows-symbolic` (used at `launcher.py:514` and `appmode.py:92`), and `palette.py:300` calls deprecated `row.get_allocation()`.
- **Proposed UX Change:**
  - Give `Visual`'s copy button `"Copied"` + `done` CSS confirmation matching `CodeBlock` / `copy_button`, and cancel copy-reset timers in `destroy` handlers on `Visual`, `CodeBlock`, and `copy_button`.
  - Put the active agent and advertised model in the PR 4 composer chip. Display “Agent default” until options arrive. Remove the unreachable hint tooltip.
  - Show “Clipboard has no text” for an empty clipboard. For an empty selection offer **Attach clipboard**. Over 64,000 characters offer attachment as a file. Preview or remove before Send.
  - Make `show_slash` cleanly consistent (`empty and not self.busy and not self.recording and not self.reveal.get_reveal_child() and not start`) and prevent overlap by packing `self.hint` (`hexpand=True`) and `self.slash` side-by-side inside a single non-targeting horizontal `Gtk.Box` overlay child (so long placeholder text ellipsizes cleanly before `[/] actions`).
  - Append a Copy button row after each non-final replayed assistant turn in `_flush_replay()`.
  - Change `ICONS['expand']` (`palette.py:32`) to `'focus-windows-symbolic'`, and replace `row.get_allocation()` (`palette.py:300`) with `ok, bounds = row.compute_bounds(self.results)` (`adj.clamp_page(bounds.get_y(), bounds.get_y() + bounds.get_height())`).
- **Implementation Touchpoints:**
  - `answers.py`: `Visual.__init__`, `CodeBlock.__init__`, `CodeBlock.copy_code`
  - `launcher.py`: `build` (overlay hint/slash box), `draw_pip`, `update_welcome`, `copy_button`, `_flush_replay`, `event` (`"ready"`)
  - `desktop.py`: `Desktop.selection`
  - `palette.py`: `ICONS`, `Palette.navigate`
- **Constraints / Risks:** Keep the overlay placeholder box `can_target=False` so clicks anywhere in the prompt area focus `self.editor`. Verify `compute_bounds` returns `True` before reading `bounds` (fallback gracefully on unallocated rows).
- **Acceptance & Test Criteria:**
  - Test Visual copy feedback, recording hiding slash actions, earlier replay Copy buttons and the expand icon. Test the model chip with absent and changed options. Follow [§1.1](hermes_launcher_plan.md#11-protect-unfinished-work) for pre-palette Undo, edit invalidation, preserved drafts on navigation and capture guards.

#### P0.2 — Fix Local Timezones, Sidebar Flicker & Header Bar Chrome in App Mode
- **Problem:**
  - `day()` (`appmode.py:40-52`), `draw_chats()` (`appmode.py:266`), and `/history` (`palette.py:347`) display raw UTC dates/times instead of local timezone.
  - Starting a new chat's first turn clears `self.sessions = None` in **both** `submit_prompt()` (`launcher.py:820-822`) and `touch_session()` (`appmode.py:312`), causing the sidebar to flash blank (`"Loading conversations…"`) on every new conversation.
  - Clicking another chat while busy (`appmode.py:284-287`) calls `draw_chats()`, rebuilding up to 80 rows and resetting sidebar scroll position.
  - In `appmode.py:89, 96-98, 119-125`, `fullscreen_button` is packed before `chats_button`, and `center_bar` never updates `show_start_title_buttons` when `self.app_layout`'s left sidebar is hidden/collapsed.
- **Proposed UX Change:**
  - Add a small shared timestamp helper (parsing ISO-8601 including trailing `Z` and calling `.astimezone()`) used by `appmode.day()`, `appmode.draw_chats()` (`%H:%M`), and `palette.py:347` (`/history` showing local relative day or `YYYY-MM-DD`).
  - Keep visible rows during refresh. In PR 3 read the local metadata index and upsert by `(instance_id, native_session_id)` without blanking the list.
  - Reselect the active row by both IDs without rebuilding when busy, recording or awaiting capture. Use the same pair for `open_chat`, `touch_session` and palette restore. Test duplicate native IDs across instances.
  - Pack `chats_button` *before* `fullscreen_button` in `self.center_bar` (`appmode.py:96-125`), and bind `self.app_layout`'s `show-sidebar` / `collapsed` state to `self.center_bar.set_show_start_title_buttons(not (app_layout.get_show_sidebar() and not app_layout.get_collapsed()))` so start-side window buttons (if enabled by the user's GNOME layout) appear on whichever left pane is outermost.
- **Implementation Touchpoints:**
  - `appmode.py`: `day`, `init_app_mode`, `draw_chats`, `open_chat`, `touch_session`
  - `launcher.py`: `submit_prompt` (`820-822`)
  - `palette.py`: `refresh` (`347`)
- **Constraints / Risks:** Handle naive or malformed timestamps safely in `day()` without raising `ValueError`, preserving `"Earlier"` fallback.
- **Acceptance & Test Criteria:**
  - `tests.py`: unit test local-timezone date/time conversion across a midnight UTC boundary; verify `chats_button` precedes `fullscreen_button` in `center_bar`; verify starting a new chat and finishing a turn does not blank `chat_list` to `"Loading conversations…"`.

#### P0.3 — Fix `Escape` & Focus Traps Across App Mode, Approvals & Interactive Cards
- **Problem:**
  - `launcher.py:434-438, 626-644` intercepts keys in `Gtk.PropagationPhase.CAPTURE`:
    1. Pressing `Escape` while typing in `self.chat_search` (`appmode.py:72`) intercepts the key before `Gtk.SearchEntry`'s `stop-search` runs, and calls `self.editor.grab_focus()` instead of `self.focus_editor()` (leaving a collapsed overlay sidebar open). Note: in GTK4, `self.chat_search.has_focus()` is always `False` because the internal `Gtk.Text` holds focus!
    2. Pressing `Escape` in compact mode while `self.approvals` is non-empty hides the launcher immediately, leaving the pending approval hidden until timeout.
    3. Pressing `Escape` while interacting with an inline `Card` (such as cancelling `<hermes-sort>`'s inline Edit at `studio.js:263`) hides the compact launcher and destroys the WebView.
  - Expanded `Card.enlarge()` `Adw.Window` (`interactive.py:201`) has no `Escape` close shortcut.
- **Proposed UX Change:**
  - In `launcher.py:key()`:
    - Detect chat search focus properly via `focus and focus.get_ancestor(Gtk.SearchEntry) is self.chat_search`. On `Escape`: if `self.chat_search.get_text()` is non-empty, return `False` so `SearchEntry` clears its query; if empty, call `self.focus_editor()` (which collapses an overlay sidebar and focuses `self.editor`).
    - When `self.app_mode` and `key == Gdk.KEY_Escape`, call `self.focus_editor()` (instead of raw `self.editor.grab_focus()`).
    - When `focus` is inside a `Card` (`focus and focus.get_ancestor(Card)`) and `key == Gdk.KEY_Escape`: because WebKitGTK handles key events over async IPC (GTK `CAPTURE` cannot synchronously know whether page JS consumed `Escape`), let `Escape` move focus back to `self.editor` on the first press in compact mode (preventing accidental launcher dismissal while never trapping keyboard users inside the WebView), or allow a dedicated `Escape` propagation in `BUBBLE` phase only when the WebView is focused inside the expanded dialog.
    - When `not self.app_mode` and `self.approvals` is non-empty on `Escape`: require a second press within 4 s (first press shows `"Permission request waiting — press Esc again to hide."`), preventing accidental dismissal.
  - In `Card.enlarge()` (`interactive.py:201`), attach a `Gtk.ShortcutController` in **`Gtk.PropagationPhase.BUBBLE`** binding `Escape` -> `dialog.close()` (and `Ctrl+W` in `CAPTURE`), so inner controls like `<hermes-sort>`'s Edit input get first chance to handle `Escape` while `Ctrl+W` or a second `Escape` reliably closes the window.
- **Implementation Touchpoints:**
  - `launcher.py`: `key` (`626-644`)
  - `appmode.py`: `focus_editor` (`158-161`)
  - `interactive.py`: `Card.enlarge` (`198-210`)
- **Constraints / Risks:** Preserve existing `tests.py --gui` behaviors (`Escape` closes palette at `palette.py:449`, hides idle compact launcher at `launcher.py:637`, and never closes App Mode).
- **Acceptance & Test Criteria:**
  - `tests.py --gui`: test `Escape` inside `chat_search` (first clears text, second collapses narrow sidebar and focuses editor); test `Escape` with active `approvals` preserves window on first press and hides on second; test `Ctrl+W` / `Escape` closes enlarged card dialog cleanly.

#### P0.4 — Balance App Mode Empty "New Chat" Layout & Restore Composer Scrollbar
- **Problem:**
  - In App Mode on a new chat, `self.history` is hidden (`launcher.py:714`) while its parent `overlay` keeps `vexpand=True` (`appmode.py:199`), pushing the composer, starters, and shortcut bar to the bottom of an empty pane.
  - `entry_scroll` (`launcher.py:496-497`) uses `Gtk.PolicyType.EXTERNAL`, giving zero scrollbar feedback on multiline drafts exceeding 110 px.
- **Proposed UX Change:**
  - Keep `overlay` visible (do not hide it) and toggle `self.history.get_parent().set_vexpand(self.app_mode and self.history.get_visible())` alongside `self.root.set_valign(Gtk.Align.CENTER if (self.app_mode and not self.history.get_visible()) else Gtk.Align.FILL)`. Importantly, **keep `valign=CENTER` when `/` palette opens on an empty App Mode chat** so the composer does not vertically teleport when toggling `/`!
  - Switch `entry_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)` so GTK4 overlay scrollbars appear automatically on long drafts.
- **Implementation Touchpoints:**
  - `launcher.py`: `build` (`497`), `update_welcome` (`589-604`), `reset` (`714`)
  - `appmode.py`: `set_app_mode` (`199`)
- **Constraints / Risks:** Compact mode must remain `Gtk.Align.FILL` and retain its exact height bounds (`155 <= height < 280` in `tests.py:606, 873`).
- **Acceptance & Test Criteria:**
  - `tests.py --gui`: existing height checks (`606, 873`) pass unchanged; in App Mode `new_chat()`, `self.root.get_valign() == Gtk.Align.CENTER` both before and while opening `/`, switching to `Gtk.Align.FILL` once `self.history` is visible.

#### P0.5 — Close Reduced-Motion, Accessibility & Wayland Pin Always-On-Top Gaps
- **Problem:**
  - Six CSS `transition:` rules in `launcher.py:31-32, 56-57, 63-64, 105, 118-119, 121` execute even when `.motion` is absent.
  - `"Launcher animations" = Off` is not propagated into WebKit cards—and SVG SMIL `<animateTransform>` (`studio.js:199, 231`) ignores CSS `animation: none`, checking only `prefers-reduced-motion` (`studio.js:236`).
  - `self.editor` (`launcher.py:490`) has no `Gtk.AccessibleProperty.LABEL`; `Visual` progress bars (`answers.py:146`) lack accessible labels; `Pip.perk_timer` (`companion.py:166-171`) is not removed on `unmap`.
  - Pinned compact launcher loses GNOME Shell `make_above()` after hide/show on Wayland because `present_launcher()` never re-sends `Pin(True)` on remap. (Note: `extension.js:37` runs `_center(win)` synchronously on `map` before D-Bus `Pin` arrives, so this client-only fix restores always-on-top; preserving dragged pinned position across hide/show would require extension-side tracking.) Also note `companion.py:43` (`.pip-button { padding: 2px; }`) intentionally overrides `launcher.py:56` (`padding: 0`) via `CSS + companion.CSS` and must be preserved.
- **Proposed UX Change:**
  - Move all six unguarded `transition:` properties in `launcher.py` `CSS` under `.motion` selectors.
  - Add `reduced_motion=False` to `card_web.theme(view, dark, ..., reduced_motion=False)` injecting `--reduced-motion: 1` (plus `animation: none !important; transition: none !important` on `html[data-studio] *`), and check `getComputedStyle(document.documentElement).getPropertyValue('--reduced-motion').trim() === '1'` alongside `matchMedia('(prefers-reduced-motion: reduce)').matches` in `studio.js:236` so SMIL `<animateTransform>` is stripped too.
  - Delegate theme refresh from `Launcher.update_motion()` (`launcher.py:387-399`) through `if hasattr(self, "card_host"): self.card_host.refresh_theme()` (no-op when no card is active, so `test_reduced_motion` at `tests.py:184` with a bare `Mock()` never crashes or imports WebKit).
  - Add `Gtk.AccessibleProperty.LABEL` to `self.editor` (`"Message prompt"`), each `Visual` `Gtk.ProgressBar` (`f"{row[0]}: {row[1]}"`), and icon-only buttons; cancel `Pip.perk_timer` in an `unmap` handler (`companion.py:145-176`).
  - Add `silent=False` to `Desktop.bridge()` (`desktop.py:538-551`) so background re-sync suppresses the `"Pinned against focus loss"` notice when the extension is absent. Mark `self._pin_sync_needed = True` in `hidden()` (`launcher.py:606`) and re-send `Pin(True)` silently once in `focus_changed()` (`launcher.py:618`) when `window.is_active()` and `self.pinned and not self.app_mode`.
- **Implementation Touchpoints:**
  - `launcher.py`: `CSS`, `build`, `update_motion`, `hidden`, `focus_changed`
  - `desktop.py`: `bridge`
  - `companion.py`: `Pip.__init__`, `Pip.settle`
  - `answers.py`: `Visual.__init__`
  - `card_web.py`: `theme`; `interactive.py`: `CardHost.refresh_theme`, `Card.start`; `studio.js`: `diagram` (`236`)
- **Constraints / Risks:** Keep `companion.py:43` intact. Scope Wayland pin re-sync strictly to restoring `make_above()` without touching `extension.js`.
- **Acceptance & Test Criteria:**
  - `tests.py`: `test_reduced_motion` (`184`) passes without importing WebKit; add assertion that `CSS` has no unguarded `transition:` outside `.motion`.
  - `trials/isolation.py`: verify `theme(view, True, reduced_motion=True)` suppresses `<animateTransform>` in `<hermes-sort>` without weakening CSP.

#### P0.6 — Modernize Preferences (`Adw.PreferencesDialog`) & Clarify Dependencies
- **Problem:**
  - `desktop.py:170-228` uses deprecated `Adw.PreferencesWindow`, lacks `try/except (OSError, GLib.Error)` around `config.save_to_file()` (`desktop.py:181`) and `OSError` handling around `gnome-control-center` (`desktop.py:204`), omits subtitles on all 6 switches, leaves `interactive` sensitive when `visuals` is off, and hides whether the async sandbox probe (`card_host.checking` / `card_host.ready`) succeeded.
- **Proposed UX Change:**
  - Migrate to `Adw.PreferencesDialog` with the current product name, presented via `prefs.present(self.window)` and tracked via `closed`. Share capability and setup state with PR 5.
  - Wrap `self.config.save_to_file()` in `try/except (OSError, GLib.Error)` calling `self.notice(...)` on failure; wrap `subprocess.Popen(['gnome-control-center', 'keyboard'])` in `try/except OSError`.
  - Add clear subtitles to all 6 `Adw.SwitchRow` items:
    - `notify`: `"Show a notification when a reply finishes while hidden"`
    - `dismiss`: `"Hide the compact launcher on focus loss unless pinned"`
    - `dark`: `"Always use the dark style instead of following GNOME"`
    - `visuals` — “Request native tables, bar charts and steps”
    - `interactive` — Show sandbox checking, unavailable or ready separately from whether the selected agent can supply cards. Disable when visuals are off. Probe and run eligible cards independently of the legacy Hermes skill. Test click-to-run replay after skill removal and reject receipts belonging to another instance.
    - `animate`: `"Opening transitions, message motion, and Pip"` or `"Disabled in GNOME Accessibility settings"` when `gtk-enable-animations` is `False`.
  - Display shortcuts using right-aligned `keycap` suffix widgets instead of flat subtitles.
- **Implementation Touchpoints:**
  - `desktop.py`: `Desktop.preferences` (`170-228`)
- **Constraints / Risks:** Verify `self.open_modal(prefs)` / `closed` -> `self.dialog_closed(prefs)` prevents unpinned compact dismissal on Wayland.
- **Acceptance & Test Criteria:**
  - `tests.py --gui`: open `app.preferences()`, verify toggling `visuals` toggles `interactive` row sensitivity, verify `closed` clears `app.modal` and restores focus to `app.editor`.

#### P0.7 — Fix Offline Startup Cue & Voice Dictation GLib Timer Bug
- **Problem:**
  - **Voice timer self-removal bug (`desktop.py:487-488, 492-495, 502-508`):** Calling `GLib.source_remove(self.record_timer)` inside `voice_end()` when triggered by `record_timer` itself—or removing `self.mic_timer` inside `voice_end()` when called from `voice_level()` which then returns `False`—triggers GLib double-removal critical warnings.
  - **Silent offline startup & stale binary cache (`backend.py:19-20, 121`):** If `hermes` is absent on launch, Pip starts asleep with zero explanation until the first submit, and `self.hermes`/`self.unavailable` are cached once in `__init__` so retrying after installation fails until the launcher restarts.
- **Proposed UX Change:**
  - In `desktop.py`: initialize `self.record_timer = self.mic_timer = None`; in `voice_level()`, clear `self.mic_timer = None` before calling `voice_end(discard=True)`; invoke `record_timer` via a tiny wrapper that sets `self.record_timer = None` and returns `False` after calling `voice_end()`; in `voice_end()`, remove each timer only if non-`None` and immediately reset it to `None`.
  - Refresh the configured command’s availability on Retry. In PR 2 share the same per-instance status object with setup and diagnostics. Passive checks stop at initialize.
  - Show a specific remedy for a missing agent and offer **Set up**. Keep local actions available, preserve the draft and remember a local-only exit from setup.
- **Implementation Touchpoints:**
  - `desktop.py`: `setup_desktop`, `voice_start`, `voice_level`, `voice_end`
  - `backend.py` — driver availability and retry
  - `launcher.py`: `reset`
- **Constraints / Risks:** Preserve `tests.py:885-887` (`app.backend.command = ["/nonexistent/hermes"]` -> `pip_state == "asleep"`).
- **Acceptance & Test Criteria:**
  - Test the 60 s timer and dead-process paths for double removal. Install a previously missing CLI and verify Retry works without restarting or creating a session.

---

### P1 — Meaningful UX & Workflow Upgrades

#### P1.1 — Upgrade Markdown Rendering, Code/Tool Readability & Progress Indicators
- **Problem:**
  - `prose_markup()` (`answers.py:58-73`) leaves `*italic*`, `_italic_`, `[links](https://...)`, `> blockquotes`, `---`, and Markdown pipe tables as raw text.
  - `Tool` (`answers.py:356-357`) has no height cap or copy button on expanded outputs; diffs (`answers.py:328-340`) are monochrome; collapsed `ToolRun` headers (`answers.py:403`) omit tool names; failed tools stay collapsed.
  - `start_progress()` (`launcher.py:868-875`) and `PENDING` visual placeholders (`answers.py:283`) lack spinners or visual framing.
- **Proposed UX Change:**
  - **Lean, safe Markdown (`answers.py`):**
    - Replace `INLINE` (`answers.py:17`) with a **single-pass alternating regex** matching (1) `` `code` ``, (2) `**bold**`, (3) `[label](https?://...)`, and (4) word-boundary-guarded `*italic*` / `_italic_`—preserving `tests.py:586` (`"**a \`b** c\`"`) and preventing `_` from ever matching inside Pango `font_family="monospace"` attributes!
    - Render validated `http://`/`https://` links with Pango `<a href="...">` and connect `Gtk.Label::activate-link` to a handler that opens ONLY `http`/`https` URIs via `Gio.AppInfo.launch_default_for_uri` and **returns `True` unconditionally** (blocking GTK fallback for any other scheme).
    - Keep `prose_markup()` pure Pango markup (no widget splitting inside prose): style `> ` blockquotes via dimmed/indented `▎ ` prefix and `---` via a subtle thin rule (`───────` dim span).
    - Detect completed GFM pipe tables (header + `|---|` separator + ≤20 rows × ≤6 cols, only when not mid-streaming on the final incomplete line) in `AnswerView.render()` and render via existing native `Visual("table", rows)`—keeping `blocks()` returning `(lang, str)` tuples so `markup()` (`answers.py:76`) and `reply_files()` (`answers.py:225`) remain 100% string-safe.
  - **Tool readability (`answers.py`):**
    - Define a local `_scroll(child, limit)` helper inside `answers.py` (do **not** import `scroll()` from `launcher.py`, which would create a circular import) and wrap `Tool.body` in `_scroll(self.body, 260)` plus a compact `Copy` button.
    - Colorize unified diff lines (`+`, `-`, `@@`) using escaped Pango markup whose hex colors are resolved dynamically from `Adw.StyleManager.get_default()` (`get_dark()`, `get_high_contrast()`), since Pango cannot evaluate CSS `var(...)`.
    - Auto-expand `Tool` **only on transition into `"failed"`** (`old_status != "failed"` in `Tool.update()`), respecting manual collapse afterward.
    - Enrich `ToolRun` collapsed headers (`answers.py:403`) to `"Completed 3 actions · Read, Search, Check"` (deduplicated, ellipsized).
  - **Progress & Pending Visuals:**
    - Decorate the single event-derived status line from launcher §1.2 with a 14 px `Adw.Spinner`. Keep pending visuals labeled “Preparing visual…”. Use static icons when motion is off. Never replace the current state with random phrases.
- **Implementation Touchpoints:**
  - `answers.py`: `INLINE`, `prose_markup`, `AnswerView.render`, `Tool.__init__`, `Tool.update`, `ToolRun.regroup`, `tool_text`, `_scroll`
  - `launcher.py`: `CSS`, `start_progress`, `update_motion`
- **Constraints / Risks:** No circular imports between `answers.py` and `launcher.py`. Never allow non-`http(s)` schemes in `activate-link`. Avoid catastrophic backtracking in inline regexes.
- **Acceptance & Test Criteria:**
  - `tests.py`: `test_render` (`580-589`, including `"**a \`b** c\`"`) passes; add unit tests for italics, `snake_case` non-italics, safe `https://` links, rejected `javascript:`/`file://` links, GFM pipe tables -> `Visual("table", ...)`, diff markup escaping, and `ToolRun` summary labels.
  - `tests.py --gui`: verify failed tool auto-expands on transition and stays collapsed if user closes it before another update; verify expanded tool height stays bounded ≤ 280 px.

#### P1.2 — Make Voice Dictation Resilient, Transparent & Accessible
- **Problem:**
  - Dictation (`desktop.py:469-536`) is hold-to-talk only (`Ctrl+Space`), lacks a clickable mic button, shows no timer toward the 60 s limit, drops Pip to `idle` while CPU Whisper transcribes, silently no-ops if re-triggered while `self.capture` is busy, and does not pad whitespace on `insert_at_cursor()` (`desktop.py:535`).
- **Proposed UX Change:**
  - Wrap `self.mic` in a compact `self.mic_bar` strip showing: mic icon, `self.mic` `Gtk.LevelBar`, elapsed/max timer (`0:08 / 1:00`, warning tint in final 10 s), and inline **Stop** + **Discard** (`×`) buttons. Update `launcher.py:538` (`for widget in (self.history, self.chips, self.mic_bar):`) so `update_welcome()` reacts cleanly.
  - Support both hold-to-talk (`Ctrl+Space` held) and **click-to-toggle** dictation (via `/voice` palette action and a welcome-bar/composer mic button) by tracking `self._voice_hold = True/False` so `palette.py:484-486` (`released()`) only stops hold-initiated recordings!
  - During local CPU transcription (`self.transcribing = True`), reuse Pip's existing `"working"` mood (preserving `tests.py:667` icon checks and `test_pip_priority` at `tests.py:175` without adding new SVG asset sets) while showing `"Transcribing locally…"` with a motion-aware spinner in `self.mic_bar`; show `"Still transcribing previous recording…"` if triggered again mid-run.
  - Pad a leading space in `desktop.py:535` when inserting into non-empty text not ending in whitespace.
- **Implementation Touchpoints:**
  - `desktop.py`: `init_attachment_tools`, `voice_start`, `voice_level`, `voice_end`
  - `launcher.py`: `build` (`538`), `build_shortcuts`, `update_pip`
  - `palette.py`: `ACTIONS`, `ICONS`, `VERBS`, `run_action`, `released` (`484-486`)
- **Constraints / Risks:** Keep `companion.status()` signature backwards-compatible (`test_pip_priority`, `tests.py:175`) and `tests.py:668-675` Pip `listening` level checks intact.
- **Acceptance & Test Criteria:**
  - `tests.py`: unit test whitespace padding, hold-vs-toggle release guard, and timer formatting; existing `test_pip_priority` and `test_mic_level` pass.
  - Manual PipeWire test: verify hold-to-talk, click-to-toggle, 60 s cutoff without GLib warnings, Escape discard, and visible transcribing indicator until text inserts.

#### P1.3 — Upgrade Attachments, Clipboard Images & Interactive "In This Chat" Panel
- **Problem:**
  - `selection(clipboard=True)` (`desktop.py:406-426`) cannot attach clipboard images (GTK4 raises `GLib.Error` on image-only clipboards in `read_text_finish()`), and pasting an image in `self.editor` does nothing.
  - Attached documents/code/folders get no quick suggestions (`desktop.py:271-289`).
  - Attachment preview popovers (`desktop.py:291-332`) have no Open/Copy/Remove actions.
  - App Mode's **"In this chat"** panel (`appmode.py:321-361`) renders draft/sent attachments as static rows, lacks `"Open folder"` on mentioned files, and hardcodes `text-x-generic-symbolic` (`appmode.py:356`).
  - Dragging files over top-bar Pip into the launcher shows only a 2 px `.dropping` outline (`launcher.py:49-50`).
- **Proposed UX Change:**
  - **Clipboard images:** In `selection(clipboard=True)`, inspect `clip.get_formats()` (and handle `GLib.Error` from `read_text_finish()`) to fall back to `clip.read_texture_async()`, encoding PNG bytes (enforcing the 4 MiB cap) into an `ImageBlock` named `"Clipboard image"` and triggering `caught-img` on Pip. Also connect `self.editor`'s **`Gtk.TextView::paste-clipboard`** signal (catching `Ctrl+V`, `Shift+Insert`, and context-menu Paste): if clipboard has a texture and no plain text, stop emission and attach the image as a chip.
  - **File/Folder suggestions:** Extend `draw_suggestions()` (`desktop.py:271-289`) with `"Summarize"`, `"Explain"`, `"Review"` for non-image files and `"Summarize folder"` for folders.
  - **Preview popover actions:** Structure `attachment_chip()` (`desktop.py:291-332`) with an outer `popover_box` containing: (1) header, (2) scrollable `body_box` (which `inspect()` at `319-322` clears and refills), and (3) a persistent footer outside `body_box` with `"Copy text"` (for text clips), `"Open folder"` / safe `"Open"` (for local files), and `"Remove"`.
  - **Interactive "In this chat" panel (`appmode.py:321-361`):**
    - `"In draft"` rows: add a `×` remove suffix button wired to `self.remove_item`.
    - `"Sent"` rows with local paths: offer `"Open folder"` (`folder-open-symbolic`) for all existing local files/folders, and offer direct `"Open"` **only** when `export_file(path) == path` (never calling `launch_default_for_uri()` on arbitrary executable `.sh`/`.desktop`/binary attachments!).
    - `"Mentioned in replies"` rows: add `"Open folder"` beside `"Open"` and resolve icons via `Gio.content_type_get_symbolic_icon` (falling back to `text-x-generic-symbolic`).
  - **Drop cue:** Show a subtle overlay pill (`"Drop files or folders to attach"`) while `DropTarget.current-drop` is active (`palette.py:127-131`).
- **Implementation Touchpoints:**
  - `desktop.py`: `selection`, `draw_suggestions`, `attachment_chip`, `attach_texture`
  - `launcher.py`: `build` (`paste-clipboard` handler), `CSS`
  - `appmode.py`: `draw_context`, `open_mentioned`
  - `palette.py`: `init_palette`
- **Constraints / Risks** — Keep the 4 MiB image limit, eight-attachment cap and `export_file()` allowlist. On agent change retain the draft and chips locally. Mark unsupported images visibly and block Send before clearing the composer. Never silently drop or transfer attachments.
- **Acceptance & Test Criteria:**
  - `tests.py`: unit test file/folder suggestions, clipboard texture fallback on `GLib.Error` from text read, 4 MiB rejection, and non-executable guard for `"Sent"` panel Open buttons.
  - `tests.py --gui` — Reopen a preview twice, remove a draft chip and open a mentioned folder. Switch to a text-only agent with an image attached. Assert no send, no dropped chip and successful recovery by switching back or removing it.

#### P1.4 — Semantic Notices, Safe Keyboard Approvals & Smarter Paste Confirmation
- **Problem:**
  - `notice()` (`palette.py:133-145`) styles errors, warnings, and confirmations identically in dim gray with a 6 s expiry.
  - Permission cards (`launcher.py:1060-1093`) have no keyboard mnemonics or accessible announcement.
  - Paste confirmation (`desktop.py:600-655`) presents a dialog even when the target is a blocked terminal/password manager (`extension.js:229-230`), failing only after the user clicks `"Paste answer"`.
- **Proposed UX Change:**
  - **Semantic notices:** Add `level="info"` (`info` | `success` | `warning` | `error`) to `notice()` with a 14 px symbolic icon, semantic CSS tint (`.note.error`, `.note.warning`, `.note.success`), 10 s expiry for errors (cleared on next input), and `Gtk.AccessibleRole.STATUS`.
  - **Safe keyboard approvals:** Add mnemonics **`_Deny` (`Alt+D`)** and **`A_llow once` (`Alt+L`)** (`use_underline=True`) on permission buttons (`launcher.py:1089-1091`) **without stealing keyboard focus from `self.editor`** (preventing a typing user from accidentally pressing Space/Enter to approve a tool call!). Announce incoming approval via `Gtk.Accessible.announce()`.
  - **Paste confirmation** — Treat the window class as advisory. For blocked targets leave the clipboard untouched and offer **Copy answer**. Keep the Shell check authoritative. Otherwise show a preview with counts, Cancel as default and an unstyled Paste button. Replace the clipboard only after explicit confirmation.
- **Implementation Touchpoints:**
  - `palette.py`: `init_palette`, `notice`
  - `launcher.py`: `CSS`, `show_permission` (`1060-1093`)
  - `desktop.py`: `replace` (`600-655`)
- **Constraints / Risks:** Verify `Alt+D` and `Alt+L` do not collide with `shortcuts.LOCAL` (`shortcuts.py:12-27`). Never auto-focus `Allow once` or style `Paste answer` as primary/default.
- **Acceptance & Test Criteria:**
  - Test mnemonic conflicts, error styling and retained editor focus. Assert pre-blocked targets and Cancel preserve the clipboard. Verify explicit Copy works without the extension. Reject changed targets, lock and clipboard races at paste time.

#### P1.5 — Interactive Card Loading, System Accent, Expanded Scroll & Studio 2 Polish
- **Problem:**
  - `Card.start()` (`interactive.py:124-157`) flashes a blank 400 px box while bwrap starts, has no Stop button once live, and styles error messages (`interactive.py:237`) as dim gray.
  - `card_web.py:68-82` hardcodes blue accent (`#87baff` / `#185abc`) and enforces `overflow:hidden!important` even inside the expanded `Adw.Window`.
  - `studio.js:266-269, 287` overwrites `header.innerHTML` every step (dropping focus/hover on `Edit`); `Hermes.player` (`studio.js:16-66`) lacks keyboard controls; bubble-sort labels (`studio.js:195`) use a fixed `17 px` font that can collide on narrow widths.
- **Proposed UX Change:**
  - **Native startup & Stop button:** Wrap `self.stage` in a `Gtk.Overlay` displaying a motion-aware `Adw.Spinner` + `"Starting isolated view…"` until `card_web.load` finishes injection; add a `Stop` (`media-playback-stop-symbolic`) icon button beside `Restart` and `Expand` while `self.view` is live; apply `.error` CSS class to `self.status` when `stop(message)` receives an error.
  - **System accent sync (outside `card_web.py`):** Resolve GNOME's accent color in **`interactive.py`** via `style.get_accent_color().to_standalone_rgba(dark)` (never import `Adw` inside `card_web.py`, keeping standalone `python3 card_web.py` probe and `trials/isolation.py` intact!) and pass it as an optional `accent=None` CSS color string to `card_web.theme(view, dark, accent=None, reduced_motion=False, scrollable=False)`. Connect `notify::accent-color` alongside `notify::dark` and disconnect both in `Card.stop()`.
  - **Expanded-view scrolling:** Because `Card.scroll()` (`interactive.py:159-168`) captures vertical wheel scrolling inline, keep `overflow: hidden` inline and pass `scrollable=True` only while enlarged in `self.dialog` (`enlarge()` / `collapse()`), setting `overflow-y: auto !important` on the **inner `iframe` `html, body`** (never the outer `SHELL`).
  - **Studio 2 player polish (`studio.js`):**
    - Create `<strong>`, `<span>`, and `<button>` once in `Sort.title()` and update only `.textContent` per step (`studio.js:287`), preserving `Edit` focus/hover during playback.
    - Add container-level `keydown` shortcuts in `Hermes.player` (`ArrowLeft`/`ArrowRight`, `Home`/`End`, and `Space` **ignoring `<input>`, `<select>`, `<textarea>`, and `<button>` targets** so Space on a focused button doesn't double-toggle Play/Pause).
    - Scale bubble-sort value label font size with bar spacing (`Math.min(17, Math.max(11, Math.round(step * 0.34)))`) at `studio.js:195`.
- **Implementation Touchpoints:**
  - `interactive.py`: `Card.__init__`, `Card.start`, `Card.enlarge`, `Card.collapse`, `Card.stop`
  - `card_web.py`: `theme` (`68-82`), `load`
  - `studio.js`: `player` (`16-66`), `diagram` (`195`), `Sort` (`266-289`)
  - `studio.css`: focus ring / expanded scroll polish
- **Constraints / Risks:** Zero new host bridges or page-world message handlers; `card_web.py` remains pure GTK4/WebKit6 with zero `Adw` dependency.
- **Acceptance & Test Criteria:**
  - `python3 trials/isolation.py` passes all 5 tests; extend `test_sorting_players` to assert: (a) `Edit` button DOM node identity (`===`) persists across `player.seek()`, (b) `ArrowRight`/`Space` keyboard shortcuts work and `Space` on Reset button does not toggle play, and (c) 10 two-digit negative numbers scale labels cleanly.

---

### P2 — Deeper Polish, Visual Craft & Power-User Features

#### P2.1 — Palette Ergonomics, Non-Blocking Local Utilities & Header Quick Actions
- **Problem:**
  - While Hermes is busy, `palette.py:309-311` blocks even local read-only utilities (`=`, `/open`, `/find`, `/copy`, `/pin`, `/expand`, `/preferences`).
  - Palette navigation lacks `Tab` command completion, `Page_Up`/`Page_Down`, matched-character highlighting, and a truncation hint when `/find` hits its 2 s / 30-result cap (`actions.py:52, 64`).
  - Compact mode's `.conversation` header (`launcher.py:457-461`) has no New Chat button, and App Mode has no visible Preferences button.
- **Proposed UX Change:**
  - Allow local non-mutating palette actions (`=`, `/open`, `/find`, `/copy`, `/pin`, `/expand`, `/preferences`) while `self.busy` is `True`; **suppress the `'Send to Hermes'` fallback** (`palette.py:194-196`) while busy and keep chat/session-mutating commands (`/new`, `/history`, `/skill`, `HERMES_COMMANDS`) blocked (preserving `tests.py:732`).
  - Add `Tab` completion for the selected `/command` when `self.reveal.get_reveal_child()` and `self.editor.has_focus()`, `Page_Up`/`Page_Down` row jumps, bold/accent Pango highlight on matched substrings, and a subtle footer hint when `/find` truncates at 30 items or 2 s.
  - Add a subtle `list-add-symbolic` ("New chat (Ctrl+N)") button in compact `.conversation` (leveraging existing `.conversation button` CSS at `launcher.py:71`) and a `preferences-system-symbolic` button in App Mode's sidebar header bar (`appmode.py:78`).
- **Implementation Touchpoints:**
  - `palette.py`: `toggle_menu`, `commands` (`195`), `run_action`, `refresh` (`309`), `show_rows`, `navigate`, `quick_key`, `search_files`
  - `actions.py`: `files` (`43-66`)
  - `launcher.py`: `build` (`457`); `appmode.py`: `init_app_mode` (`78`)
- **Constraints / Risks:** Do not steal `Tab` when the palette is closed. Keep `tests.py:695, 732` passing.
- **Acceptance & Test Criteria:**
  - `tests.py --gui`: verify `= 2+2` returns `"4"` while `app.busy = True`, `run_action("new")` remains blocked while busy, and `Tab` completes `/fi` -> `/find `.

#### P2.2 — Thread Scroll Cue & History Sidebar Polish
- **Problem:**
  - When scrolled up during streaming, `self.jump` (`launcher.py:463-466`) gives no indication that new tokens are actively arriving below.
  - In App Mode, `draw_chats()` (`appmode.py:246-271`) caps at 80 rows with no refresh button or truncation caption, and searches only `title`/`sessionId`.
- **Proposed UX Change:**
  - While `self.busy` and not following, swap `self.jump`'s CSS class from `"circular"` to **`"pill"`** (showing `"New output ↓"`), restoring `"circular"` + icon-only `go-down-symbolic` when idle so text never clips inside a circle.
  - Add a compact refresh button in the sidebar header/search area, include non-home `cwd` basename as an extra search field, and place a `"Showing 80 of N chats — search to filter"` caption **outside `self.chat_list`** (below its `ScrolledWindow`, avoiding non-session rows that would break `chat_header`/`open_chat` accessing `row.day_label` / `row.session`).
- **Implementation Touchpoints:**
  - `launcher.py`: `build` (`463`), `track_scroll`, `event` (`"text"`, `"done"`)
  - `appmode.py`: `init_app_mode`, `draw_chats`
- **Constraints / Risks:** Preserve `tests.py:766-768` (`assert app.jump.get_visible()`, `app.jump.emit("clicked")`).
- **Acceptance & Test Criteria:**
  - `tests.py --gui`: verify `jump` toggles `"pill"` vs `"circular"` cleanly and clicks scroll to bottom; unit test sidebar truncation caption with >80 mock sessions without `AttributeError`.

#### P2.3 — High-Contrast Accessibility Tokens
- **Problem:**
  - `.hermes` tokens (`launcher.py:22-23`) rely on low-opacity `alpha(currentColor, .045–.08)` that lose edge contrast in GNOME High Contrast mode.
- **Proposed UX Change:**
  - Connect `Adw.StyleManager.get_default().connect("notify::high-contrast", ...)` to toggle a `.high-contrast` CSS class on `self.root`, overriding `--hairline` with Libadwaita's `--border-color` (or `alpha(currentColor, .4)`) and adding crisp 1 px borders on `.question`, `.visual`, `.code`, `.chip`, and `.app .composer`.
- **Implementation Touchpoints:**
  - `launcher.py`: `CSS` (`22-23`), `build`
- **Constraints / Risks:** Keep default (non-high-contrast) appearance identical.
- **Acceptance & Test Criteria:**
  - Visual check under GNOME Accessibility → High Contrast (light and dark): cards, composer, chips, and permission cards show crisp borders; `test_render` (`tests.py:580-585`) passes with zero CSS parse errors.

#### P2.4 — Expanded Card In-Place Restart & Studio 2 Source Note
- **Problem:**
  - `Card.enlarge()` (`interactive.py:198-210`) opens an `Adw.Window` with an empty `Adw.HeaderBar()`, forcing users to close the window to Restart. (Note: naively wiring `Restart` to `Card.start()` would call `self.host.stop()` at `interactive.py:128`, which closes `self.dialog` at `interactive.py:229`!)
  - Copying HTML from `View source` (`interactive.py:118`) gives no reminder that `data-studio` cards rely on `studio.js`/`studio.css` externally.
- **Proposed UX Change:**
  - Add a `Restart` (`view-refresh-symbolic`, `Ctrl+R`) button to `Card.enlarge()`'s `Adw.HeaderBar` backed by an **in-place reload helper** (`Card.restart()`) that replaces `self.view` directly inside `self.dialog`'s `Adw.ToolbarView` (without closing `self.dialog`, keeping `self.host.active = self`, and re-applying `scrollable=True` theme).
  - Add a 1-line dim caption inside `self.source` for `data-studio` cards noting `"Uses launcher Studio 2 styles and player when run inside Hermes."`.
- **Implementation Touchpoints:**
  - `interactive.py`: `Card.__init__`, `Card.enlarge`, `Card.restart` (new)
- **Constraints / Risks:** Terminate the previous `WebView` process cleanly before attaching the replacement view in `self.dialog`.
- **Acceptance & Test Criteria:**
  - Manual / `trials/isolation.py`: clicking Restart inside the enlarged window reloads the sandboxed card while keeping the expanded window open and terminating the old WebKit process.

---

## 4. Phased Implementation Order, Verification Hygiene & Explicit Non-Goals

### Recommended Phased Order
1. **Baseline and Hermes workflow (PR 0–1)** — Measure focus first. Combine P0.1 copy and clipboard feedback, P0.3 focus, P0.5 labels and motion, P0.7 voice timer and P1.4 non-stealing approvals with draft safety. Test the extension-free workflow with five people. P0.4 layout can ship independently.
2. **Installation and agent core (PR 1a–2)** — Test recovery before identifier migration. Add P0.7 provider retry, P1.3 attachment guards and one event-driven status line. Repeat the workflow with a second real agent.
3. **History and setup (PR 3–5)** — Combine P0.2 with P2.2 refresh and truncation. Add the P0.1 model chip in PR 4. Fold P0.6 into setup and repeat the usability study. Test keyboard, large text and high contrast throughout.
4. **Bridge and independent polish** — Verify renderer separation before PR 5 and bridge retirement of the skill in PR 6. Schedule P1.5 and P2.4 Studio work independently. P1.1 reading, P1.2 voice, remaining attachment actions, palette tools and contrast refinements can ship as their dependencies permit.

**Verification** — Run `/usr/bin/python3 tests.py`, `/usr/bin/python3 tests.py --gui` and `/usr/bin/python3 trials/isolation.py` for relevant changes. Test replay stripping old and new hints, cancelled turns producing no card receipt, and identical session IDs and card bodies across instances. Resolve the active Hermes profile in `trials/cards.py` via `actions.hermes_home()`. Apply installed-build and fault tests from the companion plans.

### Explicit Non-Goals
- **No launcher-stored transcripts or sync.** Agents own messages. Keep only a local SQLite metadata index and scoped completion receipts per [launcher §2.4](hermes_launcher_plan.md#24-chats-across-agents). Show metadata only when neither load nor resume is available.
- **No WebKit network access, external CDNs, or Hermes tool bridge inside cards:** `POLICY` (`card_web.py:14-16`), bwrap/seccomp/netns confinement (`card_web.py:27-65`), and opaque `srcdoc` isolation must never be relaxed.
- **No auto-running interactive cards or auto-executing local files:** Click-to-run (`Run`) and safe `export_file()` allowlists remain mandatory (including in `"In this chat"` `"Sent"` rows).
- **No auto-focused approval buttons or styled primary Paste confirm buttons:** Keyboard users must never accidentally confirm a tool execution or synthetic paste while typing.
- **No GNOME Shell extension right-click `PopupMenu` or `Status(s)` D-Bus endpoint:** Desktop notifications via `Gio.Notification` (`desktop.py:236-243`) already surface background approvals and completions cleanly without expanding the Shell D-Bus surface or requiring logout/login extension reloads (`README.md:7`).
- **No GTK3 / X11-only APIs or bloated multi-view chrome:** Stay strictly within GTK 4.24 + Libadwaita 1.10 + Wayland and preserve the compact welcome height (`155–280 px`).
