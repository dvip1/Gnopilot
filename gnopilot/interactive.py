"""Click-to-run illustrations. Replies without them never import WebKit, except to draw formulas (math_web)."""
from hashlib import sha256
import html
from pathlib import Path
import re
import subprocess
import sys
import threading

from gi.repository import Adw, Gtk, GLib, Pango, Gdk

from .actions import hermes_home
from .const import DEFAULT_THEME, THEMES
from .theme import palette

LEGACY_HINT = """

[Hermes Launcher supports hermes-ui. For explicit interactive or illustrated explanations load generative-ui with skill_view. Keep simple and code-only answers ordinary.]"""

CARD_HINT = """

[Hermes Launcher supports hermes-ui Studio 2. For explicit interactive or illustrated explanations load generative-ui with skill_view. Follow its built-in component recipes. Keep simple and code-only answers ordinary.]"""

VERTICAL = Gtk.Orientation.VERTICAL


def probe_command():
    """The exact command CardHost.probe() runs to check the WebKit sandbox."""
    return [sys.executable, str(Path(__file__).with_name('card_web.py'))]


def skill_file():
    return hermes_home() / 'skills/generative-ui/SKILL.md'


def document_title(body):
    if len(body.encode()) > 128 * 1024 or '\0' in body:
        return None
    if not re.fullmatch(r'\s*(?:<!doctype html>\s*)?<html\b[^>]*>.*</html>\s*', body, re.I | re.S):
        return None
    title = re.search(r'<title>([^<>]{1,160})</title>', body, re.I)
    return ' '.join(html.unescape(title[1]).split()) if title else 'Interactive illustration'


class CardHost:
    def __init__(self, app):
        self.app = app
        self.active = None
        # Another tab has already checked that cards can run here.
        chats = getattr(app, "chats", None)
        others = [chat.state.get("card_host") for chat in chats] if isinstance(chats, list) else []
        self.ready = any(host is not None and host.ready for host in others)
        self.checking = False
        self.receipts = Path(GLib.get_user_state_dir()) / 'gnopilot' / 'completed-cards'
        self.legacy_receipts = Path(GLib.get_user_state_dir()) / 'hermes-launcher' / 'completed-cards'
        if self.enabled() and not self.ready:
            self.probe()

    def enabled(self):
        replies = self.app.settings.replies
        return replies.visuals and replies.interactive

    def probe(self):
        if self.checking:
            return
        self.checking = True

        def checked(ready):
            self.checking = False
            self.ready = ready

        def check():
            ready = False
            try:
                result = subprocess.run(probe_command(),
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
                ready = result.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                pass
            GLib.idle_add(checked, ready)

        threading.Thread(target=check, daemon=True).start()

    def advertised(self):
        return (self.render_available() and self.app.backend.driver.id == 'hermes'
                and skill_file().is_file())

    def render_available(self):
        return self.ready and self.enabled()

    def eligible(self, body, replay):
        # ACP replay has no stop reason. Store a digest only after a successful live turn.
        if not self.render_available() or not document_title(body):
            return False
        backend = self.app.backend
        session = (backend.loading or backend.session) if replay else backend.session
        if not session:
            return False
        instance = getattr(backend, 'instance_id', None) or 'hermes'
        receipt = self.receipts / sha256((instance + '\0' + session + '\0' + body).encode()).hexdigest()
        if replay:
            legacy_name = sha256((session + '\0' + body).encode()).hexdigest()
            legacy_dirs = [self.receipts]
            legacy_dir = getattr(self, 'legacy_receipts', None)
            if legacy_dir and legacy_dir != self.receipts:
                legacy_dirs.append(legacy_dir)
            if receipt.is_file():
                return True
            if instance == 'hermes':
                for folder in legacy_dirs:
                    if (folder / legacy_name).is_file() or (folder / receipt.name).is_file():
                        return True
            return False
        try:
            self.receipts.mkdir(mode=0o700, parents=True, exist_ok=True)
            receipt.touch(mode=0o600)
            self._prune_receipts()
        except OSError:
            self.app.notice("This illustration won't be available after reopening.")
        return True

    def _prune_receipts(self, limit=500):
        try:
            entries = [p for p in self.receipts.iterdir() if p.is_file() and not p.is_symlink()]
            if len(entries) <= limit:
                return
            entries.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
            for old in entries[limit:]:
                old.unlink(missing_ok=True)
        except OSError:
            pass

    def stop(self):
        if self.active:
            self.active.stop()

    def retint(self):
        """Re-apply the current theme and motion setting to the running card, if any."""
        active = self.active
        if active is not None and getattr(active, "view", None) is not None:
            active.theme_view(Adw.StyleManager.get_default().get_dark(),
                              scrollable=bool(active.dialog))


class Card(Gtk.Box):
    def __init__(self, host, body, source):
        super().__init__(orientation=VERTICAL, spacing=10, css_classes=['visual'])
        self.host, self.body = host, body
        self.view = self.dialog = self.watch = self.style_id = self._teardown = None
        bar = Gtk.Box(spacing=6)
        self.append(bar)
        bar.append(Gtk.Image(icon_name='applications-graphics-symbolic'))
        self.title = document_title(body)
        bar.append(Gtk.Label(label=self.title, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END,
                             css_classes=['heading']))
        self.run = Gtk.Button(label='Run', css_classes=['suggested-action', 'pill'])
        self.run.connect('clicked', self.start)
        bar.append(self.run)
        self.expand = Gtk.Button(icon_name='view-fullscreen-symbolic', tooltip_text='Expand',
                                 css_classes=['flat'], sensitive=False)
        self.expand.connect('clicked', self.enlarge)
        bar.append(self.expand)
        self.status = Gtk.Label(label='Runs locally. Starting another illustration resets this one.',
                                wrap=True, xalign=0, css_classes=['dim-label', 'caption'])
        self.append(self.status)
        self.stage = Gtk.Box(orientation=VERTICAL)
        self.append(self.stage)
        self.source = Gtk.Expander(label='View source', child=source)
        self.append(self.source)

    def theme_view(self, dark, *, scrollable):
        """Apply the app's theme palette, type scale and motion setting to the card."""
        from . import card_web
        app = getattr(self.host, "app", None)
        appearance = getattr(getattr(app, "settings", None), "appearance", None)
        name = getattr(appearance, "theme", DEFAULT_THEME)
        if not isinstance(name, str) or name not in THEMES:
            name = DEFAULT_THEME
        animate = getattr(appearance, "animate", True)
        animate = animate if isinstance(animate, bool) else True
        settings = self.get_settings() if hasattr(self, "get_settings") else Gtk.Settings.get_default()
        motion = animate and (settings is None or bool(settings.get_property("gtk-enable-animations")))
        card_web.theme(self.view, dark, scrollable=scrollable, theme=name, motion=motion,
                       palette=palette(name, dark) if name != DEFAULT_THEME else None)

    def start(self, *_):
        if not self.host.render_available():
            self.stop('Interactive replies are disabled or isolation is unavailable.')
            return
        self.host.stop()
        self.host.active = self
        try:
            from . import card_web
            view = self.view = card_web.make_view()
            view.set_size_request(-1, 400)
            view.set_hexpand(True)
            self.stage.append(view)
            self.run.set_icon_name('view-refresh-symbolic')
            self.run.set_tooltip_text('Restart')
            self.run.set_css_classes(['flat'])
            self.expand.set_sensitive(True)
            self.status.hide()
            self.source.set_expanded(False)
            style = Adw.StyleManager.get_default()
            self.theme_view(style.get_dark(), scrollable=False)
            self.style_id = style.connect('notify::dark', self._on_dark_changed)
            view.connect('web-process-terminated', self.terminated)
            scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
            scroll.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            scroll.connect('scroll', self.scroll)
            view.add_controller(scroll)
            self.awaiting = False
            self.watch = GLib.timeout_add_seconds(4, self.heartbeat)
            def resize(height):
                if self.view is view and not self.dialog and abs(view.get_size_request()[1] - height) > 1:
                    view.set_size_request(-1, height)
            self._teardown = card_web.load(view, self.body, lambda error: self.failed(view, error), resize=resize)
        except (OSError, ImportError, ValueError, TypeError, GLib.Error, AttributeError, RuntimeError):
            self.stop('Could not start the isolated renderer.')

    def _on_dark_changed(self, style, _):
        if self.view is not None:
            self.theme_view(style.get_dark(), scrollable=bool(self.dialog))

    def scroll(self, controller, dx, dy):
        if self.dialog:
            return False
        parent = self.get_ancestor(Gtk.ScrolledWindow)
        if parent is None:
            return False
        adj = parent.get_vadjustment()
        unit = controller.get_unit()
        delta = dy if unit.value_nick == 'surface' else dy * max(32, adj.get_step_increment())
        adj.set_value(adj.get_value() + delta)
        return True

    def failed(self, view, error):
        if self.view is view:
            self.stop(error)

    def terminated(self, view, reason):
        self.failed(view, 'Illustration stopped. Restart to try again.')

    def heartbeat(self):
        if not self.view:
            self.watch = None
            return False
        if self.awaiting:
            self.watch = None
            self.stop('Illustration stopped responding. Restart to try again.')
            return False
        self.awaiting = True
        self.view.evaluate_javascript('true', -1, None, None, None, self.responded)
        return True

    def responded(self, view, result):
        if view is self.view:
            try:
                view.evaluate_javascript_finish(result)
                self.awaiting = False
            except GLib.Error:
                self.terminated(view, None)

    def enlarge(self, *_):
        if self.dialog or self.view is None:
            return
        dialog = self.dialog = Adw.Window(title=self.title, transient_for=self.get_root(), modal=True,
                                         default_width=980, default_height=700)
        layout = Adw.ToolbarView()
        layout.add_top_bar(Adw.HeaderBar())
        dialog.set_content(layout)
        self.stage.remove(self.view)
        self.view.set_vexpand(True)
        layout.set_content(self.view)
        self.theme_view(Adw.StyleManager.get_default().get_dark(), scrollable=True)
        dialog.connect('close-request', self.collapse)
        def close_on_key(_, key, code, mods):
            if key == Gdk.KEY_Escape or (key == Gdk.KEY_w and mods & Gdk.ModifierType.CONTROL_MASK):
                dialog.close()
                return True
            return False
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect('key-pressed', close_on_key)
        dialog.add_controller(keys)
        dialog.present()

    def collapse(self, dialog):
        dialog.get_content().set_content(None)
        if self.view is not None:
            self.view.set_vexpand(False)
            self.stage.append(self.view)
            self.theme_view(Adw.StyleManager.get_default().get_dark(), scrollable=False)
        self.dialog = None
        return False

    def stop(self, message=None):
        teardown, self._teardown = self._teardown, None
        if teardown is not None:
            teardown()
        view, self.view = self.view, None
        if self.watch:
            GLib.source_remove(self.watch)
            self.watch = None
        if self.style_id:
            Adw.StyleManager.get_default().disconnect(self.style_id)
            self.style_id = None
        if self.dialog:
            self.dialog.close()
        if view is not None:
            if view.get_parent() is self.stage:
                self.stage.remove(view)
            view.terminate_web_process()
        if self.host.active is self:
            self.host.active = None
        self.expand.set_sensitive(False)
        self.status.set_label(message or 'Run again to start from the beginning.')
        self.status.show()
        self.run.set_label('Restart' if message else 'Run')
        self.run.set_tooltip_text(None)
        self.run.set_css_classes(['suggested-action', 'pill'])
        self.source.set_expanded(bool(message))
