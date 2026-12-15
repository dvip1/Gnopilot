"""Keyboard-first local actions, results and history."""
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
        self.note = Gtk.Label(wrap=True, xalign=0, visible=False, margin_start=18,
                              margin_end=18, margin_top=10, css_classes=['caption', 'dim-label'])
        self.results = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE,
                                   activate_on_single_click=True, css_classes=['navigation-sidebar'])
        self.results.connect('row-activated', lambda box, row: self.execute(row.get_index()))
        self.panel = Gtk.ScrolledWindow(child=self.results, propagate_natural_height=True,
            max_content_height=min(270, self.limit), hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.reveal = Gtk.Revealer(child=self.panel, transition_type=Gtk.RevealerTransitionType.SLIDE_UP)
        root.append(self.reveal)
        root.append(self.note)
        self.chips = Adw.WrapBox(child_spacing=6, line_spacing=6, margin_start=14,
            margin_end=14, margin_top=10, visible=False)
        root.append(self.chips)
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect('drop', self.drop_files)
        self.window.add_controller(drop)

    def notice(self, text):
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
        self.show_rows([('/' + name, title + ('   ·   ' + LOCAL[name][0] if name in LOCAL else ''),
                         lambda n=name: self.run_action(n))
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
        self.rows = rows
        clear(self.results)
        for title, sub, _ in rows:
            box = Gtk.Box(spacing=12, margin_top=5, margin_bottom=5,
                          margin_start=8, margin_end=8)
            for text, end in [(title, False), (sub, True)]:
                box.append(Gtk.Label(label=text, ellipsize=Pango.EllipsizeMode.END, xalign=int(end),
                    max_width_chars=32 if end else 40, hexpand=end,
                    css_classes=['dim-label', 'caption'] if end else []))
            self.results.append(box)
        if rows:
            self.results.select_row(self.results.get_row_at_index(0))
        self.panel.get_vadjustment().set_value(0)
        self.reveal.set_reveal_child(bool(rows))
        self.history.set_max_content_height(self.limit // 2 if rows else self.limit)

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
                self.show_rows([(p.name, str(p.parent), lambda path=p: self.open_path(path))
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
        self.line.show()
        self.progress = Gtk.Box()
        self.progress.set_spacing(8)
        self.progress.append(self.activity())
        self.status = Gtk.Label(label='Restoring conversation…')
        self.progress.append(self.status)
        self.thread.append(self.progress)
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
