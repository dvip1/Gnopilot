"""Desktop integrations for GNOME. Requests are made only on user action."""
from array import array
import base64
import mimetypes
from pathlib import Path
import signal
import subprocess
import tempfile
import threading
import uuid

from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango

from actions import attachment, transcribe
from interactive import skill_file
from shortcuts import LOCAL, CAPTURES, SCHEMA, KEY, capture_path, capture_label

BRIDGE = 'io.github.HermesLauncher.Bridge'
OBJECT = '/io/github/HermesLauncher/Bridge'
PORTAL = 'org.freedesktop.portal.Desktop'


class ImageBlock(dict):
    """Keep the source path local. JSON serialization sends only the ACP fields."""
    def __init__(self, block, path):
        super().__init__(block)
        self.path = path


def recording_level(wav):
    """Read the latest 100 ms of mono s16 samples while pw-record writes the WAV."""
    try:
        with open(wav, 'rb') as stream:
            header = stream.read(256)
            start = header.find(b'data')
            if start < 0:
                return 0
            end = stream.seek(0, 2)
            data_start = start + 8
            offset = max(data_start, end - 3200)
            offset += (offset - data_start) % 2
            stream.seek(offset)
            samples = stream.read(3200)
    except OSError:
        return 0
    if len(samples) % 2:
        samples = samples[:-1]
    peak = max(map(abs, array('h', samples)), default=0)
    return (peak / 32768) ** .5


def preview_text(text, *styles):
    return Gtk.Label(label=text, selectable=True, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                     xalign=0, max_width_chars=48, css_classes=styles)


def image_preview(icon, box, block):
    data = base64.b64decode(block['data'])
    box.append(preview_text(f"{block['mimeType']} · {GLib.format_size(len(data))}", 'caption', 'dim-label'))
    if path := getattr(block, 'path', None):
        box.append(preview_text(path, 'caption'))
    loading = preview_text('Loading preview…', 'dim-label')
    box.append(loading)

    def loaded(_, result):
        try:
            pixels = GdkPixbuf.Pixbuf.new_from_stream_finish(result)
        except GLib.Error:
            loading.set_label('Image preview unavailable')
            return
        texture = Gdk.Texture.new_for_pixbuf(pixels)
        icon.set_from_paintable(texture)
        icon.set_pixel_size(24)
        box.remove(loading)
        picture = Gtk.Picture.new_for_paintable(texture)
        picture.set_alternative_text('Attached image')
        box.append(picture)

    stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))
    GdkPixbuf.Pixbuf.new_from_stream_at_scale_async(stream, 400, 240, True, None, loaded)


def file_preview(box, block):
    if block['type'] == 'resource_link':
        path = Path(Gio.File.new_for_uri(block['uri']).get_path())
    else:
        path = Path(block['text'].partition(': ')[2])
    box.append(preview_text(str(path), 'caption'))
    try:
        if path.is_dir():
            box.append(preview_text('Folder · path only', 'dim-label'))
            return
        kind = mimetypes.guess_type(path.name)[0] or 'File'
        size = GLib.format_size(path.stat().st_size)
        mode = 'resource link' if block['type'] == 'resource_link' else 'path only'
        box.append(preview_text(f'{kind} · {size} · {mode}', 'dim-label'))
        if block['type'] == 'resource_link' and path.is_file():
            with path.open('rb') as stream:
                sample = stream.read(4097)
            if b'\x00' not in sample:
                box.append(preview_text(sample[:4096].decode('utf-8', 'replace') +
                                        ('…' if len(sample) > 4096 else ''), 'monospace', 'caption'))
    except OSError:
        box.append(preview_text('File unavailable. Check the path and attach it again.', 'error'))


def background(task, done, error):
    def run():
        try:
            result = task()
        except Exception as exc:
            GLib.idle_add(error, str(exc))
        else:
            GLib.idle_add(done, result)
    threading.Thread(target=run, daemon=True).start()


def chip_icon(name, block):
    text = block.get('text', '')
    if block.get('type') == 'image':
        return 'image-x-generic-symbolic'
    if text.startswith('Attached folder path'):
        return 'folder-symbolic'
    if text.startswith(('Selection:', 'Clipboard:')):
        return 'edit-select-all-symbolic' if text.startswith('Selection') else 'edit-paste-symbolic'
    if text.startswith('Previous window'):
        return 'focus-windows-symbolic'
    return 'text-x-generic-symbolic'


class Desktop:
    def setup_desktop(self):
        self.generation = 0
        self._modals = set()
        self.pinned = self.recording = False
        self.capture = None
        self.preferences_path = Path(GLib.get_user_config_dir()) / 'hermes-launcher/settings.ini'
        self.config = GLib.KeyFile()
        if self.preferences_path.exists():
            try:
                self.config.load_from_file(str(self.preferences_path), GLib.KeyFileFlags.NONE)
            except GLib.Error:
                pass
        self.style()

    @property
    def modal(self):
        return bool(self._modals)

    def open_modal(self, token):
        self._modals.add(token)

    def close_modal(self, token=None):
        if token is None:
            self._modals.clear()
        else:
            self._modals.discard(token)

    def get_setting(self, name, default=True):
        try:
            return self.config.get_boolean('settings', name)
        except GLib.Error:
            return default

    def style(self):
        self.get_style_manager().set_color_scheme(
            Adw.ColorScheme.FORCE_DARK if self.get_setting('dark', False)
            else Adw.ColorScheme.DEFAULT)

    def preferences(self):
        prefs = Adw.PreferencesWindow(title='Hermes Launcher', transient_for=self.window,
                                      modal=True, default_width=500, default_height=520)
        page = Adw.PreferencesPage(title='Preferences', icon_name='preferences-system-symbolic')
        prefs.add(page)
        group = Adw.PreferencesGroup(title='Launcher')
        page.add(group)

        def switch(row, _, field):
            self.config.set_boolean('settings', field, row.get_active())
            self.preferences_path.parent.mkdir(parents=True, exist_ok=True)
            self.config.save_to_file(str(self.preferences_path))
            self.style()
            if field in ('visuals', 'interactive'):
                if not self.card_host.enabled():
                    self.card_host.stop()
                elif not self.card_host.ready and skill_file().is_file():
                    self.card_host.probe()
            self.update_motion()

        for field, title, default in [('notify', 'Notify when hidden', True),
                                      ('dismiss', 'Hide on focus loss', True),
                                      ('dark', 'Always use dark appearance', False),
                                      ('visuals', 'Request visual replies', True),
                                      ('interactive', 'Allow interactive illustrations', True),
                                      ('animate', 'Launcher animations', True)]:
            row = Adw.SwitchRow(title=title, active=self.get_setting(field, default))
            row.connect('notify::active', switch, field)
            group.add(row)
        shortcuts = Adw.PreferencesGroup(title='Keyboard')
        page.add(shortcuts)
        row = Adw.ActionRow(title='Global shortcut', subtitle='GNOME Settings → Custom Shortcuts',
                            activatable=True)
        row.add_suffix(Gtk.Image(icon_name='go-next-symbolic'))
        row.connect('activated', lambda *_: subprocess.Popen(['gnome-control-center', 'keyboard']))
        shortcuts.add(row)
        paths = Gio.Settings.new(SCHEMA).get_strv(KEY)
        for name, title, modifier in CAPTURES:
            location = capture_path(name)
            if location in paths:
                binding = Gio.Settings.new_with_path(SCHEMA + '.custom-keybinding', location)
                accel = binding.get_string('binding')
                if accel:
                    shortcuts.add(Adw.ActionRow(title=title + ' from any app', subtitle=capture_label(accel, modifier),
                                                use_markup=False))
        local = Adw.PreferencesGroup(title='While the launcher is focused')
        page.add(local)
        local.add(Adw.ActionRow(title='Quick actions', subtitle='/'))
        for name, title in [('selection', 'Attach selection'), ('screen', 'Capture screen'),
                            ('window', 'Attach window title'), ('clipboard', 'Attach clipboard'),
                            ('attach', 'Choose files'), ('voice', 'Dictate while held'),
                            ('history', 'Previous conversations'), ('new', 'New conversation'),
                            ('pin', 'Pin window'), ('expand', 'Open in a window or collapse'),
                            ('fullscreen', 'Toggle fullscreen'), ('stop', 'Stop response'),
                            ('preferences', 'Preferences'), ('quit', 'Quit')]:
            local.add(Adw.ActionRow(title=title, subtitle=LOCAL[name][0]))
        self.open_modal(prefs)
        prefs.connect('close-request', lambda *_: self.dialog_closed(prefs))
        prefs.present()

    def dialog_closed(self, token=None):
        self.close_modal(token)
        if not self.modal:
            self.editor.grab_focus()
        return False

    def inform(self, title, state):
        if not self.window.get_visible() and self.get_setting('notify'):
            note = Gio.Notification.new(title)
            icon = Path(__file__).resolve().parent / 'icons/hicolor/scalable/status' / f'hermes-pip-{state}.svg'
            note.set_icon(Gio.FileIcon.new(Gio.File.new_for_path(str(icon))))
            note.set_default_action('app.show')
            self.send_notification('hermes-turn', note)

    def attach(self, name, block):
        if any(item == block for _, item in self.items):
            self.notice('Already attached. Press Esc to return to the draft.' if self.paths else 'Already attached.')
            return
        if len(self.items) >= 8:
            self.notice('Up to eight attachments per prompt')
            return
        self.items.append((name, block))
        self.draw_chips(added=True)
        return True

    def init_attachment_tools(self, root):
        self.suggestions = Adw.WrapBox(visible=False, child_spacing=4, margin_top=4,
                                       margin_start=12, margin_end=12)
        root.append(self.suggestions)
        self.reveal.connect('notify::reveal-child', self.update_suggestions)
        self.mic = Gtk.LevelBar(visible=False, margin_start=20, margin_end=20, margin_top=6,
                                tooltip_text='Microphone level')
        root.append(self.mic)

    def update_suggestions(self, *_):
        visible = (bool(self.suggestions.get_first_child()) and
            not self.busy and not self.buffer.get_char_count() and not self.reveal.get_reveal_child())
        if visible != self.suggestions.get_visible():
            self.suggestions.set_visible(visible)
            self.resize_thread()

    def draw_suggestions(self):
        while child := self.suggestions.get_first_child():
            self.suggestions.remove(child)
        if any(block['type'] == 'image' for _, block in self.items):
            choices = [('Extract text', 'Extract the text from the attached image.'),
                       ('Explain error', 'Explain the error in this image and suggest a fix.'),
                       ('Describe', 'Describe the attached image.')]
        elif any(block.get('text', '').startswith(('Selection:', 'Clipboard:')) for _, block in self.items):
            choices = [('Rewrite', 'Rewrite the attached text for clarity.'),
                       ('Explain', 'Explain the attached text in simple terms.'),
                       ('Summarize', 'Summarize the attached text.'),
                       ('Translate', 'Translate the attached text into ')]
        else:
            choices = []
        for title, prompt in choices:
            button = Gtk.Button(label=title, tooltip_text=prompt, css_classes=['flat', 'suggestion'])
            button.connect('clicked', lambda _, text=prompt: self.fill(text))
            self.suggestions.append(button)
        self.update_suggestions()

    def attachment_chip(self, name, block):
        chip = Gtk.Box(css_classes=['chip'])
        content = Gtk.Box(spacing=6)
        icon = Gtk.Image(icon_name=chip_icon(name, block), pixel_size=14)
        content.append(icon)
        content.append(Gtk.Label(label=name, max_width_chars=22, ellipsize=Pango.EllipsizeMode.END))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        preview = Gtk.Popover(child=Gtk.ScrolledWindow(child=box, propagate_natural_height=True,
            propagate_natural_width=True, max_content_width=410, max_content_height=330,
            hscrollbar_policy=Gtk.PolicyType.NEVER))
        # Focus a button on open so selectable labels don't replace the primary selection.
        header = Gtk.Box(spacing=6)
        heading = Gtk.Label(label=name, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                            xalign=0, hexpand=True, max_width_chars=40, css_classes=['heading'])
        header.append(heading)
        dismiss = Gtk.Button(icon_name='window-close-symbolic', css_classes=['flat', 'circular'],
                             valign=Gtk.Align.CENTER, tooltip_text='Close preview')
        dismiss.connect('clicked', lambda btn: btn.get_ancestor(Gtk.Popover).popdown())
        header.append(dismiss)
        box.append(header)
        # Some compositors briefly deactivate the launcher when mapping a popup.
        preview.connect('show', lambda *_: self.open_modal(preview))
        preview.connect('hide', lambda *_: self.dialog_closed(preview))
        preview.connect('destroy', lambda *_: self.close_modal(preview))
        if block['type'] == 'image':
            image_preview(icon, box, block)
        elif block['type'] == 'resource_link' or block.get('text', '').startswith(
                ('Attached folder path: ', 'Attached file path: ')):
            def inspect(*_):
                while box.get_last_child() != box.get_first_child():
                    box.remove(box.get_last_child())
                file_preview(box, block)
            preview.connect('show', inspect)
        else:
            box.append(preview_text(block.get('text', '')))
        chip.append(Gtk.MenuButton(child=content, popover=preview, has_frame=False,
                                   tooltip_text='Preview ' + name))
        close = Gtk.Button(icon_name='window-close-symbolic', css_classes=['flat', 'chip-close'],
                           focus_on_click=False, tooltip_text='Remove ' + name)
        close.connect('clicked', self.remove_item, (name, block))
        chip.append(close)
        return chip

    def draw_chips(self, added=False):
        if added:
            chip = self.attachment_chip(*self.items[-1])
            chip.add_css_class('pop')
            self.chips.append(chip)
        else:
            while child := self.chips.get_first_child():
                popover = child.get_first_child().get_popover()
                if popover is not None:
                    popover.popdown()
                    self.close_modal(popover)
                self.chips.remove(child)
            for item in self.items:
                self.chips.append(self.attachment_chip(*item))
        self.chips.set_visible(bool(self.items))
        self.draw_suggestions()
        self.draw_context()

    def remove_item(self, _, item):
        index = self.items.index(item)
        self.items.pop(index)
        chip = list(self.chips)[index]
        popover = chip.get_first_child().get_popover()
        if popover is not None:
            popover.popdown()
            self.close_modal(popover)
        self.chips.remove(chip)
        self.chips.set_visible(bool(self.items))
        self.draw_suggestions()
        self.draw_context()
        self.editor.grab_focus()

    def add_file(self, file):
        path = file.get_path()
        try:
            if not path:
                raise ValueError('Only local files can be attached')
            name, block = attachment(path)
            if block['type'] == 'image':
                block = ImageBlock(block, path)
            return self.attach(name, block)
        except (OSError, ValueError) as exc:
            self.notice(str(exc))

    def drop_files(self, target, files, x, y):
        return self.attach_files(files.get_files())

    def attach_files(self, files):
        before = len(self.items)
        for file in files:
            if len(self.items) >= 8:
                self.notice('Up to eight attachments per prompt')
                break
            self.add_file(file)
        return len(self.items) > before

    def choose_files(self):
        token = object()
        self.open_modal(token)
        generation = self.generation
        def chosen(dialog, result):
            try:
                if self.generation != generation:
                    return
                self.attach_files(dialog.open_multiple_finish(result))
            except GLib.Error as exc:
                if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                    self.notice(exc.message)
            finally:
                self.dialog_closed(token)
        Gtk.FileDialog(title='Attach files').open_multiple(self.window, None, chosen)

    def selection(self, clipboard=False):
        screen = self.window.get_display()
        clip = screen.get_clipboard() if clipboard else screen.get_primary_clipboard()
        generation = self.generation
        def read(source, result):
            if generation != self.generation:
                return
            try:
                text = source.read_text_finish(result)
                if not text:
                    self.notice('No selection available. Copy text and use /clipboard.')
                elif len(text) > 64000:
                    self.notice('Select fewer than 64,000 characters.')
                else:
                    name = 'Clipboard' if clipboard else 'Selection'
                    block = {'type': 'text', 'text': name + ':\n' + text}
                    if self.attach(f'{name} · {len(text)}', block):
                        self.catch_context('caught')
            except GLib.Error as exc:
                self.notice(exc.message)
        clip.read_text_async(None, read)

    def screenshot(self):
        if self.screenshot_pending:
            return
        self.screenshot_pending = True
        bus = self.get_dbus_connection()
        token = 'hermes' + uuid.uuid4().hex
        peer = bus.get_unique_name()[1:].replace('.', '_')
        path = f'/org/freedesktop/portal/desktop/request/{peer}/{token}'

        generation = self.generation
        def response(conn, sender, obj, iface, method, args):
            self.screenshot_pending = False
            bus.signal_unsubscribe(subscription)
            if generation != self.generation:
                return
            self.present_launcher()
            status, data = args.unpack()
            if status == 0 and 'uri' in data:
                if self.add_file(Gio.File.new_for_uri(data['uri'])):
                    self.catch_context('caught-img')
                    self.notice('Screenshot attached. Image understanding depends on your Hermes model.')
            elif status != 1:
                self.notice('Screenshot unavailable')

        def started(conn, result):
            try:
                conn.call_finish(result)
            except GLib.Error as exc:
                self.screenshot_pending = False
                bus.signal_unsubscribe(subscription)
                self.present_launcher()
                self.notice(exc.message)

        subscription = bus.signal_subscribe(PORTAL, 'org.freedesktop.portal.Request',
            'Response', path, None, Gio.DBusSignalFlags.NONE, response)
        self.window.hide()
        options = {'interactive': GLib.Variant('b', True), 'handle_token': GLib.Variant('s', token)}
        bus.call(PORTAL, '/org/freedesktop/portal/desktop', 'org.freedesktop.portal.Screenshot',
                 'Screenshot', GLib.Variant('(sa{sv})', ('', options)), None,
                 Gio.DBusCallFlags.NONE, 30000, None, started)

    def voice_start(self):
        if self.recording or self.capture:
            return
        tmp = tempfile.TemporaryDirectory()
        wav = str(Path(tmp.name) / 'voice.wav')
        try:
            proc = subprocess.Popen(['pw-record', '--format', 's16', '--rate', '16000', '--channels', '1', wav],
                                    stderr=subprocess.DEVNULL)
        except OSError:
            tmp.cleanup()
            self.notice('Install PipeWire tools for voice input.')
            return
        self.capture = (proc, tmp, wav, self.generation)
        self.recording = True
        self.update_pip()
        self.notice('Recording… Release Ctrl+Space or press Escape to discard.')
        self.mic.set_value(0)
        self.mic.show()
        self.mic_timer = GLib.timeout_add(100, self.voice_level)
        self.record_timer = GLib.timeout_add_seconds(60, self.voice_end)

    def voice_level(self):
        proc, _, wav, _ = self.capture
        if proc.poll() is not None:
            self.voice_end(discard=True)
            self.notice('Recording stopped. Check your microphone and PipeWire settings.')
            return False
        level = recording_level(wav)
        self.mic.set_value(level)
        if self.root.has_css_class('motion'):
            self.mark.get_child().level(level)
        return True

    def voice_end(self, discard=False, sync=False):
        if not self.recording:
            return
        self.recording = False
        self.update_pip()
        GLib.source_remove(self.record_timer)
        GLib.source_remove(self.mic_timer)
        self.mic.hide()
        proc, tmp, wav, generation = self.capture
        proc.send_signal(signal.SIGINT)
        self.notice('' if discard else 'Transcribing locally…')

        def work():
            try:
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                return '' if discard else transcribe(wav)
            finally:
                tmp.cleanup()

        if sync:
            self.capture = None
            work()
            return

        def finish(text, error=False):
            self.capture = None
            if not discard and self.generation == generation:
                self.notice(text if error else ('' if text else 'No speech detected'))
                if not error and text:
                    self.buffer.insert_at_cursor(text)
        background(work, finish, lambda reason: finish(reason, True))

    def bridge(self, method, params, callback):
        def reply(bus, result):
            try:
                data = bus.call_finish(result).unpack()
            except GLib.Error:
                if method == 'Pin':
                    self.notice('Pinned against focus loss' if self.pinned else 'Unpinned')
                elif method == 'Paste':
                    self.notice('Could not paste. The answer is on your clipboard.')
                else:
                    self.notice('Enable the Hermes Launcher GNOME extension for window context.')
                return
            callback(*data)
        self.get_dbus_connection().call('org.gnome.Shell', OBJECT, BRIDGE, method, params,
                                       None, Gio.DBusCallFlags.NONE, 4000, None, reply)

    def pin(self):
        self.pin_icon.set_active(not self.pinned)

    def set_pinned(self, active):
        self.pinned = active
        self.pin_icon.set_tooltip_text('Unpin (Ctrl+P)' if active else 'Pin window (Ctrl+P)')
        self.editor.grab_focus()
        self.bridge('Pin', GLib.Variant('(b)', (self.pinned,)), lambda: None)

    def context(self):
        generation = self.generation
        def received(target, title):
            if generation != self.generation:
                return
            if target:
                self.attach(title, {'type': 'text', 'text': 'Previous window: ' + title})
            else:
                self.notice('No previous window available')
        self.bridge('Context', None, received)

    def copy_answer(self):
        if self.last_answer:
            self.window.get_clipboard().set(self.last_answer)
            self.notice('Copied answer')
        else:
            self.notice('No completed answer yet')

    def paste_button(self, text):
        button = Gtk.Button(label='Paste…', visible=False, css_classes=['flat'], focus_on_click=False,
                            tooltip_text='Review and paste into the previous window')
        self.latest_paste = button
        button.connect('clicked', lambda _: self.replace(text))

        # Context issues a short-lived paste grant, so only request it on click.
        def available(bus, result):
            try:
                xml, = bus.call_finish(result).unpack()
            except GLib.Error:
                return
            if self.latest_paste is button and BRIDGE in xml:
                button.show()
        self.get_dbus_connection().call('org.gnome.Shell', OBJECT, 'org.freedesktop.DBus.Introspectable',
            'Introspect', None, GLib.VariantType.new('(s)'), Gio.DBusCallFlags.NO_AUTO_START,
            2000, None, available)
        return button

    def replace(self, text=None):
        if text is None:
            text = self.last_answer
        if not text:
            self.notice('No completed answer yet')
            return
        generation = self.generation
        def confirm(target, title):
            if self.generation != generation or self.modal or not self.window.is_active():
                return
            if not target:
                self.notice('Switch to the destination, select text and reopen Hermes.')
                return
            dialog = Adw.AlertDialog(heading='Paste into ' + title + '?', body=(
                'The clipboard will be replaced. This pastes into the focused field, '
                'replacing its current selection.'),
                body_use_markup=False, heading_use_markup=False)
            preview = Gtk.Label(label=text, selectable=True, wrap=True, wrap_mode=2,
                                max_width_chars=44, xalign=0)
            dialog.set_extra_child(Gtk.ScrolledWindow(child=preview,
                hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                max_content_height=200))
            dialog.add_response('cancel', 'Cancel')
            dialog.add_response('paste', 'Paste answer')
            dialog.set_default_response('cancel')
            dialog.set_close_response('cancel')
            def pasted(ok):
                if ok:
                    self.window.hide()
                else:
                    self.notice('Paste cancelled. Answer copied for manual paste.')

            def paste_when_focused(deadline):
                if generation != self.generation or not self.window.get_visible():
                    return False
                if not self.window.is_active():
                    if GLib.get_monotonic_time() < deadline:
                        return True
                    self.notice('Paste cancelled. Refocus Hermes and try again.')
                    return False
                self.window.get_clipboard().set(text)
                digest = GLib.compute_checksum_for_string(GLib.ChecksumType.SHA256, text, -1)
                self.bridge('Paste', GLib.Variant('(ss)', (target, digest)), pasted)
                return False

            def decided(_, response):
                if response == 'paste':
                    # A non-resizable launcher gets a separate modal window.
                    # The Shell bridge requires focus back on Hermes to paste.
                    GLib.timeout_add(40, paste_when_focused, GLib.get_monotonic_time() + 800000)

            dialog.connect('response', decided)
            dialog.connect('closed', lambda *_: self.dialog_closed(dialog))
            self.open_modal(dialog)
            dialog.present(self.window)
        self.bridge('Context', None, confirm)
