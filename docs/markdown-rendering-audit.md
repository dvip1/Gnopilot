# Markdown & Table Rendering Audit

First-pass, code-grounded audit of Gnopilot's Markdown rendering pipeline and the reported comparison-table screenshot (`/home/dvip/.t3/userdata/attachments/84d18600-c20b-470a-8e14-1b9c29481acf-6322f95b-b273-475b-a9c1-f22ef5e4848a.png`), verified on GTK `4.24.2` / Libadwaita `1.10.0` under headless `mutter 51.2`.

---

## 1. Executive Summary & Screenshot Diagnosis

### Why the comparison table takes enormous vertical space
The screenshot (1920×1200, `Sand` dark theme, app mode with both sidebars open) shows a Carbon vs. Silicon comparison table rendered as a rounded `.visual` card (`hermes-html` `<table>`, requested by default because `settings.replies.visuals = True` in `gnopilot/settings.py:90` appends `VISUAL_HINT` from `gnopilot/answers.py:704`). Below the last row (`Abundance in Earth's crust`), a huge blank void fills the lower ~30–45% of the card, pushing `Copy table` and subsequent prose off-screen and triggering the floating jump-to-latest button over the empty space.

**Proven root cause (`gnopilot/answers.py:883-885, 915-916`):**
Both `hermes-html` tables (`.visual`) and Markdown pipe tables (`.md-table`) share `Visual.__init__`, which places a `Gtk.Grid` of wrapping `Gtk.Label` cells (`wrap=True`, `width_chars=min(12, ...)`, `max_width_chars=60`) inside:

```python
scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                            vscrollbar_policy=Gtk.PolicyType.NEVER, child=grid)
```

In GTK4, setting `hscrollbar_policy=AUTOMATIC` causes `Gtk.ScrolledWindow.get_request_mode()` to return **`CONSTANT_SIZE`** (instead of `HEIGHT_FOR_WIDTH`). When the thread measures the table vertically at its allocated width (e.g. `700px` or `732px`), `ScrolledWindow` ignores `for_size` and measures the `Gtk.Grid` at `for_size = -1` — i.e., the grid's **minimum horizontal width** (`364–426px`, set by `width_chars=12`). At that narrow minimum width, multi-word cells wrap into 2–5× more lines, inflating the requested height; GTK then allocates the grid at the full `700–732px` width where the rows take far less height, leaving the difference as **dead empty vertical space**. Worse, **the wider the reading column (`READING_WIDTH_RANGE` up to 1200px), the larger the empty void grows**, because `grid_min_w` stays fixed while rendered row height shrinks.

### Measured baseline evidence (headless Mutter, GTK 4.24.2)

| Case | Window / Clamp | `sw` Alloc (W×H) | Actual Cell Bottom | Dead Vertical Void | Horizontal Scroll | Misaligned Row Borders |
|---|---:|---:|---:|---:|---:|---:|
| Carbon vs. Silicon (`hermes-html` `.visual`) | 1220 / 780 | 700×683 | 471 px | **212 px (31.0%)** | No (`700/700`) | 0 (cells vertically centered; dashed gaps) |
| Carbon vs. Silicon (Markdown `.md-table`) | 1220 / 780 | 732×607 | 399 px | **208 px (34.3%)** | No (`732/732`) | **5 rows** (16 px stair-step drops) |
| Carbon vs. Silicon (Markdown `.md-table`, compact) | 560 / none | 520×607 | 463 px | **144 px (23.7%)** | No (`520/520`) | **6 rows** (16 px stair-step drops) |
| 6-column table (Markdown `.md-table`) | 1220 / 780 | 732×404 | 164 px | **240 px (59.4%)** | No (`732/732`) | **2 rows** (16–32 px drops) |
| 6-column table (Markdown `.md-table`, compact) | 560 / none | 520×404 | 308 px | **96 px (23.8%)** | No (`520/520`) | **4 rows** (16–80 px drops) |
| 2-column `#` + long description (`.md-table`) | 1220 / 780 | 732×423 | 119 px | **304 px (71.9%)** | No (`732/732`) | **2 rows** (16 px drops) |

For the Carbon vs. Silicon `.visual` table at `700px`:
- `sw.get_request_mode()` = `constant-size`; `grid.get_request_mode()` = `height-for-width`
- `grid.measure(HORIZONTAL, -1)` = `min=426, nat=1052`
- `grid.measure(VERTICAL, -1)` = `683` == `grid.measure(VERTICAL, 426)` = `683` == `sw.measure(VERTICAL, 700)` = `683`
- `grid.measure(VERTICAL, 700)` = **`471`** (exact actual content height)

Every other `Gtk.ScrolledWindow` in `gnopilot/` uses `hscrollbar_policy=NEVER`, except `CodeBlock` (`gnopilot/answers.py:951`), which defaults to `wrap=False` and explicitly switches `hscrollbar_policy` to `NEVER` when `Wrap` is toggled on (verified: `scroll_h` tracks `body_h` cleanly in both states).

---

## 2. End-to-End Markdown Rendering Path

1. **Streaming & lifecycle (`gnopilot/launcher.py:1409-1485`)**:
   - Incoming `text` chunks append to `_answer_chunks` and schedule `render_answer()` on a 40/80/120 ms timer (`streaming=True`).
   - On `tool`/`done`/`error`, `render()` is called with `streaming=False` (`completed=True` on clean `done`).
   - Replayed history uses `AnswerView(text, replay=True)` (`gnopilot/launcher.py:1404`).
   - App mode wraps `self.history` (`Gtk.ScrolledWindow(hscrollbar_policy=NEVER)`) inside `Adw.Clamp(maximum_size=settings.layout.reading_width)` (`gnopilot/appmode.py:147`, default `780px`, range `560–1200px`).
2. **Block & inline parsing (`gnopilot/answers.py:43-613`)**:
   - `blocks(text, streaming)` splits fenced code blocks (`` ``` `` / `~~~`, 0–3 leading spaces) from prose.
   - `answer_blocks()` runs `markdown_tables()` → `markdown_blocks()` (horizontal rules `RULE`, blockquotes `QUOTE` / GitHub `ALERT`) → `split_prose_blocks()` (`HEADING`, `LIST`, paragraph `None`).
   - `inline_markup()` renders paragraphs, headings, list items, and Markdown table cells to Pango markup; `prose_markup()` renders `QUOTE` and `ALERT` bodies into a single `Gtk.Label`.
3. **Widget tree & styling**:
   - `AnswerView(Gtk.Box, orientation=VERTICAL, spacing=8)` creates `SelectableLabel`, `Visual`, `CodeBlock`, `Gtk.Separator`, `md-list` (`Gtk.Box` of horizontal `md-li` rows), `md-quote`, `md-alert`, or `Card`.
   - `SelectionManager` (`gnopilot/answers.py:1049-1479`) manages cross-block selection/copy over `self.thread`.
   - All Markdown CSS lives inline in `CSS` (`gnopilot/launcher.py:96-148`); custom theme variables live in `gnopilot/theme.py` and `gnopilot/const.py:77-96`.

---

## 3. Prioritized Findings

### P0 — Critical Layout & Visual Defects (Proven)

1. **P0.1 — Enormous dead vertical space in all tables (`.visual` and `.md-table`)**
   - **Location**: `gnopilot/answers.py:883-885, 915-916`
   - **Evidence**: 31.0%–71.9% dead height measured in headless Mutter (see Section 1); directly reproduces the user screenshot.
   - **Fix direction**: Do not wrap a wrapping height-for-width `Gtk.Grid` in a stock `Gtk.ScrolledWindow(hscrollbar_policy=AUTOMATIC, vscrollbar_policy=NEVER)`. Either keep `hscrollbar_policy=NEVER` when the table fits (and/or use a small custom `Gtk.ScrolledWindow` / container subclass reporting `HEIGHT_FOR_WIDTH` and measuring child height at `max(for_size, child_min_w)`), so vertical height always reflects actual allocated width while still allowing horizontal scroll for genuinely overflowing wide tables.

2. **P0.2 — Stair-stepped / broken horizontal row borders in `.md-table`**
   - **Location**: `gnopilot/answers.py:901-902`, `gnopilot/launcher.py:130-131`
   - **Evidence**: `.md-table` sets `cell.set_valign(Gtk.Align.START)` while drawing row dividers via CSS `border-bottom` on each `.cell` `Gtk.Label`. Whenever one column wraps to more lines than a sibling column, the shorter label shrinks to the top of its grid row and draws its `border-bottom` 16–80 px *higher* than the taller column's `border-bottom` (confirmed in 5/10 rows of Carbon/Silicon and visually verified in baseline PNGs).
   - **Fix direction**: Keep `valign=Gtk.Align.FILL` so all cells in a row share the same bottom edge for `border-bottom`, and set `cell.set_yalign(0.0)` to top-align text inside each cell.

3. **P0.3 — Disconnected dashed row dividers and vertically-centered cells in `.visual` (`hermes-html`) tables**
   - **Location**: `gnopilot/answers.py:881, 900-905`, `gnopilot/launcher.py:124`
   - **Evidence**: Directly visible in the user screenshot. `column_spacing=6` puts 6 px gaps in every horizontal row divider, and omitting `yalign=0.0` leaves single-line cells vertically centered (`yalign=0.5`) against 3-line siblings.
   - **Fix direction**: Set `column_spacing=0` (use cell horizontal padding instead) and `yalign=0.0` consistently across all table variants, or unify `.visual` and `.md-table` table layout/styling.

---

### P1 — High-Impact Table, Wrapping, Block & Streaming Bugs (Proven)

4. **P1.1 — Markdown table column alignment (`:---`, `:---:`, `---:`) is discarded; per-cell regex causes jarring zig-zag alignment**
   - **Location**: `gnopilot/answers.py:486-502, 919-920`
   - **Evidence**: `markdown_tables()` validates `TABLE_RULE` (`:?-{1,}:?`) and discards the delimiter row. `Visual.__init__` instead applies `re.fullmatch(r"[+-]?[\d.,]+%?", value)` per cell. Directly visible in the user screenshot: `6` and `14` jump to the far right edge under left-aligned headers (`Carbon (C)`, `Silicon (Si)`), while `~76 pm`, `4 (2nd shell)`, and `~0.02%` stay left-aligned in the same column.
   - **Fix direction**: Parse and pass per-column alignments (`0.0`, `0.5`, `1.0`) from the Markdown delimiter row (applying to both header and data cells). Only auto-right-align a column when all non-empty data cells in that column are numeric (and align its header consistently).

5. **P1.2 — Equal `hexpand=True` + raw-Markdown length bias distorts column widths**
   - **Location**: `gnopilot/answers.py:914-916`
   - **Evidence**: Every cell sets `hexpand=True` and `width_chars=min(12, max(len(r[j]) for r in rows))`. In `skewed2_md_app780`, a 1-character `#` column expands to `96px` instead of staying tight around its content. Additionally, `len(r[j])` measures raw Markdown source (e.g. `[docs](https://very-long-url...)` counts as 32 chars even though displayed text is 4 chars).
   - **Fix direction**: Compute column width hints from rendered plain text length (not raw Markdown), and only set `hexpand=True` on columns with longer content (or distribute width proportionally / avoid expanding narrow ID/metric columns).

6. **P1.3 — Pipes inside inline code spans and uneven row widths abort Markdown table parsing; `<br>` renders literally**
   - **Location**: `gnopilot/answers.py:444-477, 496-501`
   - **Evidence**:
     - `| \`a | b\` | bitwise or |` splits inside backticks into 3 cells, causing `len(row) != len(header)` to terminate the table after the header and dump the remaining rows as raw pipe prose (`[('TABLE', [['Expr', 'Meaning']]), (None, '| `a | b` | bitwise or |\n| `c` | plain |')]`).
     - Rows with fewer/more cells than the header (e.g. omitted trailing empty cell) abort table parsing instead of GFM pad/truncate semantics.
     - `<br>` / `<br/>` inside table cells (very common in LLM tables) is escaped to literal `&lt;br&gt;`.

7. **P1.4 — Multi-line list continuations and indented fenced code blocks inside lists break list structure**
   - **Location**: `gnopilot/answers.py:19, 550-592`
   - **Evidence**:
     - `- **Item 1**\n  Continuation line.\n- **Item 2**` splits into `LIST` → unindented paragraph `'  Continuation line.'` → second `LIST`.
     - `- Step 1:\n\n    \`\`\`python\n    print(1)\n    \`\`\`` fails `FENCE = re.compile(r"^ {0,3}...")` (only allows 0–3 leading spaces) and renders raw backticks as prose.

8. **P1.5 — Streaming Markdown tables destroy and recreate the entire `Visual` widget on every new row**
   - **Location**: `gnopilot/answers.py:1656-1660`
   - **Evidence**: Across 3 streamed rows, `view.get_first_child()` produced **3 distinct `Visual` widget IDs (`unique=3/3`)**. Every newly completed row tears down and rebuilds the table widget (and any subsequent siblings), dropping active selections, resetting horizontal scroll, and causing visible layout churn; meanwhile, the incomplete trailing row flickers as raw `| ...` prose beneath the table until `\n` arrives.
   - **Fix direction**: Support incremental row append/update on `Visual` (similar to `_sync_list()` in `gnopilot/answers.py:1609-1643`).

9. **P1.6 — Inline formatting breaks across soft-wrapped lines inside paragraphs**
   - **Location**: `gnopilot/answers.py:290-416, 560-592`
   - **Evidence**: `split_prose_blocks()` joins consecutive paragraph lines with `"\n"`, and `inline_markup()` caps every delimiter/link/code search at `line_end = text.find("\n")`. Thus `**bold text\nwrapping a line**` and `[my\nlink](https://example.com)` fail to parse and show raw Markdown markers, and hard-wrapped 80-column Markdown displays jagged short lines instead of flowing.

10. **P1.7 — `VISUAL_HINT` pushes comparison tables into brittle `hermes-html` XML that silently falls back to raw code**
    - **Location**: `gnopilot/answers.py:704-742`, `gnopilot/settings.py:90`, `gnopilot/launcher.py:1188-1223`
    - **Evidence**: `visual_data()` rejects empty cells (`<td></td>`), any inline HTML (`<code>`, `<b>`, `<i>`, `<br>`), and standard `<thead>`/`<tbody>` wrappers — all return `None` and fall through at `gnopilot/answers.py:1694` to a raw `hermes-html` `CodeBlock` of XML tags. Even when valid, `hermes-html` tables strip inline Markdown formatting and use the broken `.visual` card layout. Since native Markdown pipe tables already support inline formatting, prompting models for `hermes-html` `<table>` for comparisons is redundant and strictly worse than native Markdown tables.

---

### P2 — Medium Rich Content, Copy, Highlighting, Theme & Accessibility Bugs (Proven)

11. **P2.1 — Blockquotes (`QUOTE`) and Alerts (`ALERT`) cannot render nested blocks**
    - **Location**: `gnopilot/answers.py:1671-1686, 1698-1703`
    - **Evidence**: Both render their body through flat `prose_markup()` into a single `Gtk.Label`. Inside `> ...` or `> [!NOTE]`: nested quotes (`> > Inner`) show literal `>`, fenced code blocks show literal ```` ``` ````, tables show raw pipes, and wrapped list items lose hanging indentation.

12. **P2.2 — Common inline/block Markdown constructs missing or misparsed**
    - **Location**: `gnopilot/answers.py:281-416, 528`
    - **Evidence**:
      - **Images**: `![Alt text](https://example.com/pic.png)` renders as `!<a href="...">Alt text</a>` (literal `!` + hyperlink).
      - **Bare URLs & `<https://...>` autolinks**: not linkified; `<https://example.com>` renders with literal angle brackets.
      - **Overlapping emphasis**: `**foo *bar***` → `<b>foo *bar</b>*`; `***foo** bar*` → `<b>*foo</b> bar*`.
      - **Setext H2**: `Section Title\n---` triggers `RULE_LINE` and renders as plain paragraph + horizontal `<hr>`.
      - **Inline HTML / entities**: `CO<sub>2</sub>`, `x<sup>2</sup>`, `&mdash;` render literally as `CO&lt;sub&gt;2&lt;/sub&gt;`, `&amp;mdash;`.
      - **Multi-backtick spans inside links**: `_match_brackets_on_line` (`:176`) and `_scan_link` (`:206`) only skip single-backtick spans, breaking `` [`]`] `` inside double backticks.

13. **P2.3 — `Copy table` copies raw Markdown syntax instead of plain text**
    - **Location**: `gnopilot/answers.py:927`
    - **Evidence**: `Visual` joins raw `rows` strings (`"\t".join(r)`), so clicking `Copy table` on a Markdown table copies `**bold**` and `[link](https://...)` markup literally, diverging from `SelectionManager` which copies `lbl.get_text()`.

14. **P2.4 — WCAG AA contrast failures & missing semantic accessibility roles**
    - **Location**: `gnopilot/launcher.py:143-144`, `gnopilot/answers.py:842-850, 877-932, 1687`
    - **Evidence**:
      - `.md-alert-important` hardcodes `#a371f7` in both light and dark modes: fails WCAG AA (`4.5:1`) on **all 8 light themes** (`3.08:1`–`3.35:1`) and **7/8 dark themes** (`3.48:1`–`4.20:1`; only Midnight passes at `5.23:1`).
      - `highlight_code()` dark comments (`#8b949e`) fail WCAG AA (`4.5:1`) on blended code backgrounds in **Adwaita dark (`4.21:1`)**, **Sand dark (`4.39:1`)**, and **Moss dark (`4.49:1`)**.
      - `Visual("table")` and `.md-h1`..`.md-h6` set no GTK accessible roles/properties (contrast with `Visual("bars")` at `answers.py:895-896`, which explicitly sets `AccessibleProperty.LABEL` and `VALUE_TEXT`).

15. **P2.5 — Syntax highlighter misclassifies YAML/TOML and CSS tokens, and misses multi-line strings**
    - **Location**: `gnopilot/answers.py:786-826`
    - **Evidence**: `yaml`/`yml`/`toml` map to `"shell"`, highlighting keys like `in:`, `time:`, `local:` as red shell keywords (`<span foreground="#cf222e">in</span>: ...`). `css` maps to `"c_like"`. Python triple-quoted strings (`"""..."""`) and JS template literals (`` `...` ``) are not matched as strings, so `#` or `//` inside them highlights as comments.

16. **P2.6 — Ordered list marker misalignment past item 9**
    - **Location**: `gnopilot/launcher.py:110`
    - **Evidence**: `.md-marker { min-width: 14px; }` fits `1.`–`9.`, but `10.`+ widens the marker label and shifts body text right compared to items 1–9 in the same list.

17. **P2.7 — Synchronous filesystem `resolve(strict=True)` inside `inline_markup()` during streaming**
    - **Location**: `gnopilot/answers.py:147-153, 347`
    - **Evidence**: Every streaming `render()` call that updates a block containing local file links calls `existing_local_path(path)` (`path.resolve(strict=True)`) on the GTK main thread; also relative workspace paths `[answers.py](gnopilot/answers.py)` are ignored by `parse_file_link()` and render as raw Markdown.

---

### P3 — Polish & Unverified Observations (Distinguished from Proven Bugs)

- **Inline code / file-chip visual tightness (observed in baseline PNGs)**: `CODE` / `FILE_CHIP` (`gnopilot/answers.py:17-18`) use Pango `background="#808080" bgalpha="12%"`, which draws tight rectangles touching glyph edges with zero horizontal breathing room or rounded corners. Adding thin spaces (`\u2009`) or subtle contrast tuning improves readability without leaving `Gtk.Label`.
- **Trailing `border-bottom` on the last table row (observed in baseline PNGs)**: Both `.md-table` and `.visual` draw a bottom divider under the final row right above `Copy table`. Suppressing `.row-last` border cleans up the table footer.
- **Heading size hierarchy (`gnopilot/launcher.py:103-108`)**: `.md-h4`/`.md-h5`/`.md-h6` are `0.92em` (smaller than body text), and `.md-h6` adds `opacity: 0.72` (potential contrast drop on muted themes).
- **Unverified — Overlay horizontal scrollbar overlap on truly overflowing tables**: In the 6-column matrix, cells wrapped instead of overflowing horizontally (`hscroll=False`), so overlay scrollbar overlap against the last row was not triggered. Needs a wide nowrap/8-column fixture once P0.1 is fixed.
- **Unverified — Screen reader / keyboard Tab-stop density in large tables**: `GTK_A11Y=none` is set in headless Mutter. Because every `SelectableLabel` cell has `selectable=True` (focusable in GTK4), a 10×3 table creates 33 Tab stops; real Orca/keyboard navigation was not exercised in this pass.
- **Unverified — Compact launcher dynamic height (`resize_thread`) with tall tables**: Geometry measurements were taken in standalone `Adw.Window` + `Adw.Clamp` / `ScrolledWindow` mirroring `appmode.py` and compact width, not inside the full `Launcher.resize_thread()` compact-window growth loop.

---

## 4. Headless Mutter Test Path & Minimal Verification Plan

### Available environment (verified)
- `/usr/bin/mutter` (`51.2`) + `/usr/bin/dbus-run-session` + `/usr/bin/python3` (`GTK 4.24.2`, `Adw 1.10.0`, hardware EGL on `/dev/dri/renderD128`).
- Existing isolated harness: `./trials/check` runs all unit + headless Mutter GUI tests (`dbus-run-session -- mutter --headless --no-x11 --virtual-monitor 1280x800 --`).
- Existing screenshot helper: `trials/screens.py` captures deterministic PNGs via `Gtk.WidgetPaintable` → `window.get_renderer().render_texture(node, bounds).save_to_png(path)`.

### Smallest reliable build/run/regression commands

1. **Fast baseline & regression unit/widget run (~0.4 s)**:
   ```bash
   env -i PATH="/usr/bin:/bin" LANG=C.UTF-8 HOME="$(mktemp -d)" XDG_RUNTIME_DIR="$(mktemp -d)" \
     GSETTINGS_BACKEND=memory GIO_USE_VFS=local GTK_A11Y=none \
     dbus-run-session -- mutter --headless --no-x11 --virtual-monitor 1280x800 -- \
     /usr/bin/python3 -m unittest -v tests.test_answers
   ```
   *(Baseline verified: 13/13 tests pass in 0.375 s.)*

2. **Compact geometry + visual evidence gate (recommended addition to `tests/test_answers.py` + optional PNG dump flag)**:
   Add a single compact fixture matrix covering:
   - Carbon vs. Silicon table (both Markdown `.md-table` and `hermes-html` `.visual`) at `780px` (app mode) and `560px` (compact)
   - Skewed 2-column table (`#` + multi-sentence description) and wide 6–8 column table with long unbroken token
   - Rich Markdown block/inline fixture (pipes in code, aligned columns, `<br>`, list continuation + nested fenced code, multi-line bold/link, nested blockquote/alert, image, autolink, YAML code block, dark + light themes)
   - Streaming table fixture (3 incremental row updates)

   **Concrete regression assertions to enforce in headless Mutter:**
   - **No dead vertical void**: `sw.get_height() - max_cell_bottom <= 4` px (currently fails by **96–304 px**).
   - **Aligned row borders**: for every row `r`, `max(cell_bottoms) - min(cell_bottoms) <= 1.0` px (currently fails by **16–80 px** on `.md-table`).
   - **Column alignment**: `:---` / `:---:` / `---:` maps header + data cells to `xalign` `0.0` / `0.5` / `1.0`; mixed non-numeric columns do not isolate single numeric cells on the right edge.
   - **Narrow columns stay compact**: 1-char `#` column stays proportional instead of expanding equally with prose columns.
   - **Streaming table stability**: incremental row appends reuse the same `Visual` instance (`id(table)` unchanged across streamed rows).
   - **Visual PNG evidence**: render the compact fixture matrix in dark (`Adwaita` + `Sand`) and light (`Adwaita`) via `Gtk.WidgetPaintable` + `render_texture().save_to_png()` (same pattern as `trials/screens.py:34-54`) before and after changes.

3. **Full isolated Wayland verification before shipping**:
   ```bash
   ./trials/check
   ```

## 5. Implementation verification

The table viewport now measures its grid at the allocated width. Horizontal overflow uses a scrollbar below the last row. Markdown and legacy HTML tables share row styling and text alignment. Markdown table updates reuse existing cells, and the copy button exports rendered text in tab-separated columns.

The same Carbon/Silicon fixture was replayed into the launcher under headless Mutter before and after the change. The gap is the viewport height minus the last row’s bottom edge.

| Launcher mode and fixture | Baseline gap | Updated gap |
|---|---:|---:|
| App mode, legacy HTML in Sand dark | 195 px | 0 px |
| App mode, Markdown in Sand light | 192 px | 0 px |
| Compact mode, Markdown in Sand dark | 176 px | 0 px |

`tests.test_answers` covers table height, aligned dividers, narrow columns, a nine-column overflow case, streaming widget reuse, plain-text copy, legacy table validation, nested blocks, and inline formatting. It also verifies that the renderer defers local file resolution until streaming completes. The existing `./trials/check` and `make test` workflows exercise the launcher and history paths.

Markdown images display their alt text as a link. Local paths in replayed messages require an absolute destination because the original working directory may be unavailable. Automated accessibility checks cover GTK table and heading roles. Orca navigation and tab order still need an interactive pass.
