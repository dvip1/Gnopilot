# Gnopilot launcher extensions

Proposal for a first release aimed at people writing their own local tools.

Let authors write a small program that receives a query and returns choices. Gnopilot owns the keyboard, result list, draft, and execution of desktop actions. Authors own the search algorithm, data source, and workflow. A useful first milestone is installing a new ranking algorithm by dropping two files in a directory and enabling it without editing Gnopilot.

## What users would see

| Example | When code runs | What happens next |
| --- | --- | --- |
| `/x.apps ffx` | While typing | An extension ranks visible apps using aliases or typo tolerance. Enter opens Firefox. |
| `/x.snip standup` | While typing | The user picks a saved snippet to insert at the draft cursor. |
| `/x.rewrite Make this clearer` | On Enter | The user reviews the proposed AI request and provider, then chooses whether to insert or copy the answer. |

Show enabled commands alongside built-ins in the existing slash menu. Searching the menu for “apps” should find the extension without memorizing its prefix. Keep ordinary chat input private from extensions. A future dedicated launcher shortcut could open a preferred search command directly.

Keep the current `/open` available. [Palette](../../gnopilot/palette.py) already ranks abbreviations, caches visible apps, listens for changes and launches through Gio. The point of the first example is to let authors change **which matches win** while reusing all that desktop integration.

## Author experience

Use a directory such as `$XDG_DATA_HOME/gnopilot/extensions/example.apps/` (normally under `~/.local/share`). Keep it outside managed release directories. Start with a manifest and an executable with a shebang. Provide a small Python helper and examples once the protocol works. Any language that reads and writes JSON lines can participate.

Proposed `extension.json`

```json
{
  "id": "example.apps",
  "name": "App aliases",
  "version": "0.1.0",
  "apiVersion": 1,
  "entrypoint": "./main.py",
  "commands": [
    {"name": "apps", "title": "Search apps by alias", "mode": "search"}
  ],
  "capabilities": ["apps.list", "apps.launch"]
}
```

The host starts the executable on demand. Each line below is one message. The host sends the visible catalog on first use and whenever it changes, then sends queries. The extension returns matches in display order.

```jsonl
{"type":"apps","revision":3,"items":[{"id":"firefox.desktop","name":"Firefox"}]}
{"type":"query","id":42,"command":"apps","text":"ffx","revision":3}
{"type":"results","id":42,"items":[{"action":"apps.launch","appId":"firefox.desktop"}]}
```

An author's ranking code can be as small as this illustrative handler. The helper would handle the protocol and catalog cache.

```python
def search(text, apps):
    aliases = {"ffx": "firefox", "web": "firefox"}
    query = text.strip().casefold()
    needle = aliases.get(query, query)
    matches = [app for app in apps if needle in app["name"].casefold()]
    return [{"action": "apps.launch", "appId": app["id"]} for app in matches[:12]]
```

For launch rows, resolve the ID against the current visible catalog and derive the label and icon from Gio. Reject stale IDs. For `text.copy` and `text.insert`, accept a plain title, optional subtitle and text payload. Only a user selection executes an action. Insert through the saved draft path and leave attachments intact. Never auto-submit inserted text.

## Host design

1. **Command routing.** Add a GTK-independent command registry under `gnopilot/extensions/`. Reserve `/x.` for extensions. Reject duplicate IDs or command names with a visible diagnostic. Use one resolver in `Palette.commands`, `Palette.refresh` and [Launcher.action](../../gnopilot/launcher.py). Guard the final prompt submission path too. Today an unmatched slash command can offer “Send to agent”. Missing, disabled, failed and empty extension commands must stay local. Preserve the original argument case and spacing for scripts.
2. **Discovery and trust.** Read manifests without executing code. Enable explicitly in Preferences, showing the source directory, requested host operations and execution mode. Validate API versions and require a package-local executable. Add Disable, Reload and a startup switch to skip all extensions. Keep enablement in [settings](../../gnopilot/settings.py). Reconfirm changed capabilities or entrypoints.
3. **Worker lifecycle.** Run one lazy subprocess per active extension, using an argument array, a minimal environment and bounded JSON lines over stdin/stdout. Keep I/O and process waits off GTK. Reuse warm workers for searches and stop them on idle, disable, reload and [shutdown](../../gnopilot/launcher.py). Do not record queries, results or raw stderr in normal logs.
4. **Responsive results.** Debounce search briefly, keep only the newest pending query and invalidate old rows immediately. Reuse `search_id` to reject late replies and stale activations. Cancel on Escape or command change. Terminate and reap a stuck worker after a deadline. Start with 12 rows, 64 KiB per result message and a one-second warm search timeout. Measure cold startup separately. Render through `show_rows` using host-created callbacks.
5. **Explicit runs.** A command in `run` mode shows a Run row until Enter. Only then send the argument to the worker. Use this for slow jobs, network lookups and AI. Show progress, provide cancellation and use a separate deadline. Keep chat history, clipboard contents, selection, workspace and attachments out of the protocol unless the user explicitly shares specific data in a later version.

**Trust boundary.** A subprocess lets the launcher recover from a crash. It still runs with the user's OS access, including potential file and network access. Capability checks govern what Gnopilot does on the worker's behalf. Label this first release as trusted local code and explain that search commands can run on every keystroke within their prefix. Never auto-load code from an opened project. Defer a public extension gallery until there is a deliberate isolation, review and update model.

## AI in two steps

First ship a prompt builder that returns `text.insert`. The user can edit the prompt and send it through any selected chat agent. This works with the existing conversation and approval flow.

Then add an `ai.generate` request during explicit runs. The worker supplies a prompt. Gnopilot previews the exact text, provider, model and that the response will go back to the extension. After approval, make one bounded text-only call using the configured API provider through [api_agent.py](../../gnopilot/api_agent.py). Return the text to the worker for post-processing. Keep keys in the existing credential flow. Start with no tools, conversation history or automatic retries. Deny this operation in local-only mode and support cancellation. A CLI agent session can have tools and state, so keep those agents on the editable prompt path initially.

## Delivery order and acceptance tests

| Change | Ship when |
| --- | --- |
| 1. Reserve the prefix and register a fake search provider | Both window modes preserve `/open`, `/find`, calculator, agent commands, keyboard navigation and Escape restoring the draft and selection. Unknown `/x.` input never reaches an agent. |
| 2. Add discovery, enablement and worker execution with the app search example | A user can change aliases, reload and launch a different result. Disabled scripts never start. A stale reply, hang, crash, huge line or invalid app ID cannot trigger an action or freeze typing. |
| 3. Add explicit runs, copy and insert, a Python helper and a starter project | A second author can build a snippet tool or prompt builder without modifying core code. Test with attachments, a saved draft, no agent configured and a disposable user data directory. |
| 4. Add direct AI generation | A fake provider verifies the approved payload, one call per approval, cancellation, key handling and zero calls during typing, denial or local-only mode. |

Add pure protocol and worker tests under `tests/`, then extend [the existing launcher interaction coverage](../../tests/test_launcher.py). Run `make test` and `make test-gui`. Benchmark input-to-results latency and startup with no extensions, many disabled manifests and one warm search worker. Check upgrades and rollbacks with user extensions present.

Keep this API separate from the [GNOME Shell extension](../../extension/), [Hermes plugins](../../plugins/web-chain/) and the [display-only MCP bridge](../../gnopilot/mcp_bridge.py). Revisit custom views, global search, background triggers and agent-callable tools after real extensions show which extra hooks are useful.
