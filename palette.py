"""Keyboard-first local actions, results and history."""
from pathlib import Path

from gi.repository import Adw, Gtk, Gdk, Gio, GLib, Pango
from actions import calculate, files, skills
from desktop import background
from backend import Hermes
from shortcuts import LOCAL, local_action

ACTIONS = {
    'selection': 'Attach selected text', 'clipboard': 'Attach copied text',
    'attach': 'Choose files', 'screen': 'Capture a screenshot', 'window': 'Attach window title',
    'history': 'Search conversations', 'new': 'New conversation',
    'pin': 'Toggle pin', 'open': 'Open application', 'find': 'Find local files',
    'calc': 'Calculate locally', 'skill': 'Choose a Hermes skill', 'copy': 'Copy last answer',
    'replace': 'Paste answer into previous window…', 'preferences': 'Preferences',
    'context': 'Show Hermes context', 'tools': 'List Hermes tools',
    'compress': 'Compress this conversation', 'help': 'Hermes commands'
}
ICONS = {
    'selection': 'edit-select-all-symbolic', 'clipboard': 'edit-paste-symbolic',
    'attach': 'mail-attachment-symbolic', 'screen': 'applets-screenshooter-symbolic',
    'window': 'focus-windows-symbolic', 'history': 'document-open-recent-symbolic',
    'new': 'chat-message-new-symbolic', 'pin': 'view-pin-symbolic', 'open': 'system-run-symbolic',
    'find': 'system-search-symbolic', 'calc': 'accessories-calculator-symbolic',
    'skill': 'emoji-objects-symbolic', 'copy': 'edit-copy-symbolic', 'replace': 'edit-paste-symbolic',
    'preferences': 'preferences-system-symbolic', 'context': 'dialog-information-symbolic',
    'tools': 'applications-utilities-symbolic', 'compress': 'package-x-generic-symbolic',
    'help': 'help-browser-symbolic',
}
HERMES_COMMANDS = {'context', 'tools', 'compress', 'help'}
SEARCH = {'find', 'open', 'calc', 'history', 'skill'}


def clear(box):
    while child := box.get_first_child():
        box.remove(child)


class Palette:
    def init_palette(self, root):
        self.setup_desktop()
        self.items = []
        self.last_answer = ''
        self.index = Hermes(self.index_event)
        self.sessions = None
        self.skill_names = skills()
        self.search_id = 0
        self.rows = []
        self.note = Gtk.Label(wrap=True, xalign=0, visible=False, margin_start=20,
                              margin_end=18, margin_top=8, css_classes=['caption', 'dim-label', 'note'])
        self.results = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, margin_top=6,
                                   activate_on_single_click=True)
        self.results.connect('row-activated', lambda box, row: self.execute(row.get_index()))
        self.panel = Gtk.ScrolledWindow(child=self.results, propagate_natural_height=True,
            max_content_height=min(270, self.limit), hscrollbar_policy=Gtk.PolicyType.NEVER)
        drawer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=['palette'])
        drawer.append(self.panel)
        footer = Gtk.Box(spacing=5, css_classes=['palette-footer', 'dim-label'])
        for keys, text in [('↑↓', 'navigate'), ('↵', 'select'), ('Esc', 'close')]:
            footer.append(Gtk.Label(label=keys, css_classes=['keycap']))
            footer.append(Gtk.Label(label=text, margin_end=8))
        drawer.append(footer)
        self.reveal = Gtk.Revealer(child=drawer, transition_type=Gtk.RevealerTransitionType.SLIDE_UP)
        root.append(self.reveal)
        root.append(self.note)
        self.chips = Adw.WrapBox(child_spacing=6, line_spacing=6, margin_start=12,
            margin_end=14, margin_top=10, visible=False)
        root.append(self.chips)
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect('drop', self.drop_files)
        self.window.add_controller(drop)

    def notice(self, text):
        if text and text != self.note.get_label():
            self.note.remove_css_class('arrive')
            GLib.idle_add(lambda: self.note.add_css_class('arrive') and False)
        self.note.set_label(text)
        self.note.set_visible(bool(text))
        if text and self.capture is None:
            GLib.timeout_add_seconds(6, self.expire, text)

    def expire(self, text):
        if self.note.get_label() == text:
            self.note.hide()

    def input(self):
        return self.buffer.get_text(*self.buffer.get_bounds(), True)

    def fill(self, text):
        self.buffer.set_text(text)
        self.buffer.place_cursor(self.buffer.get_end_iter())
        self.editor.grab_focus()

    def toggle_menu(self):
        if self.busy:
            self.notice('Finish the current request to use quick actions.')
            return
        if self.input().startswith('/'):
            self.fill('')
        elif self.reveal.get_reveal_child():
            self.show_rows([])
        else:
            self.commands('')

    def commands(self, query):
        self.show_rows([(title, '/' + name, lambda n=name: self.run_action(n), ICONS[name],
                          LOCAL[name][0] if name in LOCAL else None)
                        for name, title in ACTIONS.items() if query in (name + ' ' + title).casefold()])

    def run_action(self, name):
        if self.busy:
            return
        if name in HERMES_COMMANDS and (self.items or (self.input() and not self.input().startswith('/'))):
            self.notice('Clear the draft and attachments before running a Hermes command.')
            return
        if name in SEARCH:
            self.fill('/' + name + ' ')
            return
        if self.input().startswith('/'):
            self.fill('')
        self.show_rows([])
        if name in HERMES_COMMANDS:
            self.fill('/' + name)
            self.submit_prompt()
        elif name == 'new':
            self.reset()
        else:
            {'attach': self.choose_files, 'selection': self.selection,
             'clipboard': lambda: self.selection(True), 'screen': self.screenshot,
             'window': self.context, 'pin': self.pin, 'preferences': self.preferences,
             'copy': self.copy_answer, 'replace': self.replace}[name]()

    def show_rows(self, rows):
        """Rows are (title, subtitle, callback[, icon[, shortcut]])."""
        opening = bool(rows) and not self.reveal.get_reveal_child()
        self.rows = rows
        clear(self.results)
        for i, (title, sub, _, *extra) in enumerate(rows):
            icon, keys = (list(extra) + [None, None])[:2]
            box = Gtk.Box(spacing=12, margin_top=7, margin_bottom=7, margin_start=10, margin_end=10)
            if opening and i < 6:
                box.add_css_class('stagger')
                if i:
                    box.add_css_class('d%d' % i)
            box.append(Gtk.Image(icon_name=icon or self.default_icon(), pixel_size=16,
                                 css_classes=['row-icon']))
            box.append(Gtk.Label(label=title, ellipsize=Pango.EllipsizeMode.END, xalign=0,
                                 max_width_chars=40))
            box.append(Gtk.Label(label=sub, ellipsize=Pango.EllipsizeMode.START, xalign=1, hexpand=True,
                                 max_width_chars=32, css_classes=['dim-label', 'row-sub']))
            if keys:
                box.append(Gtk.Label(label=keys, css_classes=['keycap', 'dim-label'], valign=Gtk.Align.CENTER))
            self.results.append(box)
        if rows:
            self.results.select_row(self.results.get_row_at_index(0))
        self.panel.get_vadjustment().set_value(0)
        self.reveal.set_reveal_child(bool(rows))
        self.history.set_max_content_height(self.limit // 2 if rows else self.limit)
        self.update_divider()

    def default_icon(self):
        word = self.input().partition(' ')[0]
        if self.input().startswith('='):
            word = '/calc'
        return {'/open': 'application-x-executable-symbolic', '/find': 'text-x-generic-symbolic',
                '/history': 'chat-message-new-symbolic', '/skill': 'emoji-objects-symbolic',
                '/calc': 'accessories-calculator-symbolic'}.get(word, 'go-next-symbolic')

    def execute(self, index):
        if 0 <= index < len(self.rows):
            self.rows[index][2]()
            self.editor.grab_focus()

    def navigate(self, key):
        selected = self.results.get_selected_row()
        i = selected.get_index() if selected else 0
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.execute(i)
        else:
            row = self.results.get_row_at_index((i + (1 if key == Gdk.KEY_Down else -1)) % len(self.rows))
            self.results.select_row(row)
            adj = self.panel.get_vadjustment()
            area = row.get_allocation()
            adj.clamp_page(area.y, area.y + area.height)

    def refresh(self):
        self.search_id += 1
        text = self.input()
        word, _, query = text.partition(' ')
        name = word[1:]
        query = query.strip().casefold()
        if self.busy or not text.startswith(('/', '=')):
            if self.rows:
                self.show_rows([])
        elif text.startswith('=') or word == '/calc':
            try:
                result = calculate(text[1:] if text.startswith('=') else query)
                self.show_rows([(result, 'Copy result', lambda: self.copy_number(result))])
            except (ValueError, SyntaxError, ArithmeticError):
                self.show_rows([('Enter an expression', '= 12 * 4', lambda: self.fill('= '))])
        elif name not in SEARCH or ' ' not in text:
            self.commands(name.casefold())
        elif name == 'open':
            apps = [app for app in Gio.AppInfo.get_all() if app.should_show()
                    and query in app.get_display_name().casefold()]
            apps.sort(key=lambda a: (not a.get_display_name().casefold().startswith(query), a.get_display_name()))
            self.show_rows([(a.get_display_name(), 'Open', lambda app=a: self.launch(app))
                            for a in apps[:12]])
            for i, app in enumerate(apps[:12]):
                icon = app.get_icon()
                image = self.results.get_row_at_index(i).get_child().get_first_child()
                if icon:
                    image.set_from_gicon(icon)
        elif name == 'find':
            self.show_rows([])
            if query:
                self.notice('Searching…')
                GLib.timeout_add(220, self.search_files, self.search_id, query)
        elif name == 'history':
            if self.sessions is None:
                self.show_rows([])
                if not self.index.pending:
                    self.notice('Loading conversations…')
                    self.index.browse()
            else:
                rows = []
                for item in self.sessions:
                    title = item.get('title') or item['sessionId']
                    if query in title.casefold():
                        rows.append((title, str(item.get('updatedAt') or '')[:10],
                                     lambda s=item: self.restore(s)))
                self.show_rows(rows[:40])
                self.notice('' if rows else 'No matching conversations')
        elif name == 'skill':
            self.show_rows([(skill, 'Use skill', lambda s=skill: self.fill('Use the ' + s + ' skill to '))
                            for skill in self.skill_names if query in skill.casefold()][:30])

    def copy_number(self, result):
        self.window.get_clipboard().set(result)
        self.fill('')
        self.notice('Copied ' + result)

    def launch(self, app):
        try:
            app.launch([], self.window.get_display().get_app_launch_context())
            self.fill('')
            self.window.hide()
        except GLib.Error as exc:
            self.notice(exc.message)

    def search_files(self, token, query):
        if self.search_id != token:
            return
        def found(matches):
            if self.search_id == token:
                self.notice('' if matches else 'No matching local files')
                self.show_rows([(p.name, str(p.parent).replace(str(Path.home()), '~', 1),
                                 lambda path=p: self.open_path(path),
                                 'folder-symbolic' if p.is_dir() else 'text-x-generic-symbolic')
                                for p in matches])
        background(lambda: files(query), found, self.notice)

    def open_path(self, path):
        try:
            Gio.AppInfo.launch_default_for_uri(path.as_uri(), self.window.get_display().get_app_launch_context())
            self.fill('')
            self.window.hide()
        except GLib.Error as exc:
            self.notice(exc.message)

    def index_event(self, kind, value):
        if kind == 'sessions':
            self.sessions = value
            if self.input().startswith('/history '):
                self.refresh()
        else:
            self.notice(value)

    def restore(self, item):
        self.reset()
        self.busy = True
        self.sent = ''
        self.history.show()
        self.start_progress('Restoring conversation…')
        self.update_divider()
        self.hint.set_label('Ask a follow-up…')
        self.changed()
        self.backend.browse(item['sessionId'], item.get('cwd'))

    def quick_key(self, key, mods):
        action = local_action(key, mods)
        if key == Gdk.KEY_Escape and self.recording:
            self.voice_end(True)
        elif key == Gdk.KEY_Escape and self.rows:
            self.show_rows([])
            if self.input().startswith(('/', '=')):
                self.fill('')
        elif (self.rows and not mods & Gtk.accelerator_get_default_mod_mask()
              and key in (Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_Return, Gdk.KEY_KP_Enter)):
            self.navigate(key)
        elif action == 'voice':
            self.voice_start()
        elif action == 'history':
            if not self.busy:
                self.fill('/history ')
        elif action == 'new':
            if not self.busy:
                self.reset()
        elif action:
            callbacks = {'stop': self.stop, 'quit': self.quit, 'preferences': self.preferences,
                         'pin': self.pin, 'attach': self.choose_files, 'selection': self.selection,
                         'clipboard': lambda: self.selection(True), 'screen': self.screenshot,
                         'window': self.context}
            callbacks[action]()
        else:
            return False
        return True

    def released(self, controller, key, code, mods):
        if key in (Gdk.KEY_space, Gdk.KEY_Control_L, Gdk.KEY_Control_R):
            self.voice_end()
