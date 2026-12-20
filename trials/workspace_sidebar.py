#!/usr/bin/python3
"""Standalone GTK review prototype. Run with /usr/bin/python3 trials/workspace_sidebar.py."""

import difflib
from pathlib import PurePosixPath
import re

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
gi.require_version("GtkSource", "5")

from gi.repository import Adw, Gio, GLib, Gtk, GtkSource


ROOT = "linux_agent"

BEFORE = '''"""Render Markdown replies."""

from gi.repository import Gtk, Pango


HEIGHT_FOR_WIDTH = Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH


class TableViewport(Gtk.ScrolledWindow):
    """Keep a comparison table readable."""

    def __init__(self, grid):
        super().__init__(
            child=grid,
            hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            vscrollbar_policy=Gtk.PolicyType.NEVER,
        )


def make_cell(text):
    label = Gtk.Label(label=text, xalign=0)
    label.set_wrap(True)
    label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    return label


def attach_row(grid, values, row):
    for column, value in enumerate(values):
        grid.attach(make_cell(value), column, row, 1, 1)
'''
AFTER = BEFORE.replace(
    "\n\ndef make_cell",
    """

    def do_get_request_mode(self):
        return HEIGHT_FOR_WIDTH


def make_cell""",
).replace(
    "    label = Gtk.Label(label=text, xalign=0)",
    "    label = Gtk.Label(label=text, xalign=0, yalign=0)",
)
SOURCES = {
    "gnopilot/answers.py": AFTER,
    "gnopilot/appmode.py": '''"""Build the expanded launcher window."""

from gi.repository import Adw, Gtk


def make_workspace(content, sidebar):
    return Adw.OverlaySplitView(
        content=content,
        sidebar=sidebar,
        sidebar_position=Gtk.PackType.END,
    )
''',
    "tests/test_answers.py": '''def test_table_at_allocated_width(table):
    minimum, natural, *_ = table.measure(VERTICAL, 560)
    assert minimum <= natural
''',
    "README.md": '''# Gnopilot

Gnopilot is a native GNOME chat launcher with a compact mode and an expanded workspace.

Run `make test` for unit tests or `./trials/check` for the isolated Wayland fixtures.
''',
}
CHANGES = {
    "Unstaged": {"gnopilot/answers.py": (BEFORE, AFTER)},
    "Staged": {"tests/test_answers.py": ("", SOURCES["tests/test_answers.py"])},
}
AGENTS = (
    ("Review table layout", "Gemini Neon", "Running",
     "Check long wrapped cells and horizontal overflow at narrow widths.", None,
     "gnopilot/answers.py"),
    ("Add layout coverage", "Claude Sonnet", "Completed",
     "Reproduce the comparison in the headless Mutter fixture.",
     "Added a regression case that measures the table at its allocated width.",
     "tests/test_answers.py"),
    ("Confirm the rendering issue", "Gemini Neon", "Completed",
     "Trace the extra gap below the last table row.",
     "GTK was measuring the table before it had its final width.",
     "gnopilot/answers.py"),
)


def icon_button(icon, label, callback):
    button = Gtk.Button(icon_name=icon, tooltip_text=label, css_classes=["flat"])
    button.update_property([Gtk.AccessibleProperty.LABEL], [label])
    button.connect("clicked", lambda *_: callback())
    return button


def section(title):
    return Adw.PreferencesGroup(title=title)


def row(title, subtitle="", *, icon=None, activate=None):
    result = Adw.ActionRow(title=title, subtitle=subtitle)
    result.set_use_markup(False)
    if icon:
        result.add_prefix(Gtk.Image(icon_name=icon))
    if activate:
        result.add_suffix(Gtk.Image(icon_name="go-next-symbolic", css_classes=["dim-label"]))
        result.set_activatable(True)
        result.connect("activated", lambda *_: activate())
    return result


def content_column(*children):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24,
                  margin_top=24, margin_bottom=24, margin_start=18, margin_end=18)
    for child in children:
        box.append(child)
    return Gtk.ScrolledWindow(child=Adw.Clamp(child=box, maximum_size=520),
                              hscrollbar_policy=Gtk.PolicyType.NEVER)


def source_view():
    view = GtkSource.View(buffer=GtkSource.Buffer(), show_line_numbers=True,
                          highlight_current_line=True)
    view.set_editable(False)
    view.set_monospace(True)
    view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    view.set_top_margin(14)
    view.set_bottom_margin(14)
    view.set_left_margin(12)
    view.set_right_margin(12)
    return view


def diff_lines(before, after):
    old = new = 0
    for line in list(difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm=""))[2:]:
        if line.startswith("@@"):
            hunk = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)", line)
            old, new = map(int, hunk.groups())
            yield "hunk", "", line
            continue
        prefix = line[0]
        left = "" if prefix == "+" else str(old)
        right = "" if prefix == "-" else str(new)
        yield {"+": "added", "-": "removed", " ": None}[prefix], f"{left:>3} {right:>3}", line
        old += prefix != "+"
        new += prefix != "-"


class Workspace(Adw.ApplicationWindow):
    def __init__(self, application):
        super().__init__(application=application, title="Workspace", default_width=488, default_height=690)

        self.path = "gnopilot/answers.py"
        self.change = ("Unstaged", self.path)
        self.agent = 0

        self.views = Adw.ViewStack()
        self.files = Gtk.Stack()
        self.changes = Gtk.Stack()
        self.agents = Gtk.Stack()

        self.source = source_view()
        self.source_scroll = Gtk.ScrolledWindow(child=self.source, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.files.add_named(self.source_scroll, "source")
        self.files.add_named(self.file_browser(), "browse")

        self.patch = source_view()
        self.patch.set_show_line_numbers(False)
        self.patch.set_highlight_current_line(False)
        self.patch.set_cursor_visible(False)
        self.patch_numbers = []
        gutter = GtkSource.GutterRendererText(xpad=6, xalign=1, css_classes=["monospace"])
        gutter.set_size_request(68, -1)
        gutter.set_alignment_mode(GtkSource.GutterRendererAlignmentMode.FIRST)
        gutter.connect("query-data", self.patch_number)
        self.patch.get_gutter(Gtk.TextWindowType.LEFT).insert(gutter, 0)
        self.changes.add_named(self.change_list(), "list")
        self.changes.add_named(Gtk.ScrolledWindow(child=self.patch, hscrollbar_policy=Gtk.PolicyType.NEVER), "patch")

        self.agents.add_named(self.agent_list(), "list")
        self.agent_detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.agents.add_named(self.agent_detail, "detail")

        for child, name, title, icon in (
            (self.context(), "context", "Context", "view-list-symbolic"),
            (self.files, "files", "Files", "folder-symbolic"),
            (self.changes, "diff", "Diff", "document-edit-symbolic"),
            (self.agents, "subagents", "Subagents", "system-users-symbolic"),
        ):
            self.views.add_titled_with_icon(child, name, title, icon)

        self.title_widget = Adw.WindowTitle()
        self.header = Adw.HeaderBar(title_widget=self.title_widget, show_start_title_buttons=False)
        self.browse_button = icon_button("folder-open-symbolic", "Browse files", self.browse)
        self.back_button = icon_button("go-previous-symbolic", "Back", self.back)
        self.source_button = icon_button("document-open-symbolic", "Open working file", self.open_changed_file)
        self.header.pack_start(self.browse_button)
        self.header.pack_start(self.back_button)
        self.header.pack_end(self.source_button)
        self.external = self.external_menu()
        self.header.pack_end(self.external)

        toolbar = Adw.ToolbarView(content=self.views, top_bar_style=Adw.ToolbarStyle.RAISED,
                                  bottom_bar_style=Adw.ToolbarStyle.RAISED)
        toolbar.add_top_bar(self.header)
        toolbar.add_bottom_bar(Adw.ViewSwitcherBar(stack=self.views, reveal=True))
        self.toasts = Adw.ToastOverlay(child=toolbar)
        self.set_content(self.toasts)

        self.views.connect("notify::visible-child-name", self.sync_header)
        for stack in (self.files, self.changes, self.agents):
            stack.connect("notify::visible-child-name", self.sync_header)
        for name, key, action in (("browse", "<Control>p", self.browse), ("back", "Escape", self.back)):
            shortcut = Gio.SimpleAction.new(name, None)
            shortcut.connect("activate", lambda *_, callback=action: callback())
            self.add_action(shortcut)
            application.set_accels_for_action(f"win.{name}", [key])

        self.style = Adw.StyleManager.get_default()
        self.style.connect("notify::dark", self.sync_style)
        self.sync_style()
        self.open_file(self.path)

    def sync_style(self, *_):
        schemes = GtkSource.StyleSchemeManager.get_default()
        scheme = schemes.get_scheme("Adwaita-dark" if self.style.get_dark() else "Adwaita")
        self.source.get_buffer().set_style_scheme(scheme)
        self.patch.get_buffer().set_style_scheme(scheme)
        self.render_patch()

    def sync_header(self, *_):
        page = self.views.get_visible_child_name()
        source = page == "files" and self.files.get_visible_child_name() == "source"
        patch = page == "diff" and self.changes.get_visible_child_name() == "patch"
        detail = page == "subagents" and self.agents.get_visible_child_name() == "detail"
        browsing = page == "files" and not source
        self.browse_button.set_visible(source)
        self.back_button.set_visible(patch or detail or browsing)
        self.source_button.set_visible(patch and self.change[0] == "Unstaged")
        self.external.set_visible(source)

        title, subtitle = {
            "context": ("Context", ROOT), "files": ("Files", ROOT),
            "diff": ("Changes", f"{ROOT} / main"), "subagents": ("Subagents", ""),
        }[page]
        if source:
            path = PurePosixPath(self.path)
            title, subtitle = path.name, f"{ROOT} / {path.parent}" if path.parent.name else ROOT
        elif patch:
            status, path = self.change
            title, subtitle = PurePosixPath(path).name, f"{status} Changes"
        elif detail:
            title, subtitle = AGENTS[self.agent][:2]
        self.title_widget.set_title(title)
        self.title_widget.set_subtitle(subtitle)

    def external_menu(self):
        menu = Gio.Menu()
        for ident, label in (("vscode", "Open in VS Code"), ("builder", "Open in Builder")):
            action = Gio.SimpleAction.new(ident, None)
            action.connect("activate", lambda *_, editor=label: self.toasts.add_toast(
                Adw.Toast(title=f"{editor}: {PurePosixPath(self.path).name} (preview)")))
            self.add_action(action)
            menu.append(label, f"win.{ident}")
        return Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu,
                              tooltip_text="External editors", css_classes=["flat"])

    def context(self):
        workspace = section("Workspace")
        workspace.add(row(ROOT, "~/Projects/linux_agent", icon="folder-symbolic", activate=self.browse))
        files = section("Files in this chat")
        for path, line in (("gnopilot/answers.py", 16), ("tests/test_answers.py", 1)):
            files.add(row(PurePosixPath(path).name, path, icon="text-x-generic-symbolic",
                          activate=lambda path=path, line=line: self.open_file(path, line)))
        return content_column(workspace, files)

    def file_browser(self):
        self.search = Gtk.SearchEntry(placeholder_text="Search files")
        files = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        entries = {}
        for path in SOURCES:
            name = PurePosixPath(path)
            entries[path] = row(name.name, str(name.parent) if name.parent.name else ROOT,
                                icon="text-x-generic-symbolic", activate=lambda path=path: self.open_file(path))
            files.append(entries[path])
        empty = Gtk.Label(label="No matching files", margin_top=18, margin_bottom=18, css_classes=["dim-label"])
        files.set_placeholder(empty)

        def search(entry):
            query = entry.get_text().casefold().strip()
            for path, item in entries.items():
                item.set_visible(query in path.casefold())

        self.search.connect("search-changed", search)
        return content_column(self.search, files)

    def browse(self):
        self.views.set_visible_child_name("files")
        self.files.set_visible_child_name("browse")
        self.search.grab_focus()

    def back(self):
        name = self.views.get_visible_child_name()
        if name == "files":
            if self.files.get_visible_child_name() == "browse":
                if self.search.get_text():
                    self.search.set_text("")
                else:
                    self.files.set_visible_child_name("source")
                    self.browse_button.grab_focus()
        elif name == "diff":
            self.changes.set_visible_child_name("list")
        elif name == "subagents":
            self.agents.set_visible_child_name("list")

    def open_file(self, path, line=1):
        self.path = path
        buffer = self.source.get_buffer()
        buffer.set_text(SOURCES[path])
        language = GtkSource.LanguageManager.get_default().guess_language(path, None)
        buffer.set_language(language)
        _, position = buffer.get_iter_at_line(line - 1)
        buffer.place_cursor(position)
        self.views.set_visible_child_name("files")
        self.files.set_visible_child_name("source")
        self.sync_header()
        self.source.grab_focus()

        def reveal():
            if line == 1:
                self.source_scroll.get_vadjustment().set_value(0)
            else:
                self.source.scroll_to_mark(buffer.get_insert(), 0.1, True, 0, 0.25)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(reveal)

    def change_list(self):
        groups = []
        for status, changes in CHANGES.items():
            group = section(f"{status} Changes")
            for path in changes:
                group.add(row(PurePosixPath(path).name, str(PurePosixPath(path).parent),
                              icon="document-edit-symbolic",
                              activate=lambda status=status, path=path: self.open_patch(status, path)))
            groups.append(group)
        return content_column(*groups)

    def open_patch(self, status, path):
        self.change = status, path
        self.render_patch()
        self.views.set_visible_child_name("diff")
        self.changes.set_visible_child_name("patch")
        self.sync_header()

    def open_changed_file(self):
        status, path = self.change
        before, after = CHANGES[status][path]
        matcher = difflib.SequenceMatcher(a=before.splitlines(), b=after.splitlines(), autojunk=False)
        first = next((start + 1 for tag, _, _, start, _ in matcher.get_opcodes() if tag != "equal"), 1)
        self.open_file(path, first)

    def patch_number(self, renderer, _lines, line):
        text = self.patch_numbers[line] if line < len(self.patch_numbers) else ""
        renderer.set_text(text, -1)

    def render_patch(self):
        buffer = self.patch.get_buffer()
        buffer.set_text("")
        tags = buffer.get_tag_table()
        for name in ("added", "removed", "hunk"):
            old = tags.lookup(name)
            if old:
                tags.remove(old)
        dark = self.style.get_dark()
        colors = {
            "added": ("#8ff0a4", "#23392e") if dark else ("#1a663b", "#e6f5e9"),
            "removed": ("#ffb2aa", "#432d2e") if dark else ("#a42126", "#f9e8e7"),
            "hunk": ("#a7c7f7", "#292f3a") if dark else ("#245ca4", "#eaf0f9"),
        }
        for name, (foreground, background) in colors.items():
            buffer.create_tag(name, foreground=foreground, paragraph_background=background)
        status, path = self.change
        self.patch_numbers = []
        for tag, number, line in diff_lines(*CHANGES[status][path]):
            self.patch_numbers.append(number)
            end = buffer.get_end_iter()
            if tag:
                buffer.insert_with_tags_by_name(end, line + "\n", tag)
            else:
                buffer.insert(end, line + "\n")

    def agent_list(self):
        running, finished = section("Running"), section("Finished")
        for i, (name, model, status, *_rest) in enumerate(AGENTS):
            group = running if status == "Running" else finished
            icon = "content-loading-symbolic" if status == "Running" else "object-select-symbolic"
            group.add(row(name, model, icon=icon, activate=lambda i=i: self.open_agent(i)))
        return content_column(running, finished)

    def open_agent(self, index):
        self.agent = index
        _name, _model, status, task, result, path = AGENTS[index]
        activity = section("Task")
        activity.add(row(task, status))
        if result:
            activity.add(row("Result", result, icon="object-select-symbolic"))
        files = section("Related File")
        files.add(row(PurePosixPath(path).name, path, icon="text-x-generic-symbolic",
                      activate=lambda: self.open_file(path)))
        if previous := self.agent_detail.get_first_child():
            self.agent_detail.remove(previous)
        detail = content_column(activity, files)
        detail.set_vexpand(True)
        self.agent_detail.append(detail)
        self.views.set_visible_child_name("subagents")
        self.agents.set_visible_child_name("detail")
        self.sync_header()


def main():
    app = Adw.Application(application_id="io.github.Gnopilot.WorkspacePreview")

    def activate(application):
        if window := application.get_active_window():
            window.present()
            return
        Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
        GtkSource.init()
        Workspace(application).present()

    app.connect("activate", activate)
    return app.run(None)


if __name__ == "__main__":
    raise SystemExit(main())
