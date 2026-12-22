"""GTK4 / libadwaita UI for hierarchical topic Spaces: popover picker, right panel, and filing pills."""
from pathlib import Path
import sqlite3
import time

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from .desktop import background
from .history import identity
from .projects import ProjectMap, key_project, project_key, scan
from .spaces import (
    context_layers,
    effective_cwd,
    ensure_space,
    get_space,
    humanize,
    infer_space_from_cwd,
    list_spaces,
    normalize_space,
    read_readme,
    shorten_home,
    slugify,
    space_fingerprint,
    split_space,
    write_readme,
)
from .tabs import in_front

VERTICAL = Gtk.Orientation.VERTICAL
CENTER = Gtk.Align.CENTER
RESCAN = 300  # Seconds before new project folders are looked for again.


def _heading(title):
    return Gtk.Label(label=title, xalign=0, css_classes=["heading", "side-heading"])


class SpacesUI:
    """Mixin on Launcher providing Space selection, popover picker, panel cards, and filing pills."""

    def init_spaces_ui(self):
        self._space_popover = None
        self._space_cache = None
        self._projects = None
        self._projects_sessions = None
        self._projects_scanned = None
        self._projects_scanning = False

    def scratch_dir(self):
        return Path(self.backend._scratch)

    # Projects: folders on this computer, found without the user linking them

    def project_folders(self):
        return tuple(self.settings.general.project_folders)

    def project_map(self):
        """The known projects. A scan of the user's project folders runs in the background when it is due."""
        if self._projects is None:
            self._projects = ProjectMap(self.project_folders(), scratch=self.scratch_dir())
            self._projects_sessions = None
        if self._projects_sessions is not self.sessions:
            self._projects_sessions = self.sessions
            self._add_chat_projects(self._projects)
        due = self._projects_scanned is None or time.monotonic() - self._projects_scanned > RESCAN
        if due and not self._projects_scanning and (folders := self.project_folders()):
            self._projects_scanning = True

            def scanned(projects):
                self._projects_scanning = False
                if folders != self.project_folders():
                    self.project_map()  # Changed meanwhile: look again.
                    return
                self._projects_scanned = time.monotonic()
                if self._projects is not None and set(projects) <= set(self._projects.projects):
                    return
                self._projects = ProjectMap(folders, projects, self.scratch_dir())
                self._add_chat_projects(self._projects)
                self.update_space_ui()
                self.draw_chats()

            background(lambda: scan(folders), scanned, lambda _message: scanned(()))
        return self._projects

    def _add_chat_projects(self, projects):
        """Projects of earlier chats count too, wherever they are."""
        paths = {s.get(k) for s in self.sessions or () for k in ("cwd", "workspace")}
        projects.add(filter(None, map(projects.owner, sorted(filter(None, paths)))))

    def projects_changed(self):
        """The user chose other project folders."""
        self._projects = self._projects_scanned = None
        if self.window is None:
            return  # The first-run welcome is open; the map is made when it is needed.
        self.project_map()
        self.update_space_ui()
        self.draw_chats()

    def chat_project(self, session):
        """The project folder a chat without a topic belongs to, or None for General."""
        projects = self.project_map()
        workspace = session.get("workspace")
        if workspace == "":
            return None  # Moved to General by the user.
        return (projects.owner(workspace) or (Path(workspace) if workspace else None)
                or projects.owner(session.get("cwd")) or projects.match(session.get("title")))

    def active_row(self):
        active = (self.backend.instance_id, self.backend.session)
        return next((s for s in self.sessions or () if identity(s) == active), None) if active[1] else None

    def current_project(self):
        """The open chat's project folder when it has no topic."""
        if self.active_space:
            return None
        row = self.active_row()
        if row is not None and row.get("workspace") == "":
            return None
        projects = self.project_map()
        if self._agent_workspace is not None:
            return projects.owner(self._agent_workspace) or self._agent_workspace
        return self.chat_project(row) if row is not None else projects.owner(self.backend.cwd)

    def route_new_chat(self, text):
        """Start a chat in the project its first message names, unless the user chose a place."""
        if self.backend.session or self.active_space or self.backend.selected_cwd:
            return
        project = self.project_map().match(text)
        if project is not None and project.is_dir():
            self._start_in(project)

    def _start_in(self, project):
        self.backend.set_cwd(str(project) if project else None)
        self.sync_workspace(cwd=self.backend.cwd, is_replay=False, explicit_cwd=True)

    def move_to(self, project):
        """List the open chat under a project, or under General with None. A new chat starts there."""
        self.active_space = None
        if not self.backend.session:
            self._start_in(project)
            return
        try:
            self.index.set_space(self.backend.instance_id, self.backend.session, None)
            self.index.set_workspace(self.backend.instance_id, self.backend.session, project or "")
            self.sessions = self.index.recent()
        except (OSError, sqlite3.Error):
            self.notice("Could not move this chat. Try again.")
            return
        self._agent_workspace = project
        self._project_votes = None
        self.sync_workspace()

    def invalidate_space_cache(self):
        self._space_cache = None
        if hasattr(self, "_context_key"):
            self._context_key = None

    def _spaces_cache(self):
        """Return fingerprint-validated (spaces_list, catalog, resolved_root, linked_repos, cwd_cache)."""
        scratch = self.scratch_dir()
        fp = space_fingerprint(scratch)
        cached = getattr(self, "_space_cache", None)
        if cached is not None and cached[0] == fp:
            return cached[1]
        spaces_list = list_spaces(scratch)
        catalog = {info.key: info for info in spaces_list}
        try:
            resolved_root = scratch.resolve()
        except OSError:
            resolved_root = scratch
        linked_repos = []
        for info in spaces_list:
            if info.linked_repo:
                try:
                    linked_repos.append((info.linked_repo.resolve(), info.key))
                except OSError:
                    continue
        bundle = (spaces_list, catalog, resolved_root, tuple(linked_repos), {})
        self._space_cache = (fp, bundle)
        return bundle

    def chat_space(self, session, *, _cache=None):
        """Resolve a chat record's normalized space key (explicit first, then inferred from cwd)."""
        if not isinstance(session, dict):
            return None
        explicit = normalize_space(session.get("space"))
        if explicit:
            return explicit
        cwd = session.get("cwd")
        if not cwd or not isinstance(cwd, str):
            return None
        spaces_list, _, resolved_root, linked_repos, cwd_cache = (
            _cache if _cache is not None else self._spaces_cache()
        )
        workspace = session.get("workspace")
        if workspace == "":
            return None
        key = (workspace, cwd)
        if key not in cwd_cache:
            # A linked worktree belongs to the topic of its main repository.
            places = [p for path in key if path for p in (path, linked_repos and self.project_map().owner(path)) if p]
            cwd_cache[key] = next(filter(None, (infer_space_from_cwd(
                self.scratch_dir(), str(place), spaces=spaces_list, resolved_root=resolved_root,
                linked_repos=linked_repos) for place in places)), None)
        return cwd_cache[key]

    def current_space_info(self):
        if not self.active_space:
            return None
        key = normalize_space(self.active_space)
        if not key:
            return None
        if "/" not in key:
            _, catalog, *_ = self._spaces_cache()
            if key in catalog:
                return catalog[key]
        return get_space(self.scratch_dir(), key)

    @staticmethod
    def topic_name(info):
        """A topic's name as people read it, the same in the header, sidebar, menus and panel."""
        return f"{humanize(info.topic)} / {info.title}" if info.subtopic else info.title

    def space_icon_name(self, info):
        if info is None:
            return "user-home-symbolic"
        if info.is_project:
            return "folder-saved-search-symbolic"
        return "folder-symbolic"

    def build_space_button(self):
        """Composer Space chip (shown for new chats before a session starts)."""
        content = Gtk.Box(spacing=6)
        self.space_button_icon = Gtk.Image(icon_name="folder-symbolic", pixel_size=14)
        self.space_button_label = Gtk.Label(label="Automatic Topic", ellipsize=Pango.EllipsizeMode.END, max_width_chars=22)
        arrow = Gtk.Image(icon_name="pan-down-symbolic", pixel_size=14)
        content.append(self.space_button_icon)
        content.append(self.space_button_label)
        content.append(arrow)
        btn = Gtk.Button(child=content, valign=CENTER, focus_on_click=False,
                         css_classes=["flat", "space-pill"], tooltip_text="Choose a Topic for This Chat")
        btn.connect("clicked", lambda b: self.open_space_popover(b))
        self.space_button = btn
        return btn

    def update_space_ui(self):
        info = self.current_space_info()
        in_session = bool(self.backend.session)

        # The app window's subtitle says where the chat belongs.
        title = getattr(self, "app_title", None)
        self.queue_tabs()
        if title is not None and in_front(self):
            project = self.current_project()
            title.set_subtitle(self.topic_name(info) if info else self.project_map().label(project)
                               if project is not None else "General" if in_session or self._no_project else "Automatic Topic")
            title.set_tooltip_text(f"Working Folder: {shorten_home(self._agent_workspace or self.backend.cwd)}")

        # The expanded header already names the topic. Keep the composer chip
        # for compact new chats assigned to a topic.
        btn = getattr(self, "space_button", None)
        if btn is not None:
            show = not in_session and not getattr(self, "app_mode", False) and bool(info)
            btn.set_visible(show)
            if info:
                self.space_button_icon.set_from_icon_name(
                    "emblem-symbolic-link-symbolic" if info.is_project else "folder-symbolic"
                )
                self.space_button_label.set_label(self.topic_name(info))
                btn.add_css_class("set")
            else:
                self.space_button_icon.set_from_icon_name("folder-symbolic")
                self.space_button_label.set_label("Automatic Topic")
                btn.remove_css_class("set")
        if getattr(self, "empty_chat", None) is not None and self.root.has_css_class("starting"):
            self.sync_empty_chat(True)

    def apply_space(self, space_key, *, announce=True, allow_undo=True):
        """Set or move the active chat's space, updating cwd, SQLite history, sidebar, and panel.

        A project key from projects.py lists it under that folder, and None under General."""
        project = key_project(space_key)
        before = self.current_project()
        previous = self.active_space or (project_key(before) if before else None)
        normalized = None if project else normalize_space(space_key)
        if (space_key if project else normalized) == previous and self.backend.session:
            return
        if project or not normalized and self.backend.session:
            self.move_to(project)
            if self.backend.session and announce:
                self.append_filed_pill(
                    f"Chat moved to <b>{GLib.markup_escape_text(self.project_map().label(project) if project else 'General')}</b>",
                    icon_name="folder-symbolic" if project else "user-home-symbolic", on_view=True,
                    on_undo=(lambda: self.apply_space(previous, announce=False)) if allow_undo else None)
            self._space_context_sent = False
            self.update_space_ui()
            self.draw_chats()
            self.draw_context()
            return
        scratch = self.scratch_dir()
        if normalized:
            ensure_space(scratch, normalized)
            self.invalidate_space_cache()
        self.active_space = normalized
        if not self.backend.session:
            self.backend.set_cwd(effective_cwd(scratch, normalized) if normalized else None)
            self._space_context_sent = False
            if hasattr(self, "sync_workspace"):
                self.sync_workspace(cwd=self.backend.cwd, is_replay=False, explicit_cwd=True)
        else:
            if normalized != previous:
                self._space_context_sent = False
            try:
                self.index.set_space(self.backend.instance_id, self.backend.session, normalized)
                self.sessions = self.index.recent()
            except Exception:
                pass
            if announce and normalized != previous:
                info = get_space(scratch, normalized) if normalized else None
                dest = self.topic_name(info) if info else "General"
                if info:
                    layers = context_layers(scratch, info.key)
                    extra = f", {len(layers)} note{'s' if len(layers) != 1 else ''} read next time"
                else:
                    extra = ""
                icon = "user-home-symbolic" if not info else (
                    "emblem-symbolic-link-symbolic" if info.is_project else "folder-symbolic"
                )
                undo_cb = (lambda prev=previous: self.apply_space(prev, announce=False)) if allow_undo else None
                self.append_filed_pill(
                    f"Chat moved to <b>{GLib.markup_escape_text(dest)}</b>{GLib.markup_escape_text(extra)}",
                    icon_name=icon,
                    on_view=True,
                    on_undo=undo_cb,
                )
        self.update_space_ui()
        if hasattr(self, "draw_chats"):
            self.draw_chats()
        if hasattr(self, "draw_context"):
            self.draw_context()

    def new_chat_in_space(self, space_key):
        """Start a fresh chat pre-assigned to the chosen topic/subtopic."""
        if self.app_mode and (self.busy or self.shell_runs or self.running_subagents()):
            self.new_tab()  # Leave the working chat alone.
        elif not self.start_new_chat():
            return
        if getattr(self, "app_mode", False):
            self.chat_list.unselect_all()
        self.apply_space(space_key, announce=False)
        self.focus_editor()

    def open_space_folder(self, path=None):
        target = Path(path) if path else (
            self.current_space_info().directory if self.current_space_info() else self.scratch_dir()
        )
        target.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            Gio.AppInfo.launch_default_for_uri(
                target.as_uri(),
                self.window.get_display().get_app_launch_context(),
            )
        except GLib.Error as exc:
            self.notice(exc.message)

    def focus_space_panel(self):
        if not getattr(self, "app_mode", False):
            self.set_app_mode(True)
        if getattr(self, "app_mode", False):
            if getattr(self, "workspace", None) is not None:
                self.workspace.show_page("context")
            else:
                self.inner.set_show_sidebar(True)
            self.draw_context()

    # Inline quiet filing / context-updated pill in the thread

    def append_filed_pill(self, markup, *, icon_name="folder-symbolic", on_view=True,
                          on_change=False, on_undo=None):
        pill = Gtk.Box(spacing=6, halign=Gtk.Align.START, css_classes=["filed", "arrive", "caption"])
        pill.append(Gtk.Image(icon_name=icon_name, pixel_size=14, css_classes=["filed-icon"]))
        lbl = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=52)
        lbl.set_markup(markup)
        pill.append(lbl)
        if on_view:
            view_btn = Gtk.Button(label="View", css_classes=["flat", "filed-act"], focus_on_click=False)
            view_btn.connect("clicked", lambda *_: self.focus_space_panel())
            pill.append(view_btn)
        if on_change:
            chg_btn = Gtk.Button(label="Change", css_classes=["flat", "filed-act"], focus_on_click=False)
            chg_btn.connect("clicked", lambda b: self.open_space_popover(b))
            pill.append(chg_btn)
        if on_undo is not None:
            undo_btn = Gtk.Button(label="Undo", css_classes=["flat", "filed-act"], focus_on_click=False)

            def do_undo(*_):
                on_undo()
                if pill.get_parent() is self.thread:
                    self.thread.remove(pill)
                self.notice("Change undone")

            undo_btn.connect("clicked", do_undo)
            pill.append(undo_btn)
        self.thread.append(pill)

    # Space Picker Popover (Pick / New Topic / Link Local Folder)

    def close_space_popover(self):
        pop, self._space_popover = self._space_popover, None
        if pop is not None:
            pop.popdown()
            if pop.get_parent() is not None:
                pop.unparent()

    def open_space_popover(self, anchor):
        self.close_space_popover()
        pop = Gtk.Popover(has_arrow=True, autohide=True, css_classes=["background", "agent-popover", "space-popover"])
        pop.set_parent(anchor)
        pop.set_size_request(300, -1)

        stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT,
                          transition_duration=160, vhomogeneous=False)
        pop.set_child(stack)

        scratch = self.scratch_dir()
        in_session = bool(self.backend.session)

        # --- View 1: Pick ---
        pick_box = Gtk.Box(orientation=VERTICAL, spacing=4)
        search = Gtk.SearchEntry(placeholder_text="Search Topics")
        pick_box.append(search)

        list_box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        scroll_win = Gtk.ScrolledWindow(child=list_box, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                        propagate_natural_height=True, max_content_height=300)
        pick_box.append(scroll_win)

        here = self.current_project()
        projects = self.project_map()

        def add_pick_row(icon, title, subtitle, value, *, subtopic=False, branch=""):
            row = Gtk.ListBoxRow()
            row.space_value = value
            row.search_text = f"{title} {subtitle or ''} {value or ''}".casefold()
            box = Gtk.Box(spacing=8, margin_top=4, margin_bottom=4,
                          margin_start=(22 if subtopic else 6), margin_end=6)
            if subtopic and branch:
                box.append(Gtk.Label(label=branch, css_classes=["dim-label", "monospace", "caption"]))
            else:
                box.append(Gtk.Image(icon_name=icon, pixel_size=15, css_classes=["dim-label"]))
            txt = Gtk.Box(orientation=VERTICAL, hexpand=True)
            txt.append(Gtk.Label(label=title, xalign=0, ellipsize=Pango.EllipsizeMode.END))
            if subtitle:
                txt.append(Gtk.Label(label=subtitle, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                     css_classes=["caption", "dim-label"]))
            box.append(txt)
            selected = value == (self.active_space or (project_key(here) if here else None))
            if selected:
                box.append(Gtk.Image(icon_name="object-select-symbolic", pixel_size=14, css_classes=["check"]))
            row.set_child(box)
            list_box.append(row)

        cache = self._spaces_cache()
        spaces_list = cache[0]
        # Count chats per top-level space once per popover open.
        counts = {}
        for s in (self.sessions or ()):
            sk = self.chat_space(s, _cache=cache)
            if sk:
                top, _ = split_space(sk)
                counts[top] = counts.get(top, 0) + 1

        def populate_pick(query=""):
            while r := list_box.get_row_at_index(0):
                list_box.remove(r)
            q = query.strip().casefold()

            if not in_session and (not q or q in "automatic topic scratch"):
                add_pick_row("folder-symbolic", "Automatic Topic",
                             "The agent files the chat if needed", None)

            for info in spaces_list:
                matching_subs = [sub for sub in info.subtopics
                                 if not q or q in sub or q in info.key or q in info.title.casefold()]
                if q and q not in info.key and q not in info.title.casefold() and not matching_subs:
                    continue
                n = counts.get(info.key, 0)
                if info.is_project:
                    sub = shorten_home(info.linked_repo)
                    ico = "emblem-symbolic-link-symbolic"
                else:
                    sub_bits = [f"{n} chat{'s' if n != 1 else ''}"]
                    if info.subtopics:
                        sub_bits.append(f"{len(info.subtopics)} subtopic{'s' if len(info.subtopics) != 1 else ''}")
                    sub = " · ".join(sub_bits)
                    ico = "folder-symbolic"
                add_pick_row(ico, info.title, sub, info.key)
                for idx, sub_name in enumerate(matching_subs):
                    branch = "└" if idx == len(matching_subs) - 1 else "├"
                    add_pick_row("folder-symbolic", humanize(sub_name), None, f"{info.key}/{sub_name}",
                                 subtopic=True, branch=branch)

            # Every project when searching, otherwise the ones chats were in last.
            used = dict.fromkeys(filter(None, map(self.chat_project, (self.sessions or ()) if not q else ())))
            for path in (sorted(projects.projects, key=lambda p: p.name.casefold()) if q else list(used)[:8]):
                if not q or q in str(path).casefold():
                    add_pick_row("folder-symbolic", projects.label(path), shorten_home(path), project_key(path))

            if in_session and (not q or q in "general one-off uncategorized"):
                add_pick_row("user-home-symbolic", "General", "No topic folder", None)

        populate_pick()
        search.connect("search-changed", lambda e: populate_pick(e.get_text()))

        def on_pick_activated(_, row):
            if hasattr(row, "space_value"):
                val = row.space_value
                self.close_space_popover()
                self.apply_space(val)

        list_box.connect("row-activated", on_pick_activated)

        footer = Gtk.Box(orientation=VERTICAL, spacing=2, css_classes=["footer"])
        new_btn = Gtk.Button(css_classes=["flat"], halign=Gtk.Align.FILL)
        nb = Gtk.Box(spacing=8)
        nb.append(Gtk.Image(icon_name="list-add-symbolic", pixel_size=15))
        nb.append(Gtk.Label(label="New Topic…", xalign=0, hexpand=True))
        new_btn.set_child(nb)
        footer.append(new_btn)

        link_btn = Gtk.Button(css_classes=["flat"], halign=Gtk.Align.FILL)
        lb = Gtk.Box(spacing=8)
        lb.append(Gtk.Image(icon_name="emblem-symbolic-link-symbolic", pixel_size=15))
        lb.append(Gtk.Label(label="Link Local Folder…", xalign=0, hexpand=True))
        link_btn.set_child(lb)
        footer.append(link_btn)
        pick_box.append(footer)
        stack.add_named(pick_box, "pick")

        picking = [False]
        built_views = {}

        def ensure_new_topic_view():
            if "new_topic" in built_views:
                return built_views["new_topic"]
            new_box = Gtk.Box(orientation=VERTICAL, spacing=8, margin_start=4, margin_end=4, margin_bottom=4)
            new_head = Gtk.Box(spacing=6)
            back1 = Gtk.Button(icon_name="go-previous-symbolic", css_classes=["flat"])
            back1.connect("clicked", lambda *_: stack.set_visible_child_name("pick"))
            new_head.append(back1)
            new_head.append(Gtk.Label(label="New Topic", xalign=0, css_classes=["heading"]))
            new_box.append(new_head)

            new_box.append(Gtk.Label(label="Name", xalign=0, css_classes=["caption", "dim-label"]))
            nt_entry = Gtk.Entry(placeholder_text="Probability")
            new_box.append(nt_entry)

            new_box.append(Gtk.Label(label="Inside", xalign=0, css_classes=["caption", "dim-label"]))
            parent_topics = [s for s in spaces_list if not s.is_project]
            parent_keys = [""] + [s.key for s in parent_topics]
            parent_labels = ["Nothing"] + [f"{s.title} ({s.key}/)" for s in parent_topics]
            nt_parent = Gtk.DropDown(model=Gtk.StringList.new(parent_labels))
            cur_top, _ = split_space(self.active_space)
            if cur_top in parent_keys:
                nt_parent.set_selected(parent_keys.index(cur_top))
            new_box.append(nt_parent)

            nt_preview = Gtk.Label(xalign=0, wrap=True, css_classes=["caption", "dim-label", "monospace"])
            new_box.append(nt_preview)
            nt_create = Gtk.Button(label="Create", css_classes=["suggested-action"])
            new_box.append(nt_create)

            def sync_nt(*_):
                slug = slugify(nt_entry.get_text())
                pidx = nt_parent.get_selected()
                parent = parent_keys[pidx] if 0 <= pidx < len(parent_keys) else ""
                key = f"{parent}/{slug}" if (parent and slug) else slug
                nt_preview.set_label(
                    f"Creates scratch/{key or '…'}/README.md"
                )
                nt_create.set_sensitive(bool(slug))

            nt_entry.connect("changed", sync_nt)
            nt_parent.connect("notify::selected", sync_nt)
            sync_nt()

            def create_topic(*_):
                raw_title = nt_entry.get_text().strip()
                slug = slugify(raw_title)
                if not slug:
                    return
                pidx = nt_parent.get_selected()
                parent = parent_keys[pidx] if 0 <= pidx < len(parent_keys) else ""
                key = f"{parent}/{slug}" if parent else slug
                ensure_space(scratch, key, title=raw_title)
                self.invalidate_space_cache()
                self.close_space_popover()
                self.apply_space(key)

            nt_create.connect("clicked", create_topic)
            nt_entry.connect("activate", create_topic)
            stack.add_named(new_box, "new_topic")
            built_views["new_topic"] = nt_entry
            return nt_entry

        def ensure_link_folder_view():
            if "link_folder" in built_views:
                return built_views["link_folder"]
            link_box = Gtk.Box(orientation=VERTICAL, spacing=8, margin_start=4, margin_end=4, margin_bottom=4)
            link_head = Gtk.Box(spacing=6)
            back2 = Gtk.Button(icon_name="go-previous-symbolic", css_classes=["flat"])
            back2.connect("clicked", lambda *_: stack.set_visible_child_name("pick"))
            link_head.append(back2)
            link_head.append(Gtk.Label(label="Link Local Folder", xalign=0, css_classes=["heading"]))
            link_box.append(link_head)

            link_box.append(Gtk.Label(label="Project Folder", xalign=0, css_classes=["caption", "dim-label"]))
            path_row = Gtk.Box(spacing=6)
            lk_path = Gtk.Entry(placeholder_text="/path/to/project", hexpand=True)
            lk_choose = Gtk.Button(label="Choose…")
            path_row.append(lk_path)
            path_row.append(lk_choose)
            link_box.append(path_row)

            link_box.append(Gtk.Label(label="Topic Name", xalign=0, css_classes=["caption", "dim-label"]))
            lk_name = Gtk.Entry(placeholder_text="Same as the folder")
            link_box.append(lk_name)

            lk_note = Gtk.Label(
                label="Agents work in that folder. Your notes stay outside it, so they never reach git.",
                xalign=0, wrap=True, css_classes=["caption", "dim-label"],
            )
            link_box.append(lk_note)
            lk_create = Gtk.Button(label="Link Folder", css_classes=["suggested-action"])
            link_box.append(lk_create)

            def sync_lk(*_):
                p = Path(lk_path.get_text().strip()).expanduser() if lk_path.get_text().strip() else None
                derived = slugify(lk_name.get_text().strip() or (p.name if p else ""))
                lk_create.set_sensitive(bool(p and p.is_absolute() and derived))

            def pick_local_folder(*_):
                dialog = Gtk.FileDialog(title="Choose Project Folder")
                picking[0] = True
                pop.set_autohide(False)
                self.open_modal(dialog)

                def picked(dlg, result):
                    try:
                        folder = dlg.select_folder_finish(result)
                        path = folder.get_path() if folder else None
                        if path:
                            lk_path.set_text(shorten_home(path))
                            if not lk_name.get_text().strip():
                                lk_name.set_text(slugify(Path(path).name))
                            sync_lk()
                    except GLib.Error:
                        pass
                    finally:
                        picking[0] = False
                        self.dialog_closed(dialog)
                        if self._space_popover is pop and pop.get_parent() is not None:
                            pop.set_autohide(True)
                            if not pop.get_visible():
                                pop.popup()

                dialog.select_folder(self.window, None, picked)

            lk_choose.connect("clicked", pick_local_folder)
            lk_path.connect("changed", sync_lk)
            lk_name.connect("changed", sync_lk)
            sync_lk()

            def create_linked(*_):
                raw_path = lk_path.get_text().strip()
                if not raw_path:
                    return
                repo = Path(raw_path).expanduser()
                if not repo.is_absolute():
                    return
                slug = slugify(lk_name.get_text().strip() or repo.name)
                if not slug:
                    return
                ensure_space(scratch, slug, title=humanize(slug), linked_repo=repo)
                self.invalidate_space_cache()
                self.close_space_popover()
                self.apply_space(slug)

            lk_create.connect("clicked", create_linked)
            lk_name.connect("activate", create_linked)
            stack.add_named(link_box, "link_folder")
            built_views["link_folder"] = lk_path
            return lk_path

        def open_new_topic(*_):
            entry = ensure_new_topic_view()
            stack.set_visible_child_name("new_topic")
            entry.grab_focus()

        def open_link_folder(*_):
            entry = ensure_link_folder_view()
            stack.set_visible_child_name("link_folder")
            entry.grab_focus()

        new_btn.connect("clicked", open_new_topic)
        link_btn.connect("clicked", open_link_folder)

        def closed(*_):
            if picking[0]:
                return True
            if self._space_popover is pop:
                self._space_popover = None
            if pop.get_parent() is not None:
                pop.unparent()

        pop.connect("closed", closed)
        self._space_popover = pop
        pop.popup()

    # Right Context Panel: Space card & layered README.md viewer/editor

    def draw_space_context(self, box):
        """Render the Space card and Loaded context README layers into the right context panel."""
        scratch = self.scratch_dir()
        info = self.current_space_info()

        box.append(_heading("Topic"))
        card = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        project = bool(info and info.is_project)
        folder = info.linked_repo if project and info.linked_repo.is_dir() else info.directory if info else scratch
        place = self.current_project()
        if place is not None:
            folder = place
        row = Adw.ActionRow(title=self.topic_name(info) if info else self.project_map().label(place) if place else
                            "General" if self.backend.session else "Automatic Topic",
                            subtitle=shorten_home(folder), use_markup=False, title_lines=1, subtitle_lines=2,
                            activatable=True, tooltip_text="Move to Topic")
        row.add_prefix(Gtk.Image(icon_name="emblem-symbolic-link-symbolic" if project else
                                 "folder-symbolic" if info or place else "user-home-symbolic"))
        row.add_suffix(Gtk.Image(icon_name="pan-down-symbolic"))
        row.connect("activated", self.open_space_popover)
        card.append(row)
        browsable = getattr(self, "workspace", None) is not None and self.workspace.root.available
        browse = Adw.ActionRow(title="Browse Files" if browsable else "Open Folder", activatable=True)
        browse.add_suffix(Gtk.Image(icon_name="go-next-symbolic" if browsable else "adw-external-link-symbolic"))
        browse.connect("activated", lambda *_: self.workspace.browse_files() if browsable
                       else self.open_space_folder(folder))
        card.append(browse)
        box.append(card)

        if not info:
            return
        # Notes every agent reads in this topic, the broadest first
        layers = context_layers(scratch, info.key)
        if not layers:
            return
        box.append(_heading("Notes"))
        layer_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        box.append(layer_list)
        for idx, (rel_label, readme_path, text) in enumerate(layers):
            layer_space = info.topic if (idx == 0 and info.subtopic) else info.key
            exp = Adw.ExpanderRow(title=f"{humanize(layer_space.rpartition('/')[2])} Notes", subtitle=rel_label,
                                  use_markup=False)

            body = Gtk.Box(orientation=VERTICAL, spacing=6, margin_top=6, margin_bottom=8,
                           margin_start=10, margin_end=10)
            tv = Gtk.TextView(
                editable=False,
                cursor_visible=False,
                wrap_mode=Gtk.WrapMode.WORD_CHAR,
                monospace=True,
                top_margin=6,
                bottom_margin=6,
                left_margin=8,
                right_margin=8,
                css_classes=["well", "readme-view", "caption"],
            )
            tv.get_buffer().set_text(text or "No notes yet")
            sc = Gtk.ScrolledWindow(child=tv, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                    propagate_natural_height=True, max_content_height=180)
            body.append(sc)

            foot = Gtk.Box(spacing=6)
            hint = Gtk.Label(label="Every agent reads these", xalign=0, hexpand=True,
                             css_classes=["caption", "dim-label"])
            edit_btn = Gtk.Button(label="Edit", css_classes=["flat"])
            cancel_btn = Gtk.Button(label="Cancel", css_classes=["flat"], visible=False)
            save_btn = Gtk.Button(label="Save", css_classes=["suggested-action"], visible=False)
            foot.append(hint)
            foot.append(edit_btn)
            foot.append(cancel_btn)
            foot.append(save_btn)
            body.append(foot)

            def start_edit(_, view=tv, eb=edit_btn, cb=cancel_btn, sb=save_btn, path=readme_path):
                full_text = read_readme(path, root=scratch)
                view.get_buffer().set_text(full_text)
                view.set_editable(True)
                view.set_cursor_visible(True)
                view.add_css_class("editing")
                eb.set_visible(False)
                cb.set_visible(True)
                sb.set_visible(True)
                view.grab_focus()

            def cancel_edit(_, view=tv, eb=edit_btn, cb=cancel_btn, sb=save_btn, orig=text):
                view.get_buffer().set_text(orig or "No notes yet")
                view.set_editable(False)
                view.set_cursor_visible(False)
                view.remove_css_class("editing")
                eb.set_visible(True)
                cb.set_visible(False)
                sb.set_visible(False)

            def save_edit(_, view=tv, sp_key=layer_space):
                buf = view.get_buffer()
                new_text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
                write_readme(scratch, sp_key, new_text)
                self.invalidate_space_cache()
                self.update_space_ui()
                if hasattr(self, "draw_chats"):
                    self.draw_chats()
                self.draw_context()

            edit_btn.connect("clicked", start_edit)
            cancel_btn.connect("clicked", cancel_edit)
            save_btn.connect("clicked", save_edit)

            exp.add_row(body)
            layer_list.append(exp)
