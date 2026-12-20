"""Answer renderer regressions. Widget tests run when a display is available."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Gdk, GLib, Gtk, Pango

from gnopilot.answers import (AnswerView, CodeBlock, FILE_SCHEME, MarkdownTable, QUOTE, RULE, SelectionManager,
                              TABLE, TOOL_OUTPUT_LIMIT, Tool, Visual, highlight_code, inline_markup,
                              markdown_blocks, markdown_tables, markup, prose_markup, visual_data)


class MarkdownTests(unittest.TestCase):
    def test_markup_stays_pango_compatible(self):
        ok, _, text, _ = Pango.parse_markup(
            markup("[<b>&](https://example.com/?a=1&b=2) **<i>**"), -1, "\x00")
        self.assertTrue(ok)
        self.assertEqual(text, "<b>& <i>")

    def test_streaming_table_requires_complete_delimiter_and_rows(self):
        heading = "| A | B |\n| --- | :---:"
        self.assertEqual(list(markdown_tables(heading, streaming=True)), [(None, heading)])
        table = heading + "|\n| x \\| y | <tag> |\n| partial"
        self.assertEqual(list(markdown_tables(table, streaming=True)),
                         [(TABLE, MarkdownTable([["A", "B"], ["x | y", "<tag>"]], (None, 0.5)))])
        mismatched = "| A | B |\n| --- |"
        self.assertEqual(list(markdown_tables(mismatched)), [(None, mismatched)])

    def test_table_handles_code_pipes_ragged_rows_and_alignment(self):
        source = "| A | B | C |\n| :--- | :---: | ---: |\n| `a | b` | short |\n| x | y | z | extra |"
        self.assertEqual(list(markdown_tables(source)), [
            (TABLE, MarkdownTable([["A", "B", "C"], ["`a | b`", "short", ""], ["x", "y", "z"]],
                                  (0.0, 0.5, 1.0)))])

    def test_inline_flow_emphasis_autolinks_and_safe_tags(self):
        source = (
            "**foo *bar*** and ***foo** bar*, plus **across\nlines**.  \n"
            "[my\nlink](https://example.com) <https://example.net> https://example.org/a(b). "
            "[code ``]``](https://example.com) ![Sun](https://example.com/sun.png) "
            "CO<sub>2</sub> &mdash; 10<sup>2</sup><br><script>"
        )
        result = inline_markup(source, links=True, flow=True)
        self.assertIn("<b>foo <i>bar</i></b> and <i><b>foo</b> bar</i>", result)
        self.assertIn("<b>across lines</b>.\n", result)
        self.assertIn('<a href="https://example.com">my link</a>', result)
        self.assertIn('<a href="https://example.net">https://example.net</a>', result)
        self.assertIn('href="https://example.org/a(b)"', result)
        self.assertIn('href="https://example.com">code <span', result)
        self.assertIn('<a href="https://example.com/sun.png">Sun</a>', result)
        self.assertIn('CO<sub>2</sub> — 10<sup>2</sup>\n&lt;script&gt;', result)

    def test_highlighter_keeps_comment_markers_inside_multiline_strings(self):
        for language, code, marker in (
            ("python", '"""one\n# two"""', "# two"), ("js", "`one\n// two`", "// two")
        ):
            with self.subTest(language=language):
                colored = highlight_code(code, language)
                self.assertEqual(colored.count("<span"), 1)
                self.assertIn(marker, colored)
        config = highlight_code("in: 1\nlocal: false", "yaml")
        self.assertIn(">in</span>:", config)
        self.assertIn(">local</span>:", config)

    def test_nested_inline_markdown_and_file_links(self):
        sample = (
            "**1. `./setup --interactive` breaks `path`** — "
            "[setup](file:///nonexistent/setup#L74-L84) and "
            "[`card_web.py`](file:///nonexistent/card_web.py) and "
            "*italic* _under_ foo_bar_baz ~~old~~ ***both*** "
            "[Py](https://en.wikipedia.org/wiki/Python_(programming_language))"
        )
        rendered = markup(sample)
        ok, _, text, _ = Pango.parse_markup(rendered, -1, "\x00")
        self.assertTrue(ok)
        self.assertNotIn("file://", text)
        self.assertIn("setup:74-84", text)
        self.assertIn("card_web.py", text)
        self.assertIn("foo_bar_baz", text)
        self.assertIn("<i>italic</i>", rendered)
        self.assertIn("<i>under</i>", rendered)
        self.assertIn("<s>old</s>", rendered)
        self.assertIn("<b><i>both</i></b>", rendered)
        self.assertIn("<b>1. <span", rendered)

    def test_existing_file_link_uses_safe_scheme_and_nonexistent_stays_unlinked(self):
        with TemporaryDirectory() as folder:
            real = Path(folder) / "demo.py"
            real.write_text("print(1)\n")
            linked = inline_markup(f"[demo.py]({real.as_uri()}#L1-L2)", links=True)
            self.assertIn(f'href="{FILE_SCHEME}', linked)
            self.assertIn("demo.py:1-2", linked)
            missing = inline_markup("[missing.py](file:///nonexistent/missing.py#L5)", links=True)
            self.assertNotIn("<a ", missing)
            self.assertIn("missing.py:5", missing)

    def test_markdown_blocks_rules_quotes_and_tasks(self):
        src = "Intro\n\n---\n\n> Quoted line\n> Second line\n\n- [x] Done\n  - [ ] Nested"
        parts = list(markdown_blocks(src))
        self.assertEqual([k for k, _ in parts], [None, RULE, QUOTE, None])
        self.assertEqual(parts[2][1], "Quoted line\nSecond line")
        rendered = prose_markup(parts[3][1])
        ok, _, text, _ = Pango.parse_markup(rendered, -1, "\x00")
        self.assertTrue(ok)
        self.assertIn("☑", text)
        self.assertIn("☐", text)


@unittest.skipUnless(Gdk.Display.get_default(), "requires a display")
class AnswerWidgetTests(unittest.TestCase):
    def test_links_escape_markup_and_allow_only_web_destinations(self):
        view = AnswerView("[<b>&](https://example.com/?a=1&b=2)", Mock())
        label = view.get_first_child()
        self.assertEqual(label.get_text(), "<b>&")
        self.assertIn('href="https://example.com/?a=1&amp;b=2"', label.get_label())
        for destination in ("javascript:alert", "//example.com",
                            "https://", 'https://example.com/"quote', "https://example.com/a b"):
            with self.subTest(destination=destination):
                source = f"[click]({destination})"
                view.render(source)
                self.assertEqual(label.get_text(), source)
                self.assertNotIn("<a ", label.get_label())
        view.render("[click](file:///nonexistent/demo)")
        self.assertEqual(label.get_text(), "click")
        self.assertNotIn("<a ", label.get_label())
        view.render("[unfinished](https://example.com", streaming=True)
        self.assertNotIn("<a ", label.get_label())

    def test_local_links_resolve_after_streaming_using_the_reply_directory(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "notes.txt"
            with patch("gnopilot.answers.existing_local_path", return_value=path) as lookup:
                view = AnswerView("", Mock(), base_dir=folder)
                source = "[notes.txt](notes.txt) and [notes](./notes.txt)."
                view.render(source, streaming=True)
                label = view.get_first_child()
                self.assertNotIn("<a ", label.get_label())
                lookup.assert_not_called()
                view.render(source)
                self.assertIs(view.get_first_child(), label)
                self.assertEqual(label.get_label().count(FILE_SCHEME), 2)
                lookup.assert_called_once_with(path)

    def test_table_streaming_and_code_fences(self):
        source = "Intro\n\n| A | B |\n| --- | --- |\n| **x** | <i> |\n"
        view = AnswerView("", Mock())
        view.render(source, streaming=True)
        intro, table = list(view)
        self.assertIsInstance(table, Visual)
        grid = table.get_first_child().get_child()
        # The scrolled window wraps a non-scrollable grid in a viewport.
        self.assertEqual(grid.get_child().get_child_at(1, 1).get_text(), "<i>")
        view.render(source + "\nMore", streaming=True)
        self.assertIs(view.get_first_child(), intro)
        self.assertIs(intro.get_next_sibling(), table)
        cell = grid.get_child().get_child_at(0, 1)
        view.render(source + "| new", streaming=True)
        self.assertEqual(list(view), [intro, table])
        view.render(source + "| new | row |\n", streaming=True)
        self.assertIs(grid.get_child().get_child_at(0, 1), cell)
        self.assertIs(intro.get_next_sibling(), table)
        self.assertEqual(grid.get_child().get_child_at(0, 2).get_text(), "new")
        view.render("```md\n" + source + "```")
        self.assertIsInstance(view.get_first_child(), CodeBlock)

    def test_copy_feedback_restarts_and_cancels_when_removed(self):
        window = Gtk.Window()
        view = AnswerView("```py\nsource\n```\n```hermes-html\n<ol><li>Step</li></ol>\n```", Mock())
        window.set_child(view)
        try:
            code, visual = list(view)
            for block, button, expected, idle in (
                (code, code.get_first_child().get_last_child(), "source", "Copy code"),
                (visual, visual.get_last_child().get_first_child(), "1. Step", "Copy steps"),
            ):
                clipboard = Mock()
                with patch.object(button, "get_clipboard", return_value=clipboard):
                    button.emit("clicked")
                    first = button.timeout
                    button.emit("clicked")
                    second = button.timeout
                context = GLib.MainContext.default()
                self.assertIsNone(context.find_source_by_id(first))
                self.assertIsNotNone(context.find_source_by_id(second))
                self.assertEqual(button.get_label(), "Copied")
                self.assertEqual(clipboard.set.call_count, 2)
                clipboard.set.assert_called_with(expected)
                view.remove(block)
                self.assertIsNone(context.find_source_by_id(second))
                self.assertEqual(button.get_label(), idle)
                self.assertFalse(button.has_css_class("done"))
        finally:
            window.destroy()

    def test_bars_expose_the_original_value_and_units(self):
        with patch.object(Gtk.ProgressBar, "update_property") as update:
            visual = Visual("bars", [["Name", "Hours"], ["One", "2.00"], ["Two", "4"]])
        bar = visual.get_first_child().get_child_at(1, 1)
        self.assertEqual(bar.get_fraction(), 0.5)
        self.assertEqual(update.call_args_list[0].args, (
            [Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.VALUE_TEXT],
            ["One (Hours)", "2.00"],
        ))

    def test_tool_failure_opens_and_output_is_bounded(self):
        tool = Tool()
        tool.update({"status": "in_progress"}, False)
        self.assertFalse(tool.get_expanded())
        tool.update({"status": "failed", "rawOutput": "start" + "x" * TOOL_OUTPUT_LIMIT + "end"}, False)
        self.assertTrue(tool.get_expanded())
        output = tool.body.get_text()
        self.assertTrue(output.startswith("start") and output.endswith("end"))
        self.assertIn("Output truncated", output)
        self.assertLess(len(output), TOOL_OUTPUT_LIMIT + 50)
        tool.set_expanded(False)
        tool.update({"rawOutput": "updated"}, False)
        self.assertFalse(tool.get_expanded())

    def test_headings_lists_alerts_and_streamlined_tables(self):
        src = (
            "# Title\n\n"
            "Paragraph one.\n\n"
            "- First\n  - Nested\n\n"
            "> [!WARNING]\n> Watch out\n\n"
            "| A | B |\n| --- | --- |\n| 1 | 2 |"
        )
        view = AnswerView(src, Mock())
        heading, para, lst, alert, table = list(view)
        self.assertTrue(heading.has_css_class("md-h1"))
        self.assertEqual(heading.get_text(), "Title")
        self.assertEqual(para.get_text(), "Paragraph one.")
        self.assertTrue(lst.has_css_class("md-list"))
        first_row = lst.get_first_child()
        nested_row = first_row.get_next_sibling()
        self.assertEqual(first_row.get_margin_start(), 0)
        self.assertEqual(nested_row.get_margin_start(), 16)
        self.assertTrue(alert.has_css_class("md-alert-warning"))
        self.assertEqual(alert.get_last_child().get_first_child().get_text(), "Watch out")
        self.assertIsInstance(table, Visual)
        self.assertTrue(table.has_css_class("md-table"))
        self.assertFalse(table.has_css_class("visual"))
        grid = table.get_first_child().get_child().get_child()
        self.assertTrue(grid.get_child_at(0, 0).has_css_class("col-first"))
        self.assertTrue(grid.get_child_at(1, 0).has_css_class("col-last"))

    def test_nested_blocks_and_task_continuation(self):
        source = (
            "Section title\n---\n\n"
            "- [x] **First**\n  continued here.\n\n"
            "    ```python\n    print('x')\n    ```\n- Next\n\n"
            "> [!NOTE]\n> A paragraph.\n>\n> > Inner quote\n>\n"
            "> | Name | Value |\n> | --- | --- |\n> | **X** | 1 |"
        )
        view = AnswerView(source, Mock())
        heading, lst, alert = list(view)
        self.assertEqual(heading.get_accessible_role(), Gtk.AccessibleRole.HEADING)
        self.assertEqual(heading.get_text(), "Section title")
        first, second = list(lst)
        label, code = list(first.get_last_child())
        self.assertEqual(label.get_text(), "First continued here.")
        self.assertIsInstance(code, CodeBlock)
        self.assertEqual(code.body.get_text(), "print('x')")
        self.assertEqual(second.get_last_child().get_first_child().get_text(), "Next")
        para, quote, table = list(alert.get_last_child())
        self.assertEqual(para.get_text(), "A paragraph.")
        self.assertEqual(quote.get_first_child().get_text(), "Inner quote")
        self.assertIsInstance(table, Visual)

    def test_table_copy_uses_rendered_cells_and_validates_legacy_markup(self):
        view = AnswerView("| Left | Right |\n| :--- | ---: |\n| **bold**<br>line | [link](https://example.com) |",
                          Mock())
        table = view.get_first_child()
        grid = table.get_first_child().get_child().get_child()
        self.assertEqual(grid.get_accessible_role(), Gtk.AccessibleRole.TABLE)
        self.assertEqual(grid.get_child_at(1, 0).get_xalign(), 1)
        self.assertEqual(grid.get_child_at(1, 1).get_xalign(), 1)
        self.assertEqual(grid.get_child_at(0, 1).get_yalign(), 0)
        button = table.get_last_child().get_first_child()
        clipboard = Mock()
        with patch.object(button, "get_clipboard", return_value=clipboard):
            button.emit("clicked")
        clipboard.set.assert_called_once_with("Left\tRight\nbold line\tlink")
        button.reset()

        htm = ("<table><thead><tr><th>Name</th><th>Value</th></tr></thead>"
               "<tbody><tr><td><b>One</b><br>two</td><td></td></tr></tbody></table>")
        legacy = Visual(*visual_data(htm))
        self.assertEqual(legacy._table_text(), "Name\tValue\nOne two\t")
        self.assertIsNone(visual_data(htm.replace("<b>", "<b onclick='bad()'>")))
        self.assertIsNone(visual_data(htm.replace("<b>One</b>", "<img/>")))

    def test_table_wrap_geometry_and_overflow_under_mutter(self):
        window = Gtk.Window(default_width=560, default_height=480)
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        window.set_child(scroller)
        view = AnswerView("", Mock())
        scroller.set_child(view)
        short = "Several words in this cell show how text wraps"
        wide = "More detailed instructions " * 6
        classic = f"| # | Notes |\n| --- | --- |\n| 1 | {wide} |\n| 2 | {short} |"
        labels = [f"Column {i}" for i in range(9)]
        overflow = "\n".join("| " + " | ".join(row) + " |" for row in (
            labels, ["---"] * len(labels), [short] * len(labels), ["x"] * len(labels)))
        legacy = ("```hermes-html\n<table><tr><th>#</th><th>Notes</th></tr>"
                  f"<tr><td>1</td><td>{wide}</td></tr><tr><td>2</td><td>{short}</td></tr></table>\n```")
        view.render("\n\n".join((classic, legacy, overflow)))
        window.present()
        try:
            loop = GLib.MainLoop()
            GLib.timeout_add(120, lambda: (loop.quit(), GLib.SOURCE_REMOVE)[1])
            loop.run()
            for index, table in enumerate(view):
                scroll = table.get_first_child()
                grid = scroll.get_child().get_child()
                columns = 9 if index == 2 else 2
                with self.subTest(table=index):
                    self.assertGreater(grid.get_width(), 100)
                    adj = scroll.get_hadjustment()
                    self.assertEqual(adj.get_upper() > adj.get_page_size(), index == 2)
                    if index < 2:
                        self.assertLess(grid.get_child_at(0, 1).get_width(), 64)
                    for y in range(3):
                        bottoms = []
                        for x in range(columns):
                            ok, rect = grid.get_child_at(x, y).compute_bounds(grid)
                            self.assertTrue(ok)
                            bottoms.append(rect.get_y() + rect.get_height())
                        self.assertLessEqual(max(bottoms) - min(bottoms), 1)
                    self.assertLessEqual(abs(grid.get_height() - max(bottoms)), 1)
                    bar = scroll.get_hscrollbar()
                    self.assertLessEqual(abs(scroll.get_height() - max(bottoms) - bar.get_height()), 1)
                    if index == 2:
                        adj.set_value(40)
                        self.assertEqual(adj.get_value(), 40)
        finally:
            window.destroy()

    def test_code_block_highlight_and_wrap_toggle(self):
        src = '```py\ndef hi():\n    return "<x>" # note\n```'
        view = AnswerView(src, Mock())
        code = view.get_first_child()
        self.assertIsInstance(code, CodeBlock)
        self.assertEqual(code.body.get_text(), 'def hi():\n    return "<x>" # note')
        self.assertIn("<span foreground=", code.body.get_label())
        self.assertFalse(code.body.get_wrap())
        code.wrap_toggle.set_active(True)
        self.assertTrue(code.body.get_wrap())
        self.assertEqual(code.scroll.get_policy()[0], Gtk.PolicyType.NEVER)

    def test_multi_block_selection_formatting_and_copy(self):
        src = (
            "Intro paragraph.\n\n"
            "1. **First item:** details one.\n"
            "2. **Second item:** details two.\n\n"
            "Closing line.\n\n"
            "| A | B |\n| --- | --- |\n| 1 | 2 |"
        )
        window = Gtk.Window(default_width=640, default_height=480)
        view = AnswerView(src, Mock())
        window.set_child(view)
        window.present()
        ctx = GLib.MainContext.default()
        for _ in range(15):
            while ctx.pending():
                ctx.iteration(False)
        try:
            mgr = view._own_selection
            self.assertIsInstance(mgr, SelectionManager)
            entries = mgr._collect_labels()
            # Select across list item 1 (mid-item) through item 2 and closing line.
            mgr._apply_range(entries, 1, 6, 3, len(entries[3].get_text()))
            text = mgr.selected_text()
            self.assertEqual(
                text,
                "item: details one.\n2. Second item: details two.\n\nClosing line.",
            )
            # Right-click copy-clipboard on any selected label copies the full multi-block selection.
            clipboard = Mock()
            with patch.object(entries[2], "get_clipboard", return_value=clipboard):
                entries[2].emit("copy-clipboard")
            clipboard.set.assert_called_once_with(text)
            # Table selection joins cells with tabs and rows with newlines.
            mgr._apply_range(entries, 4, 0, 7, len(entries[7].get_text()))
            self.assertEqual(mgr.selected_text(), "A\tB\n1\t2")
            # select_all and clear_selection.
            mgr.select_all(view)
            full = mgr.selected_text()
            self.assertIn("Intro paragraph.\n\n1. First item:", full)
            self.assertTrue(full.endswith("A\tB\n1\t2"))
            mgr.clear_selection()
            self.assertEqual(mgr.selected_text(), "")
        finally:
            window.destroy()


if __name__ == "__main__":
    unittest.main()
