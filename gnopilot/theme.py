"""App themes: each one overrides libadwaita's named colours, in a light and a dark version.

Only Gnopilot's windows change. The Adwaita theme leaves the system colours and accent alone.
"""
from gi.repository import Adw, Gtk

from .const import DEFAULT_THEME, THEMES

SCHEMES = {"system": Adw.ColorScheme.DEFAULT, "light": Adw.ColorScheme.FORCE_LIGHT,
           "dark": Adw.ColorScheme.FORCE_DARK}


def palette(theme, dark):
    _, light_colours, dark_colours = THEMES.get(theme, THEMES[DEFAULT_THEME])
    return dark_colours if dark else light_colours


def css(theme, dark):
    if theme == DEFAULT_THEME or theme not in THEMES:
        return ""
    window, sidebar, card, accent = palette(theme, dark)
    on_accent = "rgb(0 0 0 / 80%)" if dark else "#ffffff"
    return f""":root {{
    --window-bg-color: {window};
    --view-bg-color: {window};
    --headerbar-bg-color: {window};
    --sidebar-bg-color: {sidebar};
    --secondary-sidebar-bg-color: {sidebar};
    --card-bg-color: {card};
    --dialog-bg-color: {card};
    --popover-bg-color: {card};
    --accent-bg-color: {accent};
    --accent-color: {accent};
    --accent-fg-color: {on_accent};
}}
"""


class Themes:
    """Keeps the chosen colour scheme and theme applied, following light and dark changes."""

    def __init__(self, display):
        self.manager = Adw.StyleManager.get_default()
        self.provider = Gtk.CssProvider()
        self.theme = DEFAULT_THEME
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(display, self.provider,
                                                      Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        self.manager.connect("notify::dark", lambda *_: self.refresh())

    def apply(self, style, theme):
        self.theme = theme
        self.manager.set_color_scheme(SCHEMES.get(style, Adw.ColorScheme.DEFAULT))
        self.refresh()

    def refresh(self):
        self.provider.load_from_string(css(self.theme, self.manager.get_dark()))
