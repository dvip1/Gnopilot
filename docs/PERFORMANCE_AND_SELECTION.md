# Click Performance & Cross-Block Copy/Selection Notes

A plain-English write-up of why Gnopilot felt sluggish on clicks and frustrating to copy text from, how we tracked both down inside a headless `mutter` session, and how the fixes work.

---

## Part 1: Why Every Click Was Freezing for 200–570 ms

### What was actually happening

When you have ~250 chats across ~14 topic spaces (like `General` with 165 chats and `Linux Agent` with 43), almost every click in the expanded window — expanding the window, opening/closing a topic, typing in Search, clicking "Show 160 more", opening the Space picker, or clicking `+` on a topic — runs through the sidebar or space lookup path.

Profiling a single `draw_chats()` call in headless `mutter` with `cProfile` turned up a classic hidden $O(N \times M)$ I/O loop:

1. `draw_chats()` fetched the list of Spaces (`list_spaces(scratch)`).
2. Then it looped over all ~250 chats and called `chat_space(session)`.
3. For every chat without an explicit `space` saved in SQLite (all 165 `General` chats plus imported sessions), `chat_space()` called `infer_space_from_cwd(scratch, cwd)`.
4. Whenever `cwd` was outside `scratch/` (like `~` or a linked project repo), `infer_space_from_cwd()` called **`list_spaces(scratch)` all over again from disk** — scanning directories, opening every `README.md`, walking ancestor symlinks with `Path.resolve()`, and calling `Path.home().resolve()` on every file even when it wasn't a linked repo.

The result for **one single sidebar redraw**:
- **1,168,857 Python function calls**
- **49,019 `posix.lstat` calls**
- **8,115 `realpath` calls**
- **1,243 `open` + 1,243 `scandir` calls**
- **450 ms** blocked on the GTK main thread.

On top of that, a few smaller UI inefficiencies compounded on clicks:
- **Expand (`set_app_mode(True)`)** called `load_sessions()` (which called `draw_chats()`) and then immediately called `draw_chats()` a second time.
- **Search (`draw_search`)** called `chat_space()` three times per chat and destroyed/recreated up to 80 `ChatRow` widgets (and their grids + labels) on every single keystroke.
- **Space popover (`open_space_popover`)** recounted all chats per space on every filter keystroke and eagerly constructed the "New topic" and "Link local folder" views even when you only wanted to pick an existing space.
- **Restoring a chat (`restore`)** called `reset()` which rebuilt chips, space UI, and the right-hand context panel for the transient empty state, only for `restore()` to overwrite them lines later.
- **Right context panel (`draw_context`)** tore down and rebuilt every card and `README.md` viewer even when nothing shown in the panel had changed.
- **History SQLite (`History._open`)** ran `mkdir`, `chmod`, `touch`, and a `sqlite_master` schema check on every single read/write.

### How we fixed it

- **Stat-validated space cache (`gnopilot/spaces.py`, `gnopilot/spaces_ui.py`)**:
  - Added `space_fingerprint(scratch)` — a quick `os.scandir` + `lstat` signature of top-level topic folders and their `README.md` mtimes/sizes.
  - `SpacesUI._spaces_cache()` caches `(spaces_list, catalog, resolved_root, linked_repos, cwd_cache)` keyed by that fingerprint. If anything changes on disk (even externally), the fingerprint changes and the cache refreshes automatically.
  - Because ~250 chats typically share only ~10–15 unique `cwd` paths, `cwd_cache` resolves each unique path once instead of 250 times, and passes the precomputed `resolved_root` and `linked_repos` into `infer_space_from_cwd()` so it never rescans `scratch/`.
  - `list_spaces()` now uses `os.scandir()`, `_is_safe_file()` checks symlinks without calling `realpath()` at every directory level, and `parse_linked_repo()` only resolves `Path.home()` when a `path:` / `repo:` header actually matches.
- **Zero-churn sidebar & search (`gnopilot/sidebar.py`)**:
  - `ChatRow.show_chat()` caches `(title, agent, place, time)` and skips redundant GTK label/tooltip/accessibility updates when nothing changed.
  - `draw_search()` computes each session's topic once and **reuses** existing `ChatRow` widgets in `search_list` in place instead of destroying and reallocating 80 rows per keystroke.
  - `focus_chats()` clears the search entry *before* setting `_search_open = True` so it doesn't double-render.
- **Lazy popover views & deduplicated redraws (`gnopilot/spaces_ui.py`, `gnopilot/appmode.py`, `gnopilot/palette.py`, `gnopilot/launcher.py`, `gnopilot/history.py`)**:
  - `open_space_popover()` precomputes topic counts once and lazily builds the "New topic" and "Link local folder" views only if you click them.
  - `set_app_mode(True)` calls `load_sessions(draw=False)` so `draw_chats()` runs once instead of twice.
  - `draw_context()` fingerprints its inputs (active space, README mtimes, attachments, reply files) and skips rebuilding when nothing changed.
  - `reset(_for_restore=True)` skips transient empty-state redraws when called from `restore()`.
  - `History._open()` skips redundant directory/permission/schema checks once the SQLite inode is initialized (while still validating `PRAGMA user_version` for rollback safety).

### Before vs. After (Headless `mutter`, 248 chats, 14 topics)

| Click / Action | Before | After | Speedup |
|---|---:|---:|---:|
| Expand to app mode (`set_app_mode True`) | 572.8 ms | **8.5 ms** | ~68× |
| Re-expand to app mode | 362.7 ms | **5.9 ms** | ~62× |
| `draw_chats()` | 450.3 ms | **5.2 ms** | ~87× |
| Expand / collapse a topic header | 210–230 ms | **8.5–9.0 ms** | ~25× |
| Type in Search (`draw_search`) | 517–567 ms | **4.6–16.0 ms** | 35–114× |
| Click "Show 160 more" | 272.3 ms | **5.1 ms** | ~53× |
| Reset agent filter | 176.4 ms | **4.4 ms** | ~40× |
| Open Space popover | 187.0 ms | **13.3 ms** | ~14× |
| Apply space | 186.7 ms | **5.5 ms** | ~34× |
| Click `+` on a topic | 175.8 ms | **4.7 ms** | ~37× |
| Right panel `draw_context()` (unchanged) | 2.4 ms | **0.01 ms** | ~240× |

---

## Part 2: Why Selecting & Copying Answers Worked Poorly

### What was broken

1. **Fragmented widgets blocked drag-selection**: `AnswerView` renders Markdown semantically — each paragraph, heading, table cell, code block, and list item is its own `Gtk.Label` (and list markers like `1.` or `•` are separate non-selectable labels). Starting a drag in item `1.` and dragging down to item `2.` stopped dead at the end of item `1.`.
2. **GTK4's single primary-selection quirk**: Even if you programmatically call `select_region()` on two `Gtk.Label`s at once, GTK4 sets the display's primary clipboard on the second label, which fires a signal telling the first label to **clear its own selection**. The same thing happens if you update the primary clipboard after selecting.
3. **`Ctrl+C` silently failed when focus moved**: If you highlighted text in a reply and focus returned to the composer editor (which had no selection), the highlight stayed visible on screen while `Ctrl+C` went to the empty editor and copied nothing.
4. **`Ctrl+A` was trapped in one block**: Pressing `Ctrl+A` inside a reply only selected one bullet item or paragraph instead of the whole answer.
5. **Why Pango `set_attributes()` wasn't the answer**: Testing in headless `mutter` showed that calling `label.set_attributes()` on a `Gtk.Label` with `use-markup=True` splices into GTK's internal `markup_attrs` in a way that `set_attributes(None)` doesn't cleanly undo without re-parsing markup.

### How `SelectableLabel` + `SelectionManager` solve it

Both live in `gnopilot/answers.py` and are wired into the conversation thread in `gnopilot/launcher.py`:

- **`SelectableLabel(Gtk.Label)`**:
  - A thin subclass of `Gtk.Label` that keeps normal single-label GTK behavior intact (links, double-click word select, triple-click paragraph select, short single-label drags).
  - For multi-block selections, `set_multi_selection(start, end)` stores the character range and calls `queue_draw()`.
  - `do_snapshot()` walks the label's `Pango.Layout` lines (`index_to_x()` + `get_line_yrange()`) and draws theme-matched accent rectangles (`30%` alpha, matching libadwaita and Gnopilot's custom themes like Sand/Ember/Moss) directly behind the text. Because it never mutates markup or fights GTK's primary-clipboard ownership, any number of labels can stay highlighted simultaneously at 60+ fps.
- **`SelectionManager`**:
  - Attached once to `self.thread` in `Launcher` (and lazily to standalone `AnswerView`s for tests).
  - Uses a `CAPTURE`-phase `Gtk.GestureDrag` (left button) that stays hands-off on press — so clicks on links, buttons, expanders, double-clicks, and single-label drags work natively — and claims the drag the instant the pointer crosses outside the starting label or starts dragging on a list marker (`1.`) or gap between paragraphs.
  - Maps pointer coordinates across all visible selectable labels using `compute_bounds()` and `Pango.Layout.xy_to_index()` (with exact UTF-8 byte-to-character conversion), supports upward and downward dragging, auto-scrolls the thread viewport when dragging near the top/bottom edge, and syncs the Linux primary clipboard on release.
  - Formats copied text cleanly according to structure:
    - List items preserve their markers (`1. `, `2. `, `• `, `☑ `) when selected from the start (or when dragging from the marker) and join with `\n`.
    - Table cells join with `\t` across columns and `\n` across rows.
    - Separate paragraphs/headings/blocks join with `\n\n`.
  - **Right-click Copy**: A `CAPTURE`-phase right-click handler opens a native `Copy` / `Select All` popover when right-clicking over a multi-block selection, and `copy-clipboard` on any selected label copies the full selection.
  - **Keyboard shortcuts (`Launcher.key()`)**:
    - `Ctrl+C` lets `Gtk.TextView` / `Gtk.Editable` handle copying whenever the focused input itself has a selection; otherwise it copies the active thread selection even if the editor currently holds focus.
    - `Ctrl+A` when focus is inside an `AnswerView` selects the entire answer.
    - Clicking empty space in the thread clears any stale selection highlight.

---

## Where the Changes Live

- `gnopilot/spaces.py` — `space_fingerprint()`, faster `list_spaces()`, `_is_safe_file()`, `parse_linked_repo()`, precomputed `infer_space_from_cwd()`.
- `gnopilot/spaces_ui.py` — fingerprint-validated `_spaces_cache()`, memoized `chat_space()`, lazy Space popover secondary views.
- `gnopilot/sidebar.py` — cached topic lookups, `ChatRow` update short-circuiting, row reuse in `draw_search()`, deduped `focus_chats()` / `open_session()`.
- `gnopilot/appmode.py` — deduped `draw_chats()` on expand, fingerprinted `draw_context()`.
- `gnopilot/palette.py` — `draw` flag on `load_sessions()` / `update_index()`, `reset(_for_restore=True)` from `restore()`.
- `gnopilot/history.py` — cached SQLite directory/table initialization per inode.
- `gnopilot/answers.py` — `SelectableLabel`, `SelectionManager`, direct `CodeBlock` copy, fast-path `reply_files()`.
- `gnopilot/launcher.py` — thread-level `SelectionManager`, `Ctrl+C` / `Ctrl+A` handling, `_for_restore` fast path in `reset()`, deduped `update_space_ui()`.
- `tests/test_answers.py`, `tests/test_interactions.py`, `tests/test_spaces.py` — regression tests for multi-block selection, `Ctrl+C` / `Ctrl+A`, right-click copy, space fingerprinting, and precomputed CWD inference.

---

## Re-running the Tests in Headless `mutter`

```bash
# Headless unit tests
python3 -m unittest tests.test_backend tests.test_native_agents tests.test_history \
  tests.test_bridge tests.test_installer tests.test_spaces tests.test_review_fixes tests.test_settings
python3 tests/test_launcher.py
python3 tests/test_interactions.py

# Real GTK4 / Wayland GUI tests in an isolated headless mutter session
./trials/check
```
