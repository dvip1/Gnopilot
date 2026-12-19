"""Exercise desktop actions with synthetic content. No real Shell, mic or clipboard."""
import base64
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk, GLib, Gio, Gdk
from gnopilot.desktop import Desktop
from gnopilot.preferences import Preferences
from gnopilot.settings import Settings


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.app = app = Desktop()
        app.settings = Settings()
        app.window = Mock()
        app.generation = 0
        app._modals = set()
        app.paths, app.items = (), []
        app.notice = Mock()
        app.offer_action = Mock()
        app.draw_chips = app.catch_context = Mock()
        app.backend = Mock()
        self.display = app.window.get_display.return_value
        self.clip = self.display.get_clipboard.return_value
        self.clip.get_formats.return_value.contain_gtype.return_value = False
        self.clip.get_formats.return_value.get_mime_types.return_value = []

    def read(self, text=None, clipboard=True):
        clip = self.clip if clipboard else self.display.get_primary_clipboard.return_value
        clip.read_text_finish.return_value = text
        self.app.selection(clipboard)
        clip.read_text_async.call_args.args[-1](clip, Mock())

    def test_fallback_is_explicit(self):
        self.read(clipboard=False)
        self.clip.read_text_async.assert_not_called()
        _, label, action = self.app.offer_action.call_args.args
        self.assertEqual(label, 'Attach clipboard')
        action()
        self.clip.read_text_finish.return_value = 'draft'
        self.clip.read_text_async.call_args.args[-1](self.clip, Mock())
        self.assertEqual(self.app.items[0][1]['text'], 'Clipboard:\ndraft')
        self.app.backend.submit.assert_not_called()
        self.read()
        self.app.notice.assert_called_with('Clipboard has no text or image.')

    def test_image_paste_and_cap(self):
        editor = Mock()
        formats = self.clip.get_formats.return_value
        formats.get_mime_types.return_value = ['image/png', 'text/plain;charset=utf-8']
        self.app.paste_clipboard(editor)
        editor.stop_emission_by_name.assert_not_called()
        formats.get_mime_types.return_value = ['image/png']
        self.app.paste_clipboard(editor)
        editor.stop_emission_by_name.assert_called_once_with('paste-clipboard')
        tex = self.clip.read_texture_finish.return_value
        tex.save_to_png_bytes.return_value = GLib.Bytes.new(b'sample')
        self.clip.read_texture_async.call_args.args[-1](self.clip, Mock())
        self.assertEqual(base64.b64decode(self.app.items[0][1]['data']), b'sample')
        tex.save_to_png_bytes.return_value = GLib.Bytes.new(b'x' * (4 * 1024**2 + 1))
        self.app.attach_texture(tex)
        self.assertEqual(len(self.app.items), 1)
        self.assertIn('4 MiB', self.app.notice.call_args.args[0])
        for n in range(8):
            self.app.attach(str(n), {'type': 'text', 'text': str(n)})
        self.assertEqual(len(self.app.items), 8)

    def test_stale_and_failed_reads(self):
        self.app.selection(True)
        self.app.generation += 1
        self.clip.read_text_async.call_args.args[-1](self.clip, Mock())
        self.clip.read_text_finish.assert_not_called()
        self.clip.read_text_finish.side_effect = GLib.Error('no text')
        self.clip.get_formats.return_value.contain_gtype.return_value = True
        self.read()
        self.clip.read_texture_async.assert_called_once()
        self.app.generation += 1
        self.clip.read_texture_async.call_args.args[-1](self.clip, Mock())
        self.clip.read_texture_finish.assert_not_called()

    def test_large_text_needs_confirmation(self):
        self.read('a' * 64000)
        self.assertEqual(len(self.app.items), 1)
        self.read('b' * 64001)
        self.assertEqual(len(self.app.items), 1)
        self.assertIn('file', self.app.offer_action.call_args.args[1].lower())

    def test_blocked_paste_needs_manual_copy(self):
        for target, title in [('id', 'org.gnome.Ptyxis — demo'), ('blocked', 'Unknown')]:
            self.app.bridge = lambda method, params, callback: callback(target, title)
            self.app.replace('answer')
            clipboard = self.app.window.get_clipboard.return_value
            clipboard.set.assert_not_called()
            _, label, action = self.app.offer_action.call_args.args
            self.assertEqual(label, 'Copy answer')
            action()
            clipboard.set.assert_called_once_with('answer')
            clipboard.reset_mock()

    def test_cancel_does_not_replace_clipboard(self):
        self.app.bridge = lambda method, params, callback: callback('id', 'Editor')
        with patch('gnopilot.desktop.Adw.AlertDialog') as dialog, patch('gnopilot.desktop.Gtk.Label'), \
                patch('gnopilot.desktop.Gtk.ScrolledWindow'), patch('gnopilot.desktop.GLib.timeout_add') as timer:
            self.app.replace('answer')
            dialog.return_value.set_default_response.assert_called_once_with('cancel')
            response = dict(c.args for c in dialog.return_value.connect.call_args_list)['response']
            response(None, 'cancel')
            timer.assert_not_called()
            self.app.window.get_clipboard.return_value.set.assert_not_called()

    @unittest.skipUnless(shutil.which('node'), 'Node is needed for the isolated Shell stub')
    def test_shell_paste_races(self):
        # Run the extension methods against stubs. Nothing communicates with GNOME.
        source = (ROOT / 'extension/extension.js').read_text()
        extension = source[source.index('export default class'):].replace('export default ', '', 1)
        script = """
const assert = require('node:assert/strict');
class Extension {}
const Main = {sessionMode: {isLocked: false}, overview: {visible:false}, modalCount: 0};
let timer, read, result, keys = 0;
const GLib = {
    timeout_add: (priority, ms, tick) => {timer = tick; return 1;},
    get_monotonic_time: () => 100, ChecksumType: {}, compute_checksum_for_string: (_, text) => text,
    Variant: class { constructor(type, value) { this.value = value; } },
};
const St = {ClipboardType:{}, Clipboard:{get_default: () => ({get_text: (_, cb) => read = cb})}};
const Clutter = {ModifierType:{}, KeyState:{}};
const win = {get_wm_class: () => 'editor', get_gtk_application_id: () => 'editor', activate(){}};
global.get_current_time = () => 0;
global.get_pointer = () => [0,0,0];
let focused = win;
global.display = {get_focus_window: () => focused};
""" + extension + """
const bridge = new GnopilotBridge();
bridge._valid = () => true;
bridge._launcher = () => ({});
bridge._service = {};
bridge._keyboard = {notify_keyval: () => keys++};
const invocation = {return_value: value => result = value.value[0]};
for (const scenario of ['changed', 'locked', 'clipboard', 'success']) {
    Main.sessionMode.isLocked = false;
    focused = win;
    result = null;
    bridge._grant = {win, token:'token', expiry:200};
    bridge.PasteAsync(['token','answer'], invocation);
    timer();
    if (scenario === 'changed') focused = {};
    if (scenario === 'locked') Main.sessionMode.isLocked = true;
    read(null, scenario === 'clipboard' ? 'other' : 'answer');
    assert.equal(result, scenario === 'success');
    assert.equal(keys, scenario === 'success' ? 4 : 0);
    assert.equal(bridge._grant, null);
}
"""
        subprocess.run(['node'], input=script, text=True, check=True, timeout=5)

    def test_save_selection_is_private_and_exclusive(self):
        self.app.add_file = Mock(return_value=True)
        self.app.editor = Mock()
        def inline(save, saved, failed):
            try:
                saved(save())
            except OSError as exc:
                failed(str(exc))
        with tempfile.TemporaryDirectory() as folder, patch('gnopilot.desktop.Gtk.FileDialog') as create, \
                patch('gnopilot.desktop.background', inline):
            path = Path(folder) / 'saved.txt'
            dialog = create.return_value
            dialog.save_finish.return_value = Gio.File.new_for_path(str(path))
            for text in ('sample', 'replacement'):
                self.app.save_selection(text)
                dialog.save.call_args.args[-1](dialog, None)
                self.assertEqual(path.read_text(), 'sample')
                self.assertFalse(path.stat().st_mode & 0o077)
            self.app.add_file.assert_called_once()
            self.assertFalse(self.app.modal)

    def test_voice_cleanup(self):
        app = self.app
        app.update_pip = app.mic = Mock()
        with patch('gnopilot.desktop.background'), patch('gnopilot.desktop.GLib.source_remove') as remove:
            for trigger, timers in [('voice_level', [22]), ('voice_timeout', [11]), ('voice_end', [22, 11])]:
                app.record_timer, app.mic_timer = 22, 11
                app.recording = True
                app.capture = Mock(), Mock(), 'recording.wav', 0
                getattr(app, trigger)()
                app.voice_end()
                self.assertEqual([x.args[0] for x in remove.call_args_list], timers)
                self.assertIsNone(app.record_timer)
                self.assertIsNone(app.mic_timer)
                remove.reset_mock()


@unittest.skipUnless(Gdk.Display.get_default(), 'Requires a private GTK display')
class DesktopGuiTests(unittest.TestCase):
    def test_unsupported_image_stays_in_draft(self):
        app = Desktop()
        app.settings = Settings()
        app.chips = Adw.WrapBox()
        app.items = []
        app.backend = Mock(initialized=True)
        app.backend.status.image = False
        app.draw_context = app.draw_suggestions = app.catch_context = Mock()
        pixels = GLib.Bytes.new(bytes((50, 80, 125, 255)))
        image = Gdk.MemoryTexture.new(1, 1, Gdk.MemoryFormat.R8G8B8A8, pixels, 4)
        app.attach_texture(image)
        warning = app.chips.get_first_child().image_warning
        self.assertTrue(warning.get_visible())
        app.backend.status.image = True
        app.refresh_attachment_support()
        self.assertFalse(warning.get_visible())
        self.assertEqual(len(app.items), 1)
        app.backend.submit.assert_not_called()

    def test_preview_reopens_and_removes(self):
        app = Desktop()
        app.settings = Settings()
        app._modals = set()
        app.editor = Gtk.TextView()
        app.chips = Adw.WrapBox()
        app.draw_context = app.draw_suggestions = Mock()
        app.items = []
        app.open_mentioned = Mock()
        window = Gtk.Window(child=app.chips)
        window.present()
        try:
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'sample.txt'
                path.write_text('sample')
                self.assertTrue(app.add_file(Gio.File.new_for_path(str(path))))
                popover = app.chips.get_first_child().get_first_child().get_popover()
                footer = popover.get_child().get_last_child()
                self.assertEqual(footer.get_first_child().get_label(), 'Open')
                for _ in range(2):
                    popover.popup()
                    self.assertTrue(app.modal)
                    self.assertEqual(footer.get_last_child().get_label(), 'Remove')
                    popover.popdown()
                    popover.set_visible(False)
                    self.assertFalse(app.modal)
                footer.get_last_child().emit('clicked')
                self.assertFalse(app.items)
                path.chmod(0o700)
                buttons = []
                app.file_actions(buttons.append, path)
                self.assertEqual(len(buttons), 1)
                self.assertEqual(buttons[0].get_tooltip_text(), 'Open folder')
        finally:
            window.destroy()

    def test_preferences(self):
        app = Desktop()
        app.settings = Settings()
        app._modals = set()
        app.window = Adw.Window()
        app.editor = Gtk.TextView()
        app.window.set_content(app.editor)
        app.window.present()
        app.card_host = Mock(ready=False, checking=False)
        app.card_host.enabled.side_effect = lambda: app.settings.replies.visuals
        app.style = app.update_motion = app.set_reading_width = Mock()
        app.show_setup = Mock()
        def rows(widget):
            child = widget.get_first_child()
            while child:
                if isinstance(child, Adw.PreferencesRow):
                    yield child
                yield from rows(child)
                child = child.get_next_sibling()
        try:
            with tempfile.TemporaryDirectory() as folder:
                app.preferences_path = Path(folder) / 'settings.ini'
                app.preferences()
                dialog = app.window.get_visible_dialog()
                self.assertIsInstance(dialog, Preferences)
                self.assertTrue(app.modal)
                controls = {row.get_title(): row for row in rows(dialog)}
                # Shortcuts have their own window; Preferences only links to it.
                self.assertNotIn('Quit', controls)
                visuals = controls['Request visual replies']
                interactive = controls['Allow interactive illustrations']
                visuals.set_active(False)
                self.assertFalse(interactive.get_sensitive())
                app.card_host.stop.assert_called_once()
                visuals.set_active(True)
                self.assertTrue(interactive.get_sensitive())
                app.card_host.probe.assert_called_once()
                self.assertTrue(app.preferences_path.is_file())
                self.assertEqual(oct(app.preferences_path.stat().st_mode & 0o777), '0o600')
                self.assertTrue(Settings.load(app.preferences_path).replies.visuals)
                # A value the model refuses is marked and never saved.
                endpoint = controls['Endpoint URL']
                endpoint.set_text('http://example.com/transcribe')
                endpoint.emit('apply')
                self.assertTrue(endpoint.has_css_class('error'))
                self.assertTrue(app.settings.voice.endpoint.startswith('https://'))
                controls['Reading width'].set_value(900)
                app.set_reading_width.assert_called_with(900)
                app.preferences_path = Path(folder)
                with patch('gnopilot.preferences.subprocess.Popen', side_effect=OSError), \
                        patch.object(dialog, 'toast') as toast:
                    controls['Global shortcuts'].emit('activated')
                    visuals.set_active(False)
                    self.assertEqual(toast.call_count, 2)
                controls['Agents and models'].emit('activated')
                loop = GLib.MainLoop()
                GLib.timeout_add(600, loop.quit)
                loop.run()
                self.assertFalse(app.modal)
                app.show_setup.assert_called_once()
        finally:
            app.window.destroy()

    def test_notice_action_dismissal(self):
        app = Desktop()
        app.settings = Settings()
        app.generation = 0
        app.reveal = Gtk.Revealer()
        app.note = Gtk.Label()
        root = Gtk.Box()
        root.append(app.note)
        app.init_attachment_tools(root)
        app.notice = app.note.set_label
        app.resize_thread = Mock()
        callback = Mock()
        app.offer_action('Empty', 'Attach', callback)
        app.note.set_label('Different notice')
        self.assertFalse(app.offer_button.get_visible())
        app.offer_button.emit('clicked')
        callback.assert_not_called()
        app.offer_action('Empty', 'Attach', callback)
        app.offer_button.emit('clicked')
        callback.assert_called_once()


if __name__ == '__main__':
    unittest.main()
