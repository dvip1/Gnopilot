"""LaTeX in replies: what counts as a formula, simple formulas as text, and drawn ones."""
import re
import unittest
from unittest.mock import Mock, patch

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gdk, GLib, Gtk, Pango

from gnopilot import math_web
from gnopilot.answers import AnswerView, MathBlock, blocks, inline_markup
from gnopilot.mathtext import math_markup, split_display_math


def plain(markup):
    ok, _, text, _ = Pango.parse_markup(markup, -1, "\x00")
    assert ok, markup
    return text


def shown(tex):
    """Markup with scripts written as ^{} and _{}, to compare structure and spacing."""
    markup = math_markup(tex)
    if markup is None:
        return None
    plain(markup)
    markup = re.sub(r"</su[bp]>", "}", markup.replace("<sup>", "^{").replace("<sub>", "_{"))
    return plain(markup)


def found(widget, kind):
    out = [widget] if isinstance(widget, kind) else []
    child = widget.get_first_child()
    while child:
        out += found(child, kind)
        child = child.get_next_sibling()
    return out


class MathText(unittest.TestCase):
    def test_simple_formulas_become_text(self):
        for tex, text in {
                r"\alpha^2 \leq \beta": "α^{2} ≤ β", r"E=mc^2": "E = mc^{2}", r"-1<x": "−1 < x",
                r"\mathbb{R}^n": "ℝ^{n}", r"90^\circ": "90°", r"\sqrt{x^2+y^2}": "√(x^{2} + y^{2})",
                r"\frac{a}{b}": "a/b", r"\frac{n(n+1)}{2}": "n(n + 1)/2", r"\frac{a+b}{2c}": "(a + b)/(2c)",
                r"\frac{1}{2}mv^2": "^{1}⁄_{2}mv^{2}", r"\frac{a}{b}x": "(a/b)x",
                r"\frac{{a+b}}{c}": "(a + b)/c",
                r"P(A\mid B)": "P(A ∣ B)", r"\text{speed} \approx 5\%": "speed ≈ 5%"}.items():
            with self.subTest(tex=tex):
                self.assertEqual(shown(tex), text)

    def test_formulas_text_cannot_show_are_left_to_the_renderer(self):
        for tex in (r"\begin{pmatrix}a\end{pmatrix}", r"\binom{n}{k}", r"\unknown{x}", r"\frac{1}{2", "x^", "{" * 50, "",
                    r"\sqrt" * 40 + "x"):
            with self.subTest(tex=tex):
                self.assertIsNone(math_markup(tex))

    def test_markup_is_escaped(self):
        for tex in (r"a<b", r"\text{<b>&}", r"x & y", r"\mathrm{</span>}", r"\hat{<}"):
            if markup := math_markup(tex):
                plain(markup)

    def test_prices_variables_and_code_are_not_formulas(self):
        for text in ("costs $5 to $10", "$5-$10", "between $5, $10, and 20$ more", "$HOME/$USER and $PATH",
                     "I paid $20 and she paid $30.", "US$5 or US$6", "kill $$ and $$ now", '"$FOO" "$BAR"',
                     "${a} and ${b}", "$(date) $(ls)", "$1 and $2 are arguments"):
            with self.subTest(text=text):
                self.assertEqual(plain(inline_markup(text, flow=True)), text)
                self.assertEqual(split_display_math(text), text)
        self.assertEqual(plain(inline_markup(r"escaped \$5 and \(note\)")), "escaped $5 and (note)")
        self.assertEqual(plain(inline_markup("`$x$` and $x$")), "$x$ and x")
        # Emphasis characters inside a formula are not Markdown.
        self.assertEqual(plain(inline_markup("*a* $x_1 * y_1$ *b*")), "a x1 ∗ y1 b")
        self.assertIn("$\\foo{x}$", plain(inline_markup(r"bad $\foo{x}$ here")))

    def test_display_formulas_become_blocks(self):
        for source in ("Before\n\n$$\nx^2\n$$\n\nAfter", "Before\n$$x^2$$\nAfter", "Before $$x^2$$ After",
                       "Before\n\\[ x^2 \\]\nAfter", "Before\n\n~~~math\nx^2\n~~~\nAfter"):
            with self.subTest(source=source):
                self.assertEqual([(k, b.strip()) for k, b in blocks(source)],
                                 [(None, "Before"), ("math", "x^2"), (None, "After")])
        self.assertEqual([k for k, _ in blocks("\\begin{align}\na &= b \\\\\n- c &= d\n\\end{align}")], ["math"])
        # Code keeps its dollars, also in a fence inside a list.
        for source in ("```sh\necho $$x^2$$\n```", "- a\n\n  ```sh\n  $$\n  x^2\n  $$\n  ```", "`$$x^2$$`"):
            self.assertEqual(split_display_math(source), source)
        # An unfinished formula is only set apart while the reply is still arriving.
        self.assertEqual([k for k, _ in blocks("Hi\n\n$$\nx^2", streaming=True)], [None, "math"])
        self.assertEqual([k for k, _ in blocks("Hi\n\n$$\nx^2")], [None])


@unittest.skipUnless(Gdk.Display.get_default(), "requires a display")
class MathWidget(unittest.TestCase):
    def test_formula_stays_in_its_list_item_and_quote(self):
        view = AnswerView("1. First:\n   $$\n   - x^2\n   $$\n   Then $a \\neq 0$.\n2. $$y^2$$\n3. Third\n\n> $$z^2$$", Mock())
        lst, quote = list(view)
        self.assertEqual([len(found(row, MathBlock)) for row in lst], [1, 1, 0])
        self.assertEqual([b.tex for b in found(view, MathBlock)], ["- x^2", "y^2", "z^2"])
        self.assertEqual(len(found(quote, MathBlock)), 1)

    def test_code_right_after_a_list_marker(self):
        lst, after = list(AnswerView("- ```sh\n  ls\n  ```\n- Next\n\nAfter", Mock()))
        self.assertEqual(len(list(lst)), 2)
        self.assertEqual(after.get_text(), "After")

    def test_source_shows_until_drawn_and_copies_as_latex(self):
        renderer = Mock()
        with patch.object(math_web, "renderer", renderer):
            view = AnswerView("$$\\sqrt{x}$$", Mock())
            window = Gtk.Window(child=view)
            window.present()
            while not view.get_mapped():
                GLib.MainContext.default().iteration(True)
            block, = found(view, MathBlock)
            host, tex, _, _, drawn = renderer.request.call_args.args
            self.assertEqual((host, tex, block.formula.get_text()), (block, "\\sqrt{x}", "\\sqrt{x}"))
            texture = Gdk.MemoryTexture.new(2, 2, Gdk.MemoryFormat.R8G8B8A8, GLib.Bytes.new(bytes(16)), 8)
            drawn(math_web.Drawing(texture, 90, 40, 90))
            self.assertEqual(block.formula.measure(Gtk.Orientation.HORIZONTAL, -1)[:2], (90, 90))
            view._own_selection.select_all()
            self.assertEqual(view._own_selection.selected_text(), "\\sqrt{x}")
            # A result for an older formula is ignored.
            block.set_formula("y^2", False)
            drawn(math_web.Drawing(texture, 90, 40, 90))
            self.assertIsNone(block.formula.drawing)
            window.set_child(None)
            renderer.forget.assert_called_with(block)
            window.destroy()

    def test_without_webkit_the_source_stays(self):
        renderer = math_web.Renderer()
        renderer.ready = False
        results = []
        renderer.request(Mock(), "x", 16, 1, results.append)
        self.assertEqual(results, [None])

    def test_equation_numbers_are_left_out(self):
        self.assertEqual(math_web.prepare(r"\begin{align}a\end{align}"), r"\begin{align*}a\end{align*}")
        self.assertEqual(math_web.prepare(r"\begin{eqnarray}a&=&b\end{eqnarray}"), r"\begin{array}{rcl}a&=&b\end{array}")
        self.assertEqual(math_web.prepare(r"x \tag{1}"), r"x \qquad\text{(1)}")


if __name__ == "__main__":
    unittest.main()
