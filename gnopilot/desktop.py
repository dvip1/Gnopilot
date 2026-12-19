"""Desktop integrations for GNOME. Requests are made only on user action."""
from array import array
import base64
import mimetypes
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import threading
import uuid

from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango

from .actions import attachment, transcribe
from .answers import CopyButton, export_file
from .const import VOICE_SAMPLE_RATE
from .preferences import Preferences
from .settings import Settings, settings_path
from .shortcuts import shortcuts_dialog
from .theme import Themes

BRIDGE = 'io.github.Gnopilot.Bridge'
OBJECT = '/io/github/Gnopilot/Bridge'
LEGACY_BRIDGE = 'io.github.HermesLauncher.Bridge'
LEGACY_OBJECT = '/io/github/HermesLauncher/Bridge'
PORTAL = 'org.freedesktop.portal.Desktop'



def attachment_path(block):
    if block['type'] == 'resource_link':
        path = Gio.File.new_for_uri(block['uri']).get_path()
    elif block.get('text', '').startswith(('Attached folder path: ', 'Attached file path: ')):
        path = block['text'].partition(': ')[2]
    else:
        path = getattr(block, 'path', None)
    return Path(path) if path else None


def clipboard_formats(clip):
    formats = clip.get_formats()
    types = formats.get_mime_types()
    has_text = formats.contain_gtype(str) or any(t.startswith('text/plain') for t in types)
    has_image = formats.contain_gtype(Gdk.Texture) or any(t.startswith('image/') for t in types)
    return has_text, has_image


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
    path = attachment_path(block)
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


def keycap(text):
    return Gtk.Label(label=text, css_classes=["keycap", "dim-label"], valign=Gtk.Align.CENTER)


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
        self.mic_timer = self.record_timer = None
        self.preferences_path = settings_path()
        self.settings = Settings.load(self.preferences_path)
        self.themes = None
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

    def style(self):
        """Apply the light or dark choice and the app theme to every Gnopilot window."""
        if self.themes is None:
            display = Gdk.Display.get_default()
            if display is None:
                return
            self.themes = Themes(display)
        self.themes.apply(self.settings.appearance.style, self.settings.appearance.theme)

    def protected(self, app_name):
        """Whether to refuse direct paste into this app. Advisory: older Shell extensions
        report only a window class."""
        name = app_name.casefold()
        return any(word in name for word in self.settings.capture.protected_apps)

    def preferences(self, page=None):
        if not self.window:
            return
        if not self.window.get_visible() and hasattr(self, 'present_launcher'):
            self.present_launcher()
        visible = self.window.get_visible_dialog()
        if isinstance(visible, Preferences):
            if page:
                visible.stack.set_visible_child_name(page)
            return
        if visible is not None:
            return
        dialog = Preferences(self)
        if page:
            dialog.stack.set_visible_child_name(page)
        dialog.present(self.window)

    def show_shortcuts(self):
        if not self.window:
            return
        if not self.window.get_visible() and hasattr(self, 'present_launcher'):
            self.present_launcher()
        if self.window.get_visible_dialog() is not None:
            return
        dialog = shortcuts_dialog()
        self.open_modal(dialog)
        dialog.connect('closed', self.dialog_closed)
        dialog.present(self.window)

    def save_settings(self, failure='Could not save preferences. Changes apply this session only.'):
        """Write settings.ini. On failure, say so once unless the caller reports it itself."""
        try:
            self.settings.save(self.preferences_path)
            return True
        except OSError:
            if failure:
                self.notice(failure)
            return False

    def dialog_closed(self, token=None):
        self.close_modal(token)
        if not self.modal:
            self.editor.grab_focus()
        return False

    def inform(self, title, state):
        if not self.window.get_visible() and self.settings.general.notify:
            note = Gio.Notification.new(title)
            icon = Path(__file__).resolve().parents[1] / 'icons/hicolor/scalable/status' / f'hermes-pip-{state}.svg'
            note.set_icon(Gio.FileIcon.new(Gio.File.new_for_path(str(icon))))
            note.set_default_action('app.show')
            self.send_notification('gnopilot-turn', note)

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

    def offer_action(self, message, label, action, secondary=None):
        """A notice with one action, and optionally a second that keeps the notice (like Copy link)."""
        self.notice(message)
        if getattr(self, 'notice_timer', None) is not None:
            GLib.source_remove(self.notice_timer)
            self.notice_timer = None
        generation = self.generation
        def run(_):
            self.notice('')
            if generation == self.generation:
                action()
        self.dismiss_offer()
        self.offer_button.set_label(label)
        self.offer_handler = self.offer_button.connect('clicked', run)
        self.offer_button.set_visible(True)
        if secondary:
            title, extra = secondary

            def again(button):
                if generation != self.generation:
                    return
                extra()
                # Say it worked on the button itself; a new notice would dismiss the offer.
                button.set_label('Copied' if title.startswith('Copy') else title)
            self.offer_extra.set_label(title)
            self.offer_extra_handler = self.offer_extra.connect('clicked', again)
            self.offer_extra.set_visible(True)
        if hasattr(self.offer_button, 'announce'):
            self.offer_button.announce(f'{message} {label}', Gtk.AccessibleAnnouncementPriority.MEDIUM)
        self.resize_thread()

    def dismiss_offer(self, *_):
        if self.offer_handler is not None:
            self.offer_button.disconnect(self.offer_handler)
            self.offer_handler = None
            self.offer_button.set_visible(False)
        if self.offer_extra_handler is not None:
            self.offer_extra.disconnect(self.offer_extra_handler)
            self.offer_extra_handler = None
            self.offer_extra.set_visible(False)

    def init_attachment_tools(self, root):
        offers = Gtk.Box(spacing=4, halign=Gtk.Align.START, margin_start=12)
        self.offer_button = Gtk.Button(visible=False, css_classes=['flat'])
        self.offer_extra = Gtk.Button(visible=False, css_classes=['flat'])
        offers.append(self.offer_button)
        offers.append(self.offer_extra)
        self.offer_handler = self.offer_extra_handler = None
        root.insert_child_after(offers, self.note)
        self.note.connect('notify::label', self.dismiss_offer)
        self.note.connect('notify::visible', self.dismiss_offer)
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
        elif any(block.get('text', '').startswith('Attached folder path: ') for _, block in self.items):
            choices = [('Summarize folder', 'Summarize the contents of the attached folder.')]
        elif any(attachment_path(block) for _, block in self.items):
            choices = [('Summarize', 'Summarize the attached files.'),
                       ('Explain', 'Explain the attached files.'),
                       ('Review', 'Review the attached files.')]
        else:
            choices = []
        for title, prompt in choices:
            button = Gtk.Button(label=title, tooltip_text=prompt, css_classes=['suggestion'])
            button.connect('clicked', lambda _, text=prompt: self.fill(text))
            self.suggestions.append(button)
        self.update_suggestions()

    def attachment_chip(self, name, block):
        chip = Gtk.Box(css_classes=['chip'])
        content = Gtk.Box(spacing=6)
        icon = Gtk.Image(icon_name=chip_icon(name, block), pixel_size=14)
        content.append(icon)
        content.append(Gtk.Label(label=name, max_width_chars=22, ellipsize=Pango.EllipsizeMode.END))
        if block['type'] == 'image':
            chip.image_warning = Gtk.Label(label='Unsupported', visible=False,
                css_classes=['warning', 'caption'], tooltip_text='Remove the image or choose an agent that supports images.')
            content.append(chip.image_warning)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        preview = Gtk.Popover(child=outer)
        # Focus a button on open so selectable labels don't replace the primary selection.
        header = Gtk.Box(spacing=6)
        heading = Gtk.Label(label=name, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                            xalign=0, hexpand=True, max_width_chars=40, css_classes=['heading'])
        header.append(heading)
        dismiss = Gtk.Button(icon_name='window-close-symbolic', css_classes=['flat', 'circular'],
                             valign=Gtk.Align.CENTER, tooltip_text='Close preview')
        dismiss.connect('clicked', lambda btn: btn.get_ancestor(Gtk.Popover).popdown())
        header.append(dismiss)
        outer.append(header)
        outer.append(Gtk.ScrolledWindow(child=box, propagate_natural_height=True,
            propagate_natural_width=True, max_content_width=410, max_content_height=330,
            hscrollbar_policy=Gtk.PolicyType.NEVER))
        footer = Gtk.Box(spacing=6)
        outer.append(footer)
        # Some compositors briefly deactivate the launcher when mapping a popup.
        preview.connect('show', self.open_modal)
        preview.connect('hide', self.dialog_closed)
        preview.connect('destroy', self.close_modal)
        if block['type'] == 'image':
            image_preview(icon, box, block)
        elif attachment_path(block):
            def inspect(*_):
                while child := box.get_last_child():
                    box.remove(child)
                file_preview(box, block)
            preview.connect('show', inspect)
        else:
            box.append(preview_text(block.get('text', '')))
            text = block.get('text', '')
            if text.startswith(('Selection:', 'Clipboard:')):
                text = text.partition(':')[2].removeprefix('\n')
            footer.append(CopyButton('Copy text', lambda t=text: t))
        if path := attachment_path(block):
            self.file_actions(footer.append, path)
        remove = Gtk.Button(label='Remove')
        remove.connect('clicked', self.remove_item, (name, block))
        footer.append(remove)
        chip.append(Gtk.MenuButton(child=content, popover=preview, has_frame=False,
                                   tooltip_text='Preview ' + name))
        close = Gtk.Button(icon_name='window-close-symbolic', css_classes=['flat', 'chip-close'],
                           focus_on_click=False, tooltip_text='Remove ' + name)
        close.connect('clicked', self.remove_item, (name, block))
        chip.append(close)
        return chip

    def attachment_row_actions(self, row, name, block, draft):
        if draft:
            button = Gtk.Button(icon_name='window-close-symbolic', css_classes=['flat'],
                                valign=Gtk.Align.CENTER, tooltip_text='Remove ' + name)
            button.connect('clicked', self.remove_item, (name, block))
            row.add_suffix(button)
        elif path := attachment_path(block):
            self.file_actions(row.add_suffix, path)

    def file_actions(self, append, path):
        if export_file(str(path)) == path:
            button = Gtk.Button(label='Open', valign=Gtk.Align.CENTER)
            button.connect('clicked', self.open_mentioned, path)
            append(button)
        folder = path if path.is_dir() else path.parent
        if folder.is_dir():
            append(self.folder_button(folder))

    def folder_button(self, folder):
        button = Gtk.Button(icon_name='folder-open-symbolic', tooltip_text='Open folder',
                            valign=Gtk.Align.CENTER)
        def open_folder(btn):
            if not folder.is_dir():
                self.notice('Folder unavailable.')
                return
            try:
                Gio.AppInfo.launch_default_for_uri(folder.as_uri(),
                                                   btn.get_display().get_app_launch_context())
            except GLib.Error as exc:
                self.notice(exc.message)
        button.connect('clicked', open_folder)
        return button

    def add_folder_action(self, row, folder):
        row.add_suffix(self.folder_button(folder))

    def refresh_attachment_support(self):
        for chip in self.chips:
            if hasattr(chip, 'image_warning'):
                chip.image_warning.set_visible(self.backend.initialized and not self.backend.status.image)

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
        self.refresh_attachment_support()
        self.chips.set_visible(bool(self.items))
        self.draw_suggestions()
        self.draw_context()

    def remove_item(self, _, item):
        if item not in self.items:
            return
        index = self.items.index(item)
        self.items.pop(index)
        chips = list(self.chips)
        if index < len(chips):
            chip = chips[index]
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

    def paste_clipboard(self, editor):
        clip = self.window.get_display().get_clipboard()
        text, image = clipboard_formats(clip)
        if image and not text:
            editor.stop_emission_by_name('paste-clipboard')
            self.read_image(clip)

    def read_image(self, clip):
        generation = self.generation
        def read(source, result):
            if generation != self.generation:
                return
            try:
                texture = source.read_texture_finish(result)
                if texture:
                    self.attach_texture(texture)
                else:
                    self.notice('Clipboard image is unavailable.')
            except GLib.Error as exc:
                self.notice(exc.message)
        clip.read_texture_async(None, read)

    def attach_texture(self, texture):
        png = texture.save_to_png_bytes()
        if png.get_size() > 4 * 1024 * 1024:
            self.notice('Choose an image up to 4 MiB')
            return
        block = ImageBlock({'type': 'image', 'mimeType': 'image/png',
                            'data': base64.b64encode(png.get_data()).decode('ascii')}, None)
        if self.attach('Clipboard image', block):
            self.catch_context('caught-img')

    def save_selection(self, text):
        generation = self.generation
        dialog = Gtk.FileDialog(title='Save and attach text', initial_name='selection.txt')
        self.open_modal(dialog)

        def selected(dialog, result):
            try:
                if generation != self.generation:
                    return
                file = dialog.save_finish(result)
                path = file.get_path()
                if not path or not path.lower().endswith('.txt'):
                    self.notice('Choose a new local .txt file.')
                    return
                def save():
                    try:
                        with open(path, 'x', encoding='utf-8',
                                  opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
                            stream.write(text)
                    except FileExistsError:
                        raise OSError('Choose a new file name that does not already exist.') from None
                    return file
                def saved(file):
                    if generation == self.generation and self.add_file(file):
                        self.catch_context('caught')
                def failed(reason):
                    if generation == self.generation:
                        self.notice(reason)
                background(save, saved, failed)
            except GLib.Error as exc:
                if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                    self.notice(exc.message)
            finally:
                self.dialog_closed(dialog)

        dialog.save(self.window, None, selected)

    def selection(self, clipboard=False):
        screen = self.window.get_display()
        clip = screen.get_clipboard() if clipboard else screen.get_primary_clipboard()
        generation = self.generation
        def read(source, result):
            if generation != self.generation:
                return
            try:
                text = source.read_text_finish(result)
            except GLib.Error:
                text = None
            if not text:
                if not clipboard:
                    self.offer_action('No selection available.', 'Attach clipboard',
                                      lambda: self.selection(True))
                elif clipboard_formats(source)[1]:
                    self.read_image(source)
                else:
                    self.notice('Clipboard has no text or image.')
            elif len(text) > 64000:
                self.offer_action('Over 64,000 characters. Save a local copy to attach.',
                                  'Save and attach file…', lambda: self.save_selection(text))
            else:
                name = 'Clipboard' if clipboard else 'Selection'
                block = {'type': 'text', 'text': name + ':\n' + text}
                if self.attach(f'{name} · {len(text)}', block):
                    self.catch_context('caught')
        clip.read_text_async(None, read)

    def screenshot(self):
        if self.screenshot_pending:
            return
        bus = self.get_dbus_connection()
        unique = bus.get_unique_name() if bus is not None else None
        if not unique:
            self.notice('Screenshot unavailable without a D-Bus session.')
            return
        self.screenshot_pending = True
        token = 'hermes' + uuid.uuid4().hex
        peer = unique[1:].replace('.', '_')
        path = f'/org/freedesktop/portal/desktop/request/{peer}/{token}'

        generation = self.generation
        sub_id = [0]
        owner_id = [0]
        timeout_id = [0]

        def finish(restore=True, message=None):
            if not self.screenshot_pending:
                return False
            self.screenshot_pending = False
            if sub_id[0]:
                bus.signal_unsubscribe(sub_id[0])
                sub_id[0] = 0
            if owner_id[0]:
                bus.signal_unsubscribe(owner_id[0])
                owner_id[0] = 0
            if timeout_id[0]:
                GLib.source_remove(timeout_id[0])
                timeout_id[0] = 0
            if restore and generation == self.generation:
                self.present_launcher()
                if message:
                    self.notice(message)
            return False

        def response(conn, sender, obj, iface, method, args):
            if not self.screenshot_pending:
                return
            finish(restore=False)
            if generation != self.generation:
                return
            self.present_launcher()
            status, data = args.unpack()
            if status == 0 and 'uri' in data:
                if self.add_file(Gio.File.new_for_uri(data['uri'])):
                    self.catch_context('caught-img')
                    self.notice('Screenshot attached. Image support depends on the selected agent.')
            elif status != 1:
                self.notice('Screenshot unavailable')

        def portal_changed(conn, sender, obj, iface, method, args):
            name, _old, new = args.unpack()
            if name == PORTAL and not new:
                finish(restore=True, message='Screenshot cancelled (desktop portal stopped).')

        def started(conn, result):
            try:
                returned = conn.call_finish(result)
                handle = returned.unpack()[0] if returned and returned.n_children() else ''
                if handle and handle != path and self.screenshot_pending:
                    if sub_id[0]:
                        bus.signal_unsubscribe(sub_id[0])
                    sub_id[0] = bus.signal_subscribe(PORTAL, 'org.freedesktop.portal.Request',
                        'Response', handle, None, Gio.DBusSignalFlags.NONE, response)
            except GLib.Error as exc:
                finish(restore=True, message=exc.message)

        sub_id[0] = bus.signal_subscribe(PORTAL, 'org.freedesktop.portal.Request',
            'Response', path, None, Gio.DBusSignalFlags.NONE, response)
        owner_id[0] = bus.signal_subscribe('org.freedesktop.DBus', 'org.freedesktop.DBus',
            'NameOwnerChanged', '/org/freedesktop/DBus', PORTAL,
            Gio.DBusSignalFlags.NONE, portal_changed)
        timeout_id[0] = GLib.timeout_add_seconds(
            120, lambda: finish(restore=True, message='Screenshot timed out.'))
        self.window.hide()
        options = {'interactive': GLib.Variant('b', True), 'handle_token': GLib.Variant('s', token)}
        bus.call(PORTAL, '/org/freedesktop/portal/desktop', 'org.freedesktop.portal.Screenshot',
                 'Screenshot', GLib.Variant('(sa{sv})', ('', options)), None,
                 Gio.DBusCallFlags.NONE, 30000, None, started)

    def voice_start(self, hold=False):
        if self.recording or self.capture:
            return
        tmp = tempfile.TemporaryDirectory()
        wav = str(Path(tmp.name) / 'voice.wav')
        try:
            proc = subprocess.Popen(['pw-record', '--format', 's16', '--rate', str(VOICE_SAMPLE_RATE),
                                     '--channels', '1', wav],
                                    stderr=subprocess.DEVNULL)
        except OSError:
            tmp.cleanup()
            self.notice('Install PipeWire tools for voice input.')
            return
        self.capture = (proc, tmp, wav, self.generation)
        self.recording = True
        self.voice_hold = hold
        self.update_pip()
        self.notice('Recording… Release Ctrl+Space or press Escape to discard.' if hold
                    else 'Listening… Click the microphone again to finish, or press Esc to discard.')
        self.mic.set_value(0)
        self.mic.show()
        self.mic_timer = GLib.timeout_add(100, self.voice_level)
        self.record_timer = GLib.timeout_add_seconds(self.settings.voice.max_seconds, self.voice_timeout)

    def voice_timeout(self):
        self.record_timer = None
        self.voice_end()
        return False

    def voice_level(self):
        proc, _, wav, _ = self.capture
        if proc.poll() is not None:
            self.mic_timer = None
            self.voice_end(discard=True)
            self.notice('Recording stopped. Check your microphone and PipeWire settings.')
            return False
        level = recording_level(wav)
        self.mic.set_value(level)
        if self.root.has_css_class('motion'):
            self.mark.get_child().level(level)
        return True

    def voice_end(self, discard=False, sync=False):
        self.voice_hold = False
        if not self.recording:
            if sync and self.capture:
                proc, tmp, _, _ = self.capture
                self.capture = None
                try:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=2)
                except OSError:
                    pass
                try:
                    tmp.cleanup()
                except OSError:
                    pass
            return
        self.recording = False
        self.update_pip()
        if self.record_timer is not None:
            GLib.source_remove(self.record_timer)
            self.record_timer = None
        if self.mic_timer is not None:
            GLib.source_remove(self.mic_timer)
            self.mic_timer = None
        self.mic.hide()
        proc, tmp, wav, generation = self.capture
        proc.send_signal(signal.SIGINT)
        voice = self.settings.voice.model_copy()
        hosted = voice.engine == 'hosted'
        self.notice('' if discard else 'Transcribing with your service…' if hosted else 'Transcribing locally…')

        def work():
            try:
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                return '' if discard else transcribe(wav, voice)
            finally:
                try:
                    tmp.cleanup()
                except OSError:
                    pass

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

    def bridge(self, method, params, callback, *, quiet=False):
        bus = self.get_dbus_connection()
        if bus is None:
            if not quiet and method != 'Pin':
                self.notice('Enable the Gnopilot GNOME extension for window context.')
            return

        def should_fallback(err):
            remote = Gio.DBusError.get_remote_error(err) if Gio.DBusError.is_remote_error(err) else ''
            return remote in (
                'org.freedesktop.DBus.Error.UnknownMethod',
                'org.freedesktop.DBus.Error.UnknownObject',
                'org.freedesktop.DBus.Error.UnknownInterface',
                'org.freedesktop.DBus.Error.ServiceUnknown',
                'org.freedesktop.DBus.Error.NameHasNoOwner',
            )

        def call_endpoint(obj, iface, fallback):
            def reply(conn, result):
                try:
                    data = conn.call_finish(result).unpack()
                except GLib.Error as err:
                    if fallback and should_fallback(err):
                        call_endpoint(LEGACY_OBJECT, LEGACY_BRIDGE, False)
                        return
                    if quiet:
                        return
                    if method == 'Pin':
                        self.notice('Pinned against focus loss' if self.pinned else 'Unpinned')
                    elif method == 'Paste':
                        self.notice('Could not paste. The answer is on your clipboard.')
                    else:
                        self.notice('Enable the Gnopilot GNOME extension for window context.')
                    return
                callback(*data)
            bus.call('org.gnome.Shell', obj, iface, method, params,
                     None, Gio.DBusCallFlags.NO_AUTO_START, 4000, None, reply)
        call_endpoint(OBJECT, BRIDGE, True)

    def pin(self):
        if getattr(self, 'app_mode', False):
            return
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
        bus = self.get_dbus_connection()
        if bus is None:
            return button

        # Context issues a short-lived paste grant, so only request it on click.
        def check(obj, iface, fallback):
            def available(conn, result):
                try:
                    xml, = conn.call_finish(result).unpack()
                except GLib.Error:
                    if fallback:
                        check(LEGACY_OBJECT, LEGACY_BRIDGE, False)
                    return
                if self.latest_paste is button and iface in xml:
                    button.show()
                elif fallback:
                    check(LEGACY_OBJECT, LEGACY_BRIDGE, False)
            bus.call('org.gnome.Shell', obj, 'org.freedesktop.DBus.Introspectable',
                'Introspect', None, GLib.VariantType.new('(s)'), Gio.DBusCallFlags.NO_AUTO_START,
                2000, None, available)
        check(OBJECT, BRIDGE, True)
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
            if target == 'blocked' or self.protected(title):
                def copy():
                    self.window.get_clipboard().set(text)
                    self.notice('Copied answer')
                self.offer_action('Direct paste is disabled for this app.', 'Copy answer', copy)
                return
            dialog = Adw.AlertDialog(heading='Paste into ' + title + '?', body=(
                f'{len(text):,} characters · {len(text.splitlines()):,} lines\n'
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
                    self.notice('Could not paste automatically. The answer is on your clipboard.')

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
