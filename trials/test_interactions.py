#!/usr/bin/python3
"""Keyboard path, focus, draft safety and progress checks (plan 1.3, 1.4, 2.1, 2.2).

Run headless checks from the repository root:

    /usr/bin/python3 trials/test_interactions.py

Pass --gui on an isolated display with a private session bus (see plan.md) for the GTK scenario.
Everything uses the fake agent from tests.py and synthetic text; no clipboard contents are read.
"""
import re
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tests  # noqa: E402  (fake agent command and GTK setup)
from launcher import CSS, PHASES, PHASE_TEXT, Launcher, Hermes, GLib, Gtk, Gdk  # noqa: E402
import companion  # noqa: E402
import desktop  # noqa: E402
from shortcuts import LOCAL, KEYS, action_tip, binding_label  # noqa: E402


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
        self.assertEqual(action_tip("Capture screen", "screen"), "Capture screen (Alt+A)")
        self.assertEqual(action_tip("Attach selected text", "selection", {"selection": "Ctrl+Copilot"}),
                         "Attach selected text (Alt+S · Ctrl+Copilot from any app)")
        self.assertEqual(action_tip("Agent", "nothing"), "Agent")
        # No start-view prose names one agent while another is active.
        import shortcuts
        self.assertFalse(hasattr(shortcuts, "empty_hint"))
        self.assertEqual(binding_label("<Shift><Super>F23"), "Copilot")
        self.assertEqual(binding_label("not a binding"), "not a binding")

    def test_approval_mnemonics_are_free(self):
        for mod_key in ((Gdk.KEY_d, Gdk.ModifierType.ALT_MASK), (Gdk.KEY_l, Gdk.ModifierType.ALT_MASK),
                        (Gdk.KEY_z, Gdk.ModifierType.CONTROL_MASK)):
            self.assertNotIn(mod_key, KEYS)
        self.assertNotIn("Alt+D", [keys for keys, _ in LOCAL.values()])

    def test_phases_are_static(self):
        # Status text is derived from events, never chosen at random.
        import launcher
        self.assertFalse(hasattr(launcher, "WORKING"))
        self.assertEqual(PHASE_TEXT["Restoring conversation…"], "restoring")
        for phase in ("connecting", "waiting", "thinking", "writing", "tool", "approval", "stopping"):
            self.assertIn(phase, PHASES)

    def test_navigation_guard_reasons(self):
        app = Mock(busy=False, recording=False, capture=None, screenshot_pending=False,
                   pending_selection=False)
        self.assertFalse(Launcher.navigation_blocked(app, "starting a new chat"))
        for field, value, reason in (("busy", True, "current request"), ("recording", True, "dictating"),
                                     ("capture", object(), "transcription"),
                                     ("screenshot_pending", True, "capture")):
            app.reset_mock()
            setattr(app, field, value)
            self.assertTrue(Launcher.navigation_blocked(app, "starting a new chat"))
            self.assertIn(reason, app.notice.call_args.args[0])
            setattr(app, field, None if field == "capture" else False)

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
    app.set_application_id("io.github.HermesLauncher.Interactions")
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
            assert 110 <= app.window.get_height() <= 160, app.window.get_height()
            tips = {name: button.get_tooltip_text() for name, button in app.tool_buttons.items()}
            assert "Ctrl+O" in tips["attach"] and "Alt+V" in tips["clipboard"], tips
            assert "Alt+S" in tips["clipboard"] and "Alt+A" in tips["screen"] and "Ctrl+H" in tips["history"], tips
            assert "Ctrl+Space" in app.mic_button.get_tooltip_text()
            assert "Ctrl+E" in app.expand.get_tooltip_text() and "Ctrl+P" in app.pin_icon.get_tooltip_text()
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
            # No overlapping hints while recording.
            app.recording = True
            app.update_welcome()
            assert not app.hint.get_visible() and not app.slash.get_visible()
            app.recording = False
            app.update_welcome()
            assert app.hint.get_visible()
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

            def slow(_):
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
            assert app.status_phase[0] == "approval" and app.permissions.get_visible()
            assert "Alt+D" in app.status.get_label() and "approval" in app.last_announcement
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
            # Keyboard denial with Alt+D, focus stays in the editor.
            assert press(Gdk.KEY_d, alt)
            assert not app.approvals and not app.permissions.get_visible() and focused(app.editor)
            assert app.escape_timer is None
            while app.busy:
                yield
            assert app.last_answer.endswith("no"), app.last_answer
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

            # 1.4 App mode: Escape clears search, then closes a narrow sidebar, never the window.
            app.set_app_mode(True)
            app.app_layout.set_collapsed(True)
            app.app_layout.set_show_sidebar(True)
            app.chat_search.grab_focus()
            app.chat_search.set_text("zz")
            press(Gdk.KEY_Escape)
            assert app.chat_search.get_text() == "" and app.app_layout.get_show_sidebar()
            press(Gdk.KEY_Escape)
            assert not app.app_layout.get_show_sidebar(), "narrow sidebar stays open"
            for _ in range(4):  # Focus lands in the editor once the sidebar has folded.
                yield
            f = app.window.get_focus()
            assert focused(app.editor), (f.get_tooltip_text(), f.get_icon_name(), f.get_label())
            assert app.window.get_visible() and app.app_mode
            # 2.4 Stable sidebar rows across draw_chats and truncation caption over 80 chats.
            app.sessions = [{"instance": "hermes", "sessionId": f"s{i}", "title": f"Chat {i}",
                             "updatedAt": f"2026-12-19T10:{i % 60:02d}:00Z"} for i in range(85)]
            app.draw_chats()
            assert app.chat_count.get_visible() and "80 of 85" in app.chat_count.get_label()
            first_row = app.chat_list.get_row_at_index(0)
            app.draw_chats()
            assert app.chat_list.get_row_at_index(0) is first_row, "sidebar rows rebuilt needlessly"
            # New Chat from the sidebar button offers Undo; Ctrl+Z in chat_search must not steal it.
            app.fill("Sidebar draft")
            app.new_button.emit("clicked")
            assert app.input() == "" and app.undo is not None
            app.chat_search.grab_focus()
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
            app.set_app_mode(False)
        except Exception as exc:
            failures.append(exc)
        app.quit()

    steps = exercise()
    GLib.timeout_add(150, lambda: next(steps, False) is None)

    def timed_out():
        failures.append(TimeoutError(f"GUI stalled at line {steps.gi_frame.f_lineno}"))
        app.quit()
    GLib.timeout_add_seconds(40, timed_out)
    app.run([sys.argv[0]])
    if failures:
        raise failures[0]
    print("GUI interactions passed")


if __name__ == "__main__":
    if "--gui" in sys.argv:
        gui()
    else:
        unittest.main()
