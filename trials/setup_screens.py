#!/usr/bin/python3
"""Render the welcome tour, Preferences and Keyboard Shortcuts as each kind of desktop shows them.

Run on an isolated display, like trials/screens:

    trials/screens setup OUTPUT_DIR

Shortcut backends and the GNOME extension are stand-ins, so nothing is bound or enabled.
"""
import os
from pathlib import Path
import sys
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "trials")]

from gnopilot import preferences, welcome  # noqa: E402
from gnopilot.launcher import Adw, GLib, Gtk, Launcher  # noqa: E402
from screens import save  # noqa: E402
from tests.fakes import GNOME, KRUNNER, Fake, desktop  # noqa: E402


def run(out):
    out.mkdir(parents=True, exist_ok=True)
    os.environ["GNOPILOT_NO_WELCOME"] = "1"
    app = Launcher()
    app.set_application_id("io.github.Gnopilot.SetupScreens")
    app.send_notification = Mock()
    app.connect_after("activate", lambda *_: app.pin_icon.set_active(True))
    # Commands as the package has them; the ones for this folder are much longer.
    patch("gnopilot.shortcuts.launch_command", lambda: "gnopilot").start()
    errors = []
    manager = Adw.StyleManager.get_default()
    scheme = ["dark"]

    def frames(n=8):
        for _ in range(n):
            yield

    def tour(label, ident, stops, fake=None, launcher=True, welcomed=False, voice=False, **extension):
        """stops are (page, name, before) with before(window) run once the page shows."""
        with desktop(ident, fake, **extension), patch.object(welcome, "voice_installed", lambda: voice):
            app.settings.general.launcher = launcher
            app.settings.general.welcomed = welcomed
            window = welcome.Welcome(app)
            window.present()
            yield from frames(10)
            for page, name, before in stops:
                window.go(page, animate=False)
                yield from frames(4)
                if before:
                    before(window)
                yield from frames(8)
                save(window, out / f"{label}-{name}-{scheme[0]}.png", pad=0)
            window.stop()
            window.destroy()
            app.settings.general.launcher = True
        yield from frames(2)

    def prefs(label, ident, pages=("general",), fake=None, launcher=True, voice=False, before=None, **extension):
        with desktop(ident, fake, **extension), patch.object(preferences, "voice_installed", lambda: voice):
            app.settings.general.launcher = launcher
            app.set_app_mode(True)
            for page in pages:
                app.preferences(page)
                yield from frames(14)
                if before:
                    before(app._preferences_dialog)
                    yield from frames(10)
                save(app.window, out / f"{label}-{page}-{scheme[0]}.png", pad=0)
                while app.window.get_visible_dialog():  # A dialog opened from Preferences closes first.
                    app.window.get_visible_dialog().close()
                    yield from frames(10)
            app.settings.general.launcher = True

    def fail(window):
        window.forward.emit("clicked")

    def record(accel):
        def press(window):
            key = window.key_rows["custom"][0]
            key.emit("activated")
            ok, value, mods = Gtk.accelerator_parse(accel)
            GLib.timeout_add(250, lambda: window.get_visible_dialog().pressed(None, value, 0, mods) and False)
        return press

    def app_only():
        with desktop("kde", Fake("kde")):
            app.settings.general.launcher = False
            app.set_app_mode(True)
            app.sync_fullscreen()
            app.features = frozenset()
            app.fill("/")
            yield from frames(12)
            save(app.window, out / f"app-only-actions-{scheme[0]}.png", pad=0)
            app.fill("")
            app.show_shortcuts()
            yield from frames(14)
            save(app.window, out / f"app-only-shortcuts-{scheme[0]}.png", pad=0)
            app._shortcuts_dialog.close()
            yield from frames(8)
            print("chat menu", [app.window_menu.get_item_attribute_value(i, "label").unpack()
                                for i in range(app.window_menu.get_n_items())])
            app.settings.general.launcher = True
            app.sync_fullscreen()

    def scenario():
        while not app.window or not app.window.get_mapped():
            yield
        P = welcome
        for name in ("dark", "light"):
            scheme[0] = name
            manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK if name == "dark" else Adw.ColorScheme.FORCE_LIGHT)
            yield from tour("gnome", "gnome", [
                (P.HELLO, "1-hello", None), (P.LAUNCHER, "2-launcher", None), (P.SHORTCUT, "3-shortcut", None),
                (P.TRY, "4-try", None), (P.TRY, "4-works", lambda w: w.shortcut_pressed()),
                (P.AGENTS, "5-agents", None), (P.EXTRAS, "7-extras", None), (P.DONE, "8-done", None)],
                Fake(own=GNOME), extension="available")
            yield from tour("gnome-pending", "gnome", [(P.DONE, "done", None)], Fake(own=GNOME), extension="enabled")
            yield from tour("gnome-taken", "gnome", [(P.SHORTCUT, "shortcut", None)],
                            Fake(own=GNOME, taken={"<Alt>space": "Quick Notes"}))
            yield from tour("gnome-failed", "gnome", [(P.SHORTCUT, "shortcut", fail)],
                            Fake(own=GNOME, refuse="Already used by “Quick Notes”"))
            yield from tour("gnome-replace", "gnome", [(P.SHORTCUT, "recorder", record("<Super>v"))],
                            Fake(own={**GNOME, "<Super>v": "Notification List"}))
            yield from tour("gnome-used", "gnome", [(P.SHORTCUT, "recorder", record("<Ctrl><Alt>space"))],
                            Fake(own=GNOME, taken={"<Ctrl><Alt>space": "Quick Notes"}))
            yield from tour("gnome-off", "gnome", [(P.LAUNCHER, "launcher", None), (P.EXTRAS, "extras", None),
                                                   (P.DONE, "done", None)],
                            Fake(own=GNOME), launcher=False, extension="available")
            yield from tour("kde", "kde", [(P.SHORTCUT, "shortcut", None),
                                           (P.SHORTCUT, "setting", lambda w: w.wait("Setting the shortcut…")),
                                           (P.EXTRAS, "extras", None)], Fake("kde", own=KRUNNER))
            yield from tour("kde-again", "kde", [(P.SHORTCUT, "shortcut", None)],
                            Fake("kde", {"toggle": "<Ctrl><Alt>g"}, own=KRUNNER), welcomed=True)
            yield from tour("kde-again-none", "kde", [(P.SHORTCUT, "shortcut", None)], Fake("kde", own=KRUNNER),
                            welcomed=True)
            for ident in ("niri", "sway"):
                yield from tour(ident, ident, [
                    (P.SHORTCUT, "shortcut", None),
                    (P.TRY, "stuck", lambda w: w.try_hint.set_label("Nothing happened? " + w.try_advice())),
                    (P.DONE, "done", None)])
            yield from tour("other", "other", [(P.SHORTCUT, "shortcut", None), (P.DONE, "done", None)])
            yield from prefs("prefs-gnome", "gnome", ("general", "voice", "privacy"),
                             Fake(keys={"toggle": "<Alt>space"}, own=GNOME), extension="enabled", running=True)
            yield from prefs("prefs-gnome-off", "gnome", fake=Fake(own=GNOME), launcher=False, extension="available")
            yield from prefs("prefs-gnome-pending", "gnome", fake=Fake(own=GNOME), extension="enabled")
            yield from prefs("prefs-gnome-blocked", "gnome", fake=Fake(own=GNOME), extension="blocked")
            yield from prefs("prefs-gnome-old", "gnome", fake=Fake(own=GNOME), extension="unsupported-version")
            yield from prefs("prefs-kde", "kde", ("general", "privacy"), Fake("kde", {"toggle": "<Alt>space"}))
            yield from prefs("prefs-kde-failed", "kde", fake=Fake("kde", {"toggle": "<Alt>space"}),
                             before=lambda d: d.show_key("<Alt>space", "Already used by “Quick Notes”"))
            yield from prefs("prefs-niri", "niri")
            yield from prefs("prefs-niri-snippet", "niri", before=lambda d: d.key.emit("activated"))
            yield from prefs("prefs-other", "other")
            yield from prefs("prefs-voice-ready", "kde", ("voice",), Fake("kde"), voice=True)
            yield from app_only()
        settings = Gtk.Settings.get_default()
        settings.set_property("gtk-xft-dpi", int(96 * 1024 * 1.5))
        scheme[0] = "large"
        yield from tour("gnome", "gnome", [
            (P.LAUNCHER, "2-launcher", None), (P.SHORTCUT, "3-shortcut", None), (P.EXTRAS, "7-extras", None)],
            Fake(own=GNOME), extension="available")
        yield from tour("niri", "niri", [(P.SHORTCUT, "shortcut", None)])
        yield from prefs("prefs-gnome", "gnome", fake=Fake(keys={"toggle": "<Alt>space"}), extension="enabled",
                         before=lambda d: d.stack.notify("visible-child"))
        app.quit()

    steps = scenario()

    def advance():
        try:
            return next(steps, False) is None
        except Exception as exc:  # Report, then stop the loop.
            errors.append(exc)
            app.quit()
            return False

    GLib.timeout_add(50, advance)
    GLib.timeout_add_seconds(240, lambda: (errors.append(TimeoutError("screens stalled")), app.quit()))
    app.run([sys.argv[0]])
    if errors:
        raise errors[0]


if __name__ == "__main__":
    run(Path(sys.argv[1] if len(sys.argv) > 1 else "screens").resolve())
