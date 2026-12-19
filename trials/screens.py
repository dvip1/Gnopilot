#!/usr/bin/python3
"""Render the launcher to PNG files for visual review. Fixture agent and model names only.

Run on an isolated display, like the GUI suites in trials/check:

    trials/screens OUTPUT_DIR

Writes compact-empty, compact-models (agent picker window), compact-chat and app-mode,
each in dark and light.
"""
import json
from dataclasses import replace
import os
from pathlib import Path
import sys
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gnopilot.launcher import Launcher, GLib, Gtk, Adw, Gdk, Hermes  # noqa: E402
from gnopilot.agents import DRIVERS  # noqa: E402
from gnopilot.theme import palette  # noqa: E402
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


def save(window, path, pad=24):
    """Render a launcher or picker window on a neutral backdrop."""
    width, height = window.get_width(), window.get_height()
    snapshot = Gtk.Snapshot()
    bounds = Graphene.Rect().init(0, 0, width + 2 * pad, height + 2 * pad)
    backdrop = Adw.StyleManager.get_default().get_dark()
    snapshot.append_color(Gdk.RGBA(red=.12, green=.12, blue=.13, alpha=1) if backdrop
                          else Gdk.RGBA(red=.86, green=.86, blue=.88, alpha=1), bounds)
    paint(snapshot, window, pad, pad)
    node = snapshot.to_node()
    texture = window.get_renderer().render_texture(node, bounds)
    texture.save_to_png(str(path))
    print("wrote", path, f"{texture.get_width()}x{texture.get_height()}", f"(window {width}x{height})")


def assert_picker_surface(picker, theme):
    """Test the uncomposited picker surface, so a transparent backdrop cannot hide a regression."""
    surface = picker.get_content()
    width, height = surface.get_width(), surface.get_height()
    snapshot = Gtk.Snapshot()
    bounds = Graphene.Rect().init(0, 0, width, height)
    paint(snapshot, surface)
    texture = picker.get_renderer().render_texture(snapshot.to_node(), bounds)
    downloader = Gdk.TextureDownloader.new(texture)
    downloader.set_format(Gdk.MemoryFormat.R8G8B8A8)
    raw, stride = downloader.download_bytes()
    data = raw.get_data()
    samples = [tuple(data[y * stride + x * 4 : y * stride + x * 4 + 4])
               for x, y in ((8, height // 2), (width - 9, height // 2), (width // 2, height - 9))]
    assert all(pixel[3] == 255 for pixel in samples), f"Transparent agent picker: {samples}"
    if theme != "adwaita":
        colour = Gdk.RGBA()
        colour.parse(palette(theme, Adw.StyleManager.get_default().get_dark())[2])
        expected = tuple(round(channel * 255) for channel in (colour.red, colour.green, colour.blue))
        assert all(all(abs(actual - wanted) <= 2 for actual, wanted in zip(pixel[:3], expected))
                   for pixel in samples), f"Unexpected picker background: {samples}, expected {expected}"
    print("Verified opaque picker surface", theme, samples)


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
            app.agent_button.emit("clicked")
            yield from frames(10)
            assert_picker_surface(app.agent_picker, app.settings.appearance.theme)
            save(app.agent_picker, out / f"compact-models-{name}.png")
            app.close_agent_picker()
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
            app.agent_button.emit("clicked")
            yield from frames(10)
            assert_picker_surface(app.agent_picker, app.settings.appearance.theme)
            save(app.agent_picker, out / f"app-mode-models-{name}.png")
            app.close_agent_picker()
            app.reset()
            app.inner.set_show_sidebar(True)
            yield from frames(10)
            save(app.window, out / f"app-mode-empty-panel-{name}.png")
            app.inner.set_show_sidebar(False)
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
    theme = sys.argv[2] if len(sys.argv) > 2 else "adwaita"
    (config / "settings.ini").write_text(f"[settings]\nagent=agy\nvisuals=false\n[appearance]\ntheme={theme}\n")
    scripted = (sys.executable, str(ROOT / "tests/test_launcher.py"), "fake", "neon")
    with patch.dict(DRIVERS, agy=replace(DRIVERS["agy"], command=scripted)):
        run(output)
