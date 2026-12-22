"""Keyboard-first local actions, results and history."""
from collections import Counter, deque
import os
from pathlib import Path
import time

from gi.repository import Adw, Gtk, Gdk, Gio, GLib, Pango
from .actions import calculate, files, skills
from .agents import driver_name
from .desktop import background, keycap
from .history import History, local_time
import sqlite3
from .const import CHATS_LISTED
from .shortcuts import LOCAL, local_action
from .spaces import shorten_home
from .tabs import bound

UNTITLED = 'Untitled Chat'

ACTIONS = {
    'selection': 'Attach Selected Text', 'clipboard': 'Attach Clipboard Text',
    'attach': 'Choose Files', 'screen': 'Capture Screen', 'window': 'Attach Window Title',
    'history': 'Search Chats', 'new': 'New Chat',
    'pin': 'Pin Window', 'open': 'Open App', 'find': 'Find a Local File',
    'shell': 'Run a Command', 'terminal': 'Open in Terminal',
    'calc': 'Calculate', 'skill': 'Choose a Hermes Skill', 'copy': 'Copy Last Answer',
    'replace': 'Paste Answer…', 'preferences': 'Preferences',
    'context': 'Show Hermes Context', 'tools': 'List Hermes Tools',
    'compress': 'Compress This Chat', 'help': 'Hermes Commands',
    'expand': 'Switch Window Mode', 'shortcuts': 'Keyboard Shortcuts',
    'about': 'About Gnopilot', 'quit': 'Quit Gnopilot',
}
# Other words people type for the same action.
KEYWORDS = {
    'screen': 'screenshot', 'clipboard': 'copied text', 'history': 'conversations recent', 'new': 'conversation',
    'shell': 'bash fish', 'terminal': 'console',
    'expand': 'open in a window collapse', 'open': 'application', 'pin': 'toggle',
}
ICONS = {
    'selection': 'edit-select-all-symbolic', 'clipboard': 'edit-paste-symbolic',
    'attach': 'mail-attachment-symbolic', 'screen': 'applets-screenshooter-symbolic',
    'window': 'focus-windows-symbolic', 'history': 'system-search-symbolic',
    'new': 'chat-message-new-symbolic', 'pin': 'view-pin-symbolic', 'open': 'system-run-symbolic',
    'shell': 'utilities-terminal-symbolic', 'terminal': 'utilities-terminal-symbolic',
    'find': 'system-search-symbolic', 'calc': 'accessories-calculator-symbolic',
    'skill': 'emoji-objects-symbolic', 'copy': 'edit-copy-symbolic', 'replace': 'edit-paste-symbolic',
    'preferences': 'preferences-system-symbolic', 'context': 'dialog-information-symbolic',
    'tools': 'applications-utilities-symbolic', 'compress': 'package-x-generic-symbolic',
    'help': 'help-browser-symbolic', 'expand': 'focus-windows-symbolic',
    'shortcuts': 'preferences-desktop-keyboard-shortcuts-symbolic',
    'about': 'help-about-symbolic', 'quit': 'application-exit-symbolic',
}
HERMES_COMMANDS = {'context', 'tools', 'compress', 'help'}
SEARCH = {'find', 'open', 'calc', 'history', 'skill'}
VERBS = {
    'selection': 'Attach', 'clipboard': 'Attach', 'attach': 'Choose files',
    'screen': 'Capture', 'window': 'Attach', 'new': 'New chat', 'pin': 'Toggle',
    'copy': 'Copy', 'replace': 'Review paste', 'preferences': 'Open',
    'calc': 'Calculate', 'skill': 'Choose skill', 'expand': 'Switch', 'shortcuts': 'Open',
    'about': 'Open', 'quit': 'Quit', 'shell': 'Type a command', 'terminal': 'Open',
}


def match_score(query, *fields):
    """Rank literal matches before compact, ordered abbreviations."""
    best = None
    for field in fields:
        text = field.casefold()
        if not query or query == text:
            score = (0, 0)
        elif query in text:
            start = text.index(query)
            score = (1 if not start else 2, start)
        else:
            pos = 0
            for char in query:
                pos = text.find(char, pos) + 1
                if not pos:
                    break
            if not pos:
                continue
            score = (3, pos)
        if best is None or score < best:
            best = score
    return best


def ranked(items, query, fields):
    matches = [(score, item) for item in items if (score := match_score(query, *fields(item))) is not None]
    return [item for _, item in sorted(matches, key=lambda pair: pair[0])]


def clear(box):
    while child := box.get_first_child():
        box.remove(child)


class Palette:
    def init_library(self):
        """What every chat shares: the chat history, installed apps and skills, and file drops."""
        self.index = History(Path(GLib.get_user_state_dir()) / 'gnopilot')
        self.imported = set()
        self.sessions = None
        self.skill_names = None
        self._skills_at = 0.0
        self._apps = None
        self._app_monitor = Gio.AppInfoMonitor.get()
        self._app_monitor.connect('changed', lambda *_: setattr(self, '_apps', None))
        self.recent_actions = deque(maxlen=40)
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect('notify::current-drop', lambda target, _: (
            self.root.add_css_class if target.get_current_drop() else self.root.remove_css_class)('dropping'))
        drop.connect('drop', self.drop_files)
        self.window.add_controller(drop)

    def init_palette(self, root):
        self.note = Gtk.Label(wrap=True, xalign=0, visible=False, margin_start=20,
                              margin_end=18, margin_top=8, css_classes=['caption', 'dim-label', 'note'])
        self.results = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, margin_top=6,
                                   activate_on_single_click=True)
        self.results.connect('row-activated', lambda box, row: self.execute(row.get_index()))
        self.results.connect('row-selected', lambda box, row: self.palette_button() if row else None)
        self.panel = Gtk.ScrolledWindow(child=self.results, propagate_natural_height=True,
            max_content_height=min(270, self.limit), hscrollbar_policy=Gtk.PolicyType.NEVER)
        drawer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=['palette'])
        drawer.append(self.panel)
        self.empty_result = Gtk.Label(xalign=0, wrap=True, margin_start=18, margin_end=18,
                                      margin_top=14, margin_bottom=8, css_classes=['dim-label'])
        drawer.append(self.empty_result)
        footer = Gtk.Box(spacing=5, css_classes=['palette-footer', 'dim-label', 'caption'])
        self.controls = Gtk.Box(spacing=5)
        footer.append(self.controls)
        self.enter_label = Gtk.Label(margin_end=8)
        self.attach_hint = Gtk.Box(spacing=5)
        for box, keys, text in [(self.controls, '↑↓', 'Navigate'), (self.controls, '↵', None),
                                (self.attach_hint, 'Ctrl+↵', 'Attach'), (footer, 'Esc', 'Back')]:
            box.append(keycap(keys, dim=False))
            box.append(Gtk.Label(label=text, margin_end=8) if text else self.enter_label)
        self.controls.append(self.attach_hint)
        drawer.append(footer)
        self.reveal = Gtk.Revealer(child=drawer, transition_type=Gtk.RevealerTransitionType.SLIDE_UP)
        self.reveal.connect('notify::reveal-child', lambda *_: self.schedule_compact_fit())
        self.reveal.connect('notify::child-revealed', lambda *_: self.schedule_compact_fit())
        root.append(self.reveal)
        root.append(self.note)
        self.chips = Adw.WrapBox(child_spacing=6, line_spacing=6, margin_start=12,
            margin_end=14, margin_top=10, margin_bottom=2, visible=False)
        self.chips_scroll = Gtk.ScrolledWindow(child=self.chips, propagate_natural_height=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER, vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            visible=False, css_classes=['chips-scroll'])
        root.append(self.chips_scroll)
        self.init_attachment_tools(root)

    def notice(self, text):
        if self.notice_timer:
            GLib.source_remove(self.notice_timer)
            self.notice_timer = None
        if text and text != self.note.get_label():
            self.note.remove_css_class('arrive')
            GLib.idle_add(bound(self, lambda: self.note.add_css_class('arrive') and False))
        self.note.set_label(text)
        self.note.set_visible(bool(text))
        if hasattr(self, 'compact_fit'):
            self.compact_fit()
        else:
            self.resize_thread()
        if text and self.capture is None:
            self.notice_timer = GLib.timeout_add_seconds(6, bound(self, self.expire), text)

    def expire(self, text):
        self.notice_timer = None
        if self.note.get_label() == text:
            self.note.hide()
            if hasattr(self, 'compact_fit'):
                self.compact_fit()
            else:
                self.resize_thread()
        return False

    def input(self):
        return self.buffer.get_text(*self.buffer.get_bounds(), True)

    def fill(self, text):
        self.buffer.set_text(text)
        self.buffer.place_cursor(self.buffer.get_end_iter())
        self.editor.grab_focus()

    def begin_search(self, prefix):
        if self.saved_draft is None and not self.reveal.get_reveal_child():
            self.saved_draft = (self.input(), self.buffer.props.cursor_position,
                                self.buffer.get_iter_at_mark(self.buffer.get_selection_bound()).get_offset())
        self.fill(prefix)

    def leave_search(self):
        draft, self.saved_draft = self.saved_draft, None
        if draft is not None:
            text, cursor, bound = draft
            self.fill(text)
            self.buffer.select_range(self.buffer.get_iter_at_offset(cursor),
                                     self.buffer.get_iter_at_offset(bound))
            self.editor.scroll_mark_onscreen(self.buffer.get_insert())
        elif self.reveal.get_reveal_child():
            self.fill('')
        self.show_rows([])

    def toggle_menu(self):
        if self.busy:
            self.notice('Finish the current request to use quick actions.')
        elif self.reveal.get_reveal_child():
            self.leave_search()
        else:
            self.begin_search('/')

    def commands(self, query):
        # Keep only command names, never queries, paths or conversation text.
        weights = Counter()
        for i, name in enumerate(self.recent_actions, 1):
            weights[name] += 1 / i
        names = sorted(ACTIONS, key=lambda n: -weights[n])
        if self.local_only or self.backend.driver.id != 'hermes':
            names = [n for n in names if n not in HERMES_COMMANDS and n != 'skill']
        if getattr(self, 'app_mode', False):
            names = [n for n in names if n != 'pin']
        names = [n for n in names if self.action_available(n)]
        titles = {n: self.pin_title() if n == 'pin' else ACTIONS[n] for n in names}
        matches = ranked(names, query, lambda n: (n, titles[n], KEYWORDS.get(n, n)))
        remote = [] if self.local_only else [
            ('/' + name, self.backend.driver.name, lambda n=name: self.agent_command(n), 'go-up-symbolic', None)
            for name in self.backend.status.commands
            if name not in ACTIONS and query in name.casefold() and name.replace('-', '').replace('_', '').isalnum()]
        if not matches and not remote and not (self.saved_draft and self.saved_draft[0]):
            self.show_rows([('Send to agent', 'No local match', self.submit_prompt, 'go-up-symbolic')], 'Send')
            return
        self.show_rows([(titles[name], '/' + name, lambda n=name: self.run_action(n), ICONS[name],
                          LOCAL[name][0] if name in LOCAL else '!' if name == 'shell' else None)
                        for name in matches] + remote,
                       empty='No matching actions. Try a shorter name.')

    def action_available(self, name):
        """Whether this desktop, and the choice to use the launcher, leave the action anything to do."""
        needs = {'window': 'context', 'replace': 'paste'}.get(name)
        if needs:
            return needs in self.features
        return name != 'expand' or self.settings.general.launcher

    def agent_command(self, name):
        if self.own_items() or (self.saved_draft and self.saved_draft[0]):
            self.notice("Keep the current draft or clear it before sending an agent command.")
            return
        self.leave_search()
        self.drop_outputs()
        self.fill('/' + name)
        self.submit_prompt()

    def run_action(self, name):
        if (name in HERMES_COMMANDS or name == 'skill') and (
                self.local_only or self.backend.driver.id != 'hermes'):
            self.notice("This action belongs to a different agent.")
            return
        if self.busy:
            return
        if name in HERMES_COMMANDS and (self.own_items() or (self.saved_draft and self.saved_draft[0])):
            self.notice('Clear the draft and attachments before running a Hermes command.')
            return
        if name in SEARCH:
            self.begin_search('/' + name + ' ')
            return
        self.recent_actions.appendleft(name)
        self.leave_search()
        if name in HERMES_COMMANDS:
            self.drop_outputs()
            self.fill('/' + name)
            self.submit_prompt()
        elif name == 'new':
            self.new_chat()
        else:
            {'attach': self.choose_files, 'selection': self.selection,
             'clipboard': lambda: self.selection(True), 'screen': self.screenshot,
             'window': self.context, 'pin': self.pin, 'preferences': self.preferences,
             'shortcuts': self.show_shortcuts, 'about': self.show_about, 'quit': self.quit,
             'copy': self.copy_answer, 'replace': self.replace,
             'shell': self.start_shell, 'terminal': self.open_terminal,
             'expand': lambda: self.set_app_mode(not self.app_mode)}[name]()

    def palette_button(self):
        if self.busy or not self.reveal.get_reveal_child():
            return
        self.button.set_sensitive(bool(self.rows))
        if not self.rows:
            self.button.set_icon_name('system-search-symbolic')
            self.button.set_tooltip_text('Refine Your Search')
            return
        row = self.results.get_selected_row()
        if self.verb:
            verb, icon = self.verb, self.default_icon()
        else:
            _, command, _, icon, _ = self.rows[row.get_index() if row else 0]
            name = command[1:]
            verb = VERBS.get(name, 'Search' if name in SEARCH else 'Run')
        self.enter_label.set_text(verb)
        self.button.set_icon_name({'Copy': 'edit-copy-symbolic', 'Send': 'go-up-symbolic'}.get(verb, icon))
        self.button.set_tooltip_text(verb + ' (Enter)')

    def show_rows(self, rows, verb=None, empty='', paths=()):
        """Rows are (title, subtitle, callback[, icon[, shortcut]])."""
        opening = bool(rows) and not self.reveal.get_reveal_child()
        self.rows, self.verb, self.paths = rows, verb, paths
        self.controls.set_visible(bool(rows))
        self.attach_hint.set_visible(bool(paths))
        self.panel.set_visible(bool(rows))
        self.empty_result.set_visible(not rows and bool(empty))
        self.empty_result.set_text(empty if not rows else '')
        clear(self.results)
        for i, (title, sub, _, *extra) in enumerate(rows):
            icon, keys = (list(extra) + [None, None])[:2]
            box = Gtk.Box(spacing=12, margin_top=9, margin_bottom=9, margin_start=12, margin_end=12)
            if opening and i < 6:
                box.add_css_class('stagger')
                if i:
                    box.add_css_class('d%d' % i)
            box.append(Gtk.Image(icon_name=icon or self.default_icon(), pixel_size=16,
                                 css_classes=['row-icon']))
            box.append(Gtk.Label(label=title, ellipsize=Pango.EllipsizeMode.END, xalign=0,
                                 max_width_chars=40, css_classes=['row-title']))
            box.append(Gtk.Label(label=sub, ellipsize=Pango.EllipsizeMode.START, xalign=1, hexpand=True,
                                 max_width_chars=32, css_classes=['dim-label', 'row-sub', 'caption']))
            if keys:
                box.append(keycap(keys))
            self.results.append(box)
        if rows:
            self.results.select_row(self.results.get_row_at_index(0))
        self.panel.get_vadjustment().set_value(0)
        self.reveal.set_reveal_child(bool(rows or empty))
        self.palette_button()
        self.resize_thread()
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
            ok, rect = row.compute_bounds(self.results)
            if ok:
                adj.clamp_page(rect.get_y(), rect.get_y() + rect.get_height())

    def refresh(self):
        self.search_id += 1
        text = self.input()
        word, _, query = text.partition(' ')
        name = word[1:]
        query = query.strip().casefold()
        if self.busy:
            if self.reveal.get_reveal_child():
                self.show_rows([])
        elif not text.startswith(('/', '=')):
            if self.saved_draft is not None:
                self.commands(text.strip().casefold())
            elif self.reveal.get_reveal_child():
                self.show_rows([])
        elif text.startswith('=') or word == '/calc':
            try:
                result = calculate(text[1:] if text.startswith('=') else query)
                self.show_rows([(result, 'Copy result', lambda: self.copy_number(result))], 'Copy')
            except (ValueError, SyntaxError, ArithmeticError):
                self.show_rows([], empty='Enter an expression such as = 12 * 4')
        elif name not in SEARCH or ' ' not in text:
            self.commands(text[1:].strip().casefold())
        elif name == 'open':
            if self._apps is None:
                self._apps = sorted((a for a in Gio.AppInfo.get_all() if a.should_show()),
                                    key=lambda a: a.get_display_name().casefold())
            apps = ranked(self._apps, query, lambda a: (a.get_display_name(),))[:12]
            self.show_rows([(a.get_display_name(), 'Open', lambda app=a: self.launch(app))
                            for a in apps], 'Open', 'No matching apps. Try a shorter name.')
            for i, app in enumerate(apps):
                icon = app.get_icon()
                image = self.results.get_row_at_index(i).get_child().get_first_child()
                if icon:
                    image.set_from_gicon(icon)
        elif name == 'find':
            self.show_rows([], empty='Searching…' if query else 'Type a file name, such as notes in downloads')
            if query:
                GLib.timeout_add(220, bound(self, self.search_files), self.search_id, query)
        elif name == 'history':
            if self.sessions is None:
                self.show_rows([], empty='Loading conversations…')
                self.load_sessions()
            else:
                sessions = ranked(self.sessions, query, lambda s: (
                    s.get('title') or s['sessionId'], driver_name(s['instance'])))
                rows = [(s.get('title') or s['sessionId'],
                         driver_name(s['instance']) + (stamp.strftime(' · %x') if (stamp := local_time(s.get('updatedAt'))) else ''),
                         lambda item=s: self.restore(item)) for s in sessions[:40]]
                self.show_rows(rows, 'Resume', 'No matching conversations. Try another title.'
                               if self.sessions else 'No conversations yet. Press Esc to start a chat.')
                if len(sessions) > 40:
                    self.notice(f'Showing 40 of {len(sessions)} chats. Type to filter.')
        elif name == 'skill' and (self.local_only or self.backend.driver.id != 'hermes'):
            self.show_rows([], empty='No local skills for this agent.')
        elif name == 'skill':
            now = time.monotonic()
            if self.skill_names is None or now - self._skills_at > 5:
                self.skill_names = skills()
                self._skills_at = now
            matches = ranked(self.skill_names, query, lambda skill: (skill,))
            self.show_rows([(skill, 'Use skill', lambda s=skill: self.use_skill(s))
                            for skill in matches[:30]], 'Insert',
                           'No matching skills. Try a shorter name.' if self.skill_names else 'No skills installed.')

    def use_skill(self, skill):
        self.recent_actions.appendleft('skill')
        self.leave_search()
        self.buffer.insert_at_cursor('Use the ' + skill + ' skill to ')

    def copy_number(self, result):
        self.recent_actions.appendleft('calc')
        self.window.get_clipboard().set(result)
        self.leave_search()
        self.notice('Copied ' + result)

    def launch(self, app):
        try:
            app.launch([], self.window.get_display().get_app_launch_context())
            self.recent_actions.appendleft('open')
            self.leave_search()
            if not self.app_mode:
                self.window.hide()
        except GLib.Error as exc:
            self.notice(exc.message)

    def search_files(self, token, query):
        if self.search_id != token:
            return
        def found(matches):
            if self.search_id == token:
                self.show_rows([(p.name, shorten_home(p.parent),
                                 lambda path=p: self.open_path(path),
                                 'folder-symbolic' if p.is_dir() else 'text-x-generic-symbolic')
                                for p in matches], 'Open', 'No matching local files. Try a shorter name.', matches)
        def failed(error):
            if self.search_id == token:
                self.show_rows([], empty=error)
        root = self.settings.capture.files_root or None
        background(lambda: files(query, root), bound(self, found), bound(self, failed))

    def open_path(self, path):
        executable = path.is_file() and os.access(path, os.X_OK)
        target = path.parent if executable else path
        try:
            Gio.AppInfo.launch_default_for_uri(target.as_uri(), self.window.get_display().get_app_launch_context())
            self.recent_actions.appendleft('find')
            self.leave_search()
            if executable:
                self.notice(f'Opened folder for executable: {path.name}')
            elif not self.app_mode:
                self.window.hide()
        except GLib.Error as exc:
            self.notice(exc.message)

    def update_index(self, instance, rows, *, draw=True):
        try:
            if rows:
                self.index.merge(instance, rows)
            self.sessions = self.index.recent()
        except (OSError, sqlite3.Error):
            self.sessions = self.sessions or []
            self.notice("Recent chats unavailable. Your agent still keeps its conversations.")
        if self.input().startswith('/history '):
            self.refresh()
        if draw:
            self.draw_chats()

    def load_sessions(self, force=False, *, draw=True):
        backend = self.backend
        instance = backend.instance_id
        self.update_index(instance, [], draw=draw)
        if self.local_only:
            if force:
                self.notice("Local-only mode is active. Choose an agent in Setup to refresh chats.")
            return
        if not force and instance in self.imported:
            return

        def listed(kind, rows):
            if backend is not self.backend:
                return
            if kind == 'sessions':
                self.imported.add(instance)
                self.update_index(instance, rows)
                if force:
                    self.notice(f"Showing the latest {CHATS_LISTED} chats from this agent."
                                if backend.list_truncated else "Conversations refreshed.")
            elif force:
                self.notice(rows)

        if force or backend.process:
            if not backend.list_sessions(bound(self, listed)) and force:
                self.notice("Already refreshing conversations…")

    def restore(self, item):
        if (there := self.tab_with(item)) not in (None, self.chat):
            self.select_tab(there)  # Already open in another tab.
            return True
        if self.navigation_blocked("switching chats"):
            return False
        if item['instance'] != self.backend.instance_id or self.local_only:
            if not self.select_agent(item['instance'], restoring=True):
                return False
        self.recent_actions.appendleft('history')
        draft, items = self.saved_draft, self.items[:]
        self.reset(_for_restore=True)
        self.active_space = self.chat_space(item)
        self._space_context_sent = True
        self.update_space_ui()
        self.set_title(item.get('title') or UNTITLED)
        self.busy = True
        self.sent = ''
        self.saved_draft = draft
        self.leave_search()
        self.items.extend(items)
        self.draw_chips()
        self.history.show()
        self.start_progress('Restoring conversation…')
        self.update_divider()
        self.hint.set_label('Ask a follow-up…')
        self.changed()
        self.resize_thread()
        self.prepare_bridge()
        raw_cwd = item.get('cwd')
        project = item.get('workspace')
        self._agent_workspace = Path(project) if isinstance(project, str) and Path(project).is_absolute() else None
        explicit_cwd = isinstance(raw_cwd, str) and bool(raw_cwd.strip())
        if hasattr(self, "sync_workspace"):
            self.sync_workspace(cwd=raw_cwd if explicit_cwd else None, is_replay=True, explicit_cwd=explicit_cwd)
        if getattr(self, "workspace", None) is not None:
            self.workspace.reset_subagent_session(item['instance'], item['sessionId'])
        self.backend.browse(item['sessionId'], item.get('cwd'))
        return True

    def quick_key(self, key, mods):
        action = local_action(key, mods)
        modifiers = mods & Gtk.accelerator_get_default_mod_mask()
        in_workspace = hasattr(self, "focus_in_workspace") and self.focus_in_workspace()
        if (self.app_mode and Gdk.keyval_to_lower(key) == Gdk.KEY_p
                and modifiers == Gdk.ModifierType.CONTROL_MASK and hasattr(self, "workspace_browse")):
            # App window: Ctrl+P browses workspace files (the composer's pin is compact-only).
            self.workspace_browse()
            return True
        if key == Gdk.KEY_Escape and self.recording:
            self.voice_end(True)
        elif key == Gdk.KEY_Escape and self.reveal.get_reveal_child():
            self.leave_search()
        elif (not in_workspace and self.paths and modifiers == Gdk.ModifierType.CONTROL_MASK
              and key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter)):
            selected = self.results.get_selected_row()
            path = self.paths[selected.get_index() if selected else 0]
            if self.add_file(Gio.File.new_for_path(str(path))):
                self.recent_actions.appendleft('find')
                self.leave_search()
        elif (not in_workspace and self.rows and not modifiers
              and key in (Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_Return, Gdk.KEY_KP_Enter)):
            self.navigate(key)
        elif action == 'voice':
            self.voice_start(hold=True)
        elif action == 'fullscreen':
            self.toggle_fullscreen()
        elif action == 'history' and self.app_mode:
            self.focus_chats()
        elif action == 'history':
            self.run_action('history')
        elif action == 'new':
            self.new_chat()
        elif action == 'browse':
            # Ctrl+P only browses files in the app window; the compact launcher ignores it.
            if not (self.app_mode and hasattr(self, "workspace_browse")):
                return False
            self.workspace_browse()
        elif action in ('newtab', 'closetab', 'reopentab'):
            if not self.app_mode:
                return False
            {'newtab': self.new_tab, 'closetab': self.close_tab, 'reopentab': self.reopen_tab}[action]()
        elif action == 'pin' and self.app_mode:
            # Pin belongs to the compact launcher; never consume the key in the app window.
            return False
        elif action and not self.action_available(action):
            return False
        elif action:
            callbacks = {'stop': self.stop, 'quit': self.quit, 'preferences': self.preferences,
                         'shortcuts': self.show_shortcuts, 'about': self.show_about,
                         'pin': self.pin, 'attach': self.choose_files, 'selection': self.selection,
                         'clipboard': lambda: self.selection(True), 'screen': self.screenshot,
                         'window': self.context, 'expand': lambda: self.set_app_mode(not self.app_mode)}
            callbacks[action]()
        else:
            return False
        return True

    def released(self, controller, key, code, mods):
        if getattr(self, "voice_hold", False) and key in (Gdk.KEY_space, Gdk.KEY_Control_L, Gdk.KEY_Control_R):
            self.voice_end()
