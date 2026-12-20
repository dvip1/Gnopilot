"""App themes: each one overrides libadwaita's named colours, in a light and a dark version.

Only Gnopilot's windows change. The Adwaita theme leaves the system colours and accent alone.
Every surface colour libadwaita reads is overridden so dialogs, popovers, sidebars and their
unfocused (backdrop), shade, border and text colours stay in the theme.
"""
from gi.repository import Adw, Gtk

from .const import DEFAULT_THEME, THEMES

SCHEMES = {"system": Adw.ColorScheme.DEFAULT, "light": Adw.ColorScheme.FORCE_LIGHT,
           "dark": Adw.ColorScheme.FORCE_DARK}


def palette(theme, dark):
    _, light_colours, dark_colours = THEMES.get(theme, THEMES[DEFAULT_THEME])
    return dark_colours if dark else light_colours


def _rgb(value):
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def _mix(a, b, weight):
    """Mix hex colour a with b, taking `weight` (0..1) of b."""
    ra, rb = _rgb(a), _rgb(b)
    return "#%02x%02x%02x" % tuple(round(x * (1 - weight) + y * weight) for x, y in zip(ra, rb))


def css(theme, dark):
    if theme == DEFAULT_THEME or theme not in THEMES:
        return ""
    window, sidebar, card, accent = palette(theme, dark)
    # libadwaita's light foreground is a soft black, its dark foreground is white.
    fg = "#ffffff" if dark else "rgb(0 0 6 / 80%)"
    on_accent = "rgb(0 0 0 / 80%)" if dark else "#ffffff"
    # A backdrop is its surface pulled toward the window, as in libadwaita's palette.
    sidebar_backdrop = _mix(sidebar, window, 0.4)
    if dark:
        headerbar_shade, headerbar_darker = "rgb(0 0 6 / 36%)", "rgb(0 0 12 / 90%)"
        sidebar_shade = "rgb(0 0 6 / 25%)"
        card_shade = "rgb(0 0 6 / 36%)"
        popover_shade = shade = "rgb(0 0 6 / 25%)"
        sidebar_border = "rgb(0 0 6 / 36%)"
    else:
        headerbar_shade = headerbar_darker = "rgb(0 0 6 / 12%)"
        sidebar_shade = card_shade = "rgb(0 0 6 / 7%)"
        popover_shade = shade = "rgb(0 0 6 / 7%)"
        sidebar_border = "rgb(0 0 6 / 7%)"
    return f""":root {{
    --window-bg-color: {window};
    --window-fg-color: {fg};
    --view-bg-color: {window};
    --view-fg-color: {fg};
    --headerbar-bg-color: {window};
    --headerbar-fg-color: {fg};
    --headerbar-border-color: {fg};
    --headerbar-backdrop-color: {window};
    --headerbar-shade-color: {headerbar_shade};
    --headerbar-darker-shade-color: {headerbar_darker};
    --sidebar-bg-color: {sidebar};
    --sidebar-fg-color: {fg};
    --sidebar-backdrop-color: {sidebar_backdrop};
    --sidebar-border-color: {sidebar_border};
    --sidebar-shade-color: {sidebar_shade};
    --secondary-sidebar-bg-color: {sidebar};
    --secondary-sidebar-fg-color: {fg};
    --secondary-sidebar-backdrop-color: {sidebar_backdrop};
    --secondary-sidebar-border-color: {sidebar_border};
    --secondary-sidebar-shade-color: {sidebar_shade};
    --card-bg-color: {card};
    --card-fg-color: {fg};
    --card-shade-color: {card_shade};
    --dialog-bg-color: {card};
    --dialog-fg-color: {fg};
    --popover-bg-color: {card};
    --popover-fg-color: {fg};
    --popover-shade-color: {popover_shade};
    --thumbnail-bg-color: {card};
    --thumbnail-fg-color: {fg};
    --shade-color: {shade};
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
