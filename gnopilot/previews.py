"""Miniature Gnopilot windows, drawn for the style and theme choices in Preferences."""
import math

from gi.repository import Gdk, Gtk


def rounded(cr, x, y, width, height, radius):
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


class WindowPreview(Gtk.DrawingArea):
    """Draws one or more halves side by side; halves() returns [(colours, dark), …] when drawing."""

    def __init__(self, halves, width, height):
        super().__init__(content_width=width, content_height=height, css_classes=["preview"])
        self.halves = halves
        self.set_draw_func(self.draw)

    def draw(self, _, cr, width, height):
        halves = self.halves()
        rounded(cr, 0, 0, width, height, 9)
        cr.clip()
        step = width / len(halves)
        for index, (colours, dark) in enumerate(halves):
            cr.save()
            cr.rectangle(index * step, 0, step, height)
            cr.clip()
            paint(cr, width, height, colours, dark)
            cr.restore()
        ink = 1.0 if halves[-1][1] else 0.0
        cr.set_source_rgba(ink, ink, ink, 0.12)
        cr.set_line_width(1)
        rounded(cr, 0.5, 0.5, width - 1, height - 1, 8.5)
        cr.stroke()
