"""The expanded Gnopilot window: recent chats, the conversation, and what the chat contains.

The launcher's own widgets move into this layout and back, so the conversation, draft,
attachments and Hermes session are never copied between two windows.
"""
import ctypes
import datetime
import json
import os
import socket
import sqlite3

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Graphene, Gtk

from . import companion
from .answers import AnswerView, export_file, tool_text
from .const import (CHATS_SIDEBAR_WIDTH, COMPACT_MIN_HEIGHT, CONTEXT_PANEL_WIDTH, TIGHTEN_BELOW,
                    WINDOW_MIN_SIZE, WINDOW_SIZE, WORKSPACE_SIDEBAR_FRACTION)
from .desktop import background, home_path as home, keycap
from .desktops import detect
from .palette import clear
from .shortcuts import LOCAL
from .tabs import bound, in_front
from .workspace_files import is_external_document, resolve_within_root
from .workspace_ui import WorkspacePane
from .workspace_tracking import ProjectVotes, locate_file, locate_project, tool_mentions, tool_workspace

VERTICAL = Gtk.Orientation.VERTICAL


def header(title):
    return Gtk.Label(label=title, xalign=0, css_classes=["heading", "side-heading"])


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


def recenter(window, width, height):
    """Center the window where the desktop lets an app place itself: niri, and X11 except on GNOME."""
    if os.environ.get("NIRI_SOCKET"):
        return recenter_niri(width, height)
    surface = window.get_surface()
    # Other Wayland compositors place windows themselves; the launcher's fixed size makes them float it.
    if not hasattr(surface, "get_xid") or detect() == "gnome":
        return False
    return recenter_x11(surface, width, height)


def recenter_x11(surface, width, height):
    """Center our window on the monitor under the pointer. GTK 4 has no call for this."""
    try:
        x11 = ctypes.CDLL("libX11.so.6")
    except OSError:
        return False
    window, number, integer = ctypes.c_ulong, ctypes.c_uint, ctypes.c_int
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XDefaultRootWindow.restype = window
    x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x11.XQueryPointer.argtypes = [ctypes.c_void_p, window, *[ctypes.POINTER(kind) for kind in (
        window, window, integer, integer, integer, integer, number)]]
    x11.XGetGeometry.argtypes = [ctypes.c_void_p, window, *[ctypes.POINTER(kind) for kind in (
        window, integer, integer, number, number, number, number)]]
    x11.XMoveWindow.argtypes = [ctypes.c_void_p, window, integer, integer]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    display = x11.XOpenDisplay(None)
    if not display:
        return False
    try:
        x, y = integer(), integer()
        x11.XQueryPointer(display, x11.XDefaultRootWindow(display), window(), window(), x, y,
                          integer(), integer(), number())
        scale = surface.get_scale_factor()
        areas = [monitor.get_geometry() for monitor in surface.get_display().get_monitors()]
        area = next((a for a in areas if a.x * scale <= x.value < (a.x + a.width) * scale
                     and a.y * scale <= y.value < (a.y + a.height) * scale), areas[0] if areas else None)
        if area is None:
            return False
        # X11 counts device pixels, and its window includes the shadow GTK draws around ours.
        wide, high = number(int(width) * scale), number(int(height) * scale)
        x11.XGetGeometry(display, surface.get_xid(), window(), integer(), integer(), wide, high, number(), number())
        x11.XMoveWindow(display, surface.get_xid(), area.x * scale + (area.width * scale - wide.value) // 2,
                        area.y * scale + (area.height * scale - high.value) // 2)
        return True
    finally:
        x11.XCloseDisplay(display)


class ChatTitle(Adw.Bin):
    """The window title, which clears the old text completely when it changes.

    GTK only redraws the area it computes for a text, but letters can reach a pixel row above it.
    Without help, the tops of a long title stay on screen after a shorter one replaces it."""

    MARGIN = 4

    def __init__(self, title):
        self.label = Adw.WindowTitle(title=title)
        super().__init__(child=self.label)
        self.changes = 0
        for name in ("title", "subtitle"):
            self.label.connect(f"notify::{name}", self.changed)

    def changed(self, *_):
        self.changes += 1
        self.queue_draw()

    def do_snapshot(self, snapshot):
        # An invisible rectangle that differs after every change makes GTK redraw all it covers.
        margin = self.MARGIN + self.changes % 2
        snapshot.append_color(Gdk.RGBA(0, 0, 0, 0), Graphene.Rect().init(
            -margin, -margin, self.get_width() + 2 * margin, self.get_height() + 2 * margin))
        Adw.Bin.do_snapshot(self, snapshot)

    def get_title(self):
        return self.label.get_title()

    def set_title(self, title):
        self.label.set_title(title)

    def get_subtitle(self):
        return self.label.get_subtitle()

    def set_subtitle(self, subtitle):
        self.label.set_subtitle(subtitle)


class AppMode:
    def init_app_mode(self):
        self.app_mode = False
        self._chat_row_ids = ()
        self._context_key = None
        self._size_reset = False

        sidebar = self.build_sidebar()

        # Conversation
        self.app_title = ChatTitle("New Chat")
        self.center_bar = Adw.HeaderBar(show_start_title_buttons=False, title_widget=self.app_title)
        self.panel_toggle = Gtk.ToggleButton(icon_name="sidebar-show-right-symbolic",
                                             valign=Gtk.Align.CENTER,
                                             tooltip_text="Workspace")
        self.center_bar.pack_end(self.panel_toggle)
        self.chat_menu = self.build_chat_menu()
        self.center_bar.pack_end(self.chat_menu)
        self.window.connect("notify::fullscreened", self.sync_fullscreen)
        self.sync_fullscreen()
        self.build_tabs()
        center = Adw.ToolbarView(content=self.tab_view)
        center.add_top_bar(self.center_bar)
        center.add_top_bar(self.tab_bar)
        center.add_top_bar(self.tab_banner)
        self.center_bar.pack_end(self.tab_count)

        # Workspace utility pane: Context, Files, Diff, Subagents
        self.context_box = Gtk.Box(orientation=VERTICAL, spacing=8, css_classes=["context"])
        self.workspace = WorkspacePane(self, self.context_box)
        self.workspace_panel = self.workspace.widget

        self.inner = Adw.OverlaySplitView(content=center, sidebar=self.workspace_panel, collapsed=False,
                                          sidebar_position=Gtk.PackType.END,
                                          min_sidebar_width=CONTEXT_PANEL_WIDTH[0],
                                          max_sidebar_width=CONTEXT_PANEL_WIDTH[1],
                                          sidebar_width_fraction=WORKSPACE_SIDEBAR_FRACTION)
        self.panel_toggle.bind_property("active", self.inner, "show-sidebar",
                                        GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)
        # Window controls belong at the far right, on whichever pane is outermost.
        def sync_inner_sidebar(split, *_):
            shown = split.get_show_sidebar()
            self.center_bar.set_show_end_title_buttons(not shown)
            if shown:
                self.workspace.on_sidebar_shown()
        self.inner.connect("notify::show-sidebar", sync_inner_sidebar)
        sync_inner_sidebar(self.inner)
        self.app_layout = Adw.OverlaySplitView(sidebar=sidebar, content=self.inner, collapsed=False,
                                               min_sidebar_width=CHATS_SIDEBAR_WIDTH[0],
                                               max_sidebar_width=CHATS_SIDEBAR_WIDTH[1])
        chats_button = Gtk.ToggleButton(icon_name="sidebar-show-symbolic",
                                         tooltip_text="Toggle Chats Sidebar")
        self.center_bar.pack_start(chats_button)
        self.center_bar.pack_start(self.new_tab_button)
        self.app_layout.connect("notify::collapsed", lambda *_: self._sync_tab_count())
        self.tab_view.connect("notify::n-pages", lambda *_: self._sync_tab_count())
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
        for width, splits in ((1140, (self.inner,)), (820, (self.inner, self.app_layout))):
            point = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(f"max-width: {width}sp"))
            for split in splits:
                point.add_setter(split, "collapsed", True)
            self.window.add_breakpoint(point)
        self.window.connect("close-request", self.closing)

    def menu_action(self, name, callback):
        if not self.lookup_action(name):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda *_: callback())
            self.add_action(action)

    def build_chat_menu(self):
        """What can be done with this chat and its window; the title already says where it belongs."""
        menu, chat, self.window_menu = Gio.Menu(), Gio.Menu(), Gio.Menu()
        # After the menu itself has closed, so the two popovers never overlap.
        self.menu_action("move-chat", lambda: GLib.idle_add(self.open_space_popover, self.chat_menu))
        self.menu_action("open-folder", self.open_chat_folder)
        self.menu_action("open-terminal", self.open_terminal)
        self.menu_action("fullscreen", self.toggle_fullscreen)
        self.menu_action("return-to-launcher", lambda: self.set_app_mode(False))
        chat.append("_Move to Topic…", "app.move-chat")
        chat.append("_Open Folder", "app.open-folder")
        chat.append("Open in _Terminal", "app.open-terminal")
        menu.append_section(None, chat)
        menu.append_section(None, self.window_menu)
        button = Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu, tooltip_text="Chat Menu")
        button.update_property([Gtk.AccessibleProperty.LABEL], ["Chat Menu"])
        return button

    def open_chat_folder(self):
        self.open_space_folder(self._agent_workspace or self.backend.cwd)

    def main_menu(self):
        """The primary menu: Preferences, Keyboard Shortcuts and About, as in other GNOME apps."""
        menu = Gio.Menu()
        chats = Gio.Menu()
        if not self.lookup_action("refresh-chats"):
            action = Gio.SimpleAction.new("refresh-chats", None)
            action.connect("activate", lambda *_: self.load_sessions(force=True))
            self.add_action(action)
        chats.append("_Refresh Chats", "app.refresh-chats")
        menu.append_section(None, chats)
        app = Gio.Menu()
        menu.append_section(None, app)
        for label, name, accel, callback in (
                ("_Preferences", "preferences", LOCAL["preferences"][1], self.preferences),
                ("_Keyboard Shortcuts", "shortcuts", LOCAL["shortcuts"][1], self.show_shortcuts),
                ("_About Gnopilot", "about", None, self.show_about)):
            if not self.lookup_action(name):
                action = Gio.SimpleAction.new(name, None)
                action.connect("activate", lambda *_, run=callback: run())
                self.add_action(action)
            item = Gio.MenuItem.new(label, "app." + name)
            if accel:
                # Shown in the menu only; the window's key handler already runs these.
                item.set_attribute_value("accel", GLib.Variant.new_string(accel))
            app.append_item(item)
        menu_button = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True,
                                     tooltip_text="Main Menu")
        menu_button.update_property([Gtk.AccessibleProperty.LABEL], ["Main Menu"])
        return menu_button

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
        self.empty_title = Gtk.Label(label="What Should We Work On?", css_classes=["title-1"], wrap=True,
                                     justify=Gtk.Justification.CENTER)
        self.empty_detail = Gtk.Label(css_classes=["dim-label"], wrap=True, justify=Gtk.Justification.CENTER)
        starts = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        self.start_buttons = []
        for title, keys, action in (
                ("Attach Selected Text", LOCAL["selection"][0], lambda: self.run_action("selection")),
                ("Capture Screen", LOCAL["screen"][0], lambda: self.run_action("screen")),
                ("Find a Local File", "/find", lambda: self.fill("/find ")),
                ("Draw a Bar Chart", None, lambda: self.fill("Compare these numbers in a bar chart: "))):
            row = Adw.ActionRow(title=title, activatable=True)
            if keys:
                row.add_suffix(keycap(keys))
            row.connect("activated", lambda _, act=action: (act(), self.editor.grab_focus()))
            self.start_buttons.append(row)
            starts.append(row)
        self.start_list = starts
        # A new tab offers projects instead.
        self.project_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"],
                                        visible=self.chat.new_tab)
        starts.set_visible(not self.chat.new_tab)
        lists = Gtk.Box(orientation=VERTICAL)
        lists.append(starts)
        lists.append(self.project_list)
        if self.chat.new_tab:
            self.fill_project_list()
        for widget in (stage, self.empty_title, self.empty_detail,
                       Adw.Clamp(child=lists, maximum_size=420, margin_top=14)):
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
        if self.chat.new_tab and not (self.active_space or self.backend.selected_cwd):
            self.empty_detail.set_label("Pick a project, or name it in your message")
            return
        if self.local_only:
            detail = ["Local actions only"]
        elif self.backend.unavailable and not self.backend.command:
            detail = ["Set up an agent to start chatting"]
        else:
            detail = [self.backend.driver.name]
            model = self.agent_label.get_label()
            if model not in (self.backend.driver.name, "Set Up Agent", "Sign In"):
                detail.append(model)
        detail = [GLib.markup_escape_text(part) for part in detail]
        info = self.current_space_info()
        if info:
            detail.append("in <b>" + GLib.markup_escape_text(self.topic_name(info)) + "</b>")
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
        self.window_menu.remove_all()
        items = [("Leave _Fullscreen" if self.window.is_fullscreen() else "_Fullscreen", "fullscreen", "fullscreen")]
        if self.settings.general.launcher:
            items.append(("_Return to Launcher", "return-to-launcher", "expand"))
        for text, action, key in items:
            item = Gio.MenuItem.new(text, "app." + action)
            item.set_attribute_value("accel", GLib.Variant.new_string(LOCAL[key][1]))
            self.window_menu.append_item(item)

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
                GLib.timeout_add(20, bound(self, retry))
            return
        self.editor.grab_focus()

    def focus_in_workspace(self, widget=None):
        panel = getattr(self, "workspace_panel", None)
        if panel is None:
            return False
        target = widget if widget is not None else (self.window.get_focus() if self.window else None)
        return target is panel or bool(target and target.is_ancestor(panel))

    def sync_workspace(self, *, cwd=None, is_replay=None, explicit_cwd=None):
        if is_replay is not None:
            self._workspace_is_replay = bool(is_replay)
        if explicit_cwd is not None:
            self._workspace_explicit_cwd = bool(explicit_cwd)
        if getattr(self, "workspace", None) is None:
            return
        if self._agent_workspace is not None:
            target_cwd = str(self._agent_workspace)
        elif cwd is None:
            target_cwd = self.backend.cwd if self._workspace_explicit_cwd else None
        else:
            target_cwd = cwd
        self._workspace_cwd = target_cwd
        self.show_workspace()

    def show_workspace(self):
        """Point the workspace panel at the folder of the chat on screen."""
        if not in_front(self):
            return
        self.workspace.set_workspace(
            self._workspace_cwd,
            is_replay=self._workspace_is_replay,
            explicit_cwd=self._workspace_explicit_cwd or self._agent_workspace is not None,
        )

    def follow_workspace_tool(self, call):
        if not self.backend.session:
            return
        evidence = tool_workspace(call, self.backend.cwd, tool_text(call))
        if evidence is None or not evidence.explicit:
            if not self._workspace_confirmed:
                self.count_project_votes(call)
            return
        backend = self.backend
        session, turn = backend.session, backend.turn_id
        probe = (backend, session, turn, evidence)
        if probe == self._workspace_probe:
            return
        self._workspace_probe = probe
        scratch = backend._scratch

        def found(path):
            if (self._workspace_probe != probe or self.backend is not backend
                    or backend.session != session or backend.turn_id != turn):
                return
            if path is None:
                self._workspace_probe = None
                return
            self._workspace_confirmed = True
            self.move_to_project(path)

        background(lambda: locate_project(evidence, scratch), bound(self, found),
                   bound(self, lambda _message: found(None)))

    def count_project_votes(self, call):
        """Without a report from the agent, follow the project most of its tools work in."""
        backend = self.backend
        session = backend.session
        mentions = tool_mentions(call, backend.cwd, tool_text(call))
        if not mentions:
            return
        if self._project_votes is None or self._project_votes[0] != session:
            start = self._agent_workspace or self.project_map().owner(backend.cwd)
            self._project_votes = (session, ProjectVotes(start))
        votes, scratch, owner = self._project_votes[1], backend._scratch, self.project_map().owner

        def counted(found):
            if (self.backend is not backend or backend.session != session or self._workspace_confirmed
                    or self._project_votes is None or self._project_votes[1] is not votes):
                return
            # An explicit report that is still being resolved wins.
            if (path := votes.add(found)) is not None and self._workspace_probe is None:
                self.move_to_project(path)

        background(lambda: [(locate_file(path, scratch, owner), points) for path, points in mentions],
                   bound(self, counted), lambda _message: None)

    def move_to_project(self, path):
        """The agent works in this project now: show its files and list the chat under it."""
        if self._agent_workspace == path:
            return
        backend = self.backend
        self._agent_workspace = path
        self.sync_workspace()
        if self.response is not None:
            self.response.set_link_base(str(path))
        try:
            row = self.active_row()
            if row is None or row.get("workspace") != "":  # Empty: the user moved the chat to General.
                self.index.set_workspace(backend.instance_id, backend.session, path)
            self.sessions = self.index.recent()
        except (OSError, sqlite3.Error):
            pass
        self.update_space_ui()
        self.draw_chats()
        self.draw_context()

    def workspace_base_dir(self, *, replay=False):
        workspace = getattr(self, "workspace", None)
        if not in_front(self):
            # The panel shows another tab's folder.
            if self._workspace_cwd and (self._workspace_explicit_cwd or self._agent_workspace is not None):
                return self._workspace_cwd
        elif workspace is not None and workspace.root.available and workspace.root.resolved is not None:
            return str(workspace.root.resolved)
        if replay:
            return None
        return self.backend.cwd

    def workspace_browse(self):
        if getattr(self, "app_mode", False) and getattr(self, "workspace", None) is not None:
            self.workspace.browse_files()

    def open_workspace_file_link(self, path, line=1):
        """Open workspace-contained text/code files in the Files tab; keep docs/media external."""
        workspace = getattr(self, "workspace", None)
        if workspace is None or not workspace.root.available or workspace.root.resolved is None:
            return False
        if is_external_document(path):
            return False
        if resolve_within_root(workspace.root.resolved, path, allow_dir=False) is None:
            return False
        if not self.app_mode:
            self.set_app_mode(True)
        return workspace.open_file(path, line=line, reveal=True)

    def _settle_editor_focus(self):
        """Re-assert editor focus after reparenting/layout ticks if GTK handed it to a button."""
        def restore():
            # Tab, Escape or a click in the workspace panel ends this early.
            if (self._refocus_until and self.window and self.window.get_visible() and not self.modal
                    and not self.window.get_visible_dialog()):
                focus = self.window.get_focus()
                if (focus is None or not isinstance(focus, (Gtk.TextView, Gtk.Editable))) and not self.focus_in_workspace(focus):
                    self.window.set_focus(self.editor)
                    self.editor.grab_focus()
            return False
        GLib.idle_add(restore)
        GLib.timeout_add(60, restore)
        GLib.timeout_add(160, restore)
        GLib.timeout_add(400, restore)  # A slow first layout can still move the focus this late.

    def set_app_mode(self, on, *, closing=False):
        if on == self.app_mode or self.window is None:
            return
        if not on and not self.settings.general.launcher:
            return  # There is no launcher to go back to.
        if on and self.pinned:
            # Unpin while the launcher still has focus, so the extension accepts the request.
            self.pin_icon.set_active(False)
        if hasattr(self, "close_space_popover"):
            self.close_space_popover()
        if not on:
            if getattr(self, "filter_popover", None) is not None:
                self.filter_popover.popdown()
            if getattr(self, "_search_open", False) and getattr(self, "search_dialog", None) is not None:
                self.search_dialog.force_close()
        was_visible = self.window.get_visible()
        self.app_mode = on
        if self.resize_animation:
            self.resize_animation.skip()
        self.window.set_content(None)
        target_w, target_h = self.launcher_width, 0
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
            self.sync_workspace()
            self.apply_context_panel()
            if self.settings.layout.maximized:
                self.window.maximize()
            self.history.set_max_content_height(self.room)
            self.load_sessions(draw=False)
        else:
            self.save_app_size()
            self.window.unfullscreen()
            self.window.unmaximize()
            self.clamp.set_child(None)
            self.root.remove_css_class("app")
            self.root.set_size_request(self.launcher_width, -1)
            self.window.set_content(self.root)
            self.window.set_size_request(self.launcher_width, COMPACT_MIN_HEIGHT)
            self.window.set_default_size(self.launcher_width, 0)
            self.window.set_resizable(False)
        self.sync_page_mode()
        self.update_space_ui()
        self.draw_chats()
        self.draw_context()
        if on:
            self.restore_tabs()
        if was_visible and not closing and not on and not os.environ.get("NIRI_SOCKET"):
            # Remapping when collapsing back to the compact launcher lets Mutter (and the
            # GNOME Shell extension) spawn it centered on the focused monitor instead of
            # leaving it anchored at the expanded window's top-left corner.
            self.raising = True
            self.window.hide()
            self.raising = False
            self.window.present()
            # Remapping can restore the old state before Wayland acknowledges the exit.
            if self.window.is_fullscreen():
                self.window.unfullscreen()
            if self.window.is_maximized():
                self.window.unmaximize()
        if was_visible and not closing and not self.window.is_fullscreen() and not self.window.is_maximized():
            def center():
                if self.window and self.window.get_visible() and self.app_mode == on:
                    if not on and self.window.get_height() > self.compact_room:
                        return False
                    w = target_w if on else self.launcher_width
                    h = target_h if on else max(COMPACT_MIN_HEIGHT, self.window.get_height())
                    recenter(self.window, w, h)
                return False
            if on:
                recenter(self.window, target_w, target_h)
            GLib.idle_add(center)
            GLib.timeout_add(40, center)
        if not closing:
            self._refocus_until = GLib.get_monotonic_time() + 420_000
            self.window.set_focus(self.editor)
            self.editor.grab_focus()
            self._settle_editor_focus()

    def sync_page_mode(self):
        """Fit the chat in use to the launcher or the app window."""
        on = self.app_mode
        self.history.get_parent().set_vexpand(on)
        self.sync_empty_chat(self.root.has_css_class("starting"))
        self.heading.set_visible(not on and bool(self.title_label.get_label()))
        for widget in (self.recent, self.expand, self.pin_icon):
            widget.set_visible(not on)
        self.search_title(self.reveal)
        self.update_divider()
        if on:
            self.history.set_max_content_height(self.room)
        self.compact_fit()
        self.update_agent_button()

    def closing(self, *_):
        # Closing the big window returns Gnopilot to the launcher; any running reply carries on.
        if self.app_mode and not self.settings.general.launcher:
            self.save_app_size()
        elif self.app_mode:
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
        if layout.context_panel is not None and not self.inner.get_collapsed():
            layout.context_panel = self.inner.get_show_sidebar()
        self.save_settings(failure=None)

    def set_reading_width(self, width):
        for _ in self.each_chat():
            self.clamp.set_maximum_size(width)

    def new_chat(self):
        """New Chat from the sidebar, the palette or Ctrl+N, in either layout."""
        if self.app_mode and (self.busy or self.shell_runs or self.running_subagents()):
            self.new_tab()  # Leave the working chat alone.
            return
        if not self.start_new_chat():
            return
        if self.app_mode:
            self.chat_list.unselect_all()
        self.focus_editor()

    def touch_session(self):
        if self.backend.session:
            # Reopening a chat replays it and ends with "done" too. Only a turn sent here makes
            # the chat newer, so opening an old chat never moves it to the top of the sidebar.
            stamp = datetime.datetime.now(datetime.timezone.utc).isoformat() if self.sent else ""
            recorded_cwd = self.backend.cwd if (getattr(self, "_workspace_explicit_cwd", True) or self.sent) else None
            self.update_index(self.backend.instance_id, [{
                "sessionId": self.backend.session, "title": getattr(self.backend, "title", None) or self.chat_name or None,
                "cwd": recorded_cwd, "space": self.active_space, "updatedAt": stamp
            }])
        self.refresh_chats()

    def refresh_chats(self):
        if self.app_mode and self.backend.instance_id not in self.imported:
            self.load_sessions()

    # Attachments and files in the conversation

    def draw_context(self, *, force=False):
        if not getattr(self, "app_mode", False) or not in_front(self):
            return
        files = {}
        child = self.thread.get_first_child()
        while child:
            if isinstance(child, AnswerView):
                files.update(dict.fromkeys(child.files))
            child = child.get_next_sibling()
        space_fp = self._space_cache[0] if getattr(self, "_space_cache", None) else None
        if space_fp is None and hasattr(self, "_spaces_cache"):
            self._spaces_cache()
            space_fp = self._space_cache[0]
        sub_mtime = None
        if self.active_space and "/" in self.active_space:
            try:
                st = (self.scratch_dir() / self.active_space / "README.md").lstat()
                sub_mtime = (st.st_mtime_ns, st.st_size)
            except OSError:
                sub_mtime = None
        key = (
            self.active_space,
            self._agent_workspace,
            sub_mtime,
            bool(self.backend.session),
            space_fp,
            tuple((name, id(block)) for name, block in self.items),
            tuple((name, id(block)) for name, block in self.chat_items),
            tuple(files),
        )
        if not force and key == getattr(self, "_context_key", None) and self.context_box.get_first_child() is not None:
            return
        self._context_key = key
        if hasattr(self, "close_space_popover"):
            self.close_space_popover()
        clear(self.context_box)
        if self._agent_workspace is not None:
            self.context_box.append(header("Working Folder"))
            rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
            path = self._agent_workspace
            row = Adw.ActionRow(title=path.name, subtitle=home(path), use_markup=False,
                                title_lines=1, subtitle_lines=2)
            row.add_prefix(Gtk.Image(icon_name="folder-symbolic"))
            self.add_folder_action(row, path)
            rows.append(row)
            self.context_box.append(rows)
        self.draw_space_context(self.context_box)
        groups = [("In Draft", self.items), ("Sent", self.chat_items)]
        for title, items in groups:
            if not items:
                continue
            self.context_box.append(header(title))
            rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
            for name, block in items:
                rows.append(self.attachment_row(name, block, items is self.items))
            self.context_box.append(rows)
        if files:
            self.context_box.append(header("Mentioned in Replies"))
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
        if not is_external_document(path) and self.open_workspace_file_link(path, 1):
            return
        try:
            Gio.AppInfo.launch_default_for_uri(path.as_uri(), button.get_display().get_app_launch_context())
        except GLib.Error as exc:
            self.notice(exc.message)
