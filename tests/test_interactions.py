#!/usr/bin/python3
"""Keyboard path, focus, draft safety and progress checks (plan 1.3, 1.4, 2.1, 2.2).

Run headless checks from the repository root:

    /usr/bin/python3 tests/test_interactions.py

Pass --gui on an isolated display with a private session bus (see docs/plans/plan.md) for the GTK scenario.
Everything uses the fake agent from tests/test_launcher.py and synthetic text; no clipboard contents are read.
"""
import gc
import re
import sys
import tempfile
import threading
import unittest
import weakref
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests import test_launcher as tests  # noqa: E402  (fake agent command and GTK setup)
from gnopilot.launcher import CSS, PHASES, PHASE_TEXT, Launcher, Hermes, Adw, GLib, Gtk, Gdk, Gio  # noqa: E402
from gnopilot import companion, desktop, launcher as launcher_mod, shortcuts  # noqa: E402
from gnopilot.shortcuts import LOCAL, KEYS, action_tip, binding_label, local_action  # noqa: E402


def iter_children(widget):
    child = widget.get_first_child()
    while child:
        yield child
        child = child.get_next_sibling()


def rules(css):
    """(selectors, body) pairs of a flat stylesheet, ignoring @keyframes blocks."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"@keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", css)
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


class Headless(unittest.TestCase):
    def test_transitions_follow_reduced_motion(self):
        for css in (CSS, companion.CSS):
            for selectors, body in rules(css):
                if "transition" in body:
                    for selector in selectors.split(","):
                        self.assertTrue(selector.strip().startswith(".motion"), selectors)

    def test_tooltips_name_working_shortcuts(self):
        self.assertEqual(action_tip("Capture screen", "screen"), "Capture screen (Shift+Ctrl+A)")
        self.assertEqual(action_tip("Attach selected text", "selection", {"selection": "Ctrl+Copilot"}),
                         "Attach selected text (Shift+Ctrl+S · Ctrl+Copilot from any app)")
        self.assertEqual(action_tip("Agent", "nothing"), "Agent")
        # No start-view prose names one agent while another is active.
        self.assertFalse(hasattr(shortcuts, "empty_hint"))
        self.assertEqual(binding_label("<Shift><Super>F23"), "Copilot")
        self.assertEqual(binding_label("not a binding"), "not a binding")

    def test_approval_mnemonics_are_free(self):
        for mod_key in ((Gdk.KEY_d, Gdk.ModifierType.ALT_MASK), (Gdk.KEY_l, Gdk.ModifierType.ALT_MASK),
                        (Gdk.KEY_z, Gdk.ModifierType.CONTROL_MASK)):
            self.assertNotIn(mod_key, KEYS)
        self.assertNotIn("Alt+D", [keys for keys, _ in LOCAL.values()])

    def test_pin_and_browse_shortcuts_are_distinct(self):
        # Pin moved off GNOME's Print binding; Ctrl+P browses workspace files in the app window.
        ctrl = Gdk.ModifierType.CONTROL_MASK
        shift_ctrl = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
        self.assertEqual(LOCAL["pin"][0], "Shift+Ctrl+P")
        self.assertEqual(LOCAL["browse"][0], "Ctrl+P")
        self.assertEqual(local_action(Gdk.KEY_p, ctrl), "browse")
        self.assertEqual(local_action(Gdk.KEY_p, shift_ctrl), "pin")
        self.assertEqual(action_tip("Pin window", "pin"), "Pin window (Shift+Ctrl+P)")
        self.assertEqual(action_tip("Browse files", "browse"), "Browse files (Ctrl+P)")
        # The shortcuts window names every group action once with a distinct accelerator.
        seen = {}
        for _, items in shortcuts.GROUPS:
            for entry in items:
                name = entry[0]
                label = entry[1]
                key = ("slash" if name == "quick" else
                       shortcuts.DISPLAY[name] if name in shortcuts.DISPLAY else LOCAL[name][1])
                accel = Gtk.accelerator_parse(key)[1:]
                self.assertNotIn(accel, seen, f"{label} duplicates {seen.get(accel)}")
                seen[accel] = label
        browse_accel = Gtk.accelerator_parse("<Ctrl>p")[1:]
        self.assertEqual(seen.get(browse_accel), "Browse Files")
        self.assertIn("Pin Window", seen.values())

    def test_phases_are_static(self):
        # Status text is derived from events, never chosen at random.
        self.assertFalse(hasattr(launcher_mod, "WORKING"))
        self.assertEqual(PHASE_TEXT["Restoring conversation…"], "restoring")
        for phase in ("connecting", "waiting", "thinking", "writing", "tool", "approval", "stopping"):
            self.assertIn(phase, PHASES)
        self.assertEqual(PHASES["tool"][0].format("Run shell command"), "Run shell command…")
        self.assertNotIn("Running", PHASES["tool"][0])

    def test_navigation_guard_reasons(self):
        app = Mock(busy=False, recording=False, capture=None, screenshot_pending=False,
                   pending_selection=False, shell_runs=[])
        app.running_subagents.return_value = 1
        self.assertTrue(Launcher.navigation_blocked(app, "starting a new chat"))
        self.assertIn("running subagents", app.notice.call_args.args[0])
        app.running_subagents.return_value = 0
        self.assertFalse(Launcher.navigation_blocked(app, "starting a new chat"))
        for field, value, reason in (("busy", True, "current request"), ("shell_runs", [1], "running command"),
                                     ("recording", True, "dictating"),
                                     ("capture", object(), "transcription"),
                                     ("screenshot_pending", True, "capture")):
            app.reset_mock()
            setattr(app, field, value)
            self.assertTrue(Launcher.navigation_blocked(app, "starting a new chat"))
            self.assertIn(reason, app.notice.call_args.args[0])
            setattr(app, field, None if field == "capture" else False)

    def test_paste_thresholds_collapse_to_blob(self):
        from gnopilot.desktop import (TextBlock, attachment_meta, attachment_summary,
                                      blob_content, long_text)
        self.assertFalse(long_text('\n'.join('x' for _ in range(12))))
        self.assertTrue(long_text('\n'.join('x' for _ in range(13))))
        self.assertFalse(long_text('a' * 1200))
        self.assertTrue(long_text('a' * 1201))
        app = desktop.Desktop()
        app.items, app.paths = [], ()
        app.generation = 0
        app.notice = app.draw_chips = app.catch_context = Mock()
        app.window = Mock()
        clip = app.window.get_display.return_value.get_clipboard.return_value
        formats = clip.get_formats.return_value
        formats.get_mime_types.return_value = ['text/plain;charset=utf-8']
        editor = Mock()
        text = '\n'.join(f'line {i}' for i in range(1000))
        clip.read_text_finish.return_value = text
        app.paste_clipboard(editor)
        editor.stop_emission_by_name.assert_called_once_with('paste-clipboard')
        clip.read_text_async.call_args.args[-1](clip, Mock())
        name, block = app.items[0]
        self.assertEqual(name, 'Pasted text · 1,000 lines')
        self.assertIsInstance(block, TextBlock)
        self.assertEqual(block['text'], text)
        self.assertEqual(blob_content(block), text)
        editor.get_buffer.return_value.insert_at_cursor.assert_not_called()
        self.assertIn('1,000 lines', attachment_meta(name, block))
        self.assertIn('line 0', attachment_summary(name, block))
        # Short paste still goes into the editor at the cursor.
        clip.read_text_finish.return_value = 'short'
        app.paste_clipboard(editor)
        clip.read_text_async.call_args.args[-1](clip, Mock())
        buffer = editor.get_buffer.return_value
        buffer.delete_selection.assert_called_once_with(True, True)
        buffer.insert_at_cursor.assert_called_once_with('short')
        self.assertEqual(len(app.items), 1)

    def test_pip_timer_stops_once(self):
        pip = Mock(perk_timer=None)
        with patch.object(companion.GLib, "source_remove") as remove:
            companion.Pip.settle(pip)
            remove.assert_not_called()
            pip.perk_timer = 42
            companion.Pip.settle(pip)
            remove.assert_called_once_with(42)
            self.assertIsNone(pip.perk_timer)


class FakeProc:
    def poll(self):
        return None

    def send_signal(self, _):
        pass

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


def gui():
    app = Launcher()
    app.set_application_id("io.github.Gnopilot.Interactions")
    app.backend = Hermes(app.event, tests.command())
    app.bridge = Mock()
    app.connect_after("activate", lambda *_: app.pin_icon.set_active(True))
    failures = []
    ctrl, alt, plain = Gdk.ModifierType.CONTROL_MASK, Gdk.ModifierType.ALT_MASK, Gdk.ModifierType(0)

    def press(key, mods=plain):
        return app.key(None, key, 0, mods)

    def focused(widget):
        # Seatless mutter never activates the window, so check the window's focus widget.
        focus = app.window.get_focus()
        return focus is widget or bool(focus and focus.is_ancestor(widget))  # focus inside widget

    def activate_row(dialog, title):
        def walk(widget):
            if isinstance(widget, Adw.ActionRow) and widget.get_title() == title:
                widget.emit("activated")
                return True
            child = widget.get_first_child()
            while child:
                if walk(child):
                    return True
                child = child.get_next_sibling()
            return False
        assert walk(dialog), f"missing Preferences row {title!r}"

    def exercise():
        try:
            while not app.window.get_height():
                yield
            while app.root.get_opacity() <= 0.95:
                yield
            app.fill("")
            # 1.3 Empty state: one calm composer card. Real shortcuts live in tooltips.
            for _ in range(3):
                yield
            assert 80 <= app.window.get_height() <= 130, app.window.get_height()
            tips = {name: button.get_tooltip_text() for name, button in app.tool_buttons.items()}
            assert "Ctrl+O" in tips["attach"] and "Ctrl+O" in tips["files"], tips
            assert "Shift+Ctrl+V" in tips["clipboard"] and "Shift+Ctrl+S" not in tips["clipboard"], tips
            assert "Shift+Ctrl+S" in tips["selection"] and "Shift+Ctrl+V" not in tips["selection"], tips
            assert "Shift+Ctrl+A" in tips["screen"] and "Ctrl+F" in tips["history"], tips
            assert tips["history"].startswith("Search Chats (Ctrl+F)"), tips
            assert "Ctrl+Space" in app.mic_button.get_tooltip_text()
            assert "Ctrl+E" in app.expand.get_tooltip_text() and "Shift+Ctrl+P" in app.pin_icon.get_tooltip_text()
            # Compact launcher: Ctrl+, Ctrl+? and palette actions open Preferences, Shortcuts
            # and About in a modal transient window (the compact window cannot host a dialog),
            # blocking launcher keys and other dialogs, and closing clears modal bookkeeping
            # so the launcher can still expand.
            from gnopilot.preferences import Preferences
            assert not app.window.get_resizable()
            app.fill("Keep draft")
            assert press(Gdk.KEY_comma, ctrl)
            for _ in range(4):
                yield
            prefs = app._preferences_dialog
            assert isinstance(prefs, Preferences) and prefs.get_visible() and app.modal
            assert app.window.get_visible_dialog() is None
            host = prefs.get_root()
            assert isinstance(host, Adw.Window) and host is not app.window
            assert host.get_modal() and host.get_transient_for() is app.window
            assert host.get_application() is app and host in app._dialog_hosts
            # Modal: launcher shortcuts are blocked, and only one modal dialog can be open.
            assert not press(Gdk.KEY_e, ctrl) and not app.app_mode
            assert not press(Gdk.KEY_n, ctrl) and app.input() == "Keep draft"
            assert not press(Gdk.KEY_question, ctrl | Gdk.ModifierType.SHIFT_MASK)
            app.show_shortcuts()
            app.show_about()
            assert app._shortcuts_dialog is None and app._about_dialog is None
            assert len(app._dialog_hosts) == 1
            # Ctrl+, again reuses and raises the same Preferences window.
            app.preferences("appearance")
            for _ in range(3):
                yield
            assert app._preferences_dialog is prefs and len(app._dialog_hosts) == 1
            assert prefs.stack.get_visible_child_name() == "appearance"
            prefs.close()
            for _ in range(6):
                yield
            assert not app.modal and app._preferences_dialog is None and not app._dialog_hosts
            assert not host.get_visible() and app.window.get_sensitive()
            assert app.input() == "Keep draft"
            weak_prefs_host = weakref.ref(host)
            del host
            gc.collect()
            gc.collect()
            for _ in range(3):
                yield
            gc.collect()
            assert weak_prefs_host() is None, "Preferences host retained"
            app.fill("")
            assert press(Gdk.KEY_question, ctrl | Gdk.ModifierType.SHIFT_MASK)
            for _ in range(4):
                yield
            shortcuts_win = app._shortcuts_dialog
            assert shortcuts_win is not None and shortcuts_win.get_visible() and app.modal
            assert shortcuts_win.get_root().get_modal()
            shortcuts_host = shortcuts_win.get_root()
            weak_shortcuts, weak_shortcuts_host = weakref.ref(shortcuts_win), weakref.ref(shortcuts_host)
            shortcuts_win.close()
            for _ in range(6):
                yield
            assert not app.modal and app._shortcuts_dialog is None and not app._dialog_hosts
            del shortcuts_win, shortcuts_host
            gc.collect()
            gc.collect()
            for _ in range(3):
                yield
            gc.collect()
            assert weak_shortcuts() is None and weak_shortcuts_host() is None, "Shortcuts/host retained"
            app.toggle_menu()
            app.fill("/")
            for _ in range(3):
                yield
            listed = {row[1] for row in app.rows}
            assert {"/preferences", "/shortcuts", "/about", "/quit"} <= listed, listed
            app.fill("/preferences")
            app.run_action("preferences")
            for _ in range(4):
                yield
            assert app._preferences_dialog is not None and app._preferences_dialog.get_visible()
            app._preferences_dialog.close()
            for _ in range(6):
                yield
            assert not app.modal
            app.fill("/about")
            app.run_action("about")
            for _ in range(4):
                yield
            about = app._about_dialog
            assert isinstance(about, Adw.AboutDialog) and about.get_visible() and app.modal
            about_host = about.get_root()
            weak_about, weak_about_host = weakref.ref(about), weakref.ref(about_host)
            assert about_host.get_modal()
            # Closing the transient host window closes its dialog and cleans up too.
            about_host.close()
            for _ in range(6):
                yield
            assert not app.modal and app._about_dialog is None and not app._dialog_hosts
            del about, about_host
            gc.collect()
            gc.collect()
            for _ in range(3):
                yield
            gc.collect()
            assert weak_about() is None and weak_about_host() is None, "About/host retained"
            # The compact primary menu's app actions reach the same dialogs.
            assert app.lookup_action("preferences") is not None and app.lookup_action("about") is not None
            app.activate_action("preferences", None)
            for _ in range(4):
                yield
            assert app._preferences_dialog is not None and app._preferences_dialog.get_visible()
            app._preferences_dialog.close()
            for _ in range(6):
                yield
            assert not app.modal
            app.activate_action("about", None)
            for _ in range(4):
                yield
            assert isinstance(app._about_dialog, Adw.AboutDialog) and app._about_dialog.get_visible()
            app._about_dialog.close()
            for _ in range(6):
                yield
            assert not app.modal
            # Offer dismissal with show_message=False and reset cleanup.
            app.notice("")
            app.offer_action("Sign in to continue.", "Sign in", Mock(), show_message=False)
            assert app.offer_button.get_visible() and app.note.get_label() == ""
            app.reset()
            assert not app.offer_button.get_visible() and app.offer_handler is None
            # Ctrl+F searches chats: palette history in compact, the dialog in app mode.
            app.fill("")
            assert press(Gdk.KEY_f, ctrl)
            assert app.reveal.get_reveal_child() and app.input().startswith("/history ")
            press(Gdk.KEY_Escape)
            assert not app.reveal.get_reveal_child() and app.input() == ""
            app.fill("")
            # Clicking the mic records until clicked again, like holding Ctrl+Space.
            with patch.object(desktop.subprocess, "Popen", return_value=FakeProc()), \
                    patch.object(desktop, "transcribe", return_value=""), \
                    patch.object(desktop, "recording_level", return_value=0.0):
                app.mic_button.emit("clicked")
                assert app.recording and app.mic_button.has_css_class("recording")
                assert "microphone" in app.note.get_label()
                app.mic_button.emit("clicked")
                assert not app.recording and not app.mic_button.has_css_class("recording")
                while app.capture is not None:
                    yield
            app.notice("")
            # No overlapping hints while recording; idle empty composer shows "/ actions".
            assert app.slash.get_visible() and app.hint.get_visible()
            app.recording = True
            app.update_welcome()
            assert not app.hint.get_visible() and not app.slash.get_visible()
            app.recording = False
            app.update_welcome()
            assert app.hint.get_visible() and app.slash.get_visible()
            # Two-line Shift+Enter draft expands the composer cleanly without clipping line 1.
            app.fill("First line\nSecond line")
            for _ in range(3):
                yield
            adj = app.entry_scroll.get_vadjustment()
            assert app.entry_scroll.get_min_content_height() >= 44, app.entry_scroll.get_min_content_height()
            assert adj.get_value() == 0, adj.get_value()
            # Long drafts scroll inside the composer.
            app.fill("\n".join(f"Line {i}" for i in range(40)))
            for _ in range(3):
                yield
            assert app.entry_scroll.get_policy()[1] == Gtk.PolicyType.AUTOMATIC
            adj = app.entry_scroll.get_vadjustment()
            assert adj.get_upper() > adj.get_page_size() and app.entry_scroll.get_height() <= 130
            assert app.window.get_height() < 420, app.window.get_height()

            # 2.1 New Chat Undo from Ctrl+N: text, cursor, selection direction and chips.
            app.fill("Draft text to keep")
            app.buffer.select_range(app.buffer.get_iter_at_offset(11), app.buffer.get_iter_at_offset(6))
            app.attach("Sample", {"type": "text", "text": "Selection: synthetic"})
            assert app.quick_key(Gdk.KEY_n, ctrl)
            assert app.input() == "" and not app.items and app.undo_bar.get_visible()
            assert press(Gdk.KEY_z, ctrl)
            assert app.input() == "Draft text to keep" and len(app.items) == 1
            assert app.buffer.props.cursor_position == 11
            assert app.buffer.get_iter_at_mark(app.buffer.get_selection_bound()).get_offset() == 6
            assert not app.undo_bar.get_visible() and focused(app.editor)
            # From the palette, the snapshot is the pre-palette draft.
            app.toggle_menu()
            app.fill("/new")
            app.run_action("new")
            assert app.undo is not None and app.undo[0] == "Draft text to keep" and not app.reveal.get_reveal_child()
            app.undo_button.emit("clicked")
            assert app.input() == "Draft text to keep" and len(app.items) == 1
            # Ctrl+N with the palette open uses the saved draft too.
            app.toggle_menu()
            app.fill("/hist")
            assert app.quick_key(Gdk.KEY_n, ctrl)
            assert app.undo[0] == "Draft text to keep" and app.input() == ""
            # Undo expires on the first edit, a chip change or Send.
            app.buffer.insert_at_cursor("x")
            assert app.undo is None and not app.undo_bar.get_visible()
            press(Gdk.KEY_z, ctrl)  # Plain editor undo; the old draft stays gone.
            app.fill("Another draft")
            app.new_chat()
            app.attach("Sample", {"type": "text", "text": "Selection: synthetic"})
            assert app.undo is None
            app.remove_item(None, app.items[0])
            app.new_chat()
            assert app.undo is None, "an empty draft offers nothing to undo"

            # Long pasted text collapses into a blob card and never floods the editor.
            app.fill("")
            pasted = "\n".join(f"code line {i} = {i}" for i in range(400))
            app.insert_paste(pasted, app.editor)
            assert app.input() == "" and len(app.items) == 1 and not app.undo
            assert app.items[0][0] == "Pasted text · 400 lines"
            chip = app.chips.get_first_child()
            assert chip.has_css_class("attachment-chip") and chip.has_css_class("attachment-blob")
            assert app.suggestions.get_visible()
            menu = chip.get_first_child()
            assert isinstance(menu, Gtk.MenuButton) and menu.get_tooltip_text() == "Preview Pasted text · 400 lines"
            popover = menu.get_popover()
            popover.popup()
            for _ in range(3):
                yield
            labels = []

            def walk(widget):
                child = widget.get_first_child()
                while child:
                    if isinstance(child, Gtk.Label):
                        labels.append(child.get_label())
                    walk(child)
                    child = child.get_next_sibling()

            walk(popover.get_child())
            assert any("code line 0" in text and "code line 1" in text for text in labels), labels
            assert any("400 lines" in text for text in labels), labels
            assert any("chars" in text for text in labels), labels
            popover.popdown()
            popover.set_visible(False)
            close = chip.get_last_child()
            assert close.get_tooltip_text() == "Remove Pasted text · 400 lines"
            close.emit("clicked")
            assert not app.items and not app.chips.get_visible()
            for _ in range(3):
                yield

            # The compact window grows with wrapped chips (4 and 8 mixed attachments) without
            # pushing the composer or its toolbar outside the window.
            def bottom(widget):
                ok, rect = widget.compute_bounds(app.root)
                return rect.get_y() + rect.get_height() if ok else 10 ** 6

            def root_dimensions():
                minimum, natural, _, _ = app.root.measure(Gtk.Orientation.VERTICAL, app.launcher_width)
                return minimum, natural

            def find_buttons(widget):
                found = []

                def walk(w):
                    child = w.get_first_child()
                    while child:
                        if isinstance(child, Gtk.Button):
                            found.append(child)
                        walk(child)
                        child = child.get_next_sibling()

                walk(widget)
                return found

            with tempfile.TemporaryDirectory() as compact_tmp:
                base = Path(compact_tmp)

                def attach_mixed(index):
                    if index % 4 == 0:
                        app.insert_paste("\n".join(f"mixed {index} line {i}" for i in range(40)),
                                         app.editor)
                    elif index % 4 == 1:
                        pixels = GLib.Bytes.new(bytes((50 + index * 10, 80, 125, 255)) * 4)
                        texture = Gdk.MemoryTexture.new(2, 2, Gdk.MemoryFormat.R8G8B8A8, pixels, 8)
                        app.attach_texture(texture)
                    elif index % 4 == 2:
                        path = base / f"mixed{index}.txt"
                        path.write_text("sample")
                        app.add_file(Gio.File.new_for_path(str(path)))
                    else:
                        path = base / f"folder{index}"
                        path.mkdir()
                        app.add_file(Gio.File.new_for_path(str(path)))

                for count in (4, 8):
                    while len(app.items) < count:
                        attach_mixed(len(app.items))
                    for _ in range(8):
                        yield
                    height = app.window.get_height()
                    assert height <= app.compact_room + 1, (count, height, app.compact_room)
                    assert bottom(app.composer) <= height + 0.5, (count, bottom(app.composer), height)
                    assert bottom(app.tool_buttons["attach"]) <= height + 0.5, count
                    assert app.button.get_visible() and bottom(app.button) <= height + 0.5, count
                assert app.chips_scroll.get_max_content_height() > 0
                while app.items:
                    app.remove_item(None, app.items[0])
                    yield
                for _ in range(4):
                    yield
                assert bottom(app.composer) <= app.window.get_height() + 0.5
                assert app.window.get_height() <= 200, app.window.get_height()

                # Palette open with 4 attachments: palette reveal is budgeted, cards stay usable
                # (not a sliver) and the composer/Send remain inside the window.
                for index in range(4):
                    app.insert_paste("\n".join(f"palette {index} line {i}" for i in range(40)),
                                     app.editor)
                for _ in range(4):
                    yield
                app.toggle_menu()
                for _ in range(6):
                    yield
                height = app.window.get_height()
                minimum, _ = root_dimensions()
                assert height + 0.5 >= minimum, (height, minimum)
                assert app.reveal.get_reveal_child()
                assert app.chips_scroll.get_height() >= 100, app.chips_scroll.get_height()
                assert bottom(app.composer) <= height + 0.5
                assert bottom(app.button) <= height + 0.5
                app.leave_search()
                for _ in range(5):
                    yield
                while app.items:
                    app.remove_item(None, app.items[0])
                    yield
                for _ in range(4):
                    yield
                assert bottom(app.composer) <= app.window.get_height() + 0.5

            # Switches are blocked while recording, transcribing or capturing.
            app.fill("Keep me")
            for field, value in (("recording", True), ("capture", ("p", "t", "w", 0)),
                                 ("screenshot_pending", True)):
                setattr(app, field, value)
                app.new_chat()
                assert app.input() == "Keep me" and app.note.get_visible(), field
                setattr(app, field, None if field == "capture" else False)
            # A transcription that finishes after a reset never lands in the new chat.
            release = threading.Event()

            def slow(*_):
                release.wait(5)
                return "late words"
            with patch.object(desktop.subprocess, "Popen", return_value=FakeProc()), \
                    patch.object(desktop, "transcribe", slow), \
                    patch.object(desktop, "recording_level", return_value=0.0):
                app.voice_start()
                assert app.recording and app.capture is not None
                app.new_chat()
                assert app.input() == "Keep me"
                app.voice_end()
                assert not app.recording and app.capture is not None
                app.new_chat()
                assert app.input() == "Keep me", "blocked while transcribing"
                app.generation += 1  # Simulate a navigation that won the race.
                release.set()
                while app.capture is not None:
                    yield
            assert app.input() == "Keep me", app.input()
            app.fill("")

            # 1.4 Escape: palette first, then idle compact dismissal.
            app.toggle_menu()
            press(Gdk.KEY_Escape)
            assert not app.reveal.get_reveal_child() and app.window.get_visible()
            press(Gdk.KEY_Escape)
            assert not app.window.get_visible()
            app.present_launcher()
            while not app.window.get_visible():
                yield

            # 2.2 Progress and 1.4 approvals: first Escape keeps the request, keyboard denial works.
            app.fill("Check the example")
            app.action()
            assert app.status_phase[0] in ("connecting", "waiting"), app.status_phase
            while not app.approvals:
                yield
            for _ in range(3):
                yield
            # First-turn permission card, composer and Send stay inside the compact window.
            height = app.window.get_height()
            minimum, _ = root_dimensions()
            assert height + 0.5 >= minimum, ("approval window clipped", height, minimum)
            assert bottom(app.permissions) <= height + 0.5, (bottom(app.permissions), height)
            assert bottom(app.composer) <= height + 0.5, (bottom(app.composer), height)
            assert bottom(app.button) <= height + 0.5, (bottom(app.button), height)
            approval_buttons = find_buttons(app.permissions)
            assert len(approval_buttons) >= 2, approval_buttons
            for button in approval_buttons:
                assert button.get_visible() and bottom(button) <= height + 0.5, button.get_label()
            assert app.status_phase[0] == "approval" and app.permissions.get_visible()
            assert "permission" in app.status.get_label() and "Alt+D" in app.last_announcement
            tips = [button.get_tooltip_text() for button in app.permissions.get_last_child()]
            assert tips == ["Deny (Alt+D)", "Allow Once (Alt+L)"]
            assert focused(app.editor), "approval must not steal focus"
            focus = app.window.get_focus()
            assert not isinstance(focus, Gtk.Button)
            press(Gdk.KEY_Escape)
            assert app.window.get_visible() and app.permissions.get_visible()
            assert "Esc again" in app.note.get_label()
            # New output while scrolled up becomes a pill; jumping clears it.
            app.thread.append(app.answer_view("Long reply\n" * 90))
            while app.adj.get_upper() <= app.adj.get_page_size() + 24:
                yield
            app.adj.set_value(0)
            assert app.jump.get_visible() and not app.jump_label.get_visible()
            app.event("text", " more")
            assert app.unseen and app.jump_label.get_visible() and app.jump.has_css_class("pill")
            assert app.status_phase[0] == "approval", "writing must not hide a pending approval"
            app.jump.emit("clicked")
            assert not app.unseen and app.jump.has_css_class("circular")
            # Keyboard denial with Alt+D, focus stays in the editor and clears stale Esc warning.
            assert press(Gdk.KEY_d, alt)
            assert not app.approvals and not app.permissions.get_visible() and focused(app.editor)
            assert app.escape_timer is None
            assert "Esc again" not in app.note.get_label(), app.note.get_label()
            while app.busy:
                yield
            assert app.last_answer.endswith("no"), app.last_answer
            for _ in range(3):
                yield
            # First reply with no attachments: the window tracks the thread instead of pinning
            # to the pre-message height; the composer and Send stay inside.
            height = app.window.get_height()
            minimum, natural = root_dimensions()
            assert height + 0.5 >= minimum, ("first reply clipped", height, minimum)
            assert app.history.get_height() >= 100, app.history.get_height()
            assert bottom(app.composer) <= height + 0.5, (bottom(app.composer), height)
            assert bottom(app.button) <= height + 0.5, (bottom(app.button), height)
            assert height + 0.5 >= natural or height >= app.compact_room - 1, (height, natural)

            # Removing chips with history visible refits to the settled thread height, not an
            # animated intermediate height.
            for index in range(4):
                app.insert_paste("\n".join(f"history {index} line {i}" for i in range(40)),
                                 app.editor)
            for _ in range(4):
                yield
            while app.items:
                app.remove_item(None, app.items[0])
            for _ in range(4):
                yield
            height = app.window.get_height()
            minimum, natural = root_dimensions()
            assert height + 0.5 >= minimum, (height, minimum)
            assert height + 0.5 >= natural or height >= app.compact_room - 1, (height, natural)
            assert bottom(app.composer) <= height + 0.5, (bottom(app.composer), height)
            # Permission card omits redundant detail frame when details duplicate the title,
            # and tall 12-line details stay within compact_room without overflowing off-screen.
            app.approvals["dup"] = {"title": "Run tool", "rawInput": {}}
            app.show_permission()
            frames = []
            child = app.permissions.get_first_child()
            while child:
                if isinstance(child, Gtk.Frame):
                    frames.append(child)
                child = child.get_next_sibling()
            assert not frames, "redundant permission detail frame rendered"
            app.approvals.clear()
            app.approvals["tall"] = {"title": "Run shell command",
                                     "rawInput": {"command": "\n".join(f"echo line {i}" for i in range(12))}}
            app.show_permission()
            # Shrinking history for an approval must apply immediately (no transient overflow animation).
            assert app.resize_animation is None or app.resize_animation.get_state() != Adw.AnimationState.PLAYING
            for _ in range(3):
                yield
            assert app.window.get_height() <= app.compact_room + 16, (app.window.get_height(), app.compact_room)
            tall_detail = next(child for child in iter_children(app.permissions)
                               if child.has_css_class("permission-detail"))
            assert isinstance(tall_detail.get_first_child(), Gtk.ScrolledWindow)
            assert tall_detail.get_first_child().get_min_content_height() <= 88
            app.approvals.clear()
            app.approvals["short"] = {"title": "Run shell command",
                                      "rawInput": {"command": "ls -la"}}
            app.show_permission()
            for _ in range(3):
                yield
            short_detail = next(child for child in iter_children(app.permissions)
                                if child.has_css_class("permission-detail"))
            assert isinstance(short_detail.get_first_child(), Gtk.Label)
            assert short_detail.get_first_child().get_text() == "ls -la"
            assert short_detail.get_height() <= 64, short_detail.get_height()
            app.approvals.clear()
            app.show_permission()
            # Motion off: a still icon instead of a spinner.
            app.root.remove_css_class("motion")
            app.fill("stop")
            app.action()
            assert isinstance(app.status_icon, Gtk.Image), app.status_icon
            app.stop()
            assert app.status_phase[0] == "stopping"
            # Late text arriving during Stop must not flip status back to Writing.
            app.event("text", " trailing")
            assert app.status_phase[0] == "stopping", app.status_phase
            while app.busy:
                yield
            app.update_motion()

            # 2.1 /history restore is guarded and failed history load keeps draft + chips.
            app.fill("Keep across failed load")
            app.attach("KeepChip", {"type": "text", "text": "Selection: keep"})
            app.recording = True
            app.restore({"instance": "hermes", "sessionId": "broken", "title": "Broken"})
            assert not app.busy and app.input() == "Keep across failed load"
            app.recording = False
            app.saved_draft = ("Keep across failed load", 23, 23)
            app.restore({"instance": "hermes", "sessionId": "broken", "title": "Broken"})
            while app.busy:
                yield
            assert app.input() == "Keep across failed load" and len(app.items) == 1
            app.remove_item(None, app.items[0])
            app.fill("")

            # 1.4 App mode: expands without unmapping (no focus leak), editor focused, empty context panel closed,
            # search empty placeholder intact, overlays mutually exclusive, Escape never hides window.
            hidden_during_expand = []
            hide_id = app.window.connect("hide", lambda *_: hidden_during_expand.append(True))
            app.set_app_mode(True)
            app.window.disconnect(hide_id)
            assert not hidden_during_expand, "set_app_mode must not unmap/hide the window"
            # Immediate typing while GTK settles focus or unmapped reparented editor lands in the editor.
            app.window.set_focus(None)
            assert press(Gdk.KEY_a, plain) and app.input() == "a", app.input()
            app.window.set_focus(app.editor)
            with patch.object(app.editor, "has_focus", return_value=True), \
                    patch.object(app.editor, "get_mapped", return_value=False):
                assert press(Gdk.KEY_b, plain) and app.input() == "ab", app.input()
            app.window.set_focus(None)
            assert press(Gdk.KEY_BackSpace, plain) and press(Gdk.KEY_BackSpace, plain) and app.input() == "", app.input()
            for _ in range(3):
                yield
            assert app.window.get_width() > app.launcher_width, app.window.get_width()
            assert len(app.start_buttons) == 4
            for row in app.start_buttons:
                assert isinstance(row, Adw.ActionRow) and row.get_activatable() and row.get_title()
            for _ in range(20):  # The app puts focus back within 400 ms of expanding.
                if focused(app.editor):
                    break
                yield
            assert focused(app.editor), "App Mode expansion dropped editor focus"
            assert not app.inner.get_show_sidebar(), "empty context panel should stay closed by default"
            app.app_layout.set_collapsed(True)
            app.inner.set_collapsed(True)
            app.app_layout.set_show_sidebar(True)
            app.inner.set_show_sidebar(True)
            assert not app.app_layout.get_show_sidebar() and app.inner.get_show_sidebar()
            press(Gdk.KEY_Escape)
            assert not app.inner.get_show_sidebar()
            for _ in range(4):
                yield
            assert focused(app.editor), "closing narrow context overlay must return focus to editor"

            # In draft/Sent rows use one-line ellipsized labels, at most two subtitle lines,
            # and their preview control names its focusable ToggleButton.
            with tempfile.TemporaryDirectory() as panel_tmp:
                panel = Path(panel_tmp)
                long_dir = (panel / "a_very_long_directory_name_that_should_ellipsize"
                            / "nested_folder")
                long_dir.mkdir(parents=True)
                long_file = long_dir / "an_extremely_long_attachment_filename_for_panel_testing.txt"
                long_file.write_text("sample\n")
                app.inner.set_show_sidebar(True)
                app.fill("")
                app.insert_paste("\n".join(f"panel line {i}" for i in range(60)), app.editor)
                pixels = GLib.Bytes.new(bytes((50, 80, 125, 255)) * 4)
                app.attach_texture(Gdk.MemoryTexture.new(2, 2, Gdk.MemoryFormat.R8G8B8A8, pixels, 8))
                app.add_file(Gio.File.new_for_path(str(long_file)))
                app.add_file(Gio.File.new_for_path(str(long_dir)))
                for _ in range(8):
                    yield

                def collect(widget, kind, out):
                    child = widget.get_first_child()
                    while child:
                        if isinstance(child, kind):
                            out.append(child)
                        collect(child, kind, out)
                        child = child.get_next_sibling()

                rows = []
                collect(app.context_box, Adw.ActionRow, rows)
                names = {name for name, _ in app.items}
                attachment_rows = [row for row in rows if row.get_title() in names]
                assert len(attachment_rows) == 4, [row.get_title() for row in rows]
                for row in attachment_rows:
                    labels = []
                    collect(row, Gtk.Label, labels)
                    subs = [label for label in labels if label.has_css_class("subtitle")]
                    assert 1 <= len(subs) <= 2, [label.get_label() for label in subs]
                    for label in subs:
                        assert label.get_single_line_mode() and not label.get_wrap()
                        assert label.get_height() <= 22, label.get_height()
                    assert row.get_height() <= 64, row.get_height()
                    for label in subs:
                        ok, label_bounds = label.compute_bounds(row)
                        assert ok and label_bounds.get_x() + label_bounds.get_width() <= row.get_width() + 1
                    buttons = []
                    collect(row, Gtk.MenuButton, buttons)
                    assert buttons
                    for button in buttons:
                        focus = button.get_first_child()
                        assert isinstance(focus, Gtk.ToggleButton)
                        assert focus.get_tooltip_text().startswith("Preview "), focus.get_tooltip_text()
                        assert focus.get_has_tooltip()
                while app.items:
                    app.remove_item(None, app.items[0])
                    yield
                for _ in range(4):
                    yield
                app.inner.set_show_sidebar(False)

            app.sessions = [{"instance": "hermes", "sessionId": "s0", "title": "Alpha",
                             "updatedAt": "2026-12-19T10:00:00Z"}]
            app.draw_chats()
            assert app.chats_status.get_parent() is app.chat_list
            assert "Ctrl+F" in app.chat_search_button.get_tooltip_text()
            # Search opens in a dialog; Escape clears the field, then closes it and folds the sidebar.
            assert press(Gdk.KEY_f, ctrl)
            for _ in range(3):
                yield
            assert app.window.get_visible_dialog() is app.search_dialog
            assert app.search_stack.get_visible_child_name() == "results", "recent chats while empty"
            app.chat_search.set_text("zz")
            app.draw_search()
            assert app.search_status.get_title() == "No Results Found", app.search_status.get_title()
            app.chat_search.emit("stop-search")
            assert app.chat_search.get_text() == "" and app.window.get_visible_dialog() is app.search_dialog
            app.chat_search.emit("stop-search")
            for _ in range(6):  # The dialog animates out.
                yield
            assert app.window.get_visible_dialog() is None
            for _ in range(3):
                yield
            assert not app.app_layout.get_show_sidebar(), "narrow sidebar stays open"
            for _ in range(4):  # Focus lands in the editor once the sidebar has folded.
                yield
            f = app.window.get_focus()
            assert focused(app.editor), (f.get_tooltip_text(), f.get_icon_name(), f.get_label())
            assert app.window.get_visible() and app.app_mode
            app.app_layout.set_collapsed(False)
            app.inner.set_collapsed(False)
            # 2.4 Stable sidebar rows across draw_chats; a topic shows five chats, search caps at 80.
            from gnopilot.sidebar import MoreRow
            app.sessions = [{"instance": "hermes", "sessionId": f"s{i}", "title": f"Chat {i}",
                             "updatedAt": f"2026-12-19T10:{i % 60:02d}:00Z"} for i in range(85)]
            app.draw_chats()
            more = app.chat_list.get_row_at_index(5)
            assert isinstance(more, MoreRow) and more.hidden == 80, more
            assert app.chat_list.get_row_at_index(6) is None
            # "Show more" opens the search dialog for that topic alone.
            app.open_chat(app.chat_list, more)
            for _ in range(3):
                yield
            assert app.window.get_visible_dialog() is app.search_dialog
            assert app.search_list.get_row_at_index(79) and app.search_list.get_row_at_index(80) is None
            assert "80 of 85" in app.chat_count.get_label() and "General" in app.chat_search.get_placeholder_text()
            app.search_dialog.close()
            for _ in range(6):
                yield
            assert app.window.get_visible_dialog() is None and app._search_topic is None
            app.draw_search()
            assert app.chat_count.get_visible() and "80 of 85" in app.chat_count.get_label()
            first_row = app.chat_list.get_row_at_index(0)
            app.draw_chats()
            assert app.chat_list.get_row_at_index(0) is first_row, "sidebar rows rebuilt needlessly"
            # Older topics start folded; the filter appears once a second agent has chats.
            app.sessions = [{"instance": "agy", "sessionId": "t1", "title": "Recent", "space": "beta",
                             "updatedAt": "2026-12-19T12:00:00Z"}] + app.sessions
            app.draw_chats()
            assert app.chat_list.get_row_at_index(0).group_key == "beta"
            assert app.chat_list.get_row_at_index(1).group_collapsed, "older topics start folded"
            assert app.filter_button.get_visible()
            # Activate before the delayed search-changed signal. The match is outside
            # both the initial 80 results and the folded topic's five recent chats.
            app.focus_chats()
            for _ in range(3):
                yield
            with patch.object(app, "restore") as restore, patch.object(app, "saved_draft"):
                app.chat_search.set_text("Chat 84")
                app.chat_search.emit("activate")
                restore.assert_called_once_with(app.sessions[-1])
            for _ in range(6):
                yield
            with patch.object(app, "_active", return_value=("hermes", "s84")):
                app.draw_chats()
                assert app.chat_list.get_selected_row().session == app.sessions[-1]
            app._agent_filter = "agy"
            app.draw_chats()
            assert app.chat_list.get_row_at_index(1) is None and app.filter_label.get_label() != "All Agents"
            app._agent_filter = None
            # New Chat from the sidebar button offers Undo; Ctrl+Z outside the draft must not steal it.
            app.fill("Sidebar draft")
            app.new_button.emit("clicked")
            assert app.input() == "" and app.undo is not None
            app.new_button.grab_focus()
            press(Gdk.KEY_z, ctrl)
            assert app.input() == "" and app.undo is not None
            app.editor.grab_focus()
            press(Gdk.KEY_z, ctrl)
            assert app.input() == "Sidebar draft"
            # Navigation expires Undo even when the buffer is empty.
            app.new_button.emit("clicked")
            assert app.undo is not None
            app.reset()
            assert app.undo is None and not app.undo_bar.get_visible()
            # Multi-block Ctrl+C copies highlighted thread text even while editor has focus,
            # and Ctrl+A inside an answer selects the entire answer.
            answer = app.answer_view("First para.\n\n1. Alpha\n2. Beta", replay=True)
            app.history.show()
            app.thread.append(answer)
            for _ in range(3):
                yield
            labels = app.thread_selection._collect_labels(answer)
            labels[1].grab_focus()
            assert press(Gdk.KEY_a, ctrl)
            assert app.thread_selection.selected_text() == "First para.\n\n1. Alpha\n2. Beta"
            app.editor.grab_focus()
            clipboard = Mock()
            with patch.object(app.window, "get_clipboard", return_value=clipboard):
                assert press(Gdk.KEY_c, ctrl)
            clipboard.set.assert_called_once_with("First para.\n\n1. Alpha\n2. Beta")
            # When the editor itself has a selection, Ctrl+C falls through to the editor.
            app.fill("draft words")
            app.buffer.select_range(app.buffer.get_iter_at_offset(0), app.buffer.get_iter_at_offset(5))
            assert not press(Gdk.KEY_c, ctrl)
            # Preferences rows work after the dialog closes: Keyboard shortcuts opens Shortcuts,
            # and Agents and Models keeps the normal app window size.
            normal_size = (app.window.get_width(), app.window.get_height())
            assert normal_size[0] > app.launcher_width and normal_size[1] > 480, normal_size
            app.preferences()
            for _ in range(4):
                yield
            dialog = app.window.get_visible_dialog()
            assert isinstance(dialog, Preferences)
            activate_row(dialog, "Keyboard Shortcuts")
            for _ in range(6):
                yield
            assert app._shortcuts_dialog is not None and app._shortcuts_dialog.get_visible()
            assert app.window.get_visible_dialog() is app._shortcuts_dialog
            app._shortcuts_dialog.close()
            for _ in range(6):
                yield
            assert not app.modal and app.window.get_visible_dialog() is None
            app.preferences()
            for _ in range(4):
                yield
            dialog = app.window.get_visible_dialog()
            assert isinstance(dialog, Preferences)
            activate_row(dialog, "Agents and Models")
            for _ in range(8):
                yield
            assert app.app_mode and app.agent_dialog is not None and app.agent_dialog.get_visible()
            assert (app.window.get_width(), app.window.get_height()) == normal_size, (
                app.window.get_width(), app.window.get_height(), normal_size)
            app.agent_dialog.close()
            for _ in range(6):
                yield
            assert not app.modal
            app.reset()
            app.set_app_mode(False)
            for _ in range(40):
                if app.window.get_width() <= app.launcher_width:
                    break
                yield
            assert not app.app_mode and not app.window.get_resizable()
            # Same two Preferences rows from the compact launcher (hosted modal).
            app.preferences()
            for _ in range(4):
                yield
            prefs = app._preferences_dialog
            assert isinstance(prefs, Preferences) and prefs.get_visible()
            activate_row(prefs, "Keyboard Shortcuts")
            for _ in range(6):
                yield
            assert app._shortcuts_dialog is not None and app._shortcuts_dialog.get_visible()
            assert app._shortcuts_dialog.get_root().get_modal()
            assert not app._preferences_dialog and len(app._dialog_hosts) == 1
            app._shortcuts_dialog.close()
            for _ in range(6):
                yield
            assert not app.modal and not app._dialog_hosts
            app.preferences()
            for _ in range(4):
                yield
            prefs = app._preferences_dialog
            assert isinstance(prefs, Preferences) and prefs.get_visible()
            activate_row(prefs, "Agents and Models")
            for _ in range(100):  # The window grows when the compositor gets to it.
                yield
                if app.app_mode and app.agent_dialog and app.window.get_height() > 480:
                    break
            assert app.app_mode and app.agent_dialog is not None and app.agent_dialog.get_visible()
            assert app.window.get_width() > app.launcher_width and app.window.get_height() > 480, (
                app.window.get_width(), app.window.get_height())
            assert not app._preferences_dialog and not app._dialog_hosts
            app.agent_dialog.close()
            for _ in range(6):
                yield
            app.set_app_mode(False)
        except Exception as exc:
            failures.append(exc)
        app.quit()

    steps = exercise()
    GLib.timeout_add(150, lambda: next(steps, False) is None)

    def timed_out():
        failures.append(TimeoutError(f"GUI stalled at line {steps.gi_frame.f_lineno}"))
        app.quit()
    GLib.timeout_add_seconds(90, timed_out)
    app.run([sys.argv[0]])
    if failures:
        raise failures[0]
    print("GUI interactions passed")


if __name__ == "__main__":
    if "--gui" in sys.argv:
        gui()
    else:
        unittest.main()
