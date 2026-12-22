# Gnopilot

A compact GTK4 and Libadwaita desktop launcher for AI agents (Hermes, Antigravity, Codex, Claude Code, or local actions without an agent). The Copilot key toggles the window. Hold Ctrl or Alt while pressing it to attach context directly. Credentials stay with each agent’s CLI. Agents manage tools, session storage, model capabilities and permissions.

## Install & Upgrade

Open any previously running launcher and press **Ctrl+Q** to exit it (pressing Escape only hides it). Run `./setup` in this directory and press Copilot. This stages a verified release under `~/.local/share/gnopilot/releases/`, migrates any existing `hermes-launcher` shortcuts, settings, voice environment, and card receipts automatically, and keeps the previous release recoverable via `./setup --rollback`. Run `./setup --doctor` (or `--doctor --export report.json`) for offline diagnostics without importing GTK. See [docs/RECOVERY.md](docs/RECOVERY.md) for compatibility details and recovery steps.

If the shortcut stopped responding after an upgrade, run `./setup && ./launcher.py --show` here. This shows the running window without toggling it off. Save any draft and let active tasks finish. Press **Ctrl+Q** in the launcher and then tap **Copilot** to start the updated version. Reinstalling files alone leaves the old process in memory.

For a first install with all optional features, run

```sh
./setup --autostart --extension --voice
./launcher.py
```

The installer preserves your existing custom shortcut. You can omit any optional flags. For just the desktop app and keyboard shortcut, use `./setup`. If a voice dependency fails to install, the launcher and extension files are already installed.

- **Autostart** preloads the hidden window on login. Agents start on demand.
- **Extension** installs the local GNOME Shell 51 extension. Sign out and back in, then run `gnome-extensions enable gnopilot@local`. This enables recentering as the window grows, always-on-top pinning, previous-window context and confirmed paste. Disable with `gnome-extensions disable gnopilot@local`. A new login also reloads extension upgrades.
- **Voice** uses uv to install Python 3.13 and faster-whisper in an isolated environment and cache the English base model. Installation may download dependencies and model weights. Dictation runs locally on the CPU using PipeWire and a temporary recording, limited to 60 seconds. You can instead set `HERMES_WHISPER_PYTHON` to a Python executable with faster-whisper and a cached base.en model, or provide whisper-cli on PATH and set `WHISPER_MODEL` to its model file.

The desktop needs system Python with PyGObject, GTK4, Libadwaita, Pydantic 2 (`python3-pydantic`), libsecret (for API keys in your keyring) and an installed agent CLI, or you can use API providers or local actions only. Developed against Fedora 45, GTK 4.24, Libadwaita 1.10, Hermes 1.0.4 and Antigravity ACP 1.6.1. **Welcome tour.** The first time Gnopilot opens without a shortcut (for example from a system package), a short GNOME-style tour asks whether to use the launcher, sets the toggle key and lets you test it, picks your default agent and project folders, and offers the Shell extension on GNOME, autostart and voice typing. Run `./launcher.py --welcome` to see it again. It starts from your current setup and changes only what you change.

**Choosing the toggle key.** Run in a terminal, `./setup` asks which key should show and hide Gnopilot: the Copilot key, Alt+Space, Super+Space, Ctrl+Alt+Space, another combination you type, or none. Press Enter to keep the current key, or to stay without one. If the launcher is turned off in Preferences, setup doesn't ask and sets no shortcut. To skip the question, pass `--key copilot`, `--key 'Alt+Space'`, `--key '<Super><Shift>h'` or `--no-key`, which also removes a shortcut set earlier. If GNOME already uses the key you choose (Alt+Space opens the window menu, Super+Space switches input source), setup frees it for Gnopilot and tells you. Choosing another key or running `./setup --uninstall` gives it back. The Ctrl and Alt capture shortcuts are added only with the Copilot key. You can also change the key later in **Settings → Keyboard → View and Customize Shortcuts → Custom Shortcuts → Gnopilot**.

### Agent CLIs

| Agent | Local integration | Sign-in |
| --- | --- | --- |
| Hermes | `hermes acp` | Hermes setup |
| Antigravity | `agy acp` | Antigravity setup |
| Codex | `codex app-server` | `codex login` |
| Claude Code | `claude` stream-JSON | `claude auth login` |

Codex and Claude Code use their native protocols with the installed CLI (verified with Codex 0.179.0 and Claude Code 2.1.353). Choose them in the agent menu once installed. Existing CLI sign-ins and conversation history are available through each agent. **Load models** reads their catalog without creating a conversation, and **Subscription usage** in Account & setup refreshes limits when reported by Codex, Claude Code or Antigravity. For custom installations set `GNOPILOT_CODEX_PATH` or `GNOPILOT_CLAUDE_PATH` to the executable path before starting the launcher. The native integrations also respect `CODEX_HOME` and `CLAUDE_CONFIG_DIR` respectively.

## Supported desktops

Gnopilot runs on any desktop with GTK 4 and Libadwaita 1.8 or newer. The launcher is optional. Without it, Gnopilot opens as a normal app window. Its global shortcut works like this:

| Desktop | Shortcut |
|---|---|
| GNOME | Set from the app. The Shell extension adds recentering, always-on-top pinning, previous-window context, confirmed paste and the top bar icon. |
| KDE Plasma 6, Cinnamon, COSMIC, MATE, Xfce on X11 | Set from the app. |
| niri, Sway, Hyprland, labwc, Xfce on Wayland | The app gives you a line to add to your compositor's config. It never edits that file. |
| Others | Add a custom shortcut that runs `gnopilot` in your desktop's keyboard settings. |

If the desktop itself uses the key you choose, Gnopilot frees it and gives it back when you change or remove the shortcut. It never takes a key from another app.

**System package.** `make rpm` builds `dist/noarch/gnopilot-*.noarch.rpm` for Fedora and openSUSE. The GNOME extension is included but stays off until you enable it. A copy installed with `./setup` keeps its own files and shortcut, and its app menu entry is used while both are installed. Raise the release number to upgrade an installed build: `make rpm RPM_RELEASE=3`.

**Before removing the package,** run `gnopilot --remove-shortcuts`. Removing a package can't change your own settings, so this removes the shortcuts and autostart entry, and gives your desktop its keys back. It covers a copy installed with `./setup` too. If you used Gnopilot on Xfce or KDE Plasma as well, it may ask you to run it again there. Then remove the package, for example with `sudo dnf remove gnopilot`.

For another package format, `make install-system DESTDIR=… PREFIX=/usr` puts every file in place.

## Copilot shortcuts

| From any app | With the launcher focused | Action |
| --- | --- | --- |
| Copilot | Copilot | Show or hide Gnopilot |
| Ctrl+Copilot | Shift+Ctrl+S | Attach the selected text |
| Alt+Copilot | Shift+Ctrl+A | Open the screenshot chooser and attach a capture |

Hold the modifier, then tap the physical Copilot key. The two capture actions preserve your draft. Nothing is sent until you press Enter. Some apps don't expose a primary selection on Wayland. In those apps, copy the text, tap Copilot and press Shift+Ctrl+V.

The installer adds the two capture shortcuts when the toggle uses the Shift+Super+F23 or Shift+Super+XF86TouchpadOff mapping. It skips combinations already assigned to other GNOME custom shortcuts. If your keyboard sends a different combination, edit the Gnopilot bindings in **Settings → Keyboard → Custom Shortcuts**. The capture commands are `launcher.py --selection` and `launcher.py --screen` using the same Python and script paths as the toggle.

## Everyday use

**Fullscreen** works from either the launcher or the app window. Press **F11** to enter fullscreen. Switch chats with **Ctrl+F** or start a new one with **Ctrl+N** without changing the window mode. Press **F11** again to return to the window, or **Ctrl+E** to collapse to the launcher.

**Top bar** shows Pip when the GNOME extension is enabled. Click Pip to bring Hermes forward. To attach files, hold them over Pip briefly, then move into the Hermes window and release. Keep holding until you reach the window. Releasing on the top bar cancels the drag. You can also open files with `./launcher.py "/path/to/file"`. Files join your draft and wait for you to press Enter.

When a reply mentions an existing local file, click its link below the reply. In the app window, text and code files open in the **Files** tab at the mentioned line; documents and media open in their default desktop app. The folder icon opens the containing directory. Paths with spaces work inside backticks or Markdown links. Files open only when clicked.

The launcher is one composer card: type on the top line and press Enter. The quiet row underneath opens an attach menu with files (Ctrl+O), clipboard text (Shift+Ctrl+V), the selection (Shift+Ctrl+S) or a screenshot (Shift+Ctrl+A), and searches recent chats (Ctrl+F); hover an icon to see its shortcuts, including global ones. Click the microphone to dictate, or hold Ctrl+Space. Click Open in a Window (Ctrl+E) or Pin Window (Shift+Ctrl+P) beside Send to expand the app window or keep the launcher open while you work elsewhere.

**Agent, model and thinking.** The pill beside the microphone shows the current model and thinking level, such as `<model> · High`. Click it to open a centered agent and model dialog, where you can switch agent (Hermes, Antigravity, Codex, Claude Code or local actions), model, thinking level and mode. A change applies to the open chat at once and is remembered for new chats. The launcher remembers the choices each agent advertised in `$XDG_STATE_HOME/gnopilot/agent-catalog.json` (names only, readable only by you), so they show immediately after a restart. Before an agent's first chat, **Load models** asks the agent for its catalog, using an empty temporary session when required. Opening the launcher never creates a conversation. **Account & setup…** at the bottom of the menu handles sign-in, the working folder and dependencies. When an agent prints a sign-in link, choose **Open sign-in link** or **Copy link** to paste it into the browser profile you use for that account. The optional Shell extension keeps the compact launcher centered on the focused monitor and keeps pinned windows above other apps.

**Shell commands.** Type `!` first to run a command yourself, without the agent. Pip becomes a prompt; press Escape, or Backspace with nothing typed, to go back. Enter runs the command with your login shell in the chat's folder, and Up and Down bring back earlier commands. The output streams into the chat with its exit status, **Stop**, **Run Again** and **Copy Output**. Stopping, closing the tab or quitting ends everything the command started, except a program that detached itself. Each command starts in the chat's folder again, so join steps with `&&` after a `cd`.

The output of your last three commands is attached to your next message, up to 16,000 characters each. Click a chip to see exactly what is sent, or remove it to leave it out. Commands have no terminal and no input: full-screen programs such as `htop`, and commands that ask for a password, offer **Run in Terminal** instead. **Open in Terminal** in the chat menu opens the folder. A short shell command in a reply has an **Edit as Command** button, which puts it in the composer; only your Enter runs it. Commands and their output stay in memory and are gone when the chat is closed, apart from output you sent to an agent.

**Visual replies** are enabled by default. Try “Compare 3, 6 and 9 hours in a bar chart.” The launcher appends formatting guidance to ordinary prompts. Hermes may store that guidance in session history and other clients may show it. Turn off **Request visual replies** in Preferences to stop adding it. Slash commands pass through unchanged.

The launcher renders fenced `hermes-html` blocks as native GTK tables, bar charts or numbered steps. It accepts a single plain table with a header row, a two-column table with `data-view="bars"` and nonnegative values, or an ordered list. Use plain text in cells and items. The renderer allows up to 20 rows and 6 columns. It never runs JavaScript or fetches resources. Unsupported blocks appear as source code. Use the copy button on a visual for plain text.

**Formulas** written in LaTeX are shown as mathematics. Inside a sentence, `$x^2$` or `\(x^2\)` becomes ordinary text that you can select. Formulas on their own line (`$$…$$`, `\[…\]` or an environment such as `align`) are drawn by [Temml](https://temml.org) in a sandboxed WebKit process without network access, and **Copy LaTeX** returns the source. Without WebKitGTK 6.0, or if a formula has a mistake, the source stays visible. Prices such as $5 and shell variables are left alone.

**Interactive illustrations** are optional. Install with `./setup --interactive`, then quit the running launcher with Ctrl+Q and reopen it. The installer adds [generative-ui](skills/generative-ui/SKILL.md) to the current Hermes profile and updates previously installed launcher files only if their contents are unchanged. Local skill edits are preserved. This requires Linux, WebKitGTK 6.0 with PyGObject bindings, bubblewrap and a working WebKit process sandbox. The launcher checks support in a temporary process when starting up. To keep native visual replies alone, turn off **Allow interactive illustrations** in Preferences.

Ask “Explain bubble sort with an interactive illustration and editable numbers” or “Show how frequency changes a sine wave with a slider.” Click **Run** to start the generated HTML and JavaScript locally. Use **Expand** for a larger view, **Restart** to reset or **View source** to inspect and copy the document. Running another illustration, hiding the launcher or switching chats discards the current interactive state. Avoid entering private information into model-generated forms.

For [merge sort](docs/images/merge-sort.png), follow the colored branches down to individual values, then watch the [two sorted lists merge](docs/images/merge-step.png) into a separate output row. Merge and bubble sort use built-in players. Edit the input, scrub to a step or change playback speed. Other illustrations such as the [sine wave](docs/images/sine-wave.png) can use custom SVG, Canvas and HTML. The shared styles and player are supplied by the launcher, so copied source that refers to them needs [studio.js](gnopilot/assets/studio.js) and [studio.css](gnopilot/assets/studio.css) to work elsewhere. Old saved replies retain their original layout. Ask again for a fresh illustration.

The launcher accepts one closed `hermes-ui` document up to 128 KiB after a successful reply. It uses an ephemeral WebKit session, a sandboxed frame, restrictive content policy and no Hermes tool bridge. It keeps a completion marker keyed by the session and document digest under `$XDG_STATE_HOME/gnopilot/completed-cards` (normally `~/.local/state/gnopilot/completed-cards`). Reopened cards require that marker and another click. Source stays in Hermes history. Incomplete, unsupported or unverified replies remain readable as code. Uninstalling the launcher leaves the skill, markers and Hermes history in place.

Pip is the small winged character beside the prompt. Pip stays still while you draft, reacts to microphone volume during dictation, and briefly holds a card when you attach a selection, clipboard text or screenshot. A fluttering wing means Hermes is working. An exclamation mark means a permission request is waiting. A lowered wing with a cross indicates a failed tool, failed turn or stopped request. A sleeping Pip means Hermes is unavailable. When a reply finishes in the background, the notification uses a check mark and reopening the launcher clears it.

Click Pip or type `/` to see the available actions. Type a few letters in order, such as `sshot` for screenshot. Actions you use often or recently move up the list. Ranking remembers only the last 40 action names until you quit. Use Up and Down to select a result. The footer shows what Enter will do.

Click the search icon in the composer or press Ctrl+F to search and resume a conversation. Escape brings back the draft, cursor and selection even when there are no results. Attachments stay with your draft when you resume a conversation. Choosing New Chat clears the draft.

Attachment cards show image thumbnails, the name and type or size, and wrap above the composer; many attachments scroll inside their own area so the editor and toolbar stay visible. Long pasted or copied text (over 12 lines or 1,200 characters) becomes a compact read-only blob card such as `Pasted text · 1,000 lines` instead of filling the editor. The card shows the first two lines and character/size counts; click it to review up to the first 6,000 characters in a hard-wrapped preview and use **Copy text** to copy the full text. The full text is attached when you send. Text selections and images offer suggestions when the input is empty. A suggestion fills the editor for review. Press Enter to send.

While Hermes works, the send button becomes a red stop button. Consecutive completed tools fold into an expandable group. Active and failed actions stay visible. Expand a tool to read its output. Scroll up to pause automatic scrolling and use the down arrow to jump to the latest reply.

**App window.** Click **Open in a Window** beside Send, or press **Ctrl+E**, to turn the launcher into a normal, resizable window. The same chat, draft and attachments move with it. Recent chats sit in a sidebar. The title shows the chat’s topic, and the **Chat Menu** beside it moves the chat to another topic, opens its folder, and switches to fullscreen or back to the launcher. On the right, the **workspace sidebar** follows the project the agent is working in and has four tabs along the bottom: **Context**, **Files**, **Changes** and **Subagents**.

- **Context** shows the chat’s topic and its notes, your draft attachments (each with a remove button), and sent attachments and files mentioned in replies (with **Open** and an **Open Folder** button when they point at a local file). When the agent works in a project, a **Working Folder** card appears: its folder button opens that folder in your file manager. **Browse Files** opens the Files tab.
- **Files** lists the project's files. Type in **Search Files** to narrow the list and press Enter to open the first match, or choose a file to read it with line numbers and syntax highlighting. While reading a file the header offers **Open Externally** (an installed editor, the default app or the containing folder) and **Browse Files** (Ctrl+P) to return to the list; Escape there moves focus back to the chat without closing the file. In the list, **Refresh** reloads the folder, Escape clears the search first, and **Back** (or Escape again) returns to the file you had open.
- **Changes** lists staged, unstaged and untracked files from Git with their status. Choose a file to read its diff with old and new line numbers; **Open Working File** jumps from an unstaged change to the changed line in the code viewer, and Escape or **Back** returns to the list.
- **Subagents** lists the tasks the agent hands to other agents in this chat, running first, with what each is doing now and for how long. The same lines appear in the chat, where the agent started them. Open one to read its task, result, every action it took and related files, or to stop just that one. Subagents can go on after the reply ends, and the agent may then continue by itself. A permission request says which subagent is asking. This works with Claude Code, Codex and Antigravity; Antigravity's are read from its own records once a second and can't be stopped one by one.

**Tabs.** The app window can hold several chats at once, each with its own agent, draft and project. Press **Ctrl+T** or the New Tab button and pick a project, or just name it in your message. The bar appears with the second tab. A tab shows a spinner while its agent works, a warning sign when it needs your permission and a dot when a reply has arrived that you haven't seen; the sidebar shows the same marks. The header, sidebar and workspace panel follow the selected tab. Choosing a chat in the sidebar switches to its tab if it is open, and never interrupts a working one: that opens a new tab. A middle click always opens a new tab. If two tabs work in the same project, a banner says so. Closing a working tab asks first, and the chat stays in the sidebar. After a restart the tabs come back when you open the app window, and each loads when you select it. Only the list of open sessions is saved, never drafts. The launcher keeps showing one chat, the selected one.

In the app window, Copilot brings Gnopilot to the front, or minimizes it if it's already in front. Escape steps back inside the sidebar as described above — clearing the file search, returning from a diff or subagent detail to its list, or from the file list to the file you had open — and otherwise moves focus to the chat without closing the file; it never hides the window, and clicking elsewhere doesn't dismiss it. Press Ctrl+E, or choose Return to Launcher in the Chat Menu, to return to the launcher. Closing the window does the same and hides Gnopilot. A running reply carries on, and the next Copilot press opens the launcher on that chat. The window remembers its size and whether the sidebar was open. Narrow or tiled windows fold the sidebars over the conversation. With the extension, the window is centered once when it opens and then left where you put it. Run `./setup --extension` and sign in again to get that.

Use **Copy code** for a single fenced block or **Copy** for the full answer. With the extension, **Paste…** offers a preview and destination confirmation. **Edit prompt** restores the latest prompt and attachments. **Retry** sends them again as a new turn and asks for confirmation if the previous turn used tools. Neither action overwrites a different draft.

The launcher follows GNOME's animation setting. You can also turn off **Animations** in Preferences → Appearance. This turns off all launcher motion, including the opening transition, message entrances and Pip’s wing motion.

| Shortcut or action | What happens |
| --- | --- |
| Copilot, Escape | Toggle or dismiss. Escape closes open results first. Clicking another window hides an unpinned launcher by default. |
| Enter, Shift+Enter | Send, insert a newline |
| `!` | Run a shell command in the chat's folder |
| Ctrl+. | Request cancellation, or stop the running command |
| Ctrl+N, Ctrl+F | Start a new chat, search and resume recent Hermes ACP conversations by title or preview |
| Ctrl+O, drag and drop, Shift+Ctrl+V, Shift+Ctrl+S, Shift+Ctrl+A | Attach files, copied text, the selection or a screenshot. Drop a folder to include its path. Click a chip to preview it. Use × to remove it. The attach menu groups all four actions. Long pasted or attached text becomes a blob card. |
| Shift+Ctrl+W, `/window` | Attach the previous app and window title with the extension |
| Hold Ctrl+Space | Dictate into the draft. Watch the microphone level as you speak. Release to transcribe or press Escape to discard. Review before sending. |
| F11 | Enter or leave fullscreen |
| Ctrl+E | Open the app window, or collapse it back to the launcher |
| Ctrl+T, Ctrl+W, Shift+Ctrl+T | In the app window, open a tab, close it, or reopen the one closed last |
| Ctrl+Tab, Shift+Ctrl+Tab, Alt+1 to Alt+9 | In the app window, switch tabs |
| Ctrl+P | In the app window, open the workspace **Files** tab and focus its search |
| Shift+Ctrl+P | Keep the launcher visible on focus loss. The extension also keeps it above other windows. |
| Ctrl+, | Preferences: appearance and app themes, layout, agents, API providers, replies, voice, capture and privacy |
| Ctrl+? | Keyboard shortcuts |
| Ctrl+Q | Quit the launcher and close the session |
| `= (45 + 5) * 3` | Calculate locally. Enter copies the result. |
| `/open firefox` | Launch a matching application locally |
| `/find notes in downloads` | Find local files or folders by name. Enter opens the result and Ctrl+Enter attaches it to the draft. Looks under home for up to two seconds, skipping hidden folders and common build trees. |
| `/skill` | Choose an installed skill to insert a request into the prompt |
| `/tools`, `/context`, `/compress`, `/help` | Run a Hermes command |
| `/copy`, `/replace` | Copy the latest answer or confirm a paste back into the previous window with the extension |

## API providers and keys

Besides ACP agents, you can chat with an API provider: Anthropic, or any OpenAI-compatible service, including a local one such as Ollama. Add it in **Preferences → Providers**. It then appears as an agent. API providers answer in text only and can't run tools. Anthropic providers need the Anthropic Python SDK (`python3-anthropic` or `pip install anthropic`).

API keys for providers and hosted dictation live only in your desktop's keyring, through libsecret. Gnopilot never writes them to `settings.ini`, command lines, the environment or logs. It never shows a saved key again, and it never follows a redirect with a key. Provider and dictation addresses must use https, or http for a service on this computer. Without a keyring, keys can't be saved.

The welcome tour asks where you keep your projects. Change this later in **Preferences → General → Project Folders**; reopen the tour with `--welcome`.

Settings are in `~/.config/gnopilot/settings.ini`, readable only by you. Earlier settings files are migrated when Gnopilot starts.

## Context and permissions

- Attachments are sent with the prompt. Review the cards first. Up to eight items are allowed. Pasted, copied or selected text over 12 lines or 1,200 characters is sent as a text attachment named `Pasted text · N lines` (or `Clipboard text` / `Selected text`); the preview is read-only and does not replace the draft. Text files use ACP resource links. PDFs and files over 512 KiB are passed as paths for Hermes tools. PNG, JPEG, GIF and WebP images up to 4 MiB use ACP image input. Image interpretation depends on the configured model. The launcher does not change DeepSeek or route images to a second provider. GNOME may retain screenshots in Pictures.
- The extension sees window focus and checks the target and clipboard before simulating Ctrl+V. Check the destination and selection before confirming. A paste may insert at the caret if a selection was lost. It replaces the clipboard, sends no Enter and declines common terminal and password-manager windows. Use `/copy` for manual paste.
- Hidden requests continue. Notifications contain a status only. Hermes may time out a pending permission prompt. Only actions that Hermes submits for approval show a prompt. It appears as a highlighted card above the input with the tool name and details. Choose **Allow once** or **Deny**. Stopping cannot undo completed work.
- Search lists up to 500 recent ACP sessions, with 40 matching results shown at once. Restoring one reuses the saved working directory and session context. The launcher has no separate conversation database.

## Project layout

- [launcher.py](launcher.py) — Executable entry point (`./launcher.py` or `python3 -m gnopilot`)
- [setup](setup) — Per-user staged installer, `--doctor`, `--recover`, `--rollback`, `--uninstall`
- [gnopilot/](gnopilot/) — Application package (GTK4/Libadwaita UI, ACP client, desktop integration, sandboxed WebKit cards, installer, diagnostics) and [gnopilot/assets/](gnopilot/assets/) (`studio.css`, `studio.js`)
- [tests/](tests/) — Headless unit/contract tests and GTK GUI regression tests
- [trials/](trials/) — Full isolated Wayland test runner (`trials/check`), WebKit sandbox isolation, benchmarks, soak test, screenshot harness, and release archive builder (`trials/release.py`)
- [extension/](extension/) — Optional GNOME Shell 51 extension (`gnopilot@local`)
- [packaging/](packaging/) — RPM spec, desktop file and AppStream metadata
- [icons/](icons/) — Hicolor SVG app and Pip status icons
- [skills/](skills/) — Optional Hermes [generative-ui](skills/generative-ui/SKILL.md) skill
- [plugins/web-chain/](plugins/web-chain/) — Optional Hermes web-search chain plugin
- [docs/](docs/) — [Compatibility & recovery guide](docs/RECOVERY.md), screenshots ([docs/images/](docs/images/)), and architecture/roadmap plans ([docs/plans/](docs/plans/))

## Checks and removal

```sh
./trials/check
```

Or run the main launcher suite directly:

```sh
/usr/bin/python3 tests/test_launcher.py
/usr/bin/python3 tests/test_launcher.py --gui
```

The GUI tests need a desktop (or headless `mutter` via `./trials/check`) and open a separate test window. They check the composer, recent chats, draft restoration, file attachment, suggestions, approvals, grouping, scrolling, retry, hide/show, session replay and reset with a fake ACP server. Neither test needs a model key. To build and clean-room verify a release archive, run `/usr/bin/python3 trials/release.py --verify`.

To remove, quit with Ctrl+Q and run `./setup --uninstall`. This leaves preferences, the optional voice environment, shared model caches and agent data intact.

## License and third-party notices

Gnopilot is licensed under the **GNU General Public License v3.0 or later** ([LICENSE](LICENSE)).

- Gnopilot is an independent, unofficial open-source desktop client speaking ACP and native provider protocols. It is not affiliated with or endorsed by Nous Research, Google, Anthropic, OpenAI, or the GNOME Project.
- Users install and authenticate their own official agent CLIs (`hermes`, `agy`, `codex`, `claude`) directly under each vendor’s terms. Gnopilot ships no vendor binaries and never collects, stores, or relays credentials or OAuth tokens.
- Architecture and ACP driver patterns were informed by [T3 Code](https://github.com/pingdotgg/t3code) (MIT License). All product names and trademarks belong to their respective owners.
- Formulas are drawn with [Temml](https://github.com/ronkok/Temml) 0.14.1 (MIT License, [notice](gnopilot/assets/temml-LICENSE.txt)), bundled unmodified.
- The Codex and Claude Code provider icons are sourced from [T3 Code's icon definitions](https://github.com/pingdotgg/t3code/blob/main/apps/web/src/components/Icons.tsx), and Antigravity's mark comes from the [Google Antigravity press kit](https://antigravity.google/press/).
