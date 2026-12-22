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
import weakref

from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango

from .actions import attachment, transcribe
from .answers import CopyButton, export_file
from . import desktops, doctor
from .const import COMPACT_MIN_HEIGHT, VOICE_SAMPLE_RATE
from .preferences import Preferences
from .settings import Settings, settings_path
from .shortcuts import LOCAL, action_tip, shortcuts_dialog
from .tabs import bound, in_front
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


def preview_text(text, *styles, max_chars=48):
    return Gtk.Label(label=text, selectable=True, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                     xalign=0, max_width_chars=max_chars, css_classes=list(styles))


# Pasted or clipboard text above either limit collapses into an attachment instead of flooding
# the editor. The thresholds are deliberately low enough that multi-file paste dumps and long
# single-line strings become cards, while ordinary paragraphs and snippets stay editable.
PASTE_LINE_LIMIT = 12
PASTE_CHAR_LIMIT = 1200
# A review popover shows at most this much of a blob (hard-wrapped, see wrap_preview) so
# Pango never lays out one multi-kilobyte line; the attachment still carries the full text.
PREVIEW_CHAR_LIMIT = 6000
PREVIEW_LINE_WIDTH = 120


class TextBlock(dict):
    """Long pasted text kept out of the editor. JSON serialization sends only the ACP fields."""
    def __init__(self, block, content, prefix=''):
        super().__init__(block)
        self.content = content
        self.prefix = prefix


def long_text(text):
    return len(text) > PASTE_CHAR_LIMIT or len(text.splitlines()) > PASTE_LINE_LIMIT


def pasted_name(text, label='Pasted text'):
    lines = len(text.splitlines())
    if lines > 1:
        return f'{label} · {lines:,} lines'
    return f'{label} · {len(text):,} chars'


def blob_content(block):
    """The pasted text a blob card displays, without a Selection:/Clipboard: protocol prefix."""
    if hasattr(block, 'content'):
        return block.content
    text = block.get('text', '')
    if text.startswith(('Selection:', 'Clipboard:')):
        return text.partition(':')[2].removeprefix('\n')
    return text


def is_text_blob(name, block):
    if block.get('type') != 'text':
        return False
    if isinstance(block, TextBlock):
        return True
    text = block.get('text', '')
    if text.startswith(('Attached file path: ', 'Attached folder path: ', 'Previous window:')):
        return False
    if text.startswith(('Selection:', 'Clipboard:')):
        return long_text(blob_content(block))
    return long_text(text)


def preview_rows(text, count=2, width=64):
    """First non-empty lines truncated to width, inspecting only the lines needed."""
    rows = []
    start, length = 0, len(text)
    while len(rows) < count and start <= length:
        end = text.find('\n', start)
        if end < 0:
            end = length
        line = text[start:end].rstrip('\r').rstrip()
        start = end + 1
        if not rows and not line.strip():
            if end >= length:
                break
            continue
        rows.append(line if len(line) <= width else line[:width - 1] + '…')
        if end >= length:
            break
    return rows


def preview_lines(text, count=2, width=64):
    return '\n'.join(preview_rows(text, count, width))


def middle_ellipsis(text, limit=44):
    if len(text) <= limit:
        return text
    head = (limit - 1) // 2
    return text[:head] + '…' + text[-(limit - 1 - head):]


def wrap_preview(text, width=PREVIEW_LINE_WIDTH):
    """Hard-wrap long lines so a wrapping Gtk.Label lays out in linear rather than quadratic time."""
    lines = []
    for line in text.split('\n'):
        if len(line) <= width:
            lines.append(line)
        else:
            lines.extend(line[i:i + width] for i in range(0, len(line), width))
    return '\n'.join(lines)


def text_stats(text):
    lines = len(text.splitlines())
    chars = len(text)
    size = GLib.format_size(len(text.encode('utf-8', 'replace')))
    parts = [f'{lines:,} lines'] if lines > 1 else []
    parts.append(f'{chars:,} chars')
    parts.append(size)
    return ' · '.join(parts)


def blob_chip_meta(block):
    content = blob_content(block)
    chars = len(content)
    size = GLib.format_size(len(content.encode('utf-8', 'replace')))
    lines = len(content.splitlines())
    return f'{chars:,} chars · {size}' if lines > 1 else size


def mime_label(mime):
    return {'image/png': 'PNG', 'image/jpeg': 'JPEG', 'image/webp': 'WebP',
            'image/gif': 'GIF'}.get(mime, mime or 'Image')


def image_bytes(block):
    data = block.get('data', '') or ''
    return max(0, len(data) * 3 // 4 - (len(data) - len(data.rstrip('='))))


def home_path(path):
    text = str(path)
    root = str(Path.home())
    return '~' + text[len(root):] if text == root or text.startswith(root + '/') else text


def attachment_meta(name, block):
    """One short line of type and size metadata for a chip or card."""
    if block.get('type') == 'image':
        return f"{mime_label(block.get('mimeType'))} · {GLib.format_size(image_bytes(block))}"
    if is_text_blob(name, block):
        return text_stats(blob_content(block))
    path = attachment_path(block)
    if path is not None:
        try:
            if path.is_dir():
                return 'Folder · path only'
            kind = mimetypes.guess_type(path.name)[0] or 'File'
            return f'{kind} · {GLib.format_size(path.stat().st_size)}'
        except OSError:
            return 'File unavailable'
    text = block.get('text', '')
    if text.startswith('Previous window:'):
        return 'Previous window'
    if text.startswith(('Selection:', 'Clipboard:')):
        return f'Text · {len(blob_content(block)):,} chars'
    return 'Text'


def attachment_summary_rows(name, block):
    """At most two short lines for the In this chat panel; each line stays single-line."""
    if block.get('type') == 'image':
        meta = attachment_meta(name, block)
        path = getattr(block, 'path', None)
        return [meta, middle_ellipsis(home_path(path), 44) if path else 'Pasted from clipboard']
    if is_text_blob(name, block):
        content = blob_content(block)
        lines = len(content.splitlines())
        size = GLib.format_size(len(content.encode('utf-8', 'replace')))
        meta = (f'{lines:,} lines · {size}' if lines > 1
                else f'{len(content):,} chars · {size}')
        preview = preview_lines(content, 1, 44)
        return [meta, preview] if preview else [meta]
    path = attachment_path(block)
    if path is not None:
        try:
            if path.is_dir():
                return ['Folder · path only', middle_ellipsis(home_path(path), 44)]
            kind = mimetypes.guess_type(path.name)[0] or 'File'
            size = GLib.format_size(path.stat().st_size)
            mode = 'Resource link' if block['type'] == 'resource_link' else 'Path only'
            return [f'{kind} · {size} · {mode}', middle_ellipsis(home_path(path), 44)]
        except OSError:
            return ['File unavailable', middle_ellipsis(home_path(path), 44)]
    text = block.get('text', '')
    if text.startswith(('Selection:', 'Clipboard:')):
        content = blob_content(block)
        preview = middle_ellipsis(' '.join(content.split()), 44)
        return [f'Text · {len(content):,} chars', preview] if preview else [f'Text · {len(content):,} chars']
    if text.startswith('Previous window:'):
        return [middle_ellipsis(text.partition(':')[2].strip(), 44)]
    preview = middle_ellipsis(' '.join(text.split()), 44)
    return [preview] if preview else []


def attachment_summary(name, block):
    """The compact description used in the In this chat panel."""
    return '\n'.join(attachment_summary_rows(name, block))


def attachment_row_body(name, block):
    """Custom ActionRow child with one-line ellipsized labels (GTK wraps subtitles unbounded)."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, valign=Gtk.Align.CENTER,
                  hexpand=True)
    box.append(Gtk.Label(label=name, xalign=0, single_line_mode=True,
                         ellipsize=Pango.EllipsizeMode.END, css_classes=['title']))
    for line in attachment_summary_rows(name, block)[:2]:
        box.append(Gtk.Label(label=line, xalign=0, single_line_mode=True,
                             ellipsize=Pango.EllipsizeMode.END, css_classes=['subtitle']))
    return box


def copyable_text(block):
    text = block.get('text', '')
    if is_text_blob('', block) or text.startswith(('Selection:', 'Clipboard:')):
        return blob_content(block)
    return text


def image_texture_async(block, callback, width, height):
    try:
        data = base64.b64decode(block['data'])
    except (KeyError, ValueError):
        callback(None)
        return
    stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))

    def loaded(_, result):
        try:
            pixels = GdkPixbuf.Pixbuf.new_from_stream_finish(result)
        except GLib.Error:
            callback(None)
            return
        callback(Gdk.Texture.new_for_pixbuf(pixels))

    GdkPixbuf.Pixbuf.new_from_stream_at_scale_async(stream, width, height, True, None, loaded)


def image_preview(box, block):
    data = base64.b64decode(block['data'])
    box.append(preview_text(f"{mime_label(block.get('mimeType'))} · {GLib.format_size(len(data))}",
                            'caption', 'dim-label'))
    if path := getattr(block, 'path', None):
        box.append(preview_text(path, 'caption'))
    loading = preview_text('Loading preview…', 'caption', 'dim-label')
    box.append(loading)

    def loaded(texture):
        if texture is None:
            loading.set_label('Image preview unavailable')
            return
        if loading.get_parent() is box:
            box.remove(loading)
        picture = Gtk.Picture.new_for_paintable(texture)
        picture.set_alternative_text('Attached image')
        picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        picture.add_css_class('preview-picture')
        picture._texture = texture
        box.append(picture)

    image_texture_async(block, loaded, 400, 240)


def file_preview(box, block):
    path = attachment_path(block)
    box.append(preview_text(str(path), 'caption'))
    try:
        if path.is_dir():
            box.append(preview_text('Folder · path only', 'caption', 'dim-label'))
            return
        kind = mimetypes.guess_type(path.name)[0] or 'File'
        size = GLib.format_size(path.stat().st_size)
        mode = 'resource link' if block['type'] == 'resource_link' else 'path only'
        box.append(preview_text(f'{kind} · {size} · {mode}', 'caption', 'dim-label'))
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


class _Shortcut(Gtk.Box):
    """GtkShortcutLabel's CSS node so libadwaita's own `shortcut > .keycap` style applies."""

    __gtype_name__ = "GnopilotKeycap"


_Shortcut.set_css_name("shortcut")


def keycap(text, *, dim=True):
    box = _Shortcut(valign=Gtk.Align.CENTER)
    classes = ["keycap"] + (["dim-label"] if dim else [])
    box.append(Gtk.Label(label=text, css_classes=classes))
    return box


def chip_icon(name, block):
    text = block.get('text', '')
    if icon := getattr(block, 'icon', None):
        return icon
    if block.get('type') == 'image':
        return 'image-x-generic-symbolic'
    if is_text_blob(name, block):
        return 'text-x-generic-symbolic'
    if text.startswith('Attached folder path'):
        return 'folder-symbolic'
    if text.startswith(('Selection:', 'Clipboard:')):
        return 'edit-select-all-symbolic' if text.startswith('Selection') else 'edit-paste-symbolic'
    if text.startswith('Previous window'):
        return 'focus-windows-symbolic'
    return 'text-x-generic-symbolic'


def attachment_thumb(name, block, size=32):
    """A fixed-size rounded thumbnail well with a fallback icon; images fill in asynchronously."""
    frame = Gtk.Box(css_classes=['attachment-thumb'], width_request=size, height_request=size,
                    halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    frame.set_overflow(Gtk.Overflow.HIDDEN)
    icon = Gtk.Image(icon_name=chip_icon(name, block), pixel_size=max(16, size // 2),
                     css_classes=['attachment-fallback'])
    frame.append(icon)
    frame._texture = None
    if block.get('type') == 'image':
        def loaded(texture):
            if texture is None or frame._texture is not None:
                return
            frame._texture = texture
            if icon.get_parent() is frame:
                frame.remove(icon)
            picture = Gtk.Picture.new_for_paintable(texture)
            picture.set_content_fit(Gtk.ContentFit.COVER)
            picture.set_size_request(size, size)
            picture.set_alternative_text('Attached image preview')
            frame.append(picture)
        image_texture_async(block, loaded, size, size)
    return frame


class Desktop:
    def setup_desktop(self):
        self._modals = set()
        self._preferences_dialog = self._shortcuts_dialog = self._about_dialog = None
        self._dialog_hosts = set()
        self.pinned = False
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
        for _ in self.each_chat() if hasattr(self, "each_chat") else (None,):
            host = getattr(self, "card_host", None)
            if host is not None and hasattr(host, "retint"):
                host.retint()

    def protected(self, app_name):
        """Whether to refuse direct paste into this app. Advisory: older Shell extensions
        report only a window class."""
        name = app_name.casefold()
        return any(word in name for word in self.settings.capture.protected_apps)

    def dialog_visible(self):
        """The modal dialog currently open over the launcher, in-window or in a compact host."""
        if self.window is None:
            return None
        visible = self.window.get_visible_dialog()
        if visible is not None:
            return visible
        for attr in ('_preferences_dialog', '_shortcuts_dialog', '_about_dialog'):
            dialog = getattr(self, attr, None)
            if dialog is not None and dialog.get_visible() and dialog.get_root() is not None:
                return dialog
        return None

    def raise_dialog(self, dialog):
        """Bring an already-open dialog forward; compact dialogs live in a transient window."""
        root = dialog.get_root()
        if isinstance(root, Adw.Window) and root is not self.window:
            root.present()

    def present_dialog(self, dialog, *, title=None, width=None, height=None):
        """Present an Adw.Dialog on the resizable app window, or inside a modal transient
        Adw.Window over the compact launcher (libadwaita refuses to present a dialog on a
        non-resizable toplevel). Returns the host window, or None for an in-window dialog."""
        if self.window.get_resizable():
            dialog.present(self.window)
            return None
        if width is None:
            width = dialog.get_content_width()
        if height is None:
            height = dialog.get_content_height()
        width = width if width and width > 0 else 640
        height = height if height and height > 0 else 480
        hosts = getattr(self, '_dialog_hosts', None)
        if hosts is None:
            hosts = self._dialog_hosts = set()
        host = Adw.Window(title=title or dialog.get_title() or 'Gnopilot',
                          application=self.window.get_application(),
                          transient_for=self.window, modal=True, destroy_with_parent=True,
                          resizable=True, default_width=width, default_height=height)
        host.set_content(Adw.ToolbarView())
        hosts.add(host)
        # Keep the host reachable from its dialog so dialog_closed(token) can tear it down
        # before any close_then() callback runs; clear the attribute on close.
        dialog._gnopilot_host = host
        dialog_ref = weakref.ref(dialog)

        def close_request(*_):
            active = dialog_ref()
            if active is not None and active.get_visible():
                active.close()
                return True
            return False
        host.connect('close-request', close_request)
        host.present()
        dialog.present(host)
        return host

    def close_dialog_host(self, host):
        if host is None:
            return
        hosts = getattr(self, '_dialog_hosts', None)
        if hosts is not None:
            hosts.discard(host)
        # Hide and un-modal immediately so close_then() callbacks can switch modes / open
        # dialogs; dispose the window on the next idle turn after the closed signal returns.
        host.set_modal(False)
        if host.get_visible():
            host.hide()
        GLib.idle_add(self._destroy_dialog_host, host)

    @staticmethod
    def _destroy_dialog_host(host):
        if host is not None:
            host.destroy()
        return False

    def _clear_dialog(self, token):
        """Forget a closed dialog and destroy its compact host before after_close callbacks."""
        if token is None:
            return
        for attr in ('_preferences_dialog', '_shortcuts_dialog', '_about_dialog'):
            if getattr(self, attr, None) is token:
                setattr(self, attr, None)
        host = getattr(token, '_gnopilot_host', None)
        if host is not None:
            try:
                token._gnopilot_host = None
            except Exception:
                pass
            self.close_dialog_host(host)

    def preferences(self, page=None):
        if not self.window:
            return
        if not self.window.get_visible() and hasattr(self, 'present_launcher'):
            self.present_launcher()
        visible = self.dialog_visible()
        if visible is not None:
            if isinstance(visible, Preferences):
                if page:
                    visible.stack.set_visible_child_name(page)
                self.raise_dialog(visible)
            return
        dialog = Preferences(self)
        if page:
            dialog.stack.set_visible_child_name(page)
        self._preferences_dialog = dialog
        # Preferences calls app.dialog_closed(self) from its own closed handler before
        # running after_close(), which clears this attribute and destroys any host.
        self.present_dialog(dialog, title="Preferences", width=900, height=660)

    def show_shortcuts(self):
        if not self.window:
            return
        if not self.window.get_visible() and hasattr(self, 'present_launcher'):
            self.present_launcher()
        visible = self.dialog_visible()
        if visible is not None:
            if visible is getattr(self, '_shortcuts_dialog', None):
                self.raise_dialog(visible)
            return
        dialog = shortcuts_dialog(self.settings.general.launcher, self.features)
        self._shortcuts_dialog = dialog
        self.open_modal(dialog)
        dialog.connect('closed', self.dialog_closed)
        self.present_dialog(dialog, title=dialog.get_title() or "Keyboard Shortcuts",
                            width=640, height=860)

    def show_about(self):
        if not self.window:
            return
        if not self.window.get_visible() and hasattr(self, 'present_launcher'):
            self.present_launcher()
        visible = self.dialog_visible()
        if visible is not None:
            if visible is getattr(self, '_about_dialog', None):
                self.raise_dialog(visible)
            return
        dialog = Adw.AboutDialog(
            application_icon='io.github.Gnopilot',
            application_name='Gnopilot',
            developer_name='Gnopilot contributors',
            version=doctor.VERSION,
            comments='Your AI agents, together on your desktop.',
            copyright='© 2026 Gnopilot contributors',
            license_type=Gtk.License.GPL_3_0)
        self._about_dialog = dialog
        self.open_modal(dialog)
        dialog.connect('closed', self.dialog_closed)
        self.present_dialog(dialog, title="About Gnopilot", width=400, height=500)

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
        self._clear_dialog(token)
        self.close_modal(token)
        if not self.modal:
            self.editor.grab_focus()
        GLib.idle_add(self.leave_launcher)
        return False

    def leave_launcher(self):
        """Overridden by the app, which moves to the app window when the launcher was turned off."""
        return False

    def inform(self, title, state):
        if not self.window.get_visible() and self.settings.general.notify:
            note = Gio.Notification.new(title)
            icon = Path(__file__).resolve().parents[1] / 'icons/hicolor/scalable/status' / f'hermes-pip-{state}.svg'
            note.set_icon(Gio.FileIcon.new(Gio.File.new_for_path(str(icon))))
            note.set_default_action('app.show')
            if len(self.chats) > 1:
                # Several chats can be waiting: open the right tab, and name its project but never its text.
                if place := self._tab_place():
                    note.set_body(place)
                note.set_default_action_and_target('app.show-chat', GLib.Variant('u', id(self.chat) & 0xffffffff))
            self.send_notification(self.notice_id(), note)

    def notice_id(self):
        return 'gnopilot-turn' if len(self.chats) < 2 else f'gnopilot-turn-{id(self.chat) & 0xffffffff}'

    def withdraw_notices(self):
        self.withdraw_notification('gnopilot-turn')
        if len(self.chats) > 1:
            for _ in self.each_chat():
                self.withdraw_notification(self.notice_id())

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

    def offer_action(self, message, label, action, secondary=None, *, show_message=True):
        """A notice with one action, and optionally a second that keeps the notice (like Copy link).
        Pass show_message=False when the same sentence is already shown in the thread."""
        if show_message:
            self.notice(message)
        if getattr(self, 'notice_timer', None) is not None:
            GLib.source_remove(self.notice_timer)
            self.notice_timer = None
        generation = self.generation
        def run(_):
            self.notice('')
            self.dismiss_offer()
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
                                       margin_start=12, margin_end=12, css_classes=['suggestions'])
        root.append(self.suggestions)
        self.reveal.connect('notify::reveal-child', self.update_suggestions)
        self.mic = Gtk.LevelBar(visible=False, margin_start=20, margin_end=20, margin_top=6,
                                tooltip_text='Microphone Level')
        root.append(self.mic)

    def update_suggestions(self, *_):
        visible = (bool(self.suggestions.get_first_child()) and
            not self.busy and not self.shell_mode and not self.buffer.get_char_count()
            and not self.reveal.get_reveal_child())
        if visible != self.suggestions.get_visible():
            self.suggestions.set_visible(visible)
            self.compact_fit()

    def schedule_compact_fit(self):
        """Coalesce compact height refits after content or layout changes."""
        if getattr(self, '_compact_idle', None) is not None:
            return
        if getattr(self, 'window', None) is None:
            return

        def run():
            self._compact_idle = None
            self.compact_fit()
            return False

        self._compact_idle = GLib.idle_add(bound(self, run))

    def compact_fit(self):
        """Resize the non-resizable compact window to its content, bounding wrapped chips."""
        resize = getattr(self, 'resize_thread', None)
        if resize:
            try:
                resize(schedule=False)
            except TypeError:
                resize()
        scroll = getattr(self, 'chips_scroll', None)
        if getattr(self, 'app_mode', False) or not in_front(self):
            if scroll is not None and scroll.get_max_content_height() != -1:
                scroll.set_max_content_height(-1)
            return
        root = getattr(self, 'root', None)
        window = getattr(self, 'window', None)
        width = getattr(self, 'launcher_width', 0)
        if root is None or window is None or not width:
            return
        room = getattr(self, 'compact_room', getattr(self, 'room', 0))
        if not window.get_mapped() or room <= 0:
            return
        history = getattr(self, 'history', None)
        history_parent = history.get_parent() if history is not None else None
        chrome = 0
        child = root.get_first_child()
        reveal = getattr(self, 'reveal', None)
        while child:
            if child.get_visible() and child is not history_parent:
                widget = child
                if (child is reveal and reveal.get_child() is not None
                        and reveal.get_reveal_child()):
                    widget = reveal.get_child()
                chrome += widget.measure(Gtk.Orientation.VERTICAL, width).natural
            child = child.get_next_sibling()
        history_height = 0
        if history is not None and history.get_visible():
            thread = getattr(self, 'thread', None)
            thread_natural = (thread.measure(Gtk.Orientation.VERTICAL, width).natural
                              if thread is not None else 0)
            target_history = getattr(self, '_history_target', None)
            if target_history is None:
                target_history = history.get_max_content_height()
            history_height = min(thread_natural, max(0, target_history))
        target_natural = chrome + history_height
        minimum = root.measure(Gtk.Orientation.VERTICAL, width).minimum
        target = max(COMPACT_MIN_HEIGHT, minimum, min(room, target_natural))
        if abs(window.get_height() - target) > 1 or window.get_default_size()[1] != target:
            window.set_default_size(width, target)
            if window.get_size_request()[1] != target:
                window.set_size_request(width, target)

    def draw_suggestions(self):
        while child := self.suggestions.get_first_child():
            self.suggestions.remove(child)
        if choices := self.output_suggestions():
            pass
        elif any(block['type'] == 'image' for _, block in self.items):
            choices = [('Extract text', 'Extract the text from the attached image.'),
                       ('Explain error', 'Explain the error in this image and suggest a fix.'),
                       ('Describe', 'Describe the attached image.')]
        elif any(is_text_blob(name, block) or block.get('text', '').startswith(('Selection:', 'Clipboard:'))
                 for name, block in self.items):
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

    def preview_popover(self, name, block, draft=True):
        """Shared preview popover for composer chips and the In draft panel. Body fills on open."""
        blob = is_text_blob(name, block)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        preview = Gtk.Popover(child=outer)
        # Focus a button on open so selectable labels don't replace the primary selection.
        header = Gtk.Box(spacing=6)
        heading = Gtk.Label(label=name, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                            xalign=0, hexpand=True, max_width_chars=40, css_classes=['heading'])
        header.append(heading)
        dismiss = Gtk.Button(icon_name='window-close-symbolic', css_classes=['flat', 'circular'],
                             valign=Gtk.Align.CENTER, tooltip_text='Close Preview')
        dismiss.update_property([Gtk.AccessibleProperty.LABEL], ['Close preview'])
        dismiss.connect('clicked', lambda btn: btn.get_ancestor(Gtk.Popover).popdown())
        header.append(dismiss)
        outer.append(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        outer.append(Gtk.ScrolledWindow(child=box, propagate_natural_height=True,
            propagate_natural_width=True, max_content_width=410, max_content_height=330,
            hscrollbar_policy=Gtk.PolicyType.NEVER))
        footer = Gtk.Box(spacing=6)
        outer.append(footer)
        # Some compositors briefly deactivate the launcher when mapping a popup.
        preview.connect('show', self.open_modal)
        preview.connect('hide', self.dialog_closed)
        preview.connect('destroy', self.close_modal)
        path = attachment_path(block)
        if block['type'] != 'image' and path is None:
            copy_text = copyable_text(block)
            footer.append(CopyButton('Copy Text', lambda t=copy_text: t))
        if path is not None:
            self.file_actions(footer.append, path)
        if draft:
            remove = Gtk.Button(label='Remove')
            remove.connect('clicked', self.remove_item, (name, block))
            footer.append(remove)

        def fill(*_):
            if blob:
                if box.get_first_child() is not None:
                    return
                content = blob_content(block)
                box.append(preview_text(blob_chip_meta(block), 'caption', 'dim-label'))
                if not content:
                    box.append(preview_text('Empty text.', 'caption', 'dim-label'))
                    return
                shown = content[:PREVIEW_CHAR_LIMIT]
                # Hard-wrap long lines before Pango; wrapping one huge line is quadratic.
                if len(shown) < len(content):
                    box.append(preview_text(
                        f'Showing the first {len(shown):,} of {len(content):,} characters. '
                        'The full text is attached.', 'caption', 'dim-label'))
                box.append(preview_text(wrap_preview(shown), 'monospace', 'caption', max_chars=52))
            elif block['type'] == 'image':
                if box.get_first_child() is not None:
                    return
                image_preview(box, block)
            elif path is not None:
                while child := box.get_first_child():
                    box.remove(child)
                file_preview(box, block)
            elif box.get_first_child() is None:
                box.append(preview_text(copyable_text(block)))

        preview.connect('show', fill)
        return preview

    def attachment_chip(self, name, block):
        summary = getattr(block, 'summary', '')  # Command output is in the thread already.
        blob = is_text_blob(name, block) and not summary
        chip = Gtk.Box(css_classes=['attachment-chip', 'attachment-blob'] if blob
                       else ['attachment-chip'])
        card = Gtk.Box(spacing=8, css_classes=['attachment-card'])
        card.append(attachment_thumb(name, block, 36 if blob else 32))
        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, valign=Gtk.Align.CENTER)
        title = Gtk.Label(label=name, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                          single_line_mode=True, hexpand=True,
                          max_width_chars=30 if blob else 20,
                          css_classes=['attachment-title'])
        meta = summary or attachment_meta(name, block)
        if blob:
            content = blob_content(block)
            header = Gtk.Box(spacing=8)
            header.append(title)
            header.append(Gtk.Label(label=blob_chip_meta(block), xalign=1,
                                    single_line_mode=True, ellipsize=Pango.EllipsizeMode.END,
                                    max_width_chars=24, css_classes=['caption', 'dim-label']))
            text_box.append(header)
            rows = preview_rows(content, 2, 34)
            if content:
                rows += [' '] * (2 - len(rows))
            for line in rows[:2]:
                text_box.append(Gtk.Label(label=line or ' ', xalign=0, wrap=False,
                    single_line_mode=True, ellipsize=Pango.EllipsizeMode.END,
                    max_width_chars=34, css_classes=['attachment-preview', 'monospace', 'caption']))
        else:
            text_box.append(title)
            meta_row = Gtk.Box(spacing=4)
            meta_row.append(Gtk.Label(label=meta, xalign=0, single_line_mode=True,
                                      ellipsize=Pango.EllipsizeMode.END, max_width_chars=24,
                                      css_classes=['caption', 'dim-label']))
            if block['type'] == 'image':
                chip.image_warning = Gtk.Label(label='Unsupported', visible=False,
                    css_classes=['warning', 'caption'],
                    tooltip_text='Remove the image or choose an agent that supports images.')
                meta_row.append(chip.image_warning)
            text_box.append(meta_row)
        card.append(text_box)
        preview = self.preview_popover(name, block)
        open_button = Gtk.MenuButton(child=card, popover=preview, has_frame=False,
                                     css_classes=['attachment-open'])
        self.name_preview_control(open_button, name, meta)
        chip.append(open_button)
        close = Gtk.Button(icon_name='window-close-symbolic', css_classes=['flat', 'chip-close'],
                           focus_on_click=False, valign=Gtk.Align.CENTER, tooltip_text='Remove ' + name)
        close.update_property([Gtk.AccessibleProperty.LABEL], ['Remove ' + name])
        close.connect('clicked', self.remove_item, (name, block))
        chip.append(close)
        return chip

    def name_preview_control(self, button, name, description):
        """Name and describe the focusable control inside a MenuButton, not just the wrapper."""
        focus = button.get_first_child()
        if isinstance(focus, Gtk.ToggleButton):
            focus.set_tooltip_text('Preview ' + name)
            focus.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                  ['Preview ' + name, description])
        button.set_tooltip_text('Preview ' + name)
        button.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                               ['Preview ' + name, description])
        return button

    def attachment_row(self, name, block, draft):
        """Panel row with thumb, one-line-per-field text and preview/remove/file actions."""
        row = Adw.ActionRow(title=name, use_markup=False)
        row.set_tooltip_text(name)
        content = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        content.append(attachment_thumb(name, block, 36))
        content.append(attachment_row_body(name, block))
        preview = Gtk.MenuButton(popover=self.preview_popover(name, block, draft=draft),
                                 has_frame=False, css_classes=['flat'], valign=Gtk.Align.CENTER)
        preview.set_child(Gtk.Image(icon_name='view-reveal-symbolic', pixel_size=16))
        self.name_preview_control(preview, name,
                                  attachment_summary(name, block).replace('\n', ' · '))
        content.append(preview)
        if draft:
            remove = Gtk.Button(icon_name='window-close-symbolic', css_classes=['flat'],
                                valign=Gtk.Align.CENTER, tooltip_text='Remove ' + name)
            remove.update_property([Gtk.AccessibleProperty.LABEL], ['Remove ' + name])
            remove.connect('clicked', self.remove_item, (name, block))
            content.append(remove)
        elif path := attachment_path(block):
            self.file_actions(content.append, path)
        row.set_child(content)
        return row

    def file_actions(self, append, path):
        if export_file(str(path)) == path:
            button = Gtk.Button(label='Open', valign=Gtk.Align.CENTER)
            button.connect('clicked', self.open_mentioned, path)
            append(button)
        folder = path if path.is_dir() else path.parent
        if folder.is_dir():
            append(self.folder_button(folder))

    def folder_button(self, folder):
        button = Gtk.Button(icon_name='folder-open-symbolic', tooltip_text='Open Folder',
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
        if getattr(self, 'chips_scroll', None) is not None:
            self.chips_scroll.set_visible(bool(self.items))
        self.draw_suggestions()
        self.draw_context()
        self.compact_fit()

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
        if getattr(self, 'chips_scroll', None) is not None:
            self.chips_scroll.set_visible(bool(self.items))
        self.draw_suggestions()
        self.draw_context()
        self.compact_fit()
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
        Gtk.FileDialog(title='Attach Files').open_multiple(self.window, None, chosen)

    def paste_clipboard(self, editor):
        clip = self.window.get_display().get_clipboard()
        text, image = clipboard_formats(clip)
        if image and not text:
            editor.stop_emission_by_name('paste-clipboard')
            self.read_image(clip)
        elif text:
            # Read text ourselves so long pastes can become attachment blobs instead of filling
            # the editor. Short text is inserted at the cursor below.
            editor.stop_emission_by_name('paste-clipboard')
            self.read_paste(clip, editor)

    def read_paste(self, clip, editor):
        generation = self.generation

        def read(source, result):
            if generation != self.generation:
                return
            try:
                text = source.read_text_finish(result)
            except GLib.Error:
                text = None
            if not text:
                if clipboard_formats(source)[1]:
                    self.read_image(source)
                else:
                    self.notice('Clipboard has no text or image.')
                return
            self.insert_paste(text, editor)

        clip.read_text_async(None, read)

    def insert_paste(self, text, editor=None):
        """Collapse long pasted text into a blob attachment; insert short text at the cursor."""
        if not text:
            return
        editor = editor if editor is not None else getattr(self, 'editor', None)
        if long_text(text):
            block = TextBlock({'type': 'text', 'text': text}, text)
            if self.attach(pasted_name(text), block):
                self.catch_context('caught')
                if editor is not None:
                    buffer = editor.get_buffer()
                    if buffer.get_has_selection():
                        # Collapse a stale draft selection; the blob stays separate from the draft.
                        buffer.place_cursor(buffer.get_iter_at_mark(buffer.get_insert()))
            return
        if editor is None:
            return
        buffer = editor.get_buffer()
        # One undo step restores both the replaced selection and the pasted text.
        buffer.begin_user_action()
        try:
            buffer.delete_selection(True, True)
            buffer.insert_at_cursor(text)
        finally:
            buffer.end_user_action()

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
        dialog = Gtk.FileDialog(title='Save and Attach Text', initial_name='selection.txt')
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
                if long_text(text):
                    block = TextBlock({'type': 'text', 'text': name + ':\n' + text}, text, name)
                    attach_name = pasted_name(text, 'Clipboard text' if clipboard else 'Selected text')
                else:
                    block = {'type': 'text', 'text': name + ':\n' + text}
                    attach_name = f'{name} · {len(text)}'
                if self.attach(attach_name, block):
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
        self.mic_timer = GLib.timeout_add(100, bound(self, self.voice_level))
        self.record_timer = GLib.timeout_add_seconds(self.settings.voice.max_seconds, bound(self, self.voice_timeout))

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
        background(work, bound(self, finish), bound(self, lambda reason: finish(reason, True)))

    def bridge(self, method, params, callback, *, quiet=False):
        bus = self.get_dbus_connection()
        if bus is None:
            if not quiet and method != 'Pin':
                self.notice(desktops.extension_advice())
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
                        self.notice('Stays open when you switch apps' if self.pinned else 'Hides when you switch apps')
                    elif method == 'Paste':
                        self.notice('Could not paste. The answer is on your clipboard.')
                    else:
                        self.notice(desktops.extension_advice())
                    return
                callback(*data)
            bus.call('org.gnome.Shell', obj, iface, method, params,
                     None, Gio.DBusCallFlags.NO_AUTO_START, 4000, None, reply)
        call_endpoint(OBJECT, BRIDGE, True)

    def pin(self):
        if getattr(self, 'app_mode', False):
            return
        self.pin_icon.set_active(not self.pinned)

    def pin_title(self):
        """Only the GNOME extension also keeps the launcher above other windows, as "pin" promises."""
        return 'Pin Window' if 'pin' in self.features else 'Keep Open'

    def sync_pin(self):
        title = self.pin_title()
        self.pin_icon.set_tooltip_text(action_tip('Unpin' if self.pinned and title == 'Pin Window' else title, 'pin'))
        self.pin_icon.update_property([Gtk.AccessibleProperty.LABEL], [title])

    def sync_features(self):
        """Learn what the desktop can do now. The GNOME extension can come and go while Gnopilot runs."""
        def found(host):
            if self.window is not None and host.features != self.features:
                self.features = host.features
                self.sync_pin()
        background(desktops.current, found, lambda _error: None)

    def set_pinned(self, active):
        self.pinned = active
        self.sync_pin()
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
        button = Gtk.Button(icon_name='edit-paste-symbolic', visible=False, css_classes=['flat', 'quiet'],
                            valign=Gtk.Align.CENTER, focus_on_click=False,
                            tooltip_text='Paste…')
        button.update_property([Gtk.AccessibleProperty.LABEL], ['Paste…'])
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
                self.notice('Switch to the destination, select text and reopen Gnopilot')
                return
            if target == 'blocked' or self.protected(title):
                def copy():
                    self.window.get_clipboard().set(text)
                    self.notice('Copied answer')
                self.offer_action('Direct paste is disabled for this app.', 'Copy Answer', copy)
                return
            dialog = Adw.AlertDialog(heading='Paste Into ' + title + '?', body=(
                'This replaces the selected text and your clipboard'),
                body_use_markup=False, heading_use_markup=False)
            preview = Gtk.Label(label=text, selectable=True, wrap=True, wrap_mode=2,
                                max_width_chars=44, xalign=0)
            dialog.set_extra_child(Gtk.ScrolledWindow(child=preview,
                hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                max_content_height=200))
            dialog.add_response('cancel', 'Cancel')
            dialog.add_response('paste', 'Paste')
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
                    self.notice('Paste cancelled. Return to Gnopilot and try again')
                    return False
                self.window.get_clipboard().set(text)
                digest = GLib.compute_checksum_for_string(GLib.ChecksumType.SHA256, text, -1)
                self.bridge('Paste', GLib.Variant('(ss)', (target, digest)), pasted)
                return False

            def decided(_, response):
                if response == 'paste':
                    # A non-resizable launcher gets a separate modal window.
                    # The Shell bridge requires focus back on Gnopilot to paste.
                    GLib.timeout_add(40, paste_when_focused, GLib.get_monotonic_time() + 800000)

            dialog.connect('response', decided)
            dialog.connect('closed', lambda *_: self.dialog_closed(dialog))
            self.open_modal(dialog)
            dialog.present(self.window)
        self.bridge('Context', None, confirm)
