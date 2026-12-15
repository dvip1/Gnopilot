"""Desktop integrations for GNOME. Requests are made only on user action."""
from pathlib import Path
import signal
import subprocess
import tempfile
import threading
import uuid

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from actions import attachment, transcribe
from shortcuts import LOCAL, CAPTURES, SCHEMA, KEY, capture_path, capture_label

BRIDGE = 'io.github.HermesLauncher.Bridge'
OBJECT = '/io/github/HermesLauncher/Bridge'
PORTAL = 'org.freedesktop.portal.Desktop'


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
        self.modal = self.pinned = self.recording = False
        self.capture = None
        self.preferences_path = Path(GLib.get_user_config_dir()) / 'hermes-launcher/settings.ini'
        self.config = GLib.KeyFile()
        if self.preferences_path.exists():
            try:
                self.config.load_from_file(str(self.preferences_path), GLib.KeyFileFlags.NONE)
            except GLib.Error:
                pass
        self.style()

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
            self.update_motion()

        for field, title, default in [('notify', 'Notify when hidden', True),
                                      ('dismiss', 'Hide on focus loss', True),
                                      ('dark', 'Always use dark appearance', False),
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
                            ('pin', 'Pin window'), ('stop', 'Stop response'),
                            ('preferences', 'Preferences'), ('quit', 'Quit')]:
            local.add(Adw.ActionRow(title=title, subtitle=LOCAL[name][0]))
        self.modal = True
        prefs.connect('close-request', self.dialog_closed)
        prefs.present()

    def dialog_closed(self, *_):
        self.modal = False
        self.editor.grab_focus()
        return False

    def inform(self, title):
        if not self.window.get_visible() and self.get_setting('notify'):
            note = Gio.Notification.new(title)
            note.set_default_action('app.show')
            self.send_notification('hermes-turn', note)

    def attach(self, name, block):
        if any(item == block for _, item in self.items):
            return
        if len(self.items) >= 8:
            self.notice('Up to eight attachments per prompt')
            return
        self.items.append((name, block))
        self.draw_chips(added=True)
        return True

    def draw_chips(self, added=False):
        while child := self.chips.get_first_child():
            self.chips.remove(child)
        for name, block in self.items:
            content = Gtk.Box(spacing=6)
            content.append(Gtk.Image(icon_name=chip_icon(name, block), pixel_size=14))
            content.append(Gtk.Label(label=name, max_width_chars=22, ellipsize=3))
            content.append(Gtk.Image(icon_name='window-close-symbolic', pixel_size=12,
                                     css_classes=['chip-close']))
            tip = 'Image' if block.get('type') == 'image' else (block.get('uri') or block.get('text', ''))[:600]
            btn = Gtk.Button(child=content, css_classes=['chip', 'flat'], focus_on_click=False,
                             tooltip_text=tip + '\n\nClick to remove')
            btn.connect('clicked', self.remove_item, (name, block))
            self.chips.append(btn)
        if added:
            self.chips.get_last_child().add_css_class('pop')
        self.chips.set_visible(bool(self.items))

    def remove_item(self, _, item):
        self.items.remove(item)
        self.draw_chips()
        self.editor.grab_focus()

    def add_file(self, file):
        path = file.get_path()
        try:
            if not path:
                raise ValueError('Only local files can be attached')
            return self.attach(*attachment(path))
        except (OSError, ValueError) as exc:
            self.notice(str(exc))

    def drop_files(self, target, files, x, y):
        for file in files.get_files():
            self.add_file(file)
        return True

    def choose_files(self):
        self.modal = True
        generation = self.generation
        def chosen(dialog, result):
            try:
                if self.generation != generation:
                    return
                for file in dialog.open_multiple_finish(result):
                    self.add_file(file)
            except GLib.Error as exc:
                if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                    self.notice(exc.message)
            finally:
                self.dialog_closed()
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
                    self.attach(f'{name} · {len(text)}', {'type': 'text', 'text': name + ':\n' + text})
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
        self.mark.set_icon_name('audio-input-microphone-symbolic')
        self.mark.add_css_class('recording')
        self.notice('Recording… Release Ctrl+Space or press Escape to discard.')
        self.record_timer = GLib.timeout_add_seconds(60, self.voice_end)

    def voice_end(self, discard=False):
        if not self.recording:
            return
        self.recording = False
        self.mark.remove_css_class('recording')
        self.mark.set_icon_name('star-new-symbolic')
        GLib.source_remove(self.record_timer)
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
        self.pinned = not self.pinned
        self.pin_icon.set_visible(self.pinned)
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

    def replace(self):
        if not self.last_answer:
            self.notice('No completed answer yet')
            return
        generation = self.generation
        text = self.last_answer
        def confirm(target, title):
            if self.generation != generation:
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
            def decided(_, response):
                if response == 'paste':
                    self.window.get_clipboard().set(text)
                    def pasted(ok):
                        if ok:
                            self.window.hide()
                        else:
                            self.notice('Paste cancelled. Answer copied for manual paste.')
                    self.bridge('Paste', GLib.Variant('(ss)', (target, GLib.compute_checksum_for_string(
                        GLib.ChecksumType.SHA256, text, -1))), pasted)
            dialog.connect('response', decided)
            dialog.present(self.window)
        self.bridge('Context', None, confirm)
