"""Answer renderer regressions. Widget tests run when a display is available."""
import sys
from pathlib import Path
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

from gnopilot.answers import AnswerView, CodeBlock, TABLE, TOOL_OUTPUT_LIMIT, Tool, Visual, markdown_tables, markup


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
                         [(TABLE, [["A", "B"], ["x | y", "<tag>"]]), (None, "| partial")])
        mismatched = "| A | B |\n| --- |"
        self.assertEqual(list(markdown_tables(mismatched)), [(None, mismatched)])


@unittest.skipUnless(Gdk.Display.get_default(), "requires a display")
class AnswerWidgetTests(unittest.TestCase):
    def test_links_escape_markup_and_allow_only_web_destinations(self):
        view = AnswerView("[<b>&](https://example.com/?a=1&b=2)", Mock())
        label = view.get_first_child()
        self.assertEqual(label.get_text(), "<b>&")
        self.assertIn('href="https://example.com/?a=1&amp;b=2"', label.get_label())
        for destination in ("javascript:alert", "file:///tmp/demo", "//example.com",
                            "https://", 'https://example.com/"quote', "https://example.com/a b"):
            with self.subTest(destination=destination):
                source = f"[click]({destination})"
                view.render(source)
                self.assertEqual(label.get_text(), source)
                self.assertNotIn("<a ", label.get_label())
        view.render("[unfinished](https://example.com", streaming=True)
        self.assertNotIn("<a ", label.get_label())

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


if __name__ == "__main__":
    unittest.main()
