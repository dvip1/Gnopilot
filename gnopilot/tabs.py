"""Tabs: several chats open at once in the app window, each with its own agent, draft and page.

A `Chat` holds everything that belongs to one chat. The window's code keeps using plain names such as
`self.thread`; on the Launcher those forward to the chat in use (see `ChatState`). That is the tab on
screen, except while something from another tab runs: an agent's event or a timer set with `bound()`."""
from contextlib import contextmanager
import itertools
import json
from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from .agents import driver_name
from .history import identity
from .projects import project_key
from .settings import write_private
from .shortcuts import LOCAL
from .spaces import shorten_home

VERTICAL = Gtk.Orientation.VERTICAL
PROJECTS_SHOWN = 4    # Recent projects offered in a new tab.
REOPENED = 12         # Tabs brought back after a restart, and closed tabs remembered.

# What each tab owns. Everything else on the Launcher belongs to the window.
CHAT_STATE = """
frame _answer_chunks _turn_chunks _replay_role _replay_chunks _button_state system_hint _instructions_sent
chat_name _agent_workspace _workspace_probe _workspace_confirmed backend local_only _project_votes
_space_context_sent _space_snapshot active_space _workspace_explicit_cwd _workspace_is_replay
_workspace_cwd _no_project
answer answer_ready approvals asked denied tools subagent_groups busy failed generation follow unseen grow_pending
last_announcement last_answer latest_actions latest_paste edit_prompt response sent sent_items
items chat_items saved_draft undo _undoing live_run progress status status_icon status_phase
slumped caught catch_timer oops_timer escape_timer notice_timer mic_timer record_timer
capture recording voice_hold visual_bridge auth_link card_host
search_id rows paths verb resize_animation fade _history_target _editor_height_idle _compact_idle
root clamp heading title_label thread thread_selection history adj jump jump_label permissions line
composer mark editor buffer entry_scroll hint slash button
attach_menu attach_rows tool_buttons recent expand pin_icon mic mic_button
agent_button agent_icon agent_label agent_thinking_label space_button space_button_icon space_button_label
note results panel empty_result controls enter_label attach_hint reveal chips chips_scroll suggestions
offer_button offer_extra offer_handler offer_extra_handler undo_bar undo_button
empty_chat empty_title empty_detail hero start_buttons start_list project_list
shell_mode shell_runs shell_mark shell_hint shell_hint_label _shell_at _shell_typing _shell_filling
""".split()

_generations = itertools.count(1)


def next_generation():
    """Never the same twice, so a late result can't be taken for one that belongs to another tab."""
    return next(_generations)


class Chat:
    def __init__(self):
        self.page = None       # Its Adw.TabPage, once the window has one.
        self.closed = False
        self.unread = False    # A reply finished here while another tab was on screen.
        self.ran = False       # The same for a command of the user's.
        self.saved = None      # The session to load when this tab is first opened.
        self.shown = None      # What its tab says now.
        self.listed = False    # The sidebar knows about the turn that is running.
        self.woken = False     # The agent started the running turn by itself.
        self.new_tab = False   # Opened as a new tab, so its empty page offers projects.
        self.state = {name: None for name in (
            "frame", "_replay_role", "_button_state", "_agent_workspace", "_workspace_probe", "_project_votes",
            "_space_snapshot", "active_space", "asked", "latest_actions", "latest_paste",
            "edit_prompt", "response", "saved_draft", "undo", "live_run", "status_icon", "status_phase", "caught",
            "catch_timer", "oops_timer", "escape_timer", "notice_timer", "mic_timer", "record_timer", "capture",
            "visual_bridge", "auth_link", "resize_animation", "fade", "_editor_height_idle", "_compact_idle",
            "offer_handler", "offer_extra_handler", "_workspace_cwd")}
        self.state.update(dict.fromkeys((
            "system_hint", "_instructions_sent", "_workspace_confirmed", "local_only", "_space_context_sent",
            "_workspace_is_replay", "answer_ready", "busy", "failed", "unseen", "grow_pending", "_undoing",
            "slumped", "recording", "voice_hold", "_no_project", "shell_mode", "_shell_filling"), False))
        self.state.update(chat_name="", last_answer="", sent="", follow=True, _workspace_explicit_cwd=True,
                          approvals={}, tools={}, subagent_groups={}, denied=set(), items=[], chat_items=[], sent_items=[],
                          _answer_chunks=[], _turn_chunks=[], _replay_chunks=[], rows=[], paths=(),
                          shell_runs=[], _shell_at=None, _shell_typing="",
                          search_id=0, generation=next_generation())


class ChatState:
    """A Launcher attribute whose value belongs to the chat in use."""

    def __init__(self, name):
        self.name = name

    def __get__(self, app, owner=None):
        if app is None:
            return self
        try:
            return app.chat.state[self.name]
        except KeyError:
            raise AttributeError(self.name) from None

    def __set__(self, app, value):
        if self.name == "backend" and hasattr(value, "event"):
            # What an agent reports belongs to its own chat, whichever tab is on screen by then.
            value.event = bound(app, value.event)
        app.chat.state[self.name] = value

    def __delete__(self, app):
        app.chat.state.pop(self.name, None)


def bound(app, callback):
    """Run a delayed callback later in the chat that is in use now; never after that tab closed."""
    chat = getattr(app, "chat", None)
    if not isinstance(chat, Chat):
        return callback
    if getattr(callback, "chat", None) is chat:
        return callback

    def run(*args):
        if chat.closed:
            return False
        with app.inside(chat):
            return callback(*args)
    run.chat = chat
    return run


def in_front(app):
    """Whether the chat in use is the one on screen, so window-wide parts may show it."""
    front = getattr(app, "front", None)
    return not isinstance(front, Chat) or app.chat is front


def state_icon(state):
    """Coloured marks, each with its own shape: a warning sign asks, a dot is a new reply."""
    dark = Adw.StyleManager.get_default().get_dark()
    if state == "ask":
        fill = "#f8e45c" if dark else "#9c6e03"
        shape = (f'<path fill="{fill}" fill-rule="evenodd" d="M7.1 1.5a1 1 0 0 1 1.8 0l6 11.6a1 1 0 0 1-.9 1.4H2a1 1 0 '
                 '0 1-.9-1.4zM7 5v5h2V5zm0 6v2h2v-2z"/>')
    else:
        rgba = Adw.StyleManager.get_default().get_accent_color().to_standalone_rgba(dark)
        fill = "#" + "".join(f"{round(c * 255):02x}" for c in (rgba.red, rgba.green, rgba.blue))
        shape = f'<circle fill="{fill}" cx="8" cy="8" r="4"/>'
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16">{shape}</svg>'
    return Gio.BytesIcon.new(GLib.Bytes.new(svg.encode()))


STATES = {"ask": "Needs your permission", "work": "Working", "run": "Running a command", "new": "New reply",
          "ran": "Command finished", "": ""}


def state_mark(state):
    if state in ("work", "run"):
        return Adw.Spinner(width_request=16, height_request=16)
    return Gtk.Image(gicon=state_icon(state), pixel_size=16)


class ChatEditor(Gtk.TextView):
    """The draft. In a tab that isn't on screen it never takes the keyboard from the one that is."""

    def __init__(self, app, **props):
        super().__init__(**props)
        self.app, self.chat = app, app.chat

    def do_grab_focus(self):
        if self.app.front is not self.chat:
            return False
        return Gtk.TextView.do_grab_focus(self)


class Tabs:
    """Mixin on Launcher: the open chats, the tab bar, and what follows the selected tab."""

    def init_chats(self):
        self._inside = []
        self.front = Chat()
        self.chats = [self.front]
        self.tab_view = None
        self._tabs_idle = 0
        self._tabs_shown = None
        self._tabs_restored = False
        self._tabs_saved = None
        self._tab_confirmed = set()
        self._closed_tabs = []
        self._menu_chat = None

    @property
    def chat(self):
        """The chat in use: the one on screen, or the one a background event belongs to."""
        return self._inside[-1] if self._inside else self.front

    @contextmanager
    def inside(self, chat):
        self._inside.append(chat)
        try:
            yield chat
        finally:
            self._inside.pop()

    def each_chat(self):
        """Every open chat in turn, in use while the loop body runs."""
        for chat in list(self.chats):
            if not chat.closed:
                with self.inside(chat):
                    yield chat

    # The window's parts

    def build_tabs(self):
        """The pages and their bar. The bar shows from the second tab; narrow windows get a counter."""
        self.tab_view = Adw.TabView(shortcuts=(
            Adw.TabViewShortcuts.CONTROL_TAB | Adw.TabViewShortcuts.CONTROL_SHIFT_TAB
            | Adw.TabViewShortcuts.CONTROL_PAGE_UP | Adw.TabViewShortcuts.CONTROL_PAGE_DOWN
            | Adw.TabViewShortcuts.CONTROL_SHIFT_PAGE_UP | Adw.TabViewShortcuts.CONTROL_SHIFT_PAGE_DOWN
            | Adw.TabViewShortcuts.ALT_DIGITS))
        self.tab_bar = Adw.TabBar(view=self.tab_view, autohide=True)
        self.tab_banner = Adw.Banner(button_label="Show Tab", use_markup=False)
        self.tab_banner.connect("button-clicked", lambda *_: self._banner_chat and self.select_tab(self._banner_chat))
        self._banner_chat = None
        self.new_tab_button = Gtk.Button(icon_name="tab-new-symbolic", tooltip_text="New Tab (Ctrl+T)")
        self.new_tab_button.update_property([Gtk.AccessibleProperty.LABEL], ["New Tab"])
        self.new_tab_button.connect("clicked", lambda *_: self.new_tab())
        self.tab_count = Adw.TabButton(view=self.tab_view, visible=False, tooltip_text="Open Chats")
        self.tab_count.connect("clicked", lambda *_: self.show_open_chats())
        for name, callback in (("tab-new", self.new_tab), ("tab-reopen", self.reopen_tab),
                               ("tab-folder", self._open_tab_folder), ("tab-terminal", self._open_tab_terminal),
                               ("tab-close-others", self._close_other_tabs),
                               ("tab-close", lambda: self.close_tabs([self._menu_chat or self.front]))):
            self.menu_action(name, callback)
        show = Gio.SimpleAction.new("show-chat", GLib.VariantType.new("u"))
        show.connect("activate", self._show_notified)
        self.add_action(show)
        menu = Gio.Menu()
        for rows in ((("_New Tab", "tab-new", "newtab"), ("_Reopen Closed Tab", "tab-reopen", "reopentab")),
                     (("_Open Folder", "tab-folder", None), ("Open in _Terminal", "tab-terminal", None)),
                     (("Close _Other Tabs", "tab-close-others", None), ("_Close", "tab-close", "closetab"))):
            section = Gio.Menu()
            for text, action, key in rows:
                item = Gio.MenuItem.new(text, "app." + action)
                if key:
                    item.set_attribute_value("accel", GLib.Variant.new_string(LOCAL[key][1]))
                section.append_item(item)
            menu.append_section(None, section)
        self.tab_view.set_menu_model(menu)
        self.tab_view.connect("setup-menu", self._tab_menu)
        self.tab_view.connect("notify::selected-page", self._tab_selected)
        self.tab_view.connect("close-page", self._tab_closing)
        style = Adw.StyleManager.get_default()
        for prop in ("dark", "accent-color"):
            style.connect("notify::" + prop, lambda *_: self._restyle_tabs())
        self._add_page(self.front)

    def _restyle_tabs(self):
        self._tabs_shown = None
        for chat in self.chats:
            chat.shown = None
        self.queue_tabs()

    def _add_page(self, chat):
        chat.page = self.tab_view.append(chat.state["clamp"])
        chat.page.set_title("New Chat")

    def _chat_of(self, page):
        return next((chat for chat in self.chats if chat.page is page), None)

    def _sync_tab_count(self):
        narrow = self.app_layout.get_collapsed()  # The same width that folds the sidebar away.
        self.tab_bar.set_visible(not narrow)
        self.tab_count.set_visible(narrow and self.tab_view.get_n_pages() > 1)

    # Opening and switching

    def new_tab(self, *, saved=None, select=True):
        """Open another chat beside the others. With `saved`, that session loads when the tab is opened."""
        before = self.chat
        chat = Chat()
        chat.saved = saved
        chat.new_tab = saved is None
        local, agent = before.state["local_only"], before.state["backend"].instance_id
        self.chats.append(chat)
        with self.inside(chat):
            self.local_only = local and saved is None
            self.backend = self.make_backend(saved["instance"] if saved else agent)
            self.build_chat()
            self.root.set_size_request(-1, -1)
            self.root.add_css_class("app")
            self.clamp.set_child(self.root)
            self.reset()
            if saved:
                self.title_label.set_label(" ".join((saved.get("title") or "Untitled Chat").split())[:120])
            self.sync_page_mode()
        self._add_page(chat)
        if select:
            self.select_tab(chat)
            if not self.local_only and not self.backend.unavailable and not self.chat.state["busy"]:
                self.backend.warm()
        self.queue_tabs()
        return chat

    def select_tab(self, chat):
        if not chat.closed and chat.page is not None:
            self.tab_view.set_selected_page(chat.page)
            if chat is not self.front:
                self._bring_front(chat)

    def _show_notified(self, _action, target):
        """A notification was clicked: open the tab it came from."""
        chat = next((c for c in self.chats if id(c) & 0xffffffff == target.get_uint32()), None)
        self.present_launcher()
        if chat is not None:
            self.select_tab(chat)

    def _tab_selected(self, *_):
        chat = self._chat_of(self.tab_view.get_selected_page())
        if chat is not None and chat is not self.front:
            self._bring_front(chat)

    def _bring_front(self, chat):
        """Show a chat: the header, sidebar, workspace panel and Pip all follow it."""
        old = self.front
        if not old.closed:
            with self.inside(old):
                self.voice_end()  # What was said so far still lands in that tab's draft.
                self.card_host.stop()
                self.close_space_popover()
                if not self.app_mode:
                    self.window.set_content(None)
                    self.root.set_size_request(-1, -1)
                    self.root.add_css_class("app")
                    self.clamp.set_child(self.root)
        self.front = chat
        # A click in the old tab may have led here; what follows is meant for the new one.
        self._inside[:] = [chat if c is old else c for c in self._inside]
        with self.inside(chat):
            chat.unread = chat.ran = False
            if not self.app_mode:
                self.clamp.set_child(None)
                self.root.remove_css_class("app")
                self.root.set_size_request(self.launcher_width, -1)
                self.window.set_content(self.root)
            self.sync_page_mode()
            self.app_title.set_title(self.title_label.get_label() or "New Chat")
            self._context_key = None
            self.show_workspace()
            self.update_space_ui()
            self.update_pip()
            self.draw_pip()
            self.draw_context()
            self.workspace.refresh_subagents()
            saved, chat.saved = chat.saved, None
            if saved and not self.restore(saved):
                chat.saved = saved
            self.draw_chats()
            self.sync_tabs()
        focus = self.window.get_focus()
        if focus is None or not focus.is_ancestor(self.tab_bar):
            self.focus_editor()

    def tab_with(self, session):
        """The open tab holding this session, if there is one."""
        wanted = identity(session)
        return next((chat for chat in self.chats if self._session_of(chat) == wanted), None)

    @staticmethod
    def _session_of(chat):
        if chat.saved:
            return identity(chat.saved)
        backend = chat.state.get("backend")
        session = getattr(backend, "session", None) or getattr(backend, "loading", None)
        return (backend.instance_id, session) if session else None

    # Closing

    def close_tab(self):
        """Ctrl+W: close this tab, or the window when it is the only one."""
        if len(self.chats) == 1:
            self.window.close()
        else:
            self.close_tabs([self.front])

    def _close_other_tabs(self):
        keep = self._menu_chat if self._menu_chat in self.chats else self.front
        self.close_tabs([chat for chat in self.chats if chat is not keep])

    def close_tabs(self, chats):
        chats = [chat for chat in chats if chat in self.chats]
        if not chats:
            return
        helpers = {}
        for chat in chats:
            with self.inside(chat):
                helpers[chat] = 0 if self.busy else self.running_subagents()
        busy = [chat for chat in chats if chat.state["busy"] or chat.state["shell_runs"] or helpers[chat]]
        if not busy:
            self._close_now(chats)
            return
        if len(busy) == 1:
            with self.inside(busy[0]):
                place = self._tab_place()
                count = helpers[busy[0]]
                what = (f"{driver_name(self.backend.instance_id)} is still working" if self.busy else
                        f"{count} subagent{' is' if count == 1 else 's are'} still working" if count else
                        "A command is still running")
                body = (what
                        + (f" in {place}" if place else "") + "."
                        # Commands alone make no saved chat.
                        + (" The chat stays in the sidebar." if self.backend.session or self.busy else ""))
        else:
            saved = all(chat.state["busy"] or chat.state["backend"].session for chat in busy)
            body = f"{len(busy)} chats are still working." + (" They stay in the sidebar." if saved else "")
        alert = Adw.AlertDialog(heading="Stop and Close?", body=body, prefer_wide_layout=True)
        alert.add_response("cancel", "Cancel")
        alert.add_response("close", "Stop and Close")
        alert.set_response_appearance("close", Adw.ResponseAppearance.DESTRUCTIVE)
        alert.set_default_response("cancel")
        alert.set_close_response("cancel")
        alert.connect("response", lambda _, response: response == "close" and self._close_now(chats))
        alert.connect("closed", lambda *_: self.dialog_closed(alert))
        self.open_modal(alert)
        alert.present(self.window)

    def _close_now(self, chats):
        for chat in chats:
            if chat in self.chats and len(self.chats) > 1:
                self._tab_confirmed.add(chat)
                self.tab_view.close_page(chat.page)

    def _tab_closing(self, view, page):
        chat = self._chat_of(page)
        if chat is None or chat not in self._tab_confirmed:
            view.close_page_finish(page, False)
            if chat is not None:
                self.close_tabs([chat])
            return True
        self._tab_confirmed.discard(chat)
        self._remember_closed(chat)
        view.close_page_finish(page, True)  # Selects a neighbour first when this one was on screen.
        self._dispose(chat)
        self.queue_tabs()
        self.draw_chats()
        return True

    def _remember_closed(self, chat):
        with self.inside(chat):
            if self.busy and self.sent:
                self.touch_session()  # A first reply cut short would not be in the sidebar otherwise.
            session = chat.saved
            if session is None and (key := self._session_of(chat)):
                session = next((s for s in self.sessions or () if identity(s) == key), None)
            draft, _, _, items = self.draft_snapshot()
        if session or draft or items:
            self._closed_tabs = [*self._closed_tabs, (session, draft, items)][-REOPENED:]

    def _dispose(self, chat):
        with self.inside(chat):
            self.voice_end(True)
            self.card_host.stop()
            for name in ("frame", "catch_timer", "oops_timer", "escape_timer", "notice_timer",
                         "_editor_height_idle", "_compact_idle"):
                if (source := chat.state.get(name)) is not None:
                    GLib.source_remove(source)
                    chat.state[name] = None
            chat.closed = True
            self.end_shell()
            self.backend.close()
            if self.visual_bridge:
                self.visual_bridge.close()
        self.chats.remove(chat)
        if self._menu_chat is chat:
            self._menu_chat = None

    def reopen_tab(self):
        """Bring back the tab closed last, with its draft."""
        if not self._closed_tabs:
            self.notice("No closed tab to reopen")
            return
        session, draft, items = self._closed_tabs.pop()
        if session and (there := self.tab_with(session)) is not None:
            self.select_tab(there)
            return
        self.new_tab(saved=session)
        self.items.extend(items)
        self.draw_chips()
        if draft:
            self.fill(draft)

    def _tab_menu(self, _, page):
        if page is not None:  # Closing the menu reports None before the chosen action runs.
            self._menu_chat = self._chat_of(page)
        self.lookup_action("tab-reopen").set_enabled(bool(self._closed_tabs))

    def _open_tab_folder(self):
        with self.inside(self._menu_chat or self.front):
            self.open_chat_folder()

    def _open_tab_terminal(self):
        with self.inside(self._menu_chat or self.front):
            self.open_terminal()

    # What each tab says

    def tab_state(self, chat):
        if chat.state["approvals"]:
            return "ask"
        if chat.state["busy"]:
            return "work"
        if chat.state["shell_runs"]:
            return "run"
        return "new" if chat.unread else "ran" if chat.ran else ""

    def _tab_place(self):
        """The topic or project of the chat in use, or None when it has none."""
        saved = self.chat.saved
        if saved:
            space = self.chat_space(saved)
            if space:
                return self._topic_title(space.partition("/")[0], self._catalog())
            project = self.chat_project(saved)
        else:
            if info := self.current_space_info():
                return self.topic_name(info)
            project = self.current_project()
        return self.project_map().label(project) if project is not None else None

    def tab_title(self, chat):
        return chat.state["title_label"].get_label() or "New Chat"

    def queue_tabs(self):
        """Refresh the tabs once after whatever is happening now."""
        if self.tab_view is not None and not self._tabs_idle:
            def run():
                self._tabs_idle = 0
                if self.window is not None:
                    self.sync_tabs()
                return False
            self._tabs_idle = GLib.idle_add(run)

    def sync_tabs(self):
        places = {}
        for chat in self.each_chat():
            places[chat] = self._tab_place()
        used = list(places.values())
        for chat, place in places.items():
            title, state = self.tab_title(chat), self.tab_state(chat)
            name = f"{place}: {title}" if place and used.count(place) > 1 else place or title
            tip = "\n".join(filter(None, (title, place, STATES[state])))
            if (name, tip, state) == chat.shown:
                continue
            chat.shown = name, tip, state
            chat.page.set_title(name)
            chat.page.set_tooltip(GLib.markup_escape_text(tip))
            chat.page.set_loading(state in ("work", "run"))
            chat.page.set_icon(state_icon(state) if state in ("ask", "new", "ran") else None)
            chat.page.set_needs_attention(state in ("ask", "new", "ran"))
        self._sync_tab_banner(places)
        shown = tuple((self._session_of(chat), self.tab_state(chat)) for chat in places)
        if shown != self._tabs_shown:
            self._tabs_shown = shown
            self.draw_chats()
        self._save_tabs()

    def _sync_tab_banner(self, places):
        """Two agents in one folder can undo each other's work, so say when another one is busy there."""
        place = places.get(self.front)
        other = next((chat for chat, where in places.items()
                      if chat is not self.front and place and where == place and chat.state["busy"]), None)
        self._banner_chat = other
        if other is not None:
            edits = any(card.data.get("kind") in ("edit", "delete", "move")
                        for _, card in other.state["tools"].values())
            self.tab_banner.set_title(f"Another tab is {'changing files' if edits else 'working'} in {place}")
        self.tab_banner.set_revealed(other is not None)

    def open_states(self):
        """Every session open in a tab and what it is doing, for the sidebar. Empty with one chat."""
        if len(self.chats) < 2:
            return {}
        return {key: self.tab_state(chat) for chat in self.chats if (key := self._session_of(chat))}

    # The narrow window's list of open chats

    def show_open_chats(self):
        count = len(self.chats)
        rows = Gtk.Box(orientation=VERTICAL, spacing=12, margin_top=6, margin_bottom=18,
                       margin_start=12, margin_end=12)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=rows, vexpand=True,
                                                          hscrollbar_policy=Gtk.PolicyType.NEVER))
        title = Adw.WindowTitle(title=f"{count} Open Chats")
        bar = Adw.HeaderBar(title_widget=title, show_start_title_buttons=False, show_end_title_buttons=False)
        dialog = Adw.Dialog(child=view, title="Open Chats", content_width=480, content_height=640)

        def leave(action):
            dialog.close()
            action()
        new = Gtk.Button(icon_name="tab-new-symbolic", tooltip_text="New Tab (Ctrl+T)")
        new.connect("clicked", lambda *_: leave(self.new_tab))
        done = Gtk.Button(label="Done", css_classes=["suggested-action"])
        done.connect("clicked", lambda *_: dialog.close())
        bar.pack_start(new)
        bar.pack_end(done)
        view.add_top_bar(bar)
        for chat in self.each_chat():
            rows.append(self._open_chat_card(chat, dialog, leave))
        self.open_chats = dialog
        dialog.connect("closed", lambda *_: self.focus_editor())
        dialog.present(self.window)

    def _open_chat_card(self, chat, dialog, leave):
        place, title, state = self._tab_place(), self.tab_title(chat), self.tab_state(chat)
        grid = Gtk.Box(spacing=8)
        text = Gtk.Box(orientation=VERTICAL, spacing=2, hexpand=True, valign=Gtk.Align.CENTER)
        name = Gtk.Box(spacing=8)
        if state:
            name.append(state_mark(state))
        name.append(Gtk.Label(label=place or title, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                              css_classes=["heading"]))
        text.append(name)
        phase = self.status_phase[1] if self.busy and self.status_phase else ""
        for line in (title if place else "", phase or STATES[state]):
            if line:
                text.append(Gtk.Label(label=line, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                      css_classes=["caption", "dim-label"]))
        button = Gtk.Button(child=text, hexpand=True, css_classes=["flat", "open-chat"])
        button.update_property([Gtk.AccessibleProperty.LABEL],
                               [", ".join(filter(None, (place, title, STATES[state])))])
        button.connect("clicked", lambda *_: leave(lambda: self.select_tab(chat)))
        close = Gtk.Button(icon_name="window-close-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Close",
                           css_classes=["flat", "circular"])
        close.connect("clicked", lambda *_: leave(
            self.close_tab if len(self.chats) == 1 else lambda: self.close_tabs([chat])))
        grid.append(button)
        grid.append(close)
        card = Gtk.Box(css_classes=["card", "open-chat-card"])
        if chat is self.front:
            card.add_css_class("current")
        card.append(grid)
        return card

    # A new tab's page: pick a project

    def fill_project_list(self):
        """Recent projects first, any other folder, or none; naming one in the message works too."""
        while row := self.project_list.get_row_at_index(0):
            self.project_list.remove(row)
        known = sorted(self.project_map().projects, key=lambda path: path.name.casefold())
        projects = list(dict.fromkeys(
            [*filter(None, map(self.chat_project, self.sessions or ())), *known]))[:PROJECTS_SHOWN]
        chosen = Path(self.backend.selected_cwd) if self.backend.selected_cwd else None
        if chosen and not self._no_project and chosen not in projects:
            projects.insert(0, chosen)

        def add(title, subtitle, icon, picked, action):
            row = Adw.ActionRow(title=title, subtitle=subtitle, use_markup=False, activatable=True)
            row.add_prefix(Gtk.Image(icon_name=icon))
            row.add_suffix(Gtk.Image(icon_name="object-select-symbolic" if picked else "go-next-symbolic"))
            row.connect("activated", lambda *_: action())
            self.project_list.append(row)
        for path in projects:
            add(self.project_map().label(path), shorten_home(path), "folder-symbolic",
                path == chosen and not self._no_project, lambda p=path: self.pick_project(p))
        add("Other Folder…", "", "folder-open-symbolic", False, self._choose_project)
        add("No Project", "", "user-home-symbolic", self._no_project, lambda: self.pick_project(None))

    def pick_project(self, path):
        self._no_project = path is None
        if path is None:
            self.active_space = None
            self._start_in(self.scratch_dir())
            self.update_space_ui()
        else:
            self.apply_space(project_key(path), announce=False)
        self.fill_project_list()
        self.sync_empty_chat(True)
        self.queue_tabs()
        self.editor.grab_focus()

    def _choose_project(self):
        dialog = Gtk.FileDialog(title="Choose Project Folder")
        self.open_modal(dialog)

        def chosen(source, result):
            try:
                folder = source.select_folder_finish(result)
                if folder and folder.get_path():
                    self.pick_project(Path(folder.get_path()))
            except GLib.Error:
                pass
            finally:
                self.dialog_closed(dialog)
        dialog.select_folder(self.window, None, bound(self, chosen))

    # Reopening after a restart: only which sessions were open is written down

    @staticmethod
    def _tabs_path():
        return Path(GLib.get_user_state_dir()) / "gnopilot" / "tabs.json"

    def _save_tabs(self):
        if not self._tabs_restored:
            return
        keys = [key for chat in self._in_order() if (key := self._session_of(chat))]
        keys = keys if len(self.chats) > 1 else []
        if keys == self._tabs_saved:
            return
        self._tabs_saved = keys
        try:
            write_private(self._tabs_path(), json.dumps([list(key) for key in keys]))
        except OSError:
            pass  # The tabs just won't come back after a restart.

    def _in_order(self):
        """The chats as the bar shows them; tabs can be dragged."""
        pages = [self.tab_view.get_nth_page(i) for i in range(self.tab_view.get_n_pages())]
        return [chat for page in pages if (chat := self._chat_of(page)) is not None]

    def restore_tabs(self):
        """The first time the window opens, bring back last time's tabs. Each loads when it is opened."""
        if self._tabs_restored:
            return
        self._tabs_restored = True
        try:
            keys = [tuple(key) for key in json.loads(self._tabs_path().read_text())]
        except (OSError, ValueError, TypeError):
            return
        known = {identity(session): session for session in self.sessions or ()}
        for key in keys[:REOPENED]:
            session = known.get(key)
            if session is not None and self.tab_with(session) is None:
                self.new_tab(saved=session, select=False)


def install(cls):
    """Make every per-chat name on the Launcher forward to the chat in use."""
    for name in CHAT_STATE:
        assert not hasattr(cls, name), f"{name} is already a member of {cls.__name__}"
        setattr(cls, name, ChatState(name))
