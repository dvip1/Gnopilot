"""Exercise desktop actions with synthetic content. No real Shell, mic or clipboard."""
import base64
import json
import shutil
import subprocess
import sys
import tempfile
import time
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
from gnopilot.desktop import (Desktop, TextBlock, blob_content, long_text, attachment_meta,
                              attachment_summary, attachment_summary_rows, is_text_blob,
                              middle_ellipsis, preview_lines, preview_rows, wrap_preview,
                              PREVIEW_CHAR_LIMIT)
from gnopilot import doctor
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
        editor.stop_emission_by_name.assert_called_once_with('paste-clipboard')
        self.clip.read_text_async.assert_called_once()
        # Short pasted text still lands at the cursor, replacing any selection.
        self.clip.read_text_finish.return_value = 'draft'
        self.clip.read_text_async.call_args.args[-1](self.clip, Mock())
        buffer = editor.get_buffer.return_value
        buffer.delete_selection.assert_called_once_with(True, True)
        buffer.insert_at_cursor.assert_called_once_with('draft')
        editor.stop_emission_by_name.reset_mock()
        self.clip.read_text_async.reset_mock()
        formats.get_mime_types.return_value = ['image/png']
        self.app.paste_clipboard(editor)
        editor.stop_emission_by_name.assert_called_once_with('paste-clipboard')
        self.clip.read_text_async.assert_not_called()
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

    def test_long_paste_collapses_to_blob(self):
        editor = Mock()
        formats = self.clip.get_formats.return_value
        formats.get_mime_types.return_value = ['text/plain;charset=utf-8']
        text = '\n'.join(f'line {i}' for i in range(1000))
        self.clip.read_text_finish.return_value = text
        self.app.paste_clipboard(editor)
        editor.stop_emission_by_name.assert_called_once_with('paste-clipboard')
        self.clip.read_text_async.call_args.args[-1](self.clip, Mock())
        name, block = self.app.items[0]
        self.assertEqual(name, 'Pasted text · 1,000 lines')
        self.assertIsInstance(block, TextBlock)
        self.assertEqual(block['text'], text)
        self.assertEqual(blob_content(block), text)
        # The huge text never touches the editor buffer.
        editor.get_buffer.return_value.insert_at_cursor.assert_not_called()
        # Only the ACP fields serialize.
        self.assertEqual(json.loads(json.dumps(block)), {'type': 'text', 'text': text})
        self.assertEqual(attachment_meta(name, block),
                         f'1,000 lines · {len(text):,} chars · {GLib.format_size(len(text))}')
        self.assertIn('line 0', attachment_summary(name, block))

    def test_preview_wrapping_and_blob_detection(self):
        self.assertLessEqual(PREVIEW_CHAR_LIMIT, 8000)
        wrapped = wrap_preview('x' * 1000)
        self.assertTrue(all(len(line) <= 120 for line in wrapped.splitlines()))
        self.assertEqual(len(wrapped.replace('\n', '')), 1000)
        self.assertEqual(len(preview_rows('a\nb\nc', 2)), 2)
        self.assertEqual(preview_rows('a' * 100, 1, 20), ['a' * 19 + '…'])
        self.assertEqual(middle_ellipsis('abcdefghij', 5), 'ab…ij')
        # A copied TextBlock loses its attrs but long Selection/Clipboard text stays a blob.
        content = '\n'.join(f'line {i}' for i in range(40))
        copied = dict(TextBlock({'type': 'text', 'text': 'Selection:\n' + content}, content, 'Selection'))
        self.assertTrue(is_text_blob('Selection · 1', copied))
        rows = attachment_summary_rows('Pasted text · 40 lines',
                                       TextBlock({'type': 'text', 'text': content}, content))
        self.assertLessEqual(len(rows), 2)
        self.assertTrue(all('\n' not in row for row in rows))

    def test_long_text_thresholds_and_blobs(self):
        self.assertFalse(long_text('\n'.join('x' for _ in range(12))))
        self.assertTrue(long_text('\n'.join('x' for _ in range(13))))
        self.assertFalse(long_text('a' * 1200))
        self.assertTrue(long_text('a' * 1201))
        self.assertTrue(long_text('a' * 1500))
        self.assertEqual(preview_lines('a' * 100, 1, 20), 'a' * 19 + '…')
        # Alt+V clipboard and selected text use the same blob card.
        text = '\n'.join(f'row {i}' for i in range(40))
        self.read(text)
        name, block = self.app.items[0]
        self.assertEqual(name, 'Clipboard text · 40 lines')
        self.assertEqual(block['text'], 'Clipboard:\n' + text)
        self.assertEqual(blob_content(block), text)
        self.assertEqual(attachment_meta(name, block).split(' · ')[0], '40 lines')
        # Short clipboard text keeps its compact chip and protocol text.
        self.read('draft')
        self.assertEqual(self.app.items[1][0], 'Clipboard · 5')
        self.assertEqual(self.app.items[1][1]['text'], 'Clipboard:\ndraft')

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
            self.assertEqual(label, 'Copy Answer')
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
    def test_header_title_redraws_more_than_its_text(self):
        """GTK's text bounds can miss the top pixel row, which left bits of the old title behind."""
        from gi.repository import Graphene, Gsk
        from gnopilot.appmode import ChatTitle

        def walk(node, dx=0, dy=0):
            if isinstance(node, Gsk.ContainerNode):
                for i in range(node.get_n_children()):
                    yield from walk(node.get_child(i), dx, dy)
            elif isinstance(node, Gsk.TransformNode):
                x, y = node.get_transform().to_translate()
                yield from walk(node.get_child(), dx + x, dy + y)
            elif hasattr(node, 'get_child'):  # Clips, and the opacity of the dimmed subtitle.
                yield from walk(node.get_child(), dx, dy)
            else:
                box = node.get_bounds()
                yield type(node), Graphene.Rect().init(box.origin.x + dx, box.origin.y + dy,
                                                       box.size.width, box.size.height)

        title = ChatTitle("Start")
        title.set_subtitle("General")
        window = Adw.Window(content=Adw.HeaderBar(title_widget=title))
        window.present()
        areas = []
        try:
            for text in ("A long title with tall letters", "A new one"):
                title.set_title(text)
                loop = GLib.MainLoop()
                GLib.timeout_add(150, loop.quit)
                loop.run()
                snapshot = Gtk.Snapshot()
                Gtk.WidgetPaintable(widget=title).snapshot(snapshot, title.get_width(), title.get_height())
                nodes = list(walk(snapshot.to_node()))
                area = next((box for kind, box in nodes if kind is Gsk.ColorNode), None)
                self.assertIsNotNone(area)
                texts = [box for kind, box in nodes if kind is Gsk.TextNode]
                self.assertEqual(len(texts), 2)
                for box in texts:
                    self.assertTrue(area.contains_rect(box.inset(-2, -2)))
                areas.append(area)
            # GTK redraws a node only where it differs from the last frame.
            self.assertFalse(areas[0].equal(areas[1]))
            self.assertNotEqual(areas[0].origin.y, areas[1].origin.y)
        finally:
            window.destroy()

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
                self.assertEqual(buttons[0].get_tooltip_text(), 'Open Folder')
        finally:
            window.destroy()

    def test_blob_chip_bounds_and_focus_name(self):
        app = Desktop()
        app.settings = Settings()
        app._modals = set()
        app.editor = Gtk.TextView()
        app.chips = Adw.WrapBox()
        app.items = []
        app.draw_context = app.draw_suggestions = app.catch_context = Mock()
        app.notice = Mock()
        window = Gtk.Window(child=app.chips)
        window.set_default_size(730, 200)
        window.present()
        try:
            text = '\n'.join(f'def step_{i}(x):\n    return x + {i}' for i in range(100))
            app.insert_paste(text, app.editor)
            loop = GLib.MainLoop()
            GLib.timeout_add(150, loop.quit)
            loop.run()
            chip = app.chips.get_first_child()
            close = chip.get_last_child()
            ok, close_bounds = close.compute_bounds(chip)
            self.assertTrue(ok)
            close_left = close_bounds.get_x()
            labels, previews = [], []

            def walk(widget):
                child = widget.get_first_child()
                while child:
                    if isinstance(child, Gtk.Label):
                        labels.append(child)
                        if child.has_css_class('attachment-preview'):
                            previews.append(child)
                    walk(child)
                    child = child.get_next_sibling()

            walk(chip)
            self.assertEqual(len(previews), 2)
            for label in previews:
                ok, bounds = label.compute_bounds(chip)
                self.assertTrue(ok)
                self.assertLessEqual(bounds.get_x() + bounds.get_width(), close_left + 0.5,
                                     (bounds.get_x(), bounds.get_width(), close_left))
                self.assertFalse(label.get_wrap())
                self.assertTrue(label.get_single_line_mode())
                self.assertLessEqual(label.get_height(), 24)
            self.assertLessEqual(chip.get_height(), 96)
            self.assertGreaterEqual(chip.get_height(), 60)
            focus = chip.get_first_child().get_first_child()
            self.assertIsInstance(focus, Gtk.ToggleButton)
            self.assertEqual(focus.get_tooltip_text(), 'Preview ' + app.items[0][0])
            self.assertTrue(focus.get_has_tooltip())
        finally:
            window.destroy()

    def test_single_line_blob_preview_bounded(self):
        app = Desktop()
        app.settings = Settings()
        app._modals = set()
        app.editor = Gtk.TextView()
        app.chips = Adw.WrapBox()
        app.items = []
        app.draw_context = app.draw_suggestions = app.catch_context = Mock()
        app.notice = Mock()
        big = 'y' * 1_000_000
        window = Gtk.Window(child=app.chips)
        window.present()
        try:
            app.items.append(('Pasted text · 1,000,000 chars',
                              TextBlock({'type': 'text', 'text': big}, big)))
            app.draw_chips()
            loop = GLib.MainLoop()
            GLib.timeout_add(100, loop.quit)
            loop.run()
            chip = app.chips.get_first_child()
            preview = chip.get_first_child().get_popover()
            start = time.perf_counter()
            preview.popup()
            outer = preview.get_child()
            scroller = outer.get_first_child().get_next_sibling()
            labels = []

            def walk(widget):
                child = widget.get_first_child()
                while child:
                    if isinstance(child, Gtk.Label):
                        labels.append(child)
                    walk(child)
                    child = child.get_next_sibling()

            walk(scroller.get_child())
            for label in labels:
                label.measure(Gtk.Orientation.VERTICAL, 410)
            elapsed = time.perf_counter() - start
            self.assertLess(elapsed, 0.5, elapsed)
            texts = [label.get_label() for label in labels]
            self.assertTrue(any(text.startswith('Showing the first 6,000 of 1,000,000')
                                for text in texts), [text[:60] for text in texts])
            long_label = max(labels, key=lambda label: len(label.get_label()))
            self.assertLessEqual(len(long_label.get_label()), PREVIEW_CHAR_LIMIT + 100)
            self.assertTrue(all(len(line) <= 120 for line in long_label.get_label().splitlines()))
            preview.popdown()
            preview.set_visible(False)
        finally:
            window.destroy()

    def test_short_paste_undo_and_long_paste_selection(self):
        app = Desktop()
        app.settings = Settings()
        app._modals = set()
        app.editor = Gtk.TextView()
        app.chips = Adw.WrapBox()
        app.items = []
        app.draw_context = app.draw_suggestions = app.catch_context = Mock()
        app.notice = Mock()
        buf = app.editor.get_buffer()
        buf.set_text('hello world')
        buf.select_range(buf.get_iter_at_offset(6), buf.get_end_iter())
        app.insert_paste('SHORT', app.editor)
        self.assertEqual(buf.props.text, 'hello SHORT')
        buf.undo()
        self.assertEqual(buf.props.text, 'hello world')
        # Long paste attaches a blob and collapses a stale selection without deleting the draft.
        buf.set_text('keep me')
        buf.select_range(buf.get_iter_at_offset(5), buf.get_end_iter())
        app.insert_paste('\n'.join(f'line {i}' for i in range(40)), app.editor)
        self.assertEqual(buf.props.text, 'keep me')
        self.assertFalse(buf.get_has_selection())
        self.assertEqual(app.items[0][0], 'Pasted text · 40 lines')

    def test_image_chip_thumbnail_and_preview(self):
        app = Desktop()
        app.settings = Settings()
        app._modals = set()
        app.editor = Gtk.TextView()
        app.chips = Adw.WrapBox()
        app.items = []
        app.backend = Mock(initialized=True)
        app.backend.status.image = True
        app.draw_context = app.draw_suggestions = app.catch_context = Mock()
        app.notice = Mock()
        pixels = GLib.Bytes.new(bytes((50, 80, 125, 255)) * 4)
        image = Gdk.MemoryTexture.new(2, 2, Gdk.MemoryFormat.R8G8B8A8, pixels, 8)
        window = Gtk.Window(child=app.chips)
        window.present()
        try:
            app.attach_texture(image)
            self.assertEqual(app.items[0][0], 'Clipboard image')
            chip = app.chips.get_first_child()
            self.assertFalse(chip.has_css_class('attachment-blob'))
            card = chip.get_first_child().get_child()
            thumb = card.get_first_child()
            self.assertTrue(thumb.has_css_class('attachment-thumb'))
            labels = []
            def walk(widget):
                child = widget.get_first_child()
                while child:
                    if isinstance(child, Gtk.Label):
                        labels.append(child.get_label())
                    walk(child)
                    child = child.get_next_sibling()
            walk(card)
            self.assertEqual(labels[0], 'Clipboard image')
            self.assertTrue(any(text.startswith('PNG · ') for text in labels), labels)
            self.assertTrue(chip.image_warning.get_visible() is False)
            popover = chip.get_first_child().get_popover()
            popover.popup()
            loop = GLib.MainLoop()
            GLib.timeout_add(300, loop.quit)
            loop.run()
            body = popover.get_child().get_first_child().get_next_sibling().get_child()
            def pictures(widget):
                out = []
                child = widget.get_first_child()
                while child:
                    if isinstance(child, Gtk.Picture):
                        out.append(child)
                    out.extend(pictures(child))
                    child = child.get_next_sibling()
                return out
            self.assertTrue(pictures(body), 'image preview did not load')
            self.assertTrue(pictures(thumb), 'chip thumbnail did not load')
            popover.popdown()
            popover.set_visible(False)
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
                visuals = controls['Request Visual Replies']
                interactive = controls['Allow Interactive Illustrations']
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
                controls['Reading Width'].set_value(900)
                app.set_reading_width.assert_called_with(900)
                app.preferences_path = Path(folder)
                with patch('gnopilot.preferences.subprocess.Popen', side_effect=OSError), \
                        patch.object(dialog, 'toast') as toast:
                    controls['Global Shortcuts'].emit('activated')
                    visuals.set_active(False)
                    self.assertEqual(toast.call_count, 2)
                controls['Agents and Models'].emit('activated')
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
        # With show_message=False the notice label is already empty; the offer must still
        # dismiss and disconnect its handler when clicked.
        app.offer_action('Sign in to continue.', 'Sign in', callback, show_message=False)
        self.assertEqual(app.note.get_label(), '')
        self.assertTrue(app.offer_button.get_visible())
        self.assertTrue(app.note.get_visible() is False or app.note.get_label() == '')
        app.offer_button.emit('clicked')
        self.assertFalse(app.offer_button.get_visible())
        self.assertIsNone(app.offer_handler)
        self.assertEqual(callback.call_count, 2)

    def test_about_dialog(self):
        app = Desktop()
        app.settings = Settings()
        app._modals = set()
        app._about_dialog = None
        app.window = Adw.Window(resizable=True)
        app.editor = Gtk.TextView()
        app.window.set_content(app.editor)
        app.window.present()
        try:
            app.show_about()
            dialog = app.window.get_visible_dialog()
            self.assertIsInstance(dialog, Adw.AboutDialog)
            self.assertEqual(dialog.get_property('application-icon'), 'io.github.Gnopilot')
            self.assertEqual(dialog.get_property('application-name'), 'Gnopilot')
            self.assertEqual(dialog.get_property('version'), doctor.VERSION)
            self.assertEqual(dialog.get_property('license-type'), Gtk.License.GPL_3_0)
            self.assertTrue(dialog.get_property('comments'))
            self.assertTrue(app.modal)
            dialog.close()
            loop = GLib.MainLoop()
            GLib.timeout_add(400, loop.quit)
            loop.run()
            self.assertIsNone(app.window.get_visible_dialog())
            self.assertFalse(app.modal)
        finally:
            app.window.destroy()


if __name__ == '__main__':
    unittest.main()
