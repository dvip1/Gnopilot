"""Miniature Gnopilot windows, drawn for the choices in Preferences and the welcome tour."""
import math

import gi
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gtk  # noqa: E402

CHOICE_CSS = """
.choice { padding: 6px; border-radius: 14px; }
.choice:selected { background: none; }
.choice .preview { border-radius: 9px; }
.choice:selected .preview { outline: 3px solid var(--accent-color); outline-offset: 3px; }
.choice .check { min-width: 20px; min-height: 20px; border-radius: 10px; margin: 6px; opacity: 0;
                 background: var(--accent-bg-color); color: var(--accent-fg-color); }
.choice:selected .check { opacity: 1; }
"""


def rounded(cr, x, y, width, height, radius):
    radius = max(0.0, min(radius, width / 2, height / 2))
    cr.new_sub_path()
    cr.arc(x + width - radius, y + radius, radius, -math.pi / 2, 0)
    cr.arc(x + width - radius, y + height - radius, radius, 0, math.pi / 2)
    cr.arc(x + radius, y + height - radius, radius, math.pi / 2, math.pi)
    cr.arc(x + radius, y + radius, radius, math.pi, 3 * math.pi / 2)
    cr.close_path()


def fill(cr, colour, x, y, width, height, radius=0):
    """Fill a rectangle with a '#rrggbb' string, a Gdk.RGBA or an (r, g, b, a) tuple."""
    if isinstance(colour, str):
        rgba = Gdk.RGBA()
        rgba.parse(colour)
        colour = rgba
    if isinstance(colour, Gdk.RGBA):
        colour = (colour.red, colour.green, colour.blue, colour.alpha)
    cr.set_source_rgba(*colour)
    if radius:
        rounded(cr, x, y, width, height, radius)
    else:
        cr.rectangle(x, y, width, height)
    cr.fill()


def paint(cr, width, height, colours, dark):
    """A sidebar of chats, your message, a reply with a link, and the composer."""
    window, sidebar, card, accent = colours
    ink = 1.0 if dark else 0.0

    def text(x, y, length, alpha=0.22):
        fill(cr, (ink, ink, ink, alpha), x, y, length, 4, 2)

    fill(cr, window, 0, 0, width, height)
    side = round(width * 0.28)
    fill(cr, sidebar, 0, 0, side, height)
    for row in range(4):
        text(7, 12 + row * 11, side - 14 - (row % 2) * 6, 0.18)

    left, right = side + 10, width - 10
    fill(cr, card, right - width * 0.32, 10, width * 0.32, 13, 5)
    fill(cr, accent, left, 32, width * 0.2, 4, 2)
    text(left, 41, right - left - 8)
    text(left, 50, (right - left) * 0.6)
    fill(cr, card, left, height - 17, right - left, 10, 5)
    fill(cr, accent, right - 8, height - 15, 6, 6, 3)


def _draw_preview(area, cr, width, height):
    """Module-level draw callback avoids a C-to-Python ref cycle keeping WindowPreview alive."""
    area.draw(cr, width, height)


class WindowPreview(Gtk.DrawingArea):
    """Draws one or more halves side by side; halves() returns [(colours, dark), …] when drawing."""

    def __init__(self, halves, width, height):
        super().__init__(content_width=width, content_height=height, css_classes=["preview"])
        self.halves = halves
        self.set_draw_func(_draw_preview)

    def draw(self, cr, width, height):
        halves = self.halves()
        if not halves or width <= 0 or height <= 0:
            return
        rounded(cr, 0, 0, width, height, 9)
        cr.clip()
        step = width / len(halves)
        for index, (colours, dark) in enumerate(halves):
            cr.save()
            cr.rectangle(index * step, 0, step, height)
            cr.clip()
            paint(cr, width, height, colours, dark)
            ink = 1.0 if dark else 0.0
            cr.set_source_rgba(ink, ink, ink, 0.14 if dark else 0.12)
            cr.set_line_width(1)
            rounded(cr, 0.5, 0.5, width - 1, height - 1, 8.5)
            cr.stroke()
            cr.restore()


class ModePreview(Gtk.DrawingArea):
    """The launcher over another app, or the app window on its own."""

    def __init__(self, launcher, width=196, height=122):
        super().__init__(content_width=width, content_height=height, css_classes=["preview"])
        self.launcher = launcher
        self.set_draw_func(_draw_preview)

    def draw(self, cr, width, height):
        manager = Adw.StyleManager.get_default()
        dark = manager.get_dark()
        ink = 1.0 if dark else 0.0
        desk, window, side, card = (("#3a3a40", "#1d1d20", "#2e2e32", "#38383d") if dark
                                    else ("#d3d3d8", "#fafafb", "#ebebed", "#e2e2e5"))
        accent = manager.get_accent_color_rgba()

        def text(x, y, length, alpha=.24):
            fill(cr, (ink, ink, ink, alpha), x, y, length, 4, 2)

        rounded(cr, 0, 0, width, height, 9)
        cr.clip()
        fill(cr, desk, 0, 0, width, height)
        if self.launcher:
            cr.push_group()
            fill(cr, window, 20, 18, 156, 92, 7)
            for x, y, length in ((32, 34, 70), (32, 44, 120), (32, 84, 104), (32, 94, 126)):
                text(x, y, length)
            cr.pop_group_to_source()
            cr.paint_with_alpha(.55)
            fill(cr, (ink, ink, ink, .2), 37, 45, 122, 30, 8)
            fill(cr, window, 38, 46, 120, 28, 7)
            fill(cr, "#f4efe4" if dark else "#77767b", 46.5, 55.5, 9, 9, 4.5)
            text(62, 58, 48, .45)
            fill(cr, accent, 141, 55, 10, 10, 5)
            return
        rounded(cr, 14, 12, 168, 100, 7)
        cr.clip()
        fill(cr, window, 14, 12, 168, 100)
        fill(cr, side, 14, 12, 46, 100)
        for y, length in ((26, 30), (37, 24), (48, 30), (59, 20)):
            text(22, y, length)
        fill(cr, card, 128, 24, 44, 12, 5)
        fill(cr, accent, 72, 48, 26, 4, 2)
        text(72, 58, 92)
        text(72, 68, 66)
        fill(cr, card, 70, 90, 102, 13, 6)
        fill(cr, accent, 159, 92.5, 8, 8, 4)


def choice_grid(items, selected, chosen, per_line=4):
    """Drawn previews to pick one from, like the style choices in GNOME Settings.

    Items are (ident, preview, title) or (ident, preview, title, subtitle).
    """
    grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.BROWSE, homogeneous=True, min_children_per_line=1,
                       max_children_per_line=min(len(items), per_line), column_spacing=6, row_spacing=6)
    for ident, preview, title, *rest in items:
        frame = Gtk.Overlay(child=preview, halign=Gtk.Align.CENTER)
        frame.add_overlay(Gtk.Image(icon_name="object-select-symbolic", css_classes=["check"], halign=Gtk.Align.END,
                                    valign=Gtk.Align.END, accessible_role=Gtk.AccessibleRole.PRESENTATION))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12 if rest else 8)
        box.append(frame)
        child = Gtk.FlowBoxChild(child=box, css_classes=["choice"])
        child.update_property([Gtk.AccessibleProperty.LABEL], [title])
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        words.append(Gtk.Label(label=title, css_classes=["heading"] if rest else []))
        box.append(words)
        if rest:
            words.append(Gtk.Label(label=rest[0], wrap=True, justify=Gtk.Justification.CENTER,
                                   css_classes=["dim-label", "caption"]))
            child.update_property([Gtk.AccessibleProperty.DESCRIPTION], [rest[0]])
        child.ident = ident
        grid.append(child)
        if ident == selected:
            grid.select_child(child)

    def on_selected(flow):
        picked = flow.get_selected_children()
        if picked:
            chosen(picked[0].ident)
    grid.connect("selected-children-changed", on_selected)
    return grid
