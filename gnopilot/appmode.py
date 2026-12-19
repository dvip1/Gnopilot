"""The expanded Hermes window: recent chats, the conversation, and what the chat contains.

The launcher's own widgets move into this layout and back, so the conversation, draft,
attachments and Hermes session are never copied between two windows.
"""
import datetime
import json
import os
from pathlib import Path
import socket

from gi.repository import Adw, Gio, GLib, GObject, Gtk, Pango

from . import companion
from .agents import driver_name
from .answers import AnswerView, export_file
from .const import (CHATS_LISTED, CHATS_SHOWN, CHATS_SIDEBAR_WIDTH, CONTEXT_PANEL_WIDTH, TIGHTEN_BELOW,
                    WINDOW_MIN_SIZE, WINDOW_SIZE)
from .desktop import chip_icon, keycap
from .palette import clear, ranked
from .history import identity, local_time
from .shortcuts import LOCAL
from .spaces import humanize, list_spaces, split_space

VERTICAL = Gtk.Orientation.VERTICAL


def home(path):
    text = str(path)
    root = str(Path.home())
    return "~" + text[len(root):] if text == root or text.startswith(root + "/") else text


def summary(block):
    """One line describing an attachment, without its full contents."""
    if block["type"] == "image":
        return block.get("mimeType", "Image")
    if block["type"] == "resource_link":
        return home(Gio.File.new_for_uri(block["uri"]).get_path() or block["uri"])
    text = block.get("text", "")
    if text.startswith(("Attached file path: ", "Attached folder path: ")):
        return home(text.partition(": ")[2])
    if text.startswith(("Selection:", "Clipboard:", "Previous window:")):
        text = text.partition(":")[2]
    return " ".join(text.split())[:120]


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


class ChatRow(Gtk.ListBoxRow):
    """A chat in the sidebar: its title and time, then the agent and where it is filed."""

    def __init__(self, indent=False):
        super().__init__()
        grid = Gtk.Grid(column_spacing=12, row_spacing=2, css_classes=["chat-row"])
        if indent:
            grid.add_css_class("topic-chat-row")
        self.title = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self.time = Gtk.Label(xalign=1, css_classes=["caption", "dim-label", "numeric"])
        self.detail = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, css_classes=["caption", "dim-label"])
        grid.attach(self.title, 0, 0, 1, 1)
        grid.attach(self.time, 1, 0, 1, 1)
        grid.attach(self.detail, 0, 1, 2, 1)
        self.set_child(grid)

    def show_chat(self, session, place, time):
        self.session = session
        title = session.get("title") or "Untitled chat"
        self.set_tooltip_text(title)
        self.title.set_label(title)
        self.time.set_label(time)
        self.time.set_visible(bool(time))
        self.detail.set_label(" · ".join(filter(None, (driver_name(session["instance"]), place))))


class _AppTitle(Gtk.Box):
    """Header title widget holding the conversation title above the Space breadcrumb split button."""

    def __init__(self, title="New chat"):
        super().__init__(orientation=VERTICAL, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                         spacing=1, css_classes=["app-titlebox"])
        self._label = Gtk.Label(label=title, ellipsize=Pango.EllipsizeMode.END,
                                max_width_chars=42, css_classes=["title"])
        self.append(self._label)

    def get_title(self):
        return self._label.get_label()

    def set_title(self, title):
        self._label.set_label(title or "New chat")


def header(title):
    return Gtk.Label(label=title, xalign=0, css_classes=["heading", "dim-label", "side-heading"])


def clear_rows(listbox):
    """Remove only rows from a Gtk.ListBox; remove_all() also unparents the placeholder."""
    while row := listbox.get_row_at_index(0):
        listbox.remove(row)


def _niri_ipc(sock_path, payload):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        sock.connect(sock_path)
        sock.sendall((json.dumps(payload) + "\n").encode())
        chunks = []
        while chunk := sock.recv(65536):
            chunks.append(chunk)
            if b"\n" in chunk:
                break
        return json.loads(b"".join(chunks).decode().splitlines()[0])


def recenter_niri(width, height):
    """Center our own floating window on Niri without unmapping or dropping keyboard focus."""
    sock_path = os.environ.get("NIRI_SOCKET")
    if not sock_path:
        return False
    try:
        windows = _niri_ipc(sock_path, "Windows").get("Ok", {}).get("Windows", [])
        pid = os.getpid()
        ours = next((w for w in windows if w.get("pid") == pid and w.get("is_floating")), None)
        if not ours:
            return False
        logical = _niri_ipc(sock_path, "FocusedOutput").get("Ok", {}).get("FocusedOutput", {}).get("logical") or {}
        out_w = int(logical.get("width") or 0)
        out_h = int(logical.get("height") or 0)
        if out_w <= 0 or out_h <= 0:
            return False
        x = max(16, (out_w - int(width)) // 2)
        y = max(16, (out_h - 40 - int(height)) // 2)
        _niri_ipc(sock_path, {"Action": {"MoveFloatingWindow": {
            "id": ours["id"], "x": {"SetFixed": float(x)}, "y": {"SetFixed": float(y)},
        }}})
        return True
    except (OSError, ValueError, KeyError, IndexError):
        return False


class AppMode:
    def init_app_mode(self):
        self.app_mode = False
        self.chat_items = []
        self._chat_row_ids = ()
        self._size_reset = False

        # Recent chats
        self.chat_list = Gtk.ListBox(css_classes=["navigation-sidebar", "chats"])
        self.chat_list.set_header_func(self.chat_header)
        self.chat_list.connect("row-activated", self.open_chat)
        self.chats_status = Gtk.Label(label="Loading conversations…", wrap=True, margin_top=24,
                                      margin_start=18, margin_end=18, css_classes=["dim-label"])
        self.chat_list.set_placeholder(self.chats_status)
        self.chat_search = Gtk.SearchEntry(placeholder_text="Search chats", margin_start=6, margin_end=6,
                                           margin_top=2, margin_bottom=6)
        self.chat_search.connect("search-changed", lambda *_: self.draw_chats())
        self.chat_search.connect("stop-search", lambda *_: self.focus_editor())

        # Topics | Recent segmented view toggle
        view_box = Gtk.Box(homogeneous=True, margin_start=6, margin_end=6, margin_bottom=6,
                           css_classes=["linked", "sidebar-switch"])
        topics_content = Gtk.Box(spacing=5, halign=Gtk.Align.CENTER)
        topics_content.append(Gtk.Image(icon_name="folder-symbolic", pixel_size=13))
        topics_content.append(Gtk.Label(label="Topics"))
        self.topics_toggle = Gtk.ToggleButton(child=topics_content,
                                              active=self.settings.layout.sidebar_topics)
        recent_content = Gtk.Box(spacing=5, halign=Gtk.Align.CENTER)
        recent_content.append(Gtk.Image(icon_name="document-open-recent-symbolic", pixel_size=13))
        recent_content.append(Gtk.Label(label="Recent"))
        self.recent_toggle = Gtk.ToggleButton(child=recent_content, group=self.topics_toggle,
                                              active=not self.topics_toggle.get_active())

        def on_sidebar_mode(btn):
            if not btn.get_active():
                return
            self.settings.layout.sidebar_topics = self.topics_toggle.get_active()
            self.save_settings(failure=None)
            self._chat_row_ids = ()
            self.draw_chats()

        self.topics_toggle.connect("toggled", on_sidebar_mode)
        self.recent_toggle.connect("toggled", on_sidebar_mode)
        view_box.append(self.topics_toggle)
        view_box.append(self.recent_toggle)

        new = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="New chat (Ctrl+N)")
        new.update_property([Gtk.AccessibleProperty.LABEL], ["New chat"])
        new.connect("clicked", lambda *_: self.new_chat())
        self.new_button = new
        bar = Adw.HeaderBar(show_end_title_buttons=False, title_widget=Adw.WindowTitle(title="Chats"))
        bar.pack_end(self.main_menu())
        bar.pack_end(new)
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh from the selected agent")
        refresh.connect("clicked", lambda *_: self.load_sessions(force=True))
        bar.pack_start(refresh)
        chats = Gtk.Box(orientation=VERTICAL)
        chats.append(self.chat_search)
        chats.append(view_box)
        self.chat_scroll = Gtk.ScrolledWindow(child=self.chat_list, vexpand=True,
                                              hscrollbar_policy=Gtk.PolicyType.NEVER)
        chats.append(self.chat_scroll)
        self.chat_count = Gtk.Label(visible=False, wrap=True, xalign=0,
                                    css_classes=["caption", "dim-label", "chat-count"])
        chats.append(self.chat_count)
        sidebar = Adw.ToolbarView(content=chats)
        sidebar.add_top_bar(bar)

        # Conversation
        self.app_title = _AppTitle("New chat")
        crumb_box = Gtk.Box(spacing=5)
        self.space_crumb_icon = Gtk.Image(icon_name="folder-symbolic", pixel_size=12)
        self.space_crumb_label = Gtk.Label(label="Auto (Scratch)", ellipsize=Pango.EllipsizeMode.END,
                                           max_width_chars=34)
        crumb_box.append(self.space_crumb_icon)
        crumb_box.append(self.space_crumb_label)
        self.space_crumb = Gtk.Box(spacing=0, halign=Gtk.Align.CENTER, css_classes=["space-crumb", "caption"])
        crumb_main = Gtk.Button(child=crumb_box, css_classes=["flat", "crumb-main"], focus_on_click=False)
        crumb_main.connect("clicked", lambda *_: self.focus_space_panel())
        crumb_drop = Gtk.Button(icon_name="pan-down-symbolic", css_classes=["flat", "crumb-drop"],
                                focus_on_click=False, tooltip_text="Change space")
        crumb_drop.connect("clicked", lambda b: self.open_space_popover(b))
        self.space_crumb.append(crumb_main)
        self.space_crumb.append(crumb_drop)
        self.app_title.append(self.space_crumb)
        self.center_bar = Adw.HeaderBar(show_start_title_buttons=False, title_widget=self.app_title)
        self.panel_toggle = Gtk.ToggleButton(icon_name="sidebar-show-right-symbolic",
                                             tooltip_text="What’s in this chat")
        collapse = Gtk.Button(icon_name="focus-windows-symbolic", tooltip_text="Collapse to launcher (Ctrl+E)")
        collapse.connect("clicked", lambda *_: self.set_app_mode(False))
        self.center_bar.pack_end(self.panel_toggle)
        self.center_bar.pack_end(collapse)
        self.fullscreen_button = Gtk.Button()
        self.fullscreen_button.connect("clicked", self.toggle_fullscreen)
        self.center_bar.pack_start(self.fullscreen_button)
        self.window.connect("notify::fullscreened", self.sync_fullscreen)
        self.sync_fullscreen()
        self.clamp = Adw.Clamp(maximum_size=self.settings.layout.reading_width,
                               tightening_threshold=TIGHTEN_BELOW)
        center = Adw.ToolbarView(content=self.clamp)
        center.add_top_bar(self.center_bar)

        # In this chat
        self.context_box = Gtk.Box(orientation=VERTICAL, spacing=8, css_classes=["context"])
        context_bar = Adw.HeaderBar(show_start_title_buttons=False,
                                    title_widget=Adw.WindowTitle(title="In this chat"))
        panel = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=self.context_box, vexpand=True,
                                                           hscrollbar_policy=Gtk.PolicyType.NEVER))
        panel.add_top_bar(context_bar)

        self.inner = Adw.OverlaySplitView(content=center, sidebar=panel, collapsed=False,
                                          sidebar_position=Gtk.PackType.END,
                                          min_sidebar_width=CONTEXT_PANEL_WIDTH[0],
                                          max_sidebar_width=CONTEXT_PANEL_WIDTH[1])
        self.panel_toggle.bind_property("active", self.inner, "show-sidebar",
                                        GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)
        # Window controls belong at the far right, on whichever pane is outermost.
        self.inner.connect("notify::show-sidebar", lambda split, _: self.center_bar.set_show_end_title_buttons(
            not split.get_show_sidebar()))
        self.app_layout = Adw.OverlaySplitView(sidebar=sidebar, content=self.inner, collapsed=False,
                                               min_sidebar_width=CHATS_SIDEBAR_WIDTH[0],
                                               max_sidebar_width=CHATS_SIDEBAR_WIDTH[1])
        chats_button = Gtk.ToggleButton(icon_name="sidebar-show-symbolic",
                                         tooltip_text="Recent chats (Ctrl+H)")
        self.center_bar.pack_start(chats_button)
        self.app_layout.bind_property("collapsed", chats_button, "visible", GObject.BindingFlags.SYNC_CREATE)
        self.app_layout.bind_property("show-sidebar", chats_button, "active",
                                      GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)
        # Pin prevents uncollapsing from auto-opening an empty context panel, while collapsing folds it away.
        self.inner.set_pin_sidebar(True)
        self.inner.connect("notify::collapsed", lambda split, _: split.get_collapsed() and split.set_show_sidebar(False))
        # Keep collapsed overlay sidebars mutually exclusive so narrow windows never trap focus.
        def sync_overlays(opened, other):
            if opened.get_collapsed() and opened.get_show_sidebar() and other.get_collapsed() and other.get_show_sidebar():
                other.set_show_sidebar(False)
        self.app_layout.connect("notify::show-sidebar", lambda *_: sync_overlays(self.app_layout, self.inner))
        self.inner.connect("notify::show-sidebar", lambda *_: sync_overlays(self.inner, self.app_layout))
        # Narrow or tiled windows fold the side panes over the conversation instead of squeezing it.
        # This also covers the first frames of expanding, before the window has its new size.
        for width, splits in ((1100, (self.inner,)), (820, (self.inner, self.app_layout))):
            point = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(f"max-width: {width}sp"))
            for split in splits:
                point.add_setter(split, "collapsed", True)
            self.window.add_breakpoint(point)
        self.window.connect("close-request", self.closing)
        self.build_empty_chat()

    def main_menu(self):
        """The primary menu: Preferences, Keyboard Shortcuts and About, as in other GNOME apps."""
        menu = Gio.Menu()
        for label, name, accel, callback in (
                ("_Preferences", "preferences", LOCAL["preferences"][1], self.preferences),
                ("_Keyboard Shortcuts", "shortcuts", LOCAL["shortcuts"][1], self.show_shortcuts),
                ("_About Gnopilot", "about", None, lambda: self.preferences("about"))):
            if not self.lookup_action(name):
                action = Gio.SimpleAction.new(name, None)
                action.connect("activate", lambda *_, run=callback: run())
                self.add_action(action)
            item = Gio.MenuItem.new(label, "app." + name)
            if accel:
                # Shown in the menu only; the window's key handler already runs these.
                item.set_attribute_value("accel", GLib.Variant.new_string(accel))
            menu.append_item(item)
        return Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True,
                              tooltip_text="Main Menu")

    # The empty chat: Pip, a question, and a few ways to start

    def build_empty_chat(self):
        inner = Gtk.Box(orientation=VERTICAL, spacing=10, vexpand=True, valign=Gtk.Align.CENTER,
                        css_classes=["empty-chat"])
        self.hero = Gtk.Button(halign=Gtk.Align.CENTER, css_classes=["flat", "pip-hero"], focus_on_click=False,
                               tooltip_text="Hi, I’m Pip")
        self.hero.connect("clicked", lambda button: button.get_child().perk())
        figure = Gtk.Box(orientation=VERTICAL, halign=Gtk.Align.CENTER, css_classes=["pip-stage"])
        figure.append(self.hero)
        figure.append(Gtk.Box(halign=Gtk.Align.CENTER, css_classes=["pip-shadow"]))
        stage = Gtk.Overlay(child=figure, halign=Gtk.Align.CENTER)
        for index, (halign, valign, side, top) in enumerate((
                (Gtk.Align.END, Gtk.Align.START, 18, 18),
                (Gtk.Align.END, Gtk.Align.START, 6, 46),
                (Gtk.Align.START, Gtk.Align.START, 30, 6))):
            stage.add_overlay(Gtk.Label(label="✦", can_target=False, halign=halign, valign=valign,
                                        margin_start=side, margin_end=side, margin_top=top,
                                        accessible_role=Gtk.AccessibleRole.PRESENTATION,
                                        css_classes=["sparkle", f"sparkle-{index}"]))
        self.empty_title = Gtk.Label(label="What should we work on?", css_classes=["title-1"], wrap=True,
                                     justify=Gtk.Justification.CENTER)
        self.empty_detail = Gtk.Label(css_classes=["dim-label"], wrap=True, justify=Gtk.Justification.CENTER)
        starts = Gtk.Grid(column_spacing=10, row_spacing=10, column_homogeneous=True)
        for index, (icon, title, keys, action) in enumerate((
                ("selection-mode-symbolic", "Attach what’s selected in another app", LOCAL["selection"][0],
                 lambda: self.run_action("selection")),
                ("applets-screenshooter-symbolic", "Ask about a screenshot", LOCAL["screen"][0],
                 lambda: self.run_action("screen")),
                ("system-search-symbolic", "Find a local file", "/find", lambda: self.fill("/find ")),
                ("x-office-spreadsheet-symbolic", "Compare numbers in a bar chart", None,
                 lambda: self.fill("Compare these numbers in a bar chart: ")))):
            content = Gtk.Box(spacing=12)
            content.append(Gtk.Image(icon_name=icon))
            content.append(Gtk.Label(label=title, xalign=0, hexpand=True, wrap=True))
            if keys:
                content.append(keycap(keys))
            button = Gtk.Button(child=content, css_classes=["card", "start"])
            button.connect("clicked", lambda _, act=action: (act(), self.editor.grab_focus()))
            starts.attach(button, index % 2, index // 2, 1, 1)
        for widget in (stage, self.empty_title, self.empty_detail,
                       Adw.Clamp(child=starts, maximum_size=640, margin_top=14)):
            inner.append(widget)
        self.empty_chat = Gtk.ScrolledWindow(child=inner, vexpand=True, visible=False,
                                             hscrollbar_policy=Gtk.PolicyType.NEVER,
                                             vscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        self.root.insert_child_after(self.empty_chat, self.heading)
        self.draw_hero()

    def draw_hero(self, *_):
        if getattr(self, "hero", None) is not None:
            self.hero.set_child(companion.Pip(self.window.pip_state, 112))

    def sync_empty_chat(self, start):
        shown = self.app_mode and start
        self.empty_chat.set_visible(shown)
        self.history.get_parent().set_vexpand(self.app_mode and not shown)
        if not shown:
            return
        if self.local_only:
            detail = ["Local actions only"]
        elif self.backend.unavailable and not self.backend.command:
            detail = ["Set up an agent to start chatting"]
        else:
            detail = [self.backend.driver.name]
            model = self.agent_label.get_label()
            if model not in (self.backend.driver.name, "Set up", "Sign in"):
                detail.append(model)
        detail = [GLib.markup_escape_text(part) for part in detail]
        info = self.current_space_info()
        if info:
            detail.append("in <b>" + GLib.markup_escape_text(info.breadcrumb) + "</b>")
        self.empty_detail.set_markup(" · ".join(detail))

    def perk_hero(self):
        if self.empty_chat.get_visible() and self.window.pip_state == "idle":
            self.hero.get_child().perk()

    # Switching

    def toggle_fullscreen(self, *_):
        if self.window.is_fullscreen():
            self.window.unfullscreen()
        else:
            self.set_app_mode(True)
            self.window.fullscreen()

    def sync_fullscreen(self, *_):
        active = self.window.is_fullscreen()
        self.fullscreen_button.set_icon_name("view-restore-symbolic" if active else "view-fullscreen-symbolic")
        self.fullscreen_button.set_tooltip_text("Leave fullscreen (F11)" if active else "Fullscreen (F11)")

    def focus_chats(self):
        self.app_layout.set_show_sidebar(True)
        self.chat_search.grab_focus()

    def focus_editor(self):
        folded = False
        for split in (self.app_layout, self.inner):
            if split.get_collapsed() and split.get_show_sidebar():
                if not folded:
                    # A folding overlay that still holds focus hands it to the next pane, and the
                    # conversation can't take focus while an overlay covers it. Drop focus first.
                    self.window.set_focus(None)
                    folded = True
                split.set_show_sidebar(False)
        if folded:
            if not self.editor.grab_focus():
                # The conversation accepts focus once the fold animation ends.
                deadline = GLib.get_monotonic_time() + 1_000_000

                def retry():
                    if self.window.get_focus() is not None or self.editor.grab_focus():
                        return False
                    return GLib.get_monotonic_time() < deadline
                GLib.timeout_add(20, retry)
            return
        self.editor.grab_focus()

    def _settle_editor_focus(self):
        """Re-assert editor focus after reparenting/layout ticks if GTK handed it to a button."""
        def restore():
            if (self.window and self.window.get_visible() and not self.modal
                    and not self.window.get_visible_dialog()
                    and not (self.agent_popover and self.agent_popover.get_visible())):
                focus = self.window.get_focus()
                if focus is None or not isinstance(focus, (Gtk.TextView, Gtk.Editable)):
                    self.window.set_focus(self.editor)
                    self.editor.grab_focus()
            return False
        GLib.idle_add(restore)
        GLib.timeout_add(60, restore)

    def set_app_mode(self, on, *, closing=False):
        if on == self.app_mode or self.window is None:
            return
        if on and self.pinned:
            # Unpin while the launcher still has focus, so the extension accepts the request.
            self.pin_icon.set_active(False)
        was_visible = self.window.get_visible()
        self.app_mode = on
        if self.resize_animation:
            self.resize_animation.skip()
        self.window.set_content(None)
        target_w, target_h = self.launcher_width, 120
        if on:
            self.root.set_size_request(-1, -1)
            self.clamp.set_child(self.root)
            self.root.add_css_class("app")
            self.window.set_content(self.app_layout)
            target_w, target_h = self.app_size()
            self.window.set_size_request(*WINDOW_MIN_SIZE)
            self.window.set_resizable(True)
            self.window.set_default_size(target_w, target_h)
            self._size_reset = False
            self.apply_context_panel()
            if self.settings.layout.maximized:
                self.window.maximize()
            self.history.set_max_content_height(self.room)
            self.load_sessions()
        else:
            self.save_app_size()
            self.window.unfullscreen()
            self.window.unmaximize()
            self.clamp.set_child(None)
            self.root.remove_css_class("app")
            self.root.set_size_request(self.launcher_width, -1)
            self.window.set_content(self.root)
            self.window.set_size_request(self.launcher_width, 120)
            self.window.set_default_size(self.launcher_width, 0)
            self.window.set_resizable(False)
        self.history.get_parent().set_vexpand(on)
        self.sync_empty_chat(self.root.has_css_class("starting"))
        self.heading.set_visible(not on and bool(self.title_label.get_label()))
        for widget in (self.recent, self.expand, self.pin_icon):
            widget.set_visible(not on)
        self.search_title(self.reveal)
        self.update_divider()
        self.resize_thread()
        self.update_space_ui()
        self.draw_chats()
        self.draw_context()
        if was_visible and not closing and not on and not os.environ.get("NIRI_SOCKET"):
            # Remapping when collapsing back to the compact launcher lets Mutter (and the
            # GNOME Shell extension) spawn it centered on the focused monitor instead of
            # leaving it anchored at the expanded window's top-left corner.
            self.raising = True
            self.window.hide()
            self.raising = False
            self.window.present()
        if was_visible and not closing and not self.window.is_fullscreen() and not self.window.is_maximized():
            def center():
                if self.window and self.window.get_visible() and self.app_mode == on:
                    if not on and self.window.get_height() > self.compact_room:
                        return False
                    w = target_w if on else self.launcher_width
                    h = target_h if on else max(120, self.window.get_height())
                    recenter_niri(w, h)
                return False
            if on:
                recenter_niri(target_w, target_h)
            GLib.idle_add(center)
            GLib.timeout_add(40, center)
        if not closing:
            self._refocus_until = GLib.get_monotonic_time() + 180_000
            self.window.set_focus(self.editor)
            self.editor.grab_focus()
            self._settle_editor_focus()

    def closing(self, *_):
        # Closing the big window returns Hermes to the launcher; any running reply carries on.
        if self.app_mode:
            self.set_app_mode(False, closing=True)
        return False

    def app_size(self):
        layout = self.settings.layout
        return min(layout.width, self.screen_width - 48), min(layout.height, self.room)

    def apply_context_panel(self):
        if getattr(self, "inner", None) is None:
            return
        panel = self.settings.layout.context_panel
        has_context = bool(self.items or self.chat_items)
        self.inner.set_show_sidebar(has_context if panel is None else panel)

    def reset_app_size(self):
        layout = self.settings.layout
        layout.width, layout.height = WINDOW_SIZE
        layout.maximized = False
        self._size_reset = True
        if getattr(self, "app_mode", False) and self.window is not None:
            self.window.unfullscreen()
            self.window.unmaximize()
            self.window.set_default_size(*self.app_size())
        return self.save_settings(failure=None)

    def save_app_size(self):
        layout = self.settings.layout
        if not getattr(self, "_size_reset", False):
            maximized = self.window.is_maximized()
            if not maximized and not self.window.is_fullscreen() and self.window.get_width() > self.launcher_width:
                layout.width = max(self.window.get_width(), WINDOW_MIN_SIZE[0])
                layout.height = max(self.window.get_height(), WINDOW_MIN_SIZE[1])
            layout.maximized = maximized
        self._size_reset = False
        if layout.context_panel is not None:
            layout.context_panel = self.inner.get_show_sidebar()
        self.save_settings(failure=None)

    def set_reading_width(self, width):
        self.clamp.set_maximum_size(width)

    # Recent chats

    def draw_chats(self):
        if not self.app_mode:
            return
        if self.sessions is None:
            clear_rows(self.chat_list)
            self._chat_row_ids = ()
            self.chats_status.set_label("Loading conversations…")
            return
        query = self.chat_search.get_text().strip().casefold()
        topics_mode = getattr(self, "topics_toggle", None) and self.topics_toggle.get_active()
        space_catalog = {info.key: info for info in list_spaces(self.scratch_dir())}

        def search_fields(s):
            sk = self.chat_space(s) or ""
            top, sub = split_space(sk)
            title_space = space_catalog[top].title if top in space_catalog else ""
            return (
                s.get("title") or s["sessionId"],
                driver_name(s["instance"]),
                s["instance"],
                sk,
                title_space,
                sub or "",
                Path(s.get("cwd") or "").name,
            )

        sessions = ranked(self.sessions, query, search_fields)
        truncated = len(sessions) > CHATS_SHOWN or getattr(self.backend, "list_truncated", False)
        self.chat_count.set_visible(truncated)
        if len(sessions) > CHATS_SHOWN:
            self.chat_count.set_label(f"Showing {CHATS_SHOWN} of {len(sessions)} chats · Search to filter")
        elif getattr(self.backend, "list_truncated", False):
            self.chat_count.set_label(f"Showing the latest {CHATS_LISTED} chats from this agent")
        self.chats_status.set_label("No matching chats." if self.sessions else "No conversations yet.")
        today = datetime.date.today()
        visible = sessions[:CHATS_SHOWN]
        active = (self.backend.instance_id, self.backend.session)

        def place(session):
            top, _ = split_space(self.chat_space(session) or "")
            if not top:
                return "General"
            return space_catalog[top].title if top in space_catalog else humanize(top)

        if topics_mode:
            # Group chats by top-level directory (topic), ordered by most-recent activity, General last.
            grouped = {}
            for s in visible:
                sk = self.chat_space(s)
                top, sub = split_space(sk)
                gkey = top or "general"
                grouped.setdefault(gkey, []).append((s, sub))

            # Keep non-general groups ordered by most recently active chat descending, General last.
            non_general = sorted(
                [(k, v) for k, v in grouped.items() if k != "general"],
                key=lambda item: max((e[0].get("updatedAt") or "" for e in item[1]), default=""),
                reverse=True,
            )
            ordered_groups = non_general + ([("general", grouped["general"])] if "general" in grouped else [])

            display_rows = []
            for gkey, entries in ordered_groups:
                collapsed = (not query) and (gkey in self._collapsed_topics)
                info = space_catalog.get(gkey)
                gtitle = "General" if gkey == "general" else (info.title if info else humanize(gkey))
                is_proj = bool(info and info.is_project)
                if collapsed:
                    # Keep the first row to anchor the collapsible header; hide its inner chat content.
                    s, sub = entries[0]
                    display_rows.append((s, sub, gkey, gtitle, len(entries), is_proj, True))
                else:
                    for s, sub in entries:
                        display_rows.append((s, sub, gkey, gtitle, len(entries), is_proj, False))

            target_ids = ("topics", tuple((identity(r[0]), r[2], r[4], r[6]) for r in display_rows))
            if target_ids == getattr(self, "_chat_row_ids", ()):
                for idx, (session, sub, gkey, gtitle, count, is_proj, collapsed) in enumerate(display_rows):
                    row = self.chat_list.get_row_at_index(idx)
                    if row is None:
                        break
                    row.session = session
                    if not collapsed:
                        row.show_chat(session, sub, chat_time(session, today, False))
                        if identity(session) == active:
                            self.chat_list.select_row(row)
                return

            vadj = self.chat_scroll.get_vadjustment() if hasattr(self, "chat_scroll") else None
            saved_scroll = vadj.get_value() if vadj else 0
            clear_rows(self.chat_list)
            self._chat_row_ids = target_ids
            for session, sub, gkey, gtitle, count, is_proj, collapsed in display_rows:
                row = ChatRow(indent=True)
                row.show_chat(session, sub, chat_time(session, today, False))
                row.set_activatable(not collapsed)
                row.set_selectable(not collapsed)
                row.group_mode = "topics"
                row.group_key = gkey
                row.group_title = gtitle
                row.group_count = count
                row.group_is_project = is_proj
                row.group_collapsed = collapsed
                row.day_label = None
                if collapsed:
                    row.get_child().set_visible(False)
                    row.set_tooltip_text(None)
                    row.add_css_class("collapsed-anchor")
                self.chat_list.append(row)
                if not collapsed and identity(session) == active:
                    self.chat_list.select_row(row)
            if vadj and saved_scroll > 0:
                vadj.set_value(min(saved_scroll, max(0, vadj.get_upper() - vadj.get_page_size())))
            return

        # Recent (chronological) view
        target_ids = ("recent", tuple(identity(s) for s in visible))
        if target_ids == getattr(self, "_chat_row_ids", ()):
            for idx, session in enumerate(visible):
                row = self.chat_list.get_row_at_index(idx)
                if row is None:
                    break
                new_day = day(session.get("updatedAt"), today)
                if row.day_label != new_day:
                    row.day_label = new_day
                    self.chat_list.invalidate_headers()
                row.show_chat(session, place(session), chat_time(session, today, True))
                if identity(session) == active:
                    self.chat_list.select_row(row)
            return
        vadj = self.chat_scroll.get_vadjustment() if hasattr(self, "chat_scroll") else None
        saved_scroll = vadj.get_value() if vadj else 0
        clear_rows(self.chat_list)
        self._chat_row_ids = target_ids
        for session in visible:
            row = ChatRow()
            row.show_chat(session, place(session), chat_time(session, today, True))
            row.group_mode = "recent"
            row.day_label = day(session.get("updatedAt"), today)
            self.chat_list.append(row)
            if identity(session) == active:
                self.chat_list.select_row(row)
        if vadj and saved_scroll > 0:
            vadj.set_value(min(saved_scroll, max(0, vadj.get_upper() - vadj.get_page_size())))

    def _toggle_topic_group(self, gkey):
        if gkey in self._collapsed_topics:
            self._collapsed_topics.remove(gkey)
        else:
            self._collapsed_topics.add(gkey)
        self._chat_row_ids = ()
        self.draw_chats()

    def chat_header(self, row, before):
        if getattr(row, "group_mode", "recent") == "topics":
            gkey = row.group_key
            if before is not None and getattr(before, "group_key", None) == gkey:
                row.set_header(None)
                return
            head = Gtk.Box(spacing=4, css_classes=["topic-header"])
            toggle = Gtk.Button(css_classes=["flat", "topic-header-btn"], hexpand=True, focus_on_click=False)
            tb = Gtk.Box(spacing=6)
            chev = Gtk.Image(
                icon_name="pan-end-symbolic" if row.group_collapsed else "pan-down-symbolic",
                pixel_size=13,
                css_classes=["dim-label"],
            )
            tb.append(chev)
            tb.append(Gtk.Label(label=row.group_title, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                css_classes=["topic-name", "heading"]))
            if row.group_is_project:
                tb.append(Gtk.Image(icon_name="emblem-symbolic-link-symbolic", pixel_size=12,
                                    css_classes=["dim-label"], tooltip_text="Linked local repository"))
            tb.append(Gtk.Label(label=str(row.group_count), css_classes=["caption", "dim-label"]))
            toggle.set_child(tb)
            toggle.connect("clicked", lambda *_, k=gkey: self._toggle_topic_group(k))
            head.append(toggle)

            add = Gtk.Button(icon_name="list-add-symbolic", css_classes=["flat", "topic-add"],
                             focus_on_click=False,
                             tooltip_text=f"New chat in {row.group_title}")
            add.connect("clicked", lambda *_, k=(None if gkey == "general" else gkey): self.new_chat_in_space(k))
            head.append(add)
            row.set_header(head)
            return

        label = row.day_label
        if before is not None and before.day_label == label:
            row.set_header(None)
        elif not isinstance(row.get_header(), Gtk.Label) or row.get_header().get_label() != label:
            row.set_header(Gtk.Label(label=label, xalign=0, css_classes=["caption-heading", "dim-label", "chat-day"]))

    def open_chat(self, _, row):
        if getattr(row, "group_collapsed", False):
            self._toggle_topic_group(row.group_key)
            return
        session = row.session
        if identity(session) == (self.backend.instance_id, self.backend.session):
            self.focus_editor()
            return
        if self.navigation_blocked("switching chats"):
            self.draw_chats()
            return
        if self.saved_draft is None:
            # Keep the draft; restoring a chat starts from a reset.
            bound = self.buffer.get_iter_at_mark(self.buffer.get_selection_bound()).get_offset()
            self.saved_draft = (self.input(), self.buffer.props.cursor_position, bound)
        self.restore(session)
        self.focus_editor()

    def new_chat(self):
        """New Chat from the sidebar, the palette or Ctrl+N, in either layout."""
        if not self.start_new_chat():
            return
        if self.app_mode:
            self.chat_list.unselect_all()
        self.focus_editor()

    def touch_session(self):
        if self.backend.session:
            self.update_index(self.backend.instance_id, [{
                "sessionId": self.backend.session, "title": getattr(self.backend, "title", None),
                "cwd": self.backend.cwd, "space": self.active_space,
                "updatedAt": datetime.datetime.now(datetime.timezone.utc).isoformat()
            }])
        self.refresh_chats()

    def refresh_chats(self):
        if self.app_mode and self.backend.instance_id not in self.imported:
            self.load_sessions()

    # Attachments and files in the conversation

    def draw_context(self):
        if not getattr(self, "app_mode", False):
            return
        clear(self.context_box)
        self.draw_space_context(self.context_box)
        files = {}
        child = self.thread.get_first_child()
        while child:
            if isinstance(child, AnswerView):
                files.update(dict.fromkeys(child.files))
            child = child.get_next_sibling()
        groups = [("In draft", self.items), ("Sent", self.chat_items)]
        for title, items in groups:
            if not items:
                continue
            self.context_box.append(header(title))
            rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
            for name, block in items:
                row = Adw.ActionRow(title=name, subtitle=summary(block), use_markup=False,
                                    title_lines=1, subtitle_lines=3)
                row.add_prefix(Gtk.Image(icon_name=chip_icon(name, block)))
                self.attachment_row_actions(row, name, block, items is self.items)
                rows.append(row)
            self.context_box.append(rows)
        if files:
            self.context_box.append(header("Mentioned in replies"))
            rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
            for path in files:
                row = Adw.ActionRow(title=path.name, subtitle=home(path.parent), use_markup=False,
                                    title_lines=1, subtitle_lines=1)
                row.add_prefix(Gtk.Image(icon_name="text-x-generic-symbolic"))
                button = Gtk.Button(label="Open", valign=Gtk.Align.CENTER, tooltip_text=str(path))
                button.connect("clicked", self.open_mentioned, path)
                row.add_suffix(button)
                self.add_folder_action(row, path.parent)
                rows.append(row)
            self.context_box.append(rows)

    def open_mentioned(self, button, path):
        if export_file(str(path)) != path:
            self.notice(f"File moved or unavailable: {path.name}")
            return
        try:
            Gio.AppInfo.launch_default_for_uri(path.as_uri(), button.get_display().get_app_launch_context())
        except GLib.Error as exc:
            self.notice(exc.message)
