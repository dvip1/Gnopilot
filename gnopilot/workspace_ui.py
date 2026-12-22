"""Native GTK4/libadwaita workspace utility pane: Context, Files, Changes, and Subagents.

Follows trials/workspace_sidebar.py with native GNOME spacing, stock symbolic icons,
optional GtkSourceView 5 (with plain Gtk.TextView fallback), and system light/dark styling.
"""
from pathlib import Path, PurePosixPath
import threading

import gi
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from .agents import driver_name
from .answers import export_file
from .palette import clear
from .shortcuts import action_tip
from .tabs import in_front
from .workspace_files import (
    WorkspaceRoot,
    discover_external_editors,
    display_parent,
    is_external_document,
    launch_external_editor,
    read_workspace_file,
    resolve_within_root,
    resolve_workspace_root,
    scan_workspace_files,
)
from .workspace_git import (
    GitChange,
    GitPatchResult,
    GitStatusResult,
    change_status_label,
    read_git_patch,
    read_git_status,
)
from .subagents_ui import Clock, SubagentPage, SubagentRow
from .workspace_subagents import SubagentStore, extract_related_files

VERTICAL = Gtk.Orientation.VERTICAL
MAX_VISIBLE_FILE_ROWS = 150

_GTKSOURCE_LOADED = False
_GTKSOURCE_MOD = None


def load_gtksource():
    """Optionally load and initialize GtkSourceView 5. Never fails app startup."""
    global _GTKSOURCE_LOADED, _GTKSOURCE_MOD
    if _GTKSOURCE_LOADED:
        return _GTKSOURCE_MOD
    _GTKSOURCE_LOADED = True
    try:
        gi.require_version("GtkSource", "5")
        from gi.repository import GtkSource
        GtkSource.init()
        _GTKSOURCE_MOD = GtkSource
    except (ImportError, ValueError, GLib.Error):
        _GTKSOURCE_MOD = None
    return _GTKSOURCE_MOD


def _icon_button(icon, label, callback):
    button = Gtk.Button(icon_name=icon, tooltip_text=label, css_classes=["flat"])
    button.update_property([Gtk.AccessibleProperty.LABEL], [label])
    button.connect("clicked", lambda *_: callback())
    return button


def _section(title):
    return Adw.PreferencesGroup(title=title)


def _action_row(title, subtitle="", *, icon=None, activate=None, suffix_text=None):
    row = Adw.ActionRow(title=title, subtitle=subtitle)
    row.set_use_markup(False)
    row.set_title_lines(1)
    row.set_subtitle_lines(2)
    if icon:
        row.add_prefix(Gtk.Image(icon_name=icon))
    if suffix_text:
        row.add_suffix(Gtk.Label(label=suffix_text, valign=Gtk.Align.CENTER,
                                 css_classes=["caption", "dim-label"]))
    if activate:
        row.add_suffix(Gtk.Image(icon_name="go-next-symbolic", css_classes=["dim-label"]))
        row.set_activatable(True)
        row.connect("activated", lambda *_: activate())
    return row


def _content_column(*children):
    box = Gtk.Box(orientation=VERTICAL, spacing=20,
                  margin_top=18, margin_bottom=20, margin_start=14, margin_end=14)
    for child in children:
        box.append(child)
    return Gtk.ScrolledWindow(child=Adw.Clamp(child=box, maximum_size=520),
                              vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)


def _clear_listbox(listbox):
    while row := listbox.get_row_at_index(0):
        listbox.remove(row)


def _walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child = child.get_next_sibling()


def _row_with(container, attribute, value):
    for child in _walk(container):
        if isinstance(child, Adw.ActionRow) and getattr(child, attribute, None) == value:
            return child
    return None


def _focused_value(container, attribute):
    """Key of the row that holds keyboard focus inside `container`, for rebuilds."""
    root = container.get_root()
    focus = root.get_focus() if root is not None else None
    if focus is None or not focus.is_ancestor(container):
        return None
    return getattr(focus, attribute, None)


def _scheme_colour(scheme, style_name, alpha=1.0):
    """A colour from the active GtkSourceView style scheme, so diff rows follow light and dark."""
    style = scheme.get_style(style_name) if scheme is not None else None
    text = style.get_property("foreground") if style is not None else None
    if not text:
        return None
    rgba = Gdk.RGBA()
    if not rgba.parse(text):
        return None
    rgba.alpha = alpha
    return rgba


def _make_text_view(gtksource, *, show_line_numbers=True, highlight_current_line=True):
    if gtksource is not None:
        view = gtksource.View(
            buffer=gtksource.Buffer(),
            show_line_numbers=show_line_numbers,
            highlight_current_line=highlight_current_line,
        )
    else:
        view = Gtk.TextView(buffer=Gtk.TextBuffer())
    view.set_editable(False)
    view.set_monospace(True)
    view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    view.set_top_margin(14)
    view.set_bottom_margin(14)
    view.set_left_margin(12)
    view.set_right_margin(12)
    return view


class WorkspacePane:
    """Right-hand adaptive workspace pane with Context, Files, Diff, and Subagents."""

    def __init__(self, app, context_box, *, gtksource=None, _use_default_gtksource=True):
        self.app = app
        self.context_box = context_box
        self.gtksource = load_gtksource() if _use_default_gtksource and gtksource is None else gtksource
        self.subagent_store = SubagentStore()

        # Workspace & async state
        self._gen = 0
        self._refresh_timer = 0
        self._root = WorkspaceRoot(None, None, None, False, "No workspace active.", "Workspace", "")
        self._file_scan_cancel = None
        self._files_loaded_gen = -1
        self._files_loading = False
        self._scanned_files = ()
        self._files_truncated = False
        self._files_error = ""

        self._current_file_rel = None
        self._current_file_abs = None
        self._current_file_line = 1
        self._current_file_base = None

        self._git_cancel = None
        self._git_loaded_gen = -1
        self._git_loading = False
        self._git_status = None

        self._patch_cancel = None
        self._patch_req = 0
        self._current_change = None
        self._current_patch = None
        self._patch_numbers = []

        self._selected_subagent_id = None
        self._subagent_rows, self._subagent_order = {}, None
        self._editors = []
        self._external_actions = []

        # Primary page stack
        self.views = Adw.ViewStack()
        self.files_stack = Gtk.Stack()
        self.diff_stack = Gtk.Stack()
        self.subagents_stack = Gtk.Stack()

        # 1. Context page (preserves existing self.context_box)
        self.context_scroll = Gtk.ScrolledWindow(
            child=self.context_box,
            vexpand=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
        )

        # 2. Files page
        self.files_empty = Adw.StatusPage(icon_name="folder-symbolic", title="No Workspace",
                                          description="", css_classes=["compact"])
        self.files_stack.add_named(self.files_empty, "empty")
        self.files_stack.add_named(self._build_file_browser(), "browse")
        self.files_stack.add_named(self._build_source_pane(), "source")

        # 3. Diff page
        self.diff_empty = Adw.StatusPage(icon_name="document-edit-symbolic", title="No Changes",
                                         description="", css_classes=["compact"])
        self.diff_stack.add_named(self.diff_empty, "empty")
        self.diff_list_box = Gtk.Box(orientation=VERTICAL, spacing=20,
                                     margin_top=18, margin_bottom=20, margin_start=14, margin_end=14)
        self.diff_list_scroll = Gtk.ScrolledWindow(
            child=Adw.Clamp(child=self.diff_list_box, maximum_size=520),
            vexpand=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
        )
        self.diff_stack.add_named(self.diff_list_scroll, "list")
        self.diff_stack.add_named(self._build_patch_pane(), "patch")

        # 4. Subagents page
        self.subagents_empty = Adw.StatusPage(icon_name="system-users-symbolic", title="Subagents",
                                              description="", css_classes=["compact"])
        self.subagents_stack.add_named(self.subagents_empty, "empty")
        self.subagents_list_box = Gtk.Box(orientation=VERTICAL, spacing=20,
                                          margin_top=18, margin_bottom=20, margin_start=14, margin_end=14)
        self.subagents_list_scroll = Gtk.ScrolledWindow(
            child=Adw.Clamp(child=self.subagents_list_box, maximum_size=520),
            vexpand=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
        )
        self.subagents_stack.add_named(self.subagents_list_scroll, "list")
        self._subagent_clock = Clock(self.subagents_list_scroll, lambda: self._subagent_rows.values())
        self.subagent_detail = SubagentPage(self.app, self.open_file)
        self.subagents_stack.add_named(self.subagent_detail, "detail")

        for child, name, title, icon in (
            (self.context_scroll, "context", "Context", "view-list-symbolic"),
            (self.files_stack, "files", "Files", "folder-symbolic"),
            (self.diff_stack, "diff", "Changes", "document-edit-symbolic"),
            (self.subagents_stack, "subagents", "Subagents", "system-users-symbolic"),
        ):
            self.views.add_titled_with_icon(child, name, title, icon)

        # HeaderBar
        from .appmode import ChatTitle  # Clears the old text; a plain title leaves specks behind.
        self.title_widget = ChatTitle("Context")
        self.header = Adw.HeaderBar(title_widget=self.title_widget, show_start_title_buttons=False)
        self.browse_button = _icon_button("folder-open-symbolic", action_tip("Browse Files", "browse"), self.browse_files)
        self.back_button = _icon_button("go-previous-symbolic", "Back (Esc)", self.go_back)
        self.refresh_button = _icon_button("view-refresh-symbolic", "Refresh", self.refresh_current)
        self.source_button = _icon_button("document-open-symbolic", "Open Working File", self.open_changed_file)
        self.external_button = self._build_external_menu()
        self.stop_button = _icon_button("media-playback-stop-symbolic", "Stop Subagent", self.stop_subagent)

        self.header.pack_start(self.browse_button)
        self.header.pack_start(self.back_button)
        self.header.pack_end(self.external_button)
        self.header.pack_end(self.stop_button)
        self.header.pack_end(self.source_button)
        self.header.pack_end(self.refresh_button)

        self.switcher = Adw.ViewSwitcherBar(stack=self.views, reveal=True)
        # Toasts live inside the toolbar content so they rise above the switcher bar instead of covering it.
        self.toasts = Adw.ToastOverlay(child=self.views)
        self.toolbar = Adw.ToolbarView(
            content=self.toasts,
        )
        self.toolbar.add_top_bar(self.header)
        self.toolbar.add_bottom_bar(self.switcher)
        self.widget = self.toolbar

        self.views.connect("notify::visible-child-name", self._on_view_changed)
        for stack in (self.files_stack, self.diff_stack, self.subagents_stack):
            stack.connect("notify::visible-child-name", lambda *_: self.sync_header())

        self.style_manager = Adw.StyleManager.get_default()
        self._style_handler = self.style_manager.connect("notify::dark", self.sync_style)
        self.sync_style()
        self.sync_header()

    # --- Widget builders ---

    def _build_file_browser(self):
        self.search_entry = Gtk.SearchEntry(placeholder_text="Search Files",
                                            margin_top=12, margin_bottom=6, margin_start=12, margin_end=12)
        self.search_entry.update_property([Gtk.AccessibleProperty.LABEL], ["Search workspace files"])
        self.search_entry.connect("search-changed", lambda *_: self._render_file_rows())
        self.search_entry.connect("activate", lambda *_: self._open_first_file_row())
        self.search_entry.connect("stop-search", lambda *_: self._handle_search_stop())

        self.files_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        self.files_list.update_property([Gtk.AccessibleProperty.LABEL], ["Workspace files"])
        self.files_placeholder = Gtk.Label(
            label="No files in this folder",
            margin_top=18, margin_bottom=18,
            css_classes=["dim-label"],
        )
        self.files_list.set_placeholder(self.files_placeholder)
        self.files_footer = Gtk.Label(
            visible=False, xalign=0, wrap=True,
            margin_top=6, margin_bottom=8, margin_start=16, margin_end=16,
            css_classes=["caption", "dim-label"],
        )

        # Keep the search entry and the scan summary fixed; only the file rows scroll.
        rows = Gtk.Box(orientation=VERTICAL, spacing=0,
                       margin_top=6, margin_bottom=12, margin_start=14, margin_end=14)
        rows.append(self.files_list)
        column = Gtk.Box(orientation=VERTICAL)
        column.append(self.search_entry)
        self.files_scroll = Gtk.ScrolledWindow(
            child=Adw.Clamp(child=rows, maximum_size=520),
            vexpand=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
        )
        column.append(self.files_scroll)
        column.append(self.files_footer)
        return column

    def _build_source_pane(self):
        box = Gtk.Box(orientation=VERTICAL, vexpand=True)
        self.source_fallback_banner = Adw.Banner(
            title="Install GtkSourceView 5 for syntax highlighting",
            revealed=(self.gtksource is None),
        )
        box.append(self.source_fallback_banner)
        self.source_view = _make_text_view(self.gtksource, show_line_numbers=True, highlight_current_line=True)
        self.source_view.update_property([Gtk.AccessibleProperty.LABEL], ["File contents"])
        self.source_scroll = Gtk.ScrolledWindow(
            child=self.source_view,
            vexpand=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
        )
        box.append(self.source_scroll)
        return box

    def _build_patch_pane(self):
        box = Gtk.Box(orientation=VERTICAL, vexpand=True)
        self.patch_banner = Adw.Banner(title="", revealed=False)
        box.append(self.patch_banner)
        self.patch_view = _make_text_view(self.gtksource, show_line_numbers=False, highlight_current_line=False)
        # The caret stays enabled: it is the visible focus cue when a patch is opened from the keyboard.
        self.patch_view.update_property([Gtk.AccessibleProperty.LABEL], ["Changes in this file"])
        self.patch_gutter = None
        if self.gtksource is not None:
            gutter = self.gtksource.GutterRendererText(xpad=6, xalign=1, css_classes=["monospace"])
            gutter.set_alignment_mode(self.gtksource.GutterRendererAlignmentMode.FIRST)
            gutter.connect("query-data", self._query_patch_number)
            self.patch_view.get_gutter(Gtk.TextWindowType.LEFT).insert(gutter, 0)
            self.patch_gutter = gutter
        self.patch_scroll = Gtk.ScrolledWindow(
            child=self.patch_view,
            vexpand=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER,
        )
        box.append(self.patch_scroll)
        return box

    def _build_external_menu(self):
        self._external_popover_menu = Gio.Menu()
        self._action_group = Gio.SimpleActionGroup()
        btn = Gtk.MenuButton(
            icon_name="view-more-symbolic",
            menu_model=self._external_popover_menu,
            tooltip_text="Open Externally",
            css_classes=["flat"],
        )
        btn.update_property([Gtk.AccessibleProperty.LABEL], ["Open Externally"])
        btn.set_focusable(True)  # Gtk.MenuButton is not a tab stop by default.
        btn.insert_action_group("workspace", self._action_group)
        btn.set_create_popup_func(lambda *_: self._refresh_external_menu())
        return btn

    def _refresh_external_menu(self):
        self._external_popover_menu.remove_all()
        for name in self._external_actions:
            self._action_group.remove_action(name)
        self._external_actions.clear()

        if self._current_file_abs is None:
            return

        editors = discover_external_editors()
        editor_section = Gio.Menu()
        for editor in editors:
            action_name = f"open-{editor.ident}"
            action = Gio.SimpleAction.new(action_name, None)
            action.connect("activate", lambda *_, ed=editor: self._launch_editor(ed))
            self._action_group.add_action(action)
            self._external_actions.append(action_name)
            editor_section.append(editor.label, f"workspace.{action_name}")
        if editors:
            self._external_popover_menu.append_section(None, editor_section)

        fallback_section = Gio.Menu()
        for action_name, label, callback in (
            ("open-default", "Open with Default App", self._open_current_default),
            ("open-folder", "Open Containing Folder", self._open_current_folder),
        ):
            action = Gio.SimpleAction.new(action_name, None)
            action.connect("activate", lambda *_, cb=callback: cb())
            self._action_group.add_action(action)
            self._external_actions.append(action_name)
            fallback_section.append(label, f"workspace.{action_name}")
        self._external_popover_menu.append_section(None, fallback_section)

    def _launch_editor(self, editor):
        path = self._current_file_abs
        if path is None or not path.exists():
            self.toast("File is no longer available.")
            return
        try:
            launch_external_editor(editor, path, self._current_file_line)
        except OSError as exc:
            self.toast(f"Could not open {editor.label}: {exc.strerror or 'failed'}")

    def _open_current_default(self):
        path = self._current_file_abs
        if path is None or not path.exists():
            self.toast("File is no longer available.")
            return
        display = self.widget.get_display()
        context = display.get_app_launch_context() if display else None
        try:
            if export_file(str(path)) == path:
                Gio.AppInfo.launch_default_for_uri(path.as_uri(), context)
            else:
                editor = Gio.AppInfo.get_default_for_type("text/plain", False)
                if editor:
                    editor.launch_uris([path.as_uri()], context)
                else:
                    Gio.AppInfo.launch_default_for_uri(path.parent.as_uri(), context)
        except GLib.Error as exc:
            self.toast(exc.message)

    def _open_current_folder(self):
        path = self._current_file_abs
        if path is None or not path.parent.is_dir():
            self.toast("Folder is no longer available.")
            return
        display = self.widget.get_display()
        context = display.get_app_launch_context() if display else None
        try:
            Gio.AppInfo.launch_default_for_uri(path.parent.as_uri(), context)
        except GLib.Error as exc:
            self.toast(exc.message)

    def toast(self, message):
        if message:
            self.toasts.add_toast(Adw.Toast(title=message, use_markup=False))

    # --- Theme & Header ---

    def sync_style(self, *_):
        dark = self.style_manager.get_dark()
        if self.gtksource is not None:
            schemes = self.gtksource.StyleSchemeManager.get_default()
            preferred = ("Adwaita-dark", "classic-dark") if dark else ("Adwaita", "classic")
            scheme = next((s for name in preferred if (s := schemes.get_scheme(name)) is not None), None)
            self.source_view.get_buffer().set_style_scheme(scheme)
            self.patch_view.get_buffer().set_style_scheme(scheme)
        if self._current_patch is not None and self.diff_stack.get_visible_child_name() == "patch":
            self._render_patch(self._current_patch)

    def sync_header(self, *_):
        page = self.views.get_visible_child_name() or "context"
        files_page = self.files_stack.get_visible_child_name() or "empty"
        diff_page = self.diff_stack.get_visible_child_name() or "empty"
        sub_page = self.subagents_stack.get_visible_child_name() or "empty"

        on_source = page == "files" and files_page == "source" and self._current_file_rel is not None
        on_browse = page == "files" and files_page == "browse"
        on_files_error = page == "files" and files_page == "empty" and self._root.available
        on_patch = page == "diff" and diff_page == "patch" and self._current_change is not None
        on_detail = page == "subagents" and sub_page == "detail" and self._selected_subagent_id is not None

        self.browse_button.set_visible((on_source or on_files_error) and self._root.available)
        self.back_button.set_visible(
            on_patch or on_detail or (on_browse and self._current_file_rel is not None)
        )
        self.refresh_button.set_visible(
            self._root.available and (
                on_browse
                or (page == "diff" and diff_page in ("list", "empty")
                    and (self._git_status is None or self._git_status.state not in ("missing_git",)))
            )
        )
        can_open_working = (
            on_patch
            and self._current_change is not None
            and self._current_change.can_open_working_file
            and self._current_patch is not None
            and self._current_patch.state in ("ok", "empty")
        )
        self.source_button.set_visible(can_open_working)
        self.external_button.set_visible(on_source and self._current_file_abs is not None)

        record = self._active_subagent_record(self._selected_subagent_id) if on_detail else None
        self.stop_button.set_visible(record is not None and record.is_active and record.can_stop)

        root_title = self._root.title if self._root.available else ""
        if page == "context":
            title, subtitle = "Context", root_title
        elif page == "files":
            if on_source:
                p = PurePosixPath(self._current_file_rel)
                parent = str(p.parent) if p.parent.name else ""
                title = p.name
                subtitle = f"{root_title} / {parent}" if parent and root_title else (parent or root_title)
            else:
                title, subtitle = "Files", root_title
        elif page == "diff":
            if on_patch:
                sec = {
                    "staged": "Staged Changes",
                    "unstaged": "Unstaged Changes",
                    "untracked": "Untracked File",
                }.get(self._current_change.section, "Changes")
                title = PurePosixPath(self._current_change.path).name
                subtitle = sec
            else:
                branch = self._git_status.branch if self._git_status and self._git_status.branch else ""
                title = "Changes"
                subtitle = f"{root_title} / {branch}" if root_title and branch else (branch or root_title)
        else:
            if on_detail:
                if record is not None:
                    title = record.name
                    subtitle = " · ".join(p for p in (record.model, record.status_label) if p)
                else:
                    title, subtitle = "Subagent", ""
            else:
                title = "Subagents"
                subtitle = driver_name(self._backend.instance_id) if self._subagents_supported() else ""

        self.title_widget.set_title(title)
        self.title_widget.set_subtitle(subtitle)

    # --- Workspace root lifecycle & stale protection ---

    @property
    def root(self):
        return self._root

    def _cancel_async(self):
        if self._refresh_timer:
            GLib.source_remove(self._refresh_timer)
            self._refresh_timer = 0
        for attr in ("_file_scan_cancel", "_git_cancel", "_patch_cancel"):
            ev = getattr(self, attr)
            if ev is not None:
                ev.set()
                setattr(self, attr, None)
        self._files_loading = False
        self._git_loading = False

    def close(self):
        self._cancel_async()
        if self._style_handler:
            self.style_manager.disconnect(self._style_handler)
            self._style_handler = 0

    def set_workspace(self, cwd, *, is_replay=False, explicit_cwd=True):
        """Bind the workspace pane to the active chat's real cwd (or recorded replay cwd)."""
        new_root = resolve_workspace_root(cwd, is_replay=is_replay, explicit_cwd=explicit_cwd)
        changed = (
            new_root.resolved != self._root.resolved
            or new_root.available != self._root.available
            or new_root.reason != self._root.reason
            or new_root.is_replay != self._root.is_replay
        )
        self._root = new_root
        if not changed:
            self.sync_header()
            return

        self._cancel_async()
        self._gen += 1
        self._files_loaded_gen = -1
        self._scanned_files = ()
        self._files_truncated = False
        self._files_error = ""
        self._current_file_rel = None
        self._current_file_abs = None
        self._current_file_line = 1
        self._current_file_base = None
        self._git_loaded_gen = -1
        self._git_status = None
        self._current_change = None
        self._current_patch = None
        self._patch_numbers = []
        self._selected_subagent_id = None

        if self.search_entry.get_text():
            self.search_entry.set_text("")
        self.source_view.get_buffer().set_text("")
        self.patch_view.get_buffer().set_text("")
        self.patch_banner.set_revealed(False)

        if not self._root.available:
            self._show_files_empty("Workspace Unavailable", self._root.reason)
            self._show_diff_empty("Changes Unavailable", self._root.reason)
        else:
            self.files_stack.set_visible_child_name("browse")
            self.diff_stack.set_visible_child_name("empty")
            self._show_diff_empty("Checking Changes…", "Waiting for Git status.")

        self.refresh_subagents()
        self.sync_header()
        if self._is_visible():
            self._ensure_active_tab_loaded()

    def _is_visible(self):
        return bool(
            getattr(self.app, "app_mode", False)
            and getattr(self.app, "inner", None) is not None
            and self.app.inner.get_show_sidebar()
        )

    def on_sidebar_shown(self):
        if self._is_visible():
            self._ensure_active_tab_loaded()
            self.sync_header()

    def _on_view_changed(self, *_):
        self.sync_header()
        if self._is_visible():
            self._ensure_active_tab_loaded()

    def _ensure_active_tab_loaded(self):
        page = self.views.get_visible_child_name()
        if page == "files":
            if not self._root.available:
                self._show_files_empty("Workspace Unavailable", self._root.reason)
            elif self._files_loaded_gen != self._gen and not self._files_loading:
                self.refresh_files()
        elif page == "diff":
            if not self._root.available:
                self._show_diff_empty("Changes Unavailable", self._root.reason)
            elif self._git_loaded_gen != self._gen and not self._git_loading:
                self.refresh_diff()
        elif page == "subagents":
            self.refresh_subagents()

    def queue_refresh(self):
        """Coalesce tool completions and keep hidden tabs ready to refresh on their next opening."""
        self._files_loaded_gen = self._git_loaded_gen = -1
        if not self._refresh_timer and self._is_visible() and self._root.available:
            self._refresh_timer = GLib.timeout_add(450, self._refresh_after_tools)

    def _refresh_after_tools(self):
        if self._is_visible():
            page = self.views.get_visible_child_name()
            if (page == "diff" and self._git_loading) or (page == "files" and self._files_loading):
                return GLib.SOURCE_CONTINUE
            if page == "diff":
                self.refresh_diff()
            elif page == "files" and self.files_stack.get_visible_child_name() == "browse":
                self.refresh_files()
        self._refresh_timer = 0
        return GLib.SOURCE_REMOVE

    # --- Navigation & keyboard ---

    def show_page(self, name):
        if getattr(self.app, "inner", None) is not None:
            self.app.inner.set_show_sidebar(True)
        self.views.set_visible_child_name(name)
        self._ensure_active_tab_loaded()
        self.sync_header()

    def browse_files(self):
        if getattr(self.app, "inner", None) is not None:
            self.app.inner.set_show_sidebar(True)
        self.views.set_visible_child_name("files")
        if not self._root.available:
            self._show_files_empty("Workspace Unavailable", self._root.reason)
            self.sync_header()
            return
        self.files_stack.set_visible_child_name("browse")
        if self._files_loaded_gen != self._gen and not self._files_loading:
            self.refresh_files()
        self.sync_header()
        if hasattr(self.app, "_refocus_until"):
            self.app._refocus_until = 0
        self.search_entry.grab_focus()

    def go_back(self):
        page = self.views.get_visible_child_name()
        if page == "files":
            if self.files_stack.get_visible_child_name() == "browse":
                if self.search_entry.get_text():
                    self.search_entry.set_text("")
                    return True
                if self._current_file_rel is not None:
                    self.files_stack.set_visible_child_name("source")
                    self.sync_header()
                    self.browse_button.grab_focus()
                    return True
            return False
        if page == "diff" and self.diff_stack.get_visible_child_name() == "patch":
            self._cancel_patch()
            self.diff_stack.set_visible_child_name("list")
            self.sync_header()
            # Return keyboard focus to the change the patch was opened from.
            row = _row_with(self.diff_list_box, "_workspace_change", self._current_change)
            if row is not None:
                row.grab_focus()
            return True
        if page == "subagents" and self.subagents_stack.get_visible_child_name() == "detail":
            selected = self._selected_subagent_id
            self._selected_subagent_id = None
            self.subagents_stack.set_visible_child_name("list")
            self.sync_header()
            row = _row_with(self.subagents_list_box, "_subagent_id", selected)
            if row is not None:
                row.grab_focus()
            return True
        return False

    def handle_escape(self, focus):
        """Step back inside workspace views when focused; return True if handled."""
        return self.go_back()

    def _handle_search_stop(self):
        if not self.handle_escape(self.search_entry):
            self.app.focus_editor()

    def refresh_current(self):
        page = self.views.get_visible_child_name()
        if page == "files":
            self.refresh_files()
        elif page == "diff":
            self.refresh_diff()
        elif page == "subagents":
            self.refresh_subagents()

    # --- Files ---

    def _show_files_empty(self, title, description, *, child=None):
        self.files_empty.set_title(title)
        self.files_empty.set_description(description)
        self.files_empty.set_child(child)
        self.files_stack.set_visible_child_name("empty")
        self.sync_header()

    def refresh_files(self):
        if not self._root.available or self._root.resolved is None:
            self._show_files_empty("Workspace Unavailable", self._root.reason)
            return
        if self._file_scan_cancel is not None:
            self._file_scan_cancel.set()
        cancel = threading.Event()
        self._file_scan_cancel = cancel
        self._files_loading = True
        gen = self._gen
        root_resolved = self._root.resolved

        # Keep rows on screen during a rescan so tool completions do not flash the list.
        if not self._scanned_files:
            _clear_listbox(self.files_list)
            self.files_placeholder.set_label("Scanning files…")
            self.files_footer.set_visible(False)
        if self.files_stack.get_visible_child_name() != "source":
            self.files_stack.set_visible_child_name("browse")

        def worker():
            result = scan_workspace_files(root_resolved, cancel_event=cancel)
            GLib.idle_add(self._on_files_scanned, gen, cancel, result)

        threading.Thread(target=worker, daemon=True).start()

    def _on_files_scanned(self, gen, cancel, result):
        if gen != self._gen or cancel is not self._file_scan_cancel or result.cancelled:
            return False
        self._files_loading = False
        self._files_loaded_gen = gen
        self._scanned_files = result.files
        self._files_truncated = result.truncated
        self._files_error = result.error
        if result.error:
            self._show_files_empty("Cannot Browse Files", result.error)
            return False
        self._render_file_rows(keep_position=True)
        self.sync_header()
        return False

    def _render_file_rows(self, *, keep_position=False):
        # A rescan rebuilds the rows; keep the focused file and scroll offset so a background
        # refresh never moves a keyboard user off the file they are on.
        focused = _focused_value(self.files_list, "_workspace_path")
        offset = self.files_scroll.get_vadjustment().get_value() if keep_position else 0.0
        _clear_listbox(self.files_list)
        if not self._scanned_files:
            self.files_placeholder.set_label(
                "Scanning files…" if self._files_loading else "No files in this folder"
            )
            self.files_footer.set_visible(False)
            return

        query = self.search_entry.get_text().strip().casefold()
        if query:
            matches = [p for p in self._scanned_files if query in p.casefold()]
            matches.sort(key=lambda p: (query not in PurePosixPath(p).name.casefold(), p.count("/"), p.casefold()))
        else:
            matches = list(self._scanned_files)

        if not matches:
            self.files_placeholder.set_label("No matching files")
            self.files_footer.set_visible(False)
            return

        shown = matches[:MAX_VISIBLE_FILE_ROWS]
        root_title = self._root.title
        for rel in shown:
            p = PurePosixPath(rel)
            item = _action_row(
                p.name,
                display_parent(rel, root_title),
                icon="text-x-generic-symbolic",
                activate=lambda path=rel: self.open_file(path),
            )
            item._workspace_path = rel
            self.files_list.append(item)

        notes = []
        if len(matches) > MAX_VISIBLE_FILE_ROWS:
            notes.append(f"Showing {MAX_VISIBLE_FILE_ROWS} of {len(matches)} files · Type to filter")
        if self._files_truncated:
            notes.append("Scan capped for large folders")
        self.files_footer.set_label(" · ".join(notes))
        self.files_footer.set_visible(bool(notes))

        if focused is not None:
            row = _row_with(self.files_list, "_workspace_path", focused)
            if row is not None:
                row.grab_focus()
        if keep_position:
            def restore_scroll():
                adjust = self.files_scroll.get_vadjustment()
                low, high = adjust.get_lower(), max(adjust.get_lower(), adjust.get_upper() - adjust.get_page_size())
                adjust.set_value(min(max(offset, low), high))
                return GLib.SOURCE_REMOVE

            GLib.idle_add(restore_scroll)

    def _open_first_file_row(self):
        row = self.files_list.get_row_at_index(0)
        rel = getattr(row, "_workspace_path", None) if row is not None else None
        if rel:
            self.open_file(rel)

    def open_file(self, path, line=1, *, base_root=None, reveal=True):
        """Open a workspace-contained text file in the read-only source view at `line`."""
        root = base_root if base_root is not None else self._root.resolved
        if root is None:
            return False
        resolved = resolve_within_root(root, path, allow_dir=False)
        if resolved is None:
            return False

        # Preserve external desktop open for inert binary documents and media.
        if is_external_document(resolved):
            return False

        result = read_workspace_file(root, resolved)
        if reveal and getattr(self.app, "inner", None) is not None:
            self.app.inner.set_show_sidebar(True)
        self.views.set_visible_child_name("files")

        if not result.ok:
            self._current_file_rel = None
            self._current_file_abs = result.abs_path
            self._current_file_line = 1
            self._current_file_base = root
            # Stack the actions vertically so two pills never dictate the pane's minimum width.
            box = Gtk.Box(orientation=VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
            if self._root.available:
                browse = Gtk.Button(label="Browse Files", css_classes=["pill"])
                browse.connect("clicked", lambda *_: self.browse_files())
                box.append(browse)
            if result.abs_path is not None:
                ext = Gtk.Button(label="Open Externally", css_classes=["pill"])
                ext.connect("clicked", lambda *_: self._open_current_default())
                box.append(ext)
            heading = {
                "binary": "Binary File",
                "too_large": "File Too Large",
                "not_regular": "Unsupported File",
            }.get(result.error_kind, "Cannot Open File")
            self._show_files_empty(heading, result.error_message, child=box)
            return True

        line = max(1, min(int(line or 1), max(1, result.line_count)))
        self._current_file_rel = result.rel_path
        self._current_file_abs = result.abs_path
        self._current_file_line = line
        self._current_file_base = root

        buf = self.source_view.get_buffer()
        buf.set_text(result.text)
        if self.gtksource is not None:
            language = self.gtksource.LanguageManager.get_default().guess_language(result.rel_path, None)
            buf.set_language(language)

        ok, pos = buf.get_iter_at_line(line - 1)
        if not ok:
            pos = buf.get_start_iter()
        buf.place_cursor(pos)

        self.files_stack.set_visible_child_name("source")
        self.sync_header()
        if hasattr(self.app, "_refocus_until"):
            self.app._refocus_until = 0
        self.source_view.grab_focus()

        target_gen = self._gen
        target_rel = result.rel_path

        def reveal_line():
            if target_gen != self._gen or self._current_file_rel != target_rel:
                return GLib.SOURCE_REMOVE
            if line <= 1:
                self.source_scroll.get_vadjustment().set_value(0)
            else:
                self.source_view.scroll_to_mark(buf.get_insert(), 0.1, True, 0.0, 0.25)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(reveal_line)
        return True

    # --- Diff ---

    def _show_diff_empty(self, title, description, *, show_refresh=False):
        self.diff_empty.set_title(title)
        self.diff_empty.set_description(description)
        if show_refresh:
            btn = Gtk.Button(label="Refresh", halign=Gtk.Align.CENTER, css_classes=["pill"])
            btn.connect("clicked", lambda *_: self.refresh_diff())
            self.diff_empty.set_child(btn)
        else:
            self.diff_empty.set_child(None)
        self.diff_stack.set_visible_child_name("empty")
        self.sync_header()

    def _cancel_patch(self):
        if self._patch_cancel is not None:
            self._patch_cancel.set()
            self._patch_cancel = None
        self._patch_req += 1

    def refresh_diff(self):
        if not self._root.available or self._root.resolved is None:
            self._show_diff_empty("Changes Unavailable", self._root.reason)
            return
        if self._git_cancel is not None:
            self._git_cancel.set()
        self._cancel_patch()
        cancel = threading.Event()
        self._git_cancel = cancel
        self._git_loading = True
        gen = self._gen
        root_resolved = self._root.resolved

        if self._git_status is None:
            self._show_diff_empty("Checking Changes…", "Inspecting Git working tree.")

        def worker():
            status = read_git_status(root_resolved, cancel_event=cancel)
            GLib.idle_add(self._on_git_status, gen, cancel, status)

        threading.Thread(target=worker, daemon=True).start()

    def _on_git_status(self, gen, cancel, status):
        if gen != self._gen or cancel is not self._git_cancel or status.state == "cancelled":
            return False
        self._git_loading = False
        self._git_loaded_gen = gen
        previous = self._git_status
        self._git_status = status
        selected = self._current_change if (self.views.get_visible_child_name() == "diff"
                                             and self.diff_stack.get_visible_child_name() == "patch") else None

        if status.state == "missing_git":
            self._show_diff_empty("Git Not Installed", status.message)
        elif status.state == "not_repo":
            self._show_diff_empty("Not a Git Repository", status.message)
        elif status.state == "filters_paused":
            self._show_diff_empty("Worktree Filters Enabled", status.message, show_refresh=True)
        elif status.state != "ok":
            self._show_diff_empty("Git Status Error", status.message, show_refresh=True)
        elif status.total_changes == 0:
            branch_note = f"Working tree clean on {status.branch}." if status.branch else "Working tree is clean."
            self._show_diff_empty("No Local Changes", branch_note)
        elif selected in (*status.staged, *status.unstaged, *status.untracked):
            self.open_patch(selected, refresh=True, focus=False)
        elif status != previous or self.diff_stack.get_visible_child_name() != "list":
            self._render_diff_list(status)
        self.sync_header()
        return False

    def _render_diff_list(self, status):
        focused = _focused_value(self.diff_list_box, "_workspace_change")
        clear(self.diff_list_box)
        sections = (
            ("Staged Changes", status.staged),
            ("Unstaged Changes", status.unstaged),
            ("Untracked Files", status.untracked),
        )
        for heading, entries in sections:
            if not entries:
                continue
            group = _section(heading)
            for change in entries:
                p = PurePosixPath(change.path)
                parent = str(p.parent) if p.parent.name else (
                    status.worktree_root.name if status.worktree_root else self._root.title
                )
                if change.orig_path and change.orig_path != change.path:
                    subtitle = f"From {change.orig_path}"
                else:
                    subtitle = parent
                icon = "document-new-symbolic" if change.section == "untracked" else "document-edit-symbolic"
                row = _action_row(
                    p.name,
                    subtitle,
                    icon=icon,
                    suffix_text=change_status_label(change),
                    activate=lambda ch=change: self.open_patch(ch),
                )
                row._workspace_change = change
                group.add(row)
            self.diff_list_box.append(group)

        if status.truncated:
            self.diff_list_box.append(Gtk.Label(
                label="Only the first changes are listed",
                xalign=0, wrap=True, css_classes=["caption", "dim-label"],
            ))
        self.diff_stack.set_visible_child_name("list")
        if focused is not None:
            row = _row_with(self.diff_list_box, "_workspace_change", focused)
            if row is not None:
                row.grab_focus()

    def open_patch(self, change, *, refresh=False, focus=True):
        if self._git_status is None or self._git_status.worktree_root is None:
            return
        self._cancel_patch()
        self._current_change = change
        if not refresh or self._current_patch is None:
            self._current_patch = None
            self._patch_numbers = []
            self.patch_banner.set_revealed(False)
            self.patch_view.get_buffer().set_text("Loading diff…")

        cancel = threading.Event()
        self._patch_cancel = cancel
        req = self._patch_req
        gen = self._gen
        worktree_root = self._git_status.worktree_root

        self.views.set_visible_child_name("diff")
        self.diff_stack.set_visible_child_name("patch")
        self.sync_header()
        if focus:
            self.patch_view.grab_focus()

        def worker():
            patch = read_git_patch(worktree_root, change, cancel_event=cancel)
            GLib.idle_add(self._on_patch_loaded, gen, req, worktree_root, change, patch)

        threading.Thread(target=worker, daemon=True).start()

    def _on_patch_loaded(self, gen, req, worktree_root, change, patch):
        if gen != self._gen or req != self._patch_req or patch.state == "cancelled":
            return False
        if self._git_status is None or self._git_status.worktree_root != worktree_root:
            return False
        self._current_change = change
        if patch == self._current_patch:
            return False
        self._current_patch = patch
        self._render_patch(patch)
        self.sync_header()
        return False

    def _query_patch_number(self, renderer, _lines, line):
        text = self._patch_numbers[line] if line < len(self._patch_numbers) else ""
        renderer.set_text(text, -1)

    def _render_patch(self, patch):
        buf = self.patch_view.get_buffer()
        buf.set_text("")
        self._patch_numbers = []
        tags = buf.get_tag_table()
        for name in ("added", "removed", "hunk", "meta", "gutter"):
            old = tags.lookup(name)
            if old is not None:
                tags.remove(old)

        # Diff rows keep the theme's text colour and take a soft tint from the active
        # GtkSourceView style scheme, so added, removed and hunk lines follow light and dark
        # (the view paints the scheme's own background; custom app themes are not followed)
        # without hard-coded colours. The +/-/@@ prefixes carry the meaning.
        scheme = buf.get_style_scheme() if self.gtksource is not None else None
        tints = {
            "added": _scheme_colour(scheme, "diff:added-line", 0.22),
            "removed": _scheme_colour(scheme, "diff:removed-line", 0.22),
            "hunk": _scheme_colour(scheme, "diff:location", 0.14),
        }
        comment = _scheme_colour(scheme, "def:comment")
        for name, tint in tints.items():
            if tint is not None:
                buf.create_tag(name, paragraph_background_rgba=tint)
            else:
                buf.create_tag(name)
        for name in ("meta", "gutter"):
            if comment is not None:
                buf.create_tag(name, foreground_rgba=comment)
            else:
                buf.create_tag(name)

        if patch.state != "ok":
            self.patch_banner.set_revealed(False)
            self._patch_numbers.append("")
            buf.insert_with_tags_by_name(buf.get_end_iter(), patch.message or "No diff available.", "meta")
            buf.place_cursor(buf.get_start_iter())
            return

        if patch.truncated:
            self.patch_banner.set_title(patch.message or "Diff truncated to keep preview responsive.")
            self.patch_banner.set_revealed(True)
        else:
            self.patch_banner.set_revealed(False)

        max_num = max(
            (n for entry in patch.lines for n in (entry.old_num, entry.new_num) if n is not None),
            default=99,
        )
        width = max(3, len(str(max_num)))
        inline_gutter = self.gtksource is None
        if self.patch_gutter is not None:
            # Both line-number columns plus their padding; the gutter must never clip wide numbers.
            digit = max(6, self.patch_view.create_pango_layout("0").get_pixel_size()[0])
            self.patch_gutter.set_size_request(digit * (width * 2 + 1) + 14, -1)

        for entry in patch.lines:
            left = str(entry.old_num) if entry.old_num is not None else ""
            right = str(entry.new_num) if entry.new_num is not None else ""
            gutter_text = f"{left:>{width}} {right:>{width}}" if (left or right) else ""
            self._patch_numbers.append(gutter_text)
            end = buf.get_end_iter()
            if inline_gutter:
                prefix = f"{gutter_text:<{width * 2 + 1}}  "
                buf.insert_with_tags_by_name(end, prefix, "gutter")
                end = buf.get_end_iter()
            if entry.tag:
                buf.insert_with_tags_by_name(end, entry.text + "\n", entry.tag)
            else:
                buf.insert(end, entry.text + "\n")

        # Leave the caret at the top so the focused patch view shows its cue where reading starts.
        buf.place_cursor(buf.get_start_iter())
        self.patch_scroll.get_vadjustment().set_value(0)

    def open_changed_file(self):
        """Open the working-tree file for an unstaged or untracked change (never staged index lines)."""
        change = self._current_change
        patch = self._current_patch
        if change is None or not change.can_open_working_file:
            return
        if self._git_status is None or self._git_status.worktree_root is None:
            return
        line = 1
        if change.section == "unstaged" and patch is not None and patch.first_working_line:
            line = patch.first_working_line
        worktree_root = self._git_status.worktree_root
        target_root = self._root.resolved if self._root.resolved is not None else worktree_root
        abs_target = resolve_within_root(worktree_root, change.path, allow_dir=False)
        if abs_target is None:
            self.toast("Working file is unavailable.")
            return
        # Prefer opening relative to the chat workspace root when inside it; otherwise keep bound to its own worktree.
        if self._root.resolved is not None and resolve_within_root(self._root.resolved, abs_target) is not None:
            opened = self.open_file(abs_target, line=line, base_root=self._root.resolved)
        else:
            opened = self.open_file(abs_target, line=line, base_root=worktree_root)
        if not opened:
            self.toast("Cannot open this file in the code viewer.")

    # --- Subagents ---

    @property
    def _backend(self):
        """The agent of the chat on screen, also while another tab's agent reports something."""
        front = getattr(self.app, "front", None)
        return front.state["backend"] if hasattr(front, "state") else self.app.backend

    def _active_provider_session(self):
        backend = self._backend
        session = backend.session or backend.loading
        return backend.instance_id, session

    def _subagents_supported(self):
        if getattr(self.app, "local_only", False):
            return False
        backend = self._backend
        if backend.status.subagents:
            return True
        # Before Codex initializes, recognize the Codex native driver id without claiming capabilities for others.
        return backend.driver.id == "codex" and not backend.unavailable

    def _active_subagent_record(self, subagent_id):
        provider, session = self._active_provider_session()
        return self.subagent_store.get(provider, session, subagent_id)

    def reset_subagent_session(self, provider, parent_session):
        self.subagent_store.replace_session(provider, parent_session)
        self._selected_subagent_id = None
        self.refresh_subagents()

    def ingest_subagent(self, provider, parent_session, payload):
        """Remember one update and show it if it belongs to the chat on screen. Returns its record."""
        record = self.subagent_store.apply(provider, parent_session, payload)
        if record is not None and (provider, parent_session) == self._active_provider_session():
            self.sync_subagent_badge()
            if self._selected_subagent_id == f"pending:{payload.get('callId')}":
                self._selected_subagent_id = record.subagent_id
            if self._is_visible() and self.views.get_visible_child_name() == "subagents":
                self.refresh_subagents()
        return record

    def end_subagents(self, provider, parent_session):
        """Their agent's process is gone."""
        self.subagent_store.end_running(provider, parent_session)
        running, finished = self.subagent_store.list_for(provider, parent_session)
        self.refresh_subagents()
        return finished

    def sync_subagent_badge(self):
        """How many are working, on the page's own tab."""
        running, _ = self.subagent_store.list_for(*self._active_provider_session())
        self.views.get_page(self.subagents_stack).set_badge_number(len(running))

    def refresh_subagents(self):
        if not in_front(self.app):
            return
        self.sync_subagent_badge()
        provider, session = self._active_provider_session()
        running, finished = self.subagent_store.list_for(provider, session)

        if not running and not finished:
            self._selected_subagent_id = None
            self._subagent_rows, self._subagent_order = {}, None
            clear(self.subagents_list_box)
            name = driver_name(provider)
            title, text = "Subagents Unavailable", f"{name} does not report its subagents"
            if getattr(self.app, "local_only", False):
                text = "Local actions mode does not run an agent"
            elif self._subagents_supported():
                title, text = "No Subagents", f"Work that {name} hands to other agents in this chat appears here"
            self.subagents_empty.set_title(title)
            self.subagents_empty.set_description(text)
            self.subagents_stack.set_visible_child_name("empty")
            self.sync_header()
            return

        self._draw_subagent_list(running, finished)
        if self._selected_subagent_id:
            selected = self.subagent_store.get(provider, session, self._selected_subagent_id)
            if selected is not None:
                self._render_subagent_detail(selected)
                self.subagents_stack.set_visible_child_name("detail")
                self.sync_header()
                return
            self._selected_subagent_id = None
        self.subagents_stack.set_visible_child_name("list")
        self.sync_header()

    def _draw_subagent_list(self, running, finished):
        """Rows stay in place while they only change, so focus and scrolling survive each update."""
        sections = [(heading, records) for heading, records in (
            ("Running", running),
            ("Finished", [record for record in reversed(finished) if record.status != "unknown"]),
            ("Outcome Not Reported", [record for record in reversed(finished) if record.status == "unknown"]),
        ) if records]
        order = [(heading, [record.subagent_id for record in records]) for heading, records in sections]
        if order != self._subagent_order:
            focused = _focused_value(self.subagents_list_box, "_subagent_id")
            clear(self.subagents_list_box)
            self._subagent_order, self._subagent_rows = order, {}
            for heading, records in sections:
                group = _section(heading)
                for record in records:
                    row = self._subagent_rows[record.subagent_id] = SubagentRow(record.subagent_id, self.open_subagent)
                    group.add(row)
                self.subagents_list_box.append(group)
            if focused in self._subagent_rows:
                self._subagent_rows[focused].grab_focus()
        for _, records in sections:
            for record in records:
                self._subagent_rows[record.subagent_id].update(record)
        self._subagent_clock.wind()

    def open_subagent(self, subagent_id):
        record = self._active_subagent_record(subagent_id)
        if record is None:
            return
        self._selected_subagent_id = subagent_id
        if record.has_more and not record.steps:
            self._backend.read_subagent(subagent_id)
        self._render_subagent_detail(record)
        self.views.set_visible_child_name("subagents")
        self.subagents_stack.set_visible_child_name("detail")
        self.sync_header()
        self.back_button.grab_focus()

    def stop_subagent(self):
        if self._selected_subagent_id:
            self._backend.stop_subagent(self._selected_subagent_id)
            self.back_button.grab_focus()  # The button that had the focus goes away.

    def _render_subagent_detail(self, record):
        parent = self._active_subagent_record(record.parent_id) if record.parent_id else None
        self.subagent_detail.show(record, parent, extract_related_files(record, self._root.resolved))
