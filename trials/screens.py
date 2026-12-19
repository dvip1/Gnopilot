#!/usr/bin/python3
"""Render the launcher to PNG files for visual review. Fixture agent and model names only.

Run on an isolated display, like the GUI suites in trials/check:

    trials/screens OUTPUT_DIR

Writes compact-empty, compact-models (agent popover open), compact-chat and app-mode,
each in dark and light.
"""
import json
import os
from pathlib import Path
import sys
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gnopilot.launcher import Launcher, GLib, Gtk, Adw, Gdk, Hermes  # noqa: E402
from gnopilot.agents import DRIVERS, Driver  # noqa: E402
from gi.repository import Graphene  # noqa: E402

# Fixture catalog, shaped like what Antigravity advertises over ACP.
CATALOG = {"agy": {
    "models": {"neon": "Gemini Neon", "flash": "Gemini Flash", "sonnet": "Claude Sonnet",
               "opus": "Claude Opus"},
    "model": "neon", "model_config": "model",
    "thought_levels": {"low": "Low", "medium": "Medium", "high": "High", "extra": "Extra"},
    "thought_level": "high",
    "modes": {"default": "Default", "accept": "Accept edits", "auto": "Auto", "plan": "Plan"},
    "mode": "default"}}


def paint(snapshot, widget, x=0, y=0):
    paintable = Gtk.WidgetPaintable(widget=widget)
    snapshot.save()
    snapshot.translate(Graphene.Point().init(x, y))
    paintable.snapshot(snapshot, widget.get_width(), widget.get_height())
    snapshot.restore()


def save(window, path, popover=None, pad=24):
    """The window, with an open popover composited where the compositor placed it."""
    width, height = window.get_width(), window.get_height()
    left = top = 0
    right, bottom = width, height
    place = None
    if popover is not None and popover.get_mapped():
        surface = popover.get_native().get_surface()
        px, py = surface.get_position_x(), surface.get_position_y()
        # Popup surfaces are placed relative to the parent's surface, shadows included.
        sx, sy = window.get_surface_transform()
        place = (px - sx, py - sy)
        left, top = min(left, place[0]), min(top, place[1])
        right = max(right, place[0] + popover.get_width())
        bottom = max(bottom, place[1] + popover.get_height())
    snapshot = Gtk.Snapshot()
    bounds = Graphene.Rect().init(0, 0, right - left + 2 * pad, bottom - top + 2 * pad)
    backdrop = Adw.StyleManager.get_default().get_dark()
    snapshot.append_color(Gdk.RGBA(red=.12, green=.12, blue=.13, alpha=1) if backdrop
                          else Gdk.RGBA(red=.86, green=.86, blue=.88, alpha=1), bounds)
    paint(snapshot, window, pad - left, pad - top)
    if place:
        paint(snapshot, popover, place[0] + pad - left, place[1] + pad - top)
    node = snapshot.to_node()
    texture = window.get_renderer().render_texture(node, bounds)
    texture.save_to_png(str(path))
    print("wrote", path, f"{texture.get_width()}x{texture.get_height()}", f"(window {width}x{height})")


def run(out):
    out.mkdir(parents=True, exist_ok=True)
    app = Launcher()
    app.set_application_id("io.github.Gnopilot.Screens")
    app.bridge = Mock()
    app.send_notification = Mock()
    app.connect_after("activate", lambda *_: app.pin_icon.set_active(True))
    errors = []

    def frames(n=6):
        for _ in range(n):
            yield

    def scenario():
        while not app.window or not app.window.get_mapped() or app.root.get_opacity() < 0.99:
            yield
        manager = Adw.StyleManager.get_default()
        for scheme, name in ((Adw.ColorScheme.FORCE_DARK, "dark"), (Adw.ColorScheme.FORCE_LIGHT, "light")):
            manager.set_color_scheme(scheme)
            app.reset()
            app.fill("")
            yield from frames()
            save(app.window, out / f"compact-empty-{name}.png")
            app.agent_button.popup()
            yield from frames(10)
            save(app.window, out / f"compact-models-{name}.png", app.agent_popover)
            app.agent_popover.popdown()
            yield from frames()
            app.fill("Compare merge sort and quick sort in one line")
            app.action()
            while app.busy:
                if app.approvals:
                    app.decide(None, next(iter(app.approvals)), True)
                yield
            app.fill("")
            yield from frames(8)
            save(app.window, out / f"compact-chat-{name}.png")
            app.set_app_mode(True)
            while app.window.get_width() <= app.launcher_width:
                yield
            yield from frames(10)
            save(app.window, out / f"app-mode-{name}.png")
            app.agent_button.popup()
            yield from frames(10)
            save(app.window, out / f"app-mode-models-{name}.png", app.agent_popover)
            app.agent_popover.popdown()
            app.set_app_mode(False)
            app.pin_icon.set_active(True)  # Expanding unpins; keep the compact window up while capturing.
            while app.window.get_width() > app.launcher_width:
                yield
        app.quit()

    steps = scenario()

    def advance():
        try:
            return next(steps, False) is None
        except Exception as exc:  # Report, then stop the loop.
            errors.append(exc)
            app.quit()
            return False

    GLib.timeout_add(80, advance)
    GLib.timeout_add_seconds(60, lambda: (errors.append(TimeoutError("screens stalled")), app.quit()))
    app.run([sys.argv[0]])
    if errors:
        raise errors[0]


if __name__ == "__main__":
    output = Path(sys.argv[1] if len(sys.argv) > 1 else "screens").resolve()
    state = Path(GLib.get_user_state_dir()) / "gnopilot"
    state.mkdir(parents=True, exist_ok=True)
    (state / "agent-catalog.json").write_text(json.dumps(CATALOG))
    config = Path(GLib.get_user_config_dir()) / "gnopilot"
    config.mkdir(parents=True, exist_ok=True)
    (config / "settings.ini").write_text("[settings]\nagent=agy\nvisuals=false\n")
    scripted = (sys.executable, str(ROOT / "tests/test_launcher.py"), "fake", "neon")
    with patch.dict(DRIVERS, agy=Driver("agy", "Antigravity", scripted)):
        run(output)
