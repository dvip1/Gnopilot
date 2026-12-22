"""The app window's chats sidebar.

Topics list their latest few chats: the topic used last leads, open, and the others follow in
alphabetical order, folded. Search opens in a dialog over the window, as in GNOME Builder, with
recent chats while the field is empty; "Show more" opens the same dialog for one topic. The agent
filter is a popover. The sidebar itself stays plain text.
"""
import datetime
import os
from pathlib import Path

from gi.repository import Adw, GLib, Gtk, Pango

from .agents import driver_icon, driver_name
from .const import CHATS_LISTED, CHATS_SHOWN
from .history import identity, local_time
from .palette import ranked
from .projects import key_project, project_key
from .spaces import humanize, list_spaces, split_space
from .tabs import STATES, state_mark

VERTICAL = Gtk.Orientation.VERTICAL
TOPIC_SHOWN = 5  # Chats a topic shows before "Show more"


def day(stamp, today=None):
    local = local_time(stamp)
    if not local:
        return "Earlier"
    date = local.date()
    today = today or datetime.date.today()
    delta = (today - date).days
    if delta <= 0:
        return "Today"
    if delta == 1:
        return "Yesterday"
    if delta < 7:
        return date.strftime("%A")
    return date.strftime("%-d %B %Y" if date.year != today.year else "%-d %B")


def chat_time(session, today, headed):
    """The time of day, or the day itself when no day heading above the row says it."""
    stamp = local_time(session.get("updatedAt"))
    if not stamp:
        return ""
    days = (today - stamp.date()).days
    if headed or days <= 0:
        return stamp.strftime("%H:%M")
    if days == 1:
        return "Yesterday"
    return stamp.strftime("%a" if days < 7 else "%-d %b")


def clear_rows(listbox):
    """Remove only rows from a Gtk.ListBox; remove_all() also unparents the placeholder."""
    while row := listbox.get_row_at_index(0):
        listbox.remove(row)


class ChatRow(Gtk.ListBoxRow):
    """A chat: its title and time, then where it is filed when that adds something."""

    def __init__(self, indent=False):
        super().__init__()
        self.day_label = None
        self._shown = None
        grid = Gtk.Grid(column_spacing=8, row_spacing=1, valign=Gtk.Align.CENTER, css_classes=["chat-row"])
        if indent:
            grid.add_css_class("topic-chat-row")
        self.title = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self.time = Gtk.Label(xalign=1, css_classes=["caption", "dim-label", "numeric"])
        self.mark = Adw.Bin(visible=False)  # What an open tab is doing takes the time's place.
        self.detail = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, visible=False,
                                css_classes=["caption", "dim-label"])
        grid.attach(self.title, 0, 0, 1, 1)
        grid.attach(self.time, 1, 0, 1, 1)
        grid.attach(self.mark, 2, 0, 1, 1)
        grid.attach(self.detail, 0, 1, 2, 1)
        self.set_child(grid)

    def show_chat(self, session, place, time, doing=""):
        self.session = session
        title = session.get("title") or "Untitled Chat"
        agent = driver_name(session["instance"])
        state = (title, agent, place or "", time or "", doing)
        if state == self._shown:
            return
        self._shown = state
        said = STATES[doing]
        self.set_tooltip_text("\n".join(filter(None, (title, agent, said))))
        self.mark.set_child(state_mark(doing) if doing else None)
        self.mark.set_visible(bool(doing))
        self.title.set_label(title)
        self.time.set_label(time)
        self.time.set_visible(bool(time) and not doing)
        self.detail.set_label(place or "")
        self.detail.set_visible(bool(place))
        self.update_property([Gtk.AccessibleProperty.LABEL],
                             [", ".join(filter(None, (title, agent, place, said or time)))])


class MoreRow(Gtk.ListBoxRow):
    """The rest of a topic's chats, opened in a popover."""

    def __init__(self, hidden):
        super().__init__(selectable=False, css_classes=["more-row"])
        self.hidden = hidden
        box = Gtk.Box(spacing=4, css_classes=["topic-chat-row"])
        box.append(Gtk.Label(label=f"Show {hidden} More", xalign=0, css_classes=["dim-label"]))
        self.set_child(box)
        self.update_property([Gtk.AccessibleProperty.LABEL], [f"Show {hidden} more chats"])


def chat_popover(child, **props):
    return Gtk.Popover(child=child, css_classes=["background", "chat-popover"], **props)


def result_list(header_func=None):
    listbox = Gtk.ListBox(css_classes=["navigation-sidebar", "chat-results"])
    if header_func:
        listbox.set_header_func(header_func)
    return listbox


class Sidebar:
    def build_sidebar(self):
        self._chat_row_ids = ()
        self._agent_filter = None
        self._collapsed_topics = set()  # Folded by hand; only the leading topic starts open.
        self._expanded_topics = set()   # Opened by hand.

        self.chat_list = Gtk.ListBox(css_classes=["navigation-sidebar", "chats"])
        self.chat_list.set_header_func(self.chat_header)
        self.chat_list.connect("row-activated", self.open_chat)
        middle = Gtk.GestureClick(button=2)
        middle.connect("released", self._middle_click)
        self.chat_list.add_controller(middle)
        self.chats_status = Gtk.Label(label="Loading chats…", wrap=True, margin_top=24,
                                      margin_start=18, margin_end=18, css_classes=["dim-label"])
        self.chat_list.set_placeholder(self.chats_status)

        # Search: a dialog over the window, as in Builder, listing recent chats until you type
        self._search_open = False
        self._search_topic = None  # Set when "Show more" opened the dialog for one topic.
        self._picking_filter = False
        self.chat_search = Gtk.SearchEntry(placeholder_text="Search Chats", hexpand=True,
                                           css_classes=["search-dialog-entry"])
        self.chat_search.update_property([Gtk.AccessibleProperty.LABEL], ["Search Chats"])
        self.chat_search.connect("search-changed", lambda *_: self._search_open and self.draw_search())
        self.chat_search.connect("stop-search", self._stop_search)
        self.chat_search.connect("activate", lambda *_: self._open_first_result())
        close = Gtk.Button(icon_name="window-close-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Close",
                           css_classes=["circular"])
        close.update_property([Gtk.AccessibleProperty.LABEL], ["Close search"])
        close.connect("clicked", lambda *_: self.search_dialog.close())
        top = Gtk.Box(spacing=12, css_classes=["search-dialog-top"])
        top.append(self.chat_search)
        top.append(close)
        self.search_list = result_list(self.search_header)
        self.search_list.connect("row-activated", self.open_result)
        self.search_status = Adw.StatusPage(icon_name="system-search-symbolic", title="Type to Search",
                                            description="Find a chat by its title, topic or agent",
                                            css_classes=["compact"])
        self.chat_count = Gtk.Label(visible=False, wrap=True, xalign=0,
                                    css_classes=["caption", "dim-label", "chat-count"])
        results = Gtk.Box(orientation=VERTICAL)
        results.append(Gtk.ScrolledWindow(child=self.search_list, vexpand=True,
                                          hscrollbar_policy=Gtk.PolicyType.NEVER))
        results.append(self.chat_count)
        self.search_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, vexpand=True)
        self.search_stack.add_named(results, "results")
        self.search_stack.add_named(self.search_status, "status")
        view = Adw.ToolbarView(content=self.search_stack, top_bar_style=Adw.ToolbarStyle.RAISED)
        view.add_top_bar(top)
        self.search_dialog = Adw.Dialog(child=view, title="Search Chats", content_width=640, content_height=560,
                                        css_classes=["search-dialog"])
        self.search_dialog.connect("closed", self._search_closed)
        self.chat_search_button = Gtk.Button(icon_name="system-search-symbolic", tooltip_text="Search Chats (Ctrl+F)")
        self.chat_search_button.update_property([Gtk.AccessibleProperty.LABEL], ["Search Chats"])
        self.chat_search_button.connect("clicked", lambda *_: self.focus_chats())

        # Filter by agent, offered once chats come from more than one
        self.filter_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["navigation-sidebar"])
        self.filter_list.connect("row-activated", self._pick_filter)
        filter_box = Gtk.Box(orientation=VERTICAL, spacing=2, width_request=220)
        filter_box.append(Gtk.Label(label="Show Chats From", xalign=0,
                                    css_classes=["caption-heading", "dim-label", "popover-heading"]))
        filter_box.append(self.filter_list)
        self.filter_popover = chat_popover(filter_box)
        self.filter_popover.connect("closed", self._popover_closed)
        self.filter_label = Gtk.Label(label="All Agents", xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        filter_line = Gtk.Box(spacing=6)
        filter_line.append(self.filter_label)
        filter_line.append(Gtk.Image(icon_name="pan-down-symbolic", css_classes=["dim-label"]))
        self.filter_button = Gtk.MenuButton(child=filter_line, popover=self.filter_popover,
                                            css_classes=["flat", "agent-filter"], visible=False)
        self.filter_button.update_property([Gtk.AccessibleProperty.LABEL], ["Filter chats by agent"])
        self.filter_button.set_create_popup_func(lambda *_: self.draw_filter())

        new = Gtk.Button(icon_name="chat-message-new-symbolic", tooltip_text="New Chat (Ctrl+N)")
        new.update_property([Gtk.AccessibleProperty.LABEL], ["New Chat"])
        new.connect("clicked", lambda *_: self.new_chat())
        self.new_button = new
        self.chats_title = Adw.WindowTitle(title="Chats")
        bar = Adw.HeaderBar(show_end_title_buttons=False, title_widget=self.chats_title)
        bar.pack_start(new)
        bar.pack_end(self.main_menu())
        bar.pack_end(self.chat_search_button)
        self.chat_scroll = Gtk.ScrolledWindow(child=self.chat_list, vexpand=True,
                                              hscrollbar_policy=Gtk.PolicyType.NEVER)
        sidebar = Adw.ToolbarView(content=self.chat_scroll)
        sidebar.add_top_bar(bar)
        sidebar.add_top_bar(self.filter_button)
        return sidebar

    # Shared

    def _agent_ok(self, session):
        return self._agent_filter is None or session["instance"] == self._agent_filter

    def _topic_of(self, session, _cache=None):
        top, sub = split_space(self.chat_space(session, _cache=_cache) or "")
        if not top and (project := self.chat_project(session)) is not None:
            return project_key(project), None
        return top or "general", sub

    def _topic_title(self, gkey, catalog):
        if gkey == "general":
            return "General"
        if (project := key_project(gkey)) is not None:
            return self.project_map().label(project)
        return catalog[gkey].title if gkey in catalog else humanize(gkey)

    def _place(self, session, catalog, _cache=None):
        gkey, sub = self._topic_of(session, _cache)
        title = self._topic_title(gkey, catalog)
        return f"{title} › {sub}" if sub else title

    def _active(self):
        backend = self.front.state["backend"]
        return (backend.instance_id, backend.session or backend.loading)

    def _catalog(self):
        if hasattr(self, "_spaces_cache"):
            return self._spaces_cache()[1]
        return {info.key: info for info in list_spaces(self.scratch_dir())}

    def open_session(self, session, *, reveal_topic=False, new_tab=False):
        there = self.tab_with(session)
        current = there is self.front
        if there is not None and not current:
            self.select_tab(there)
            current = True
        elif not current and self.app_mode and (new_tab or self.busy or self.shell_runs or self.running_subagents()):
            # A chat that is working is never interrupted: the other one opens beside it.
            self.new_tab()
            self.chat.new_tab = False
        if not current and self.navigation_blocked("switching chats"):
            self.draw_chats()
            return
        if reveal_topic:
            topic, _ = self._topic_of(session)
            self._collapsed_topics.discard(topic)
            self._expanded_topics.add(topic)
            if current:
                self.draw_chats()
        if current:
            self.focus_editor()
            return
        prev_draft = self.saved_draft
        if self.saved_draft is None:
            # Keep the draft; restoring a chat starts from a reset.
            bound = self.buffer.get_iter_at_mark(self.buffer.get_selection_bound()).get_offset()
            self.saved_draft = (self.input(), self.buffer.props.cursor_position, bound)
        if not self.restore(session):
            self.saved_draft = prev_draft
            return
        if reveal_topic:
            self.draw_chats()
        self.focus_editor()

    def _popover_closed(self, *_):
        if getattr(self, "_picking_filter", False):
            self._picking_filter = False
            if self.app_layout.get_collapsed() and self.app_layout.get_show_sidebar():
                return
        # Escape or a click outside hands the keyboard back to the draft.
        def settle():
            if (self.app_mode and self.window and self.window.get_visible()
                    and not self.modal and not self.window.get_visible_dialog()
                    and not self._search_open and not any(
                    p.get_visible() for p in (self.filter_popover,))):
                self.focus_editor()
            return False
        GLib.idle_add(settle)

    # Topics

    def draw_chats(self):
        if not self.app_mode:
            return
        if self._search_open:
            self.draw_search()
        if self.sessions is None:
            clear_rows(self.chat_list)
            self._chat_row_ids = ()
            self.chats_status.set_label("Loading chats…")
            return
        self.update_filter()
        cache = self._spaces_cache() if hasattr(self, "_spaces_cache") else None
        catalog = cache[1] if cache is not None else self._catalog()
        sessions = [s for s in self.sessions if self._agent_ok(s)]
        if self._agent_filter and self.sessions:
            self.chats_status.set_label(f"No chats with {driver_name(self._agent_filter)}")
        else:
            self.chats_status.set_label("No chats yet")
        today = datetime.date.today()
        active = self._active()
        states = self.open_states()

        grouped = {}
        for session in sessions:  # Newest first, so the first topic is the one used last.
            gkey, sub = self._topic_of(session, cache)
            grouped.setdefault(gkey, []).append((session, sub))
        order = list(grouped)
        if order:
            # The others keep one order, General last, so a reply elsewhere doesn't reshuffle them.
            order[1:] = sorted(order[1:], key=lambda k: (k == "general", self._topic_title(k, catalog).casefold()))
        # With several tabs, the projects they belong to lead, in the order of the tabs.
        opened = [key for key in dict.fromkeys(
            next((g for g, entries in grouped.items() if any(identity(e[0]) == ident for e in entries)), None)
            for ident in states) if key]
        if opened:
            order = opened + sorted((k for k in grouped if k not in opened),
                                    key=lambda k: (k == "general", self._topic_title(k, catalog).casefold()))
        leading = len(opened) or 1

        display = []  # (kind, session, sub, gkey, count, collapsed, section, hidden)
        for index, gkey in enumerate(order):
            entries = grouped[gkey]
            if index < leading:
                collapsed = gkey in self._collapsed_topics
            else:
                collapsed = gkey not in self._expanded_topics
            section = None
            if index == 0 and (opened or len(order) > 1):
                section = "Open" if opened else "Last Used"
            elif index == leading:
                section = "All Projects"
            if collapsed:
                # A folded topic keeps its first row, hidden, to anchor the header.
                display.append(("anchor", *entries[0], gkey, len(entries), True, section, 0))
                continue
            shown = entries[:TOPIC_SHOWN]
            # The open chat stays in view even when it is older than the topic's latest few.
            shown += [e for e in entries[TOPIC_SHOWN:] if identity(e[0]) == active or identity(e[0]) in states]
            for session, sub in shown:
                display.append(("chat", session, sub, gkey, len(entries), False, section, 0))
            if len(entries) > len(shown):
                display.append(("more", None, None, gkey, len(entries), False, section, len(entries) - len(shown)))

        target_ids = tuple((kind, identity(s) if s else None, gkey, self._topic_title(gkey, catalog),
                            count, collapsed, section, hidden)
                           for kind, s, _, gkey, count, collapsed, section, hidden in display)
        selected = None
        if target_ids == self._chat_row_ids:
            for index, (kind, session, sub, *_) in enumerate(display):
                row = self.chat_list.get_row_at_index(index)
                if row is None:
                    break
                if kind == "chat":
                    row.show_chat(session, sub, chat_time(session, today, False), states.get(identity(session), ""))
                    if identity(session) == active:
                        selected = row
        else:
            vadj = self.chat_scroll.get_vadjustment()
            saved_scroll = vadj.get_value()
            clear_rows(self.chat_list)
            self._chat_row_ids = target_ids
            for kind, session, sub, gkey, count, collapsed, section, hidden in display:
                if kind == "more":
                    row = MoreRow(hidden)
                else:
                    row = ChatRow(indent=True)
                    row.show_chat(session, sub, chat_time(session, today, False), states.get(identity(session), ""))
                if collapsed:
                    row.get_child().set_visible(False)
                    row.set_activatable(False)
                    row.set_selectable(False)
                    row.set_tooltip_text(None)
                    row.add_css_class("collapsed-anchor")
                info = catalog.get(gkey)
                row.group_key = gkey
                row.group_title = self._topic_title(gkey, catalog)
                row.group_count = count
                row.group_is_project = bool(info and info.is_project)
                row.group_collapsed = collapsed
                row.group_section = section
                self.chat_list.append(row)
                if kind == "chat" and identity(session) == active:
                    selected = row
            if saved_scroll > 0:
                vadj.set_value(min(saved_scroll, max(0, vadj.get_upper() - vadj.get_page_size())))
        if selected is not None:
            self.chat_list.select_row(selected)
        else:
            self.chat_list.unselect_all()

    def _toggle_topic_group(self, gkey):
        index, collapsed = 0, False
        while (row := self.chat_list.get_row_at_index(index)) is not None:
            if getattr(row, "group_key", None) == gkey:
                collapsed = row.group_collapsed
                break
            index += 1
        if collapsed:
            self._collapsed_topics.discard(gkey)
            self._expanded_topics.add(gkey)
        else:
            self._expanded_topics.discard(gkey)
            self._collapsed_topics.add(gkey)
        self.draw_chats()

    def chat_header(self, row, before):
        gkey = row.group_key
        if before is not None and getattr(before, "group_key", None) == gkey:
            row.set_header(None)
            return
        outer = Gtk.Box(orientation=VERTICAL)
        if row.group_section:
            outer.append(Gtk.Label(label=row.group_section, xalign=0,
                                   css_classes=["caption-heading", "dim-label", "topic-section"]))
        head = Gtk.Box(spacing=2, css_classes=["topic-header"])
        outer.append(head)
        toggle = Gtk.Button(css_classes=["flat", "topic-header-btn"], hexpand=True, focus_on_click=False,
                            tooltip_text=("Show" if row.group_collapsed else "Hide") + " Chats in This Topic")
        content = Gtk.Box(spacing=6)
        content.append(Gtk.Label(label=row.group_title, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END,
                                 css_classes=["topic-name"]))
        content.append(Gtk.Label(label=str(row.group_count), css_classes=["caption", "dim-label", "numeric"]))
        content.append(Gtk.Image(icon_name="pan-end-symbolic" if row.group_collapsed else "pan-down-symbolic",
                                 pixel_size=12, css_classes=["dim-label", "topic-chevron"]))
        toggle.set_child(content)
        toggle.connect("clicked", lambda *_, k=gkey: self._toggle_topic_group(k))
        toggle.update_property([Gtk.AccessibleProperty.LABEL], [f"{row.group_title}, {row.group_count} chats"])
        toggle.update_state([Gtk.AccessibleState.EXPANDED], [int(not row.group_collapsed)])
        head.append(toggle)
        add = Gtk.Button(icon_name="list-add-symbolic", css_classes=["flat", "topic-add"], focus_on_click=False,
                         tooltip_text=f"New Chat in {row.group_title}")
        add.update_property([Gtk.AccessibleProperty.LABEL], [f"New Chat in {row.group_title}"])
        add.connect("clicked", lambda *_, k=(None if gkey == "general" else gkey): self.new_chat_in_space(k))
        head.append(add)
        row.set_header(outer)

    def open_chat(self, _, row):
        if isinstance(row, MoreRow):
            self.show_more(row)
        elif not getattr(row, "group_collapsed", False):
            self.open_session(row.session)

    def _middle_click(self, _gesture, _presses, _x, y):
        row = self.chat_list.get_row_at_y(int(y))
        if isinstance(row, ChatRow) and not getattr(row, "group_collapsed", False):
            self.open_session(row.session, new_tab=True)

    def show_more(self, row):
        """A topic's older chats, in the search dialog narrowed to that topic."""
        self.focus_chats(topic=row.group_key)

    def open_result(self, listbox, row):
        if listbox is self.search_list:
            self.search_dialog.close()
        self.open_session(row.session, reveal_topic=True)

    # Search

    def focus_chats(self, topic=None):
        """Ctrl+F and the search button: search chats, starting from the recent ones.
        With a topic, "Show more": that topic's chats, searchable among themselves."""
        if self._search_open or not self.app_mode:
            return
        self._search_topic = topic
        title = self._topic_title(topic, self._catalog()) if topic else ""
        self.chat_search.set_placeholder_text(f"Search {title}" if topic else "Search Chats")
        self.search_dialog.set_title(title or "Search Chats")
        if self.chat_search.get_text():
            self.chat_search.set_text("")
        self._search_open = True
        self.draw_search()
        self.search_dialog.present(self.window)
        self.search_dialog.set_focus(self.chat_search)

    def _search_closed(self, *_):
        self._search_open = False
        self._search_topic = None
        self.chat_search.set_text("")
        self._popover_closed()

    def _stop_search(self, *_):
        # Escape clears what was typed first, then closes.
        if self.chat_search.get_text():
            self.chat_search.set_text("")
        else:
            self.search_dialog.close()

    def _open_first_result(self):
        # Enter can arrive before Gtk.SearchEntry emits its delayed search-changed.
        self.draw_search()
        row = self.search_list.get_selected_row() if not self.chat_search.get_text() else None
        row = row or self.search_list.get_row_at_index(0)
        if row is not None:
            self.open_result(self.search_list, row)

    def search_header(self, row, before):
        label = row.day_label
        if label is None or (before is not None and before.day_label == label):
            row.set_header(None)
        elif not isinstance(row.get_header(), Gtk.Label) or row.get_header().get_label() != label:
            row.set_header(Gtk.Label(label=label, xalign=0, css_classes=["caption-heading", "dim-label", "chat-day"]))

    def draw_search(self):
        if self.sessions is None:
            clear_rows(self.search_list)
            self.show_search_status("Loading Conversations…", "")
            return
        query = self.chat_search.get_text().strip().casefold()
        cache = self._spaces_cache() if hasattr(self, "_spaces_cache") else None
        catalog = cache[1] if cache is not None else self._catalog()
        topic = self._search_topic
        entries = []
        for s in self.sessions:
            if not self._agent_ok(s):
                continue
            gkey, sub = self._topic_of(s, cache)
            if topic is not None and gkey != topic:
                continue
            entries.append((s, gkey, sub))

        def fields(entry):
            s, gkey, sub = entry
            space_key = f"{gkey}/{sub}" if sub else ("" if gkey == "general" else gkey)
            cwd = s.get("cwd") or ""
            return (s.get("title") or s["sessionId"], driver_name(s["instance"]), s["instance"],
                    space_key, self._topic_title(gkey, catalog), sub or "",
                    os.path.basename(cwd.rstrip("/")) if cwd else "")

        # Empty, it lists recent chats by day; typed, the best matches first.
        results = ranked(entries, query, fields) if query else entries
        if not results:
            clear_rows(self.search_list)
            if query:
                self.show_search_status("No Results Found", "Try a different search")
            else:
                self.show_search_status("Type to Search", "Find a chat by its title, topic or agent")
            return
        self.search_stack.set_visible_child_name("results")
        truncated = getattr(self.backend, "list_truncated", False)
        self.chat_count.set_visible(len(results) > CHATS_SHOWN or truncated)
        if len(results) > CHATS_SHOWN:
            self.chat_count.set_label(f"Showing {CHATS_SHOWN} of {len(results)} chats · Keep typing to narrow")
        elif truncated:
            self.chat_count.set_label(f"Showing the latest {CHATS_LISTED} chats from this agent")
        today = datetime.date.today()
        active = self._active()
        visible = results[:CHATS_SHOWN]
        selected = None
        for idx, (session, gkey, sub) in enumerate(visible):
            row = self.search_list.get_row_at_index(idx)
            if row is None:
                row = ChatRow()
                self.search_list.append(row)
            # Within one topic, only a subtopic is worth naming.
            if topic:
                place = sub
            else:
                title = self._topic_title(gkey, catalog)
                place = f"{title} › {sub}" if sub else title
            row.show_chat(session, place, chat_time(session, today, not query))
            row.day_label = None if query else day(session.get("updatedAt"), today)
            if identity(session) == active:
                selected = row
        while (extra := self.search_list.get_row_at_index(len(visible))) is not None:
            self.search_list.remove(extra)
        self.search_list.invalidate_headers()
        if query:
            first = self.search_list.get_row_at_index(0)
            if first is not None:
                self.search_list.select_row(first)
        elif selected is not None:
            self.search_list.select_row(selected)
        else:
            self.search_list.unselect_all()

    def show_search_status(self, title, description):
        self.search_status.set_title(title)
        self.search_status.set_description(description)
        self.chat_count.set_visible(False)
        self.search_stack.set_visible_child_name("status")

    # Agent filter

    def _agents_in_use(self):
        return list(dict.fromkeys(s["instance"] for s in self.sessions or ()))

    def update_filter(self):
        agents = self._agents_in_use()
        if self._agent_filter not in agents:
            self._agent_filter = None
        self.filter_button.set_visible(len(agents) > 1)
        self.filter_label.set_label(driver_name(self._agent_filter) if self._agent_filter else "All Agents")
        self.filter_button.update_property([Gtk.AccessibleProperty.LABEL],
                                           ["Show Chats From: " + self.filter_label.get_label()])

    def draw_filter(self):
        clear_rows(self.filter_list)
        for value in (None, *self._agents_in_use()):
            box = Gtk.Box(spacing=8)
            if value:
                box.append(Gtk.Image(icon_name=driver_icon(value), pixel_size=16))
            box.append(Gtk.Label(label=driver_name(value) if value else "All Agents", xalign=0, hexpand=True))
            box.append(Gtk.Image(icon_name="object-select-symbolic", css_classes=["check"],
                                 opacity=1 if value == self._agent_filter else 0))
            row = Gtk.ListBoxRow(child=box)
            row.value = value
            self.filter_list.append(row)

    def _pick_filter(self, _, row):
        self._agent_filter = row.value
        self._picking_filter = True
        self.filter_popover.popdown()
        self.draw_chats()
