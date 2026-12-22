#!/usr/bin/python3
"""The real app with the launcher turned off and on, and Preferences on desktops with and without a key."""
from pathlib import Path
import sys
import tempfile
import traceback
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gnopilot import preferences, setup_ui, shortcuts  # noqa: E402
from gnopilot.launcher import Adw, Gdk, Gio, GLib, Gtk, Launcher  # noqa: E402
from gnopilot.settings import Settings  # noqa: E402
from tests.fakes import GNOME, Fake, desktop  # noqa: E402


def rows(widget):
    """Rows by title that are on screen; hidden groups don't count."""
    out, child = {}, widget.get_first_child()
    while child:
        if child.get_visible():
            if isinstance(child, Adw.PreferencesRow):
                out[child.get_title()] = child
            out.update(rows(child))
        child = child.get_next_sibling()
    return out


def texts(widget):
    out, child = [], widget.get_first_child()
    while child:
        if child.get_visible():
            out += [child.get_label()] if isinstance(child, Gtk.Label) else []
            out += texts(child)
        child = child.get_next_sibling()
    return out


def titles(app, query=""):
    app.fill("/" + query)
    found = [row[0] for row in app.rows]
    app.fill("")
    return found


def menu(app):
    return [app.window_menu.get_item_attribute_value(i, "label").unpack()
            for i in range(app.window_menu.get_n_items())]


def exercise(app):
    def until(check, what, limit=150):
        for _ in range(limit):
            if check():
                return
            yield
        raise AssertionError("timed out: " + what)

    def opened():
        app.preferences("general")
        yield from until(lambda: app._preferences_dialog and app._preferences_dialog.get_mapped(), "Preferences")
        return app._preferences_dialog

    def closed():
        app._preferences_dialog.close()
        yield from until(lambda: not app._preferences_dialog and not app.modal, "Preferences closing")
        for _ in range(4):
            yield

    yield from until(lambda: app.window and app.window.get_mapped(), "window")
    app.pin_icon.set_active(True)  # Headless windows lose the focus.
    ctrl, shift = Gdk.ModifierType.CONTROL_MASK, Gdk.ModifierType.SHIFT_MASK

    fake = Fake("kde", {"toggle": "<Ctrl><Alt>g"}, slow=True)
    with desktop("kde", fake):
        # Turning it off over the compact launcher saves at once and moves once Preferences closes.
        app.features = frozenset()
        app.sync_pin()
        assert app.pin_icon.get_tooltip_text().startswith("Keep Open")
        assert not app.app_mode and app.settings.general.launcher
        app.fill("half a thought")
        dialog = yield from opened()
        yield from until(lambda: dialog.accel, "current key")
        shown = rows(dialog)
        assert "Shell Extension" not in shown and "Shortcut" in shown, list(shown)
        assert "unless kept open" in shown["Hide on Focus Loss"].get_subtitle()
        shown["Use Launcher"].set_active(False)
        yield from until(lambda: not fake.keys, "key removed")
        assert not Settings.load(app.preferences_path).general.launcher
        assert not app.app_mode and app._preferences_dialog is dialog
        shown = rows(dialog)
        assert "Shortcut" not in shown and "Hide on Focus Loss" not in shown
        yield from closed()
        yield from until(lambda: app.app_mode, "the app window")
        assert app.buffer.get_text(*app.buffer.get_bounds(), False) == "half a thought"
        app.fill("")

        # Nothing left leads back to it.
        assert not any("Launcher" in item for item in menu(app)), menu(app)
        app.set_app_mode(False)
        assert app.app_mode
        assert not app.action_available("expand") and not app.quick_key(Gdk.KEY_e, ctrl)
        assert "Switch Window Mode" not in titles(app, "switch") and "Keyboard Shortcuts" in titles(app, "shortcuts")
        assert not app.action_available("window") and not app.action_available("replace")
        assert not app.quick_key(Gdk.KEY_w, ctrl | shift)
        listed = [title for _, items in shortcuts.groups(False, app.features) for _, title, *_ in items]
        assert not {"Pin Window", "Keep Open", "Attach Window Title", "Hide or Dismiss"} & set(listed), listed
        assert "Dismiss" in listed and not any("Launcher" in title for title in listed), listed
        app.show_shortcuts()
        yield from until(lambda: app._shortcuts_dialog.get_mapped(), "Keyboard Shortcuts")
        assert not any("launcher" in text.lower() or "any app" in text.lower()
                       for text in texts(app._shortcuts_dialog)), texts(app._shortcuts_dialog)
        app._shortcuts_dialog.close()
        yield from until(lambda: not app.modal, "Keyboard Shortcuts closing")
        app.present_launcher()
        assert app.app_mode

        # Turning it back on restores the key and the ways back, and leaves the window alone.
        dialog = yield from opened()
        rows(dialog)["Use Launcher"].set_active(True)
        yield from until(lambda: fake.keys == {"toggle": "<Ctrl><Alt>g"} and dialog.accel, "key restored")
        assert "Shortcut" in rows(dialog) and app.app_mode
        assert any("Launcher" in item for item in menu(app))
        assert app.action_available("expand")

        # A change that fails keeps the old key, on screen too, and says why.
        fake.refuse = "Already used by “Quick Notes”"
        app.preferences("general")
        before = len(fake.calls)
        dialog.key.emit("activated")
        yield from until(lambda: isinstance(app.window.get_visible_dialog(), setup_ui.KeyRecorder), "recorder")
        app.window.get_visible_dialog().pressed(None, Gdk.KEY_h, 0, ctrl | Gdk.ModifierType.ALT_MASK)
        yield from until(lambda: len(fake.calls) > before and dialog.key.has_css_class("failed"), "failed bind")
        assert dialog.key.get_subtitle() == fake.refuse and dialog.accel == "<Ctrl><Alt>g"
        assert ["Ctrl", "Alt", "G"] == texts(dialog.key_value), texts(dialog.key_value)
        use = rows(dialog)["Use Launcher"]
        use.set_active(False)
        yield from until(lambda: use.has_css_class("failed"), "failed removal")
        assert use.get_subtitle() == fake.refuse and not app.settings.general.launcher
        fake.refuse = ""
        use.set_active(True)
        yield from until(lambda: not use.has_css_class("failed") and dialog.accel, "recovery")

        # Backspace in the recorder means no shortcut.
        dialog.key.emit("activated")
        yield from until(lambda: isinstance(app.window.get_visible_dialog(), setup_ui.KeyRecorder), "recorder")
        app.window.get_visible_dialog().pressed(None, Gdk.KEY_BackSpace, 0, Gdk.ModifierType(0))
        yield from until(lambda: not fake.keys and "Not Set" in texts(dialog.key_value), "no shortcut")
        yield from closed()

    with desktop("niri"):
        dialog = yield from opened()
        assert rows(dialog)["Shortcut"].get_subtitle() == "Add a key in your niri config"
        with patch.object(dialog, "toast") as toast:
            rows(dialog)["Use Launcher"].set_active(False)
            yield from until(lambda: toast.called, "toast")
            toast.assert_called_once_with("A key in your niri config will now open the app window")
        app.preferences("privacy")
        assert "App Names, Separated by Commas" not in rows(dialog.stack.get_visible_child())
        rows(dialog)["Use Launcher"].set_active(True)
        yield from closed()

    for state, running, sensitive, text in (
            ("available", False, True, "Adds a top bar icon"), ("enabled", True, True, "Adds a top bar icon"),
            ("enabled", False, True, "Sign out to start it"), ("blocked", False, False, "Turn on extensions"),
            ("unsupported-version", False, False, "Needs GNOME 51"), ("missing", False, True, "Not installed")):
        with desktop("gnome", Fake(own=GNOME), extension=state, running=running):
            dialog = yield from opened()
            row = rows(dialog)["Shell Extension"]
            assert row.get_sensitive() is sensitive and row.get_subtitle().startswith(text), (state, row.get_subtitle())
            yield from closed()

    # Voice Typing offers to install itself, and its settings appear once it is there.
    ready = [False]
    install = setup_ui.voice_install
    with desktop("kde", Fake("kde")), patch.object(preferences, "voice_installed", lambda: ready[0]), \
            patch.object(preferences, "find_uv", lambda: "/bin/true"), \
            patch.object(setup_ui, "find_uv", lambda: "/bin/true"), \
            patch.object(setup_ui, "voice_install_steps", lambda *_: [("Failing", ["/bin/false"])]):
        dialog = yield from opened()
        app.preferences("voice")
        page = dialog.stack.get_visible_child()
        assert "Voice Typing" in rows(page) and "Model" not in rows(page), list(rows(page))
        install.start()
        assert rows(page)["Voice Typing"].get_subtitle() == "Failing…"
        yield from until(lambda: install.failed, "failed install")
        assert "Try Again" in texts(page)
        ready[0] = True
        install.failed = False
        install.changed()
        assert "Voice Typing" not in rows(page) and "Model" in rows(page)
        yield from closed()
        assert not install.listeners


def run():
    failures = []
    with tempfile.TemporaryDirectory() as folder, \
            patch("gnopilot.launcher.settings_path", lambda: Path(folder) / "settings.ini"):
        app = Launcher()
        app.set_application_id("io.github.Gnopilot.SetupTest")
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        app.send_notification = Mock()
        steps = exercise(app)

        def step():
            try:
                next(steps)
                return True
            except StopIteration:
                pass
            except BaseException as error:
                failures.append(error)
                traceback.print_exc()
            app.quit()
            return False
        GLib.timeout_add(20, step)
        app.run([])
    if failures:
        sys.exit(1)
    print("setup ok")


if __name__ == "__main__":
    run()
