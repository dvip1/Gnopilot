"""Preferences: a sidebar of pages, each row bound to one field of the typed settings.

Every change is validated by the settings model, saved at once, and applied without a restart.
Keyboard shortcuts have their own window (shortcuts.py); API keys go to the keyring only.
"""
import re
import weakref

from gi.repository import Adw, Gdk, Gio, GLib, Gtk
from pydantic import ValidationError

from . import credentials, desktops, doctor
from .agents import PROVIDER_PREFIX, register_providers
from .const import DEFAULT_THEME, PROVIDER_KINDS, THEMES, WINDOW_SIZE
from .settings import Provider, SLUG
from .spaces import shorten_home
from .previews import CHOICE_CSS, WindowPreview, choice_grid
from .setup_ui import (CSS as SETUP_CSS, KeyRecorder, SnippetDialog, announce, config_name, copy_button,
                       extension_text, find_uv, keycaps, voice_install, voice_installed)
from .theme import palette

SAVE_FAILED = "Could not save preferences. Changes apply this session only."
CSS = """
.appearance-choices { padding: 6px; }
.appearance-choices.card { padding: 18px 12px; }
.instructions { border-radius: 12px; padding: 10px 12px; }
row.failed .subtitle { color: var(--error-color); opacity: 1; }
""" + CHOICE_CSS + SETUP_CSS


def bounds(model, field):
    low = high = None
    for rule in type(model).model_fields[field].metadata:
        low = getattr(rule, "ge", low)
        high = getattr(rule, "le", high)
    return low, high


def first_error(error):
    return error.errors()[0]["msg"].removeprefix("Value error, ")


def words(text):
    return [word.strip() for word in text.split(",") if word.strip()]


class Preferences(Adw.Dialog):
    def __init__(self, app):
        super().__init__(title="Preferences", content_width=900, content_height=660,
                         width_request=360, height_request=360)
        self.app = app
        self.settings = app.settings
        self.desktop = desktops.current()
        self.manager = Adw.StyleManager.get_default()
        self.css = Gtk.CssProvider()
        self.css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self.css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 2)
        self.previews = []
        redraw = lambda *_: [preview.queue_draw() for preview in self.previews]
        dark_handler = self.manager.connect("notify::dark", redraw)
        accent_handler = self.manager.connect("notify::accent-color-rgba", redraw)
        self.after_close = None
        self.toasts = Adw.ToastOverlay()

        self.stack = Adw.ViewStack()
        for name, title, icon, build in (
                ("general", "General", "preferences-system-symbolic", self.general),
                ("appearance", "Appearance", "applications-graphics-symbolic", self.appearance),
                ("layout", "Layout", "view-dual-symbolic", self.layout),
                ("agents", "Agents", "system-run-symbolic", self.agents),
                ("providers", "Providers", "network-server-symbolic", self.providers),
                ("replies", "Replies", "chat-message-new-symbolic", self.replies),
                ("voice", "Voice", "audio-input-microphone-symbolic", self.voice),
                ("privacy", "Privacy", "security-medium-symbolic", self.privacy)):
            page = Adw.PreferencesPage(title=title, icon_name=icon)
            build(page)
            self.stack.add_titled_with_icon(page, name, title, icon)

        sidebar = Adw.ToolbarView(content=Adw.ViewSwitcherSidebar(stack=self.stack))
        sidebar.add_top_bar(Adw.HeaderBar())
        content_title = Adw.WindowTitle()
        content = Adw.ToolbarView(content=self.stack)
        content.add_top_bar(Adw.HeaderBar(title_widget=content_title))
        self.toasts.set_child(content)
        self.content = Adw.NavigationPage(title="General", child=self.toasts)
        split = Adw.NavigationSplitView(sidebar=Adw.NavigationPage(title="Preferences", child=sidebar),
                                        content=self.content, min_sidebar_width=200, max_sidebar_width=240)

        def page_changed(*_):
            title = self.stack.get_page(self.stack.get_visible_child()).get_title()
            self.content.set_title(title)
            content_title.set_title(title)
            split.set_show_content(True)
        self.stack.connect("notify::visible-child", page_changed)
        page_changed()
        split.set_show_content(False)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 640sp"))
        narrow.add_setter(split, "collapsed", True)
        self.add_breakpoint(narrow)
        self.set_child(split)

        self._closed = False
        self_ref = weakref.ref(self)
        manager, css = self.manager, self.css

        def closed(_):
            # Avoid a strong self-reference cycle through our own closed signal.
            pref = self_ref()
            if pref is None:
                return
            pref._closed = True
            manager.disconnect(dark_handler)
            manager.disconnect(accent_handler)
            for preview in pref.previews:
                preview.set_draw_func(None)
            pref.previews.clear()
            Gtk.StyleContext.remove_provider_for_display(Gdk.Display.get_default(), css)
            app.dialog_closed(pref)
            if pref.after_close:
                # Defer links until the closed signal returns and the compact host has been
                # destroyed (so switching to app mode / opening another dialog can resize).
                action, pref.after_close = pref.after_close, None
                GLib.timeout_add(50, lambda: (action(), False)[-1])
        app.open_modal(self)
        self.connect("closed", closed)

    def toast(self, title):
        if not getattr(self, "_closed", False):
            self.toasts.add_toast(Adw.Toast(title=title, use_markup=False))

    def close_then(self, action):
        self.after_close = action
        self.close()

    # Binding rows to settings

    def update(self, section, field, value, then=None):
        model = getattr(self.settings, section)
        if getattr(model, field) == value:
            self._last_saved = True
            return True
        try:
            setattr(model, field, value)
        except ValidationError as error:
            self._last_saved = False
            self.toast(first_error(error))
            return False
        self._last_saved = bool(self.app.save_settings(failure=None))
        if not self._last_saved:
            self.toast(SAVE_FAILED)
        if then:
            then()
        return True

    def switch(self, group, section, field, title, subtitle="", then=None):
        row = Adw.SwitchRow(title=title, subtitle=subtitle, active=getattr(getattr(self.settings, section), field))
        row.connect("notify::active", lambda row, _: self.update(section, field, row.get_active(), then))
        group.add(row)
        return row

    def spin(self, group, section, field, title, subtitle="", step=1, then=None):
        model = getattr(self.settings, section)
        low, high = bounds(model, field)
        row = Adw.SpinRow.new_with_range(low, high, step)
        row.set_title(title)
        row.set_subtitle(subtitle)
        row.set_value(getattr(model, field))
        row.connect("notify::value", lambda row, _: self.update(section, field, int(row.get_value()), then))
        group.add(row)
        return row

    def combo(self, group, section, field, title, options, subtitle="", then=None):
        values = list(options)
        row = Adw.ComboRow(title=title, subtitle=subtitle, model=Gtk.StringList.new(list(options.values())))
        current = getattr(getattr(self.settings, section), field)
        row.set_selected(values.index(current) if current in values else 0)

        def changed(row, _):
            if not self.update(section, field, values[row.get_selected()], then):
                row.set_selected(values.index(getattr(getattr(self.settings, section), field)))
        row.connect("notify::selected", changed)
        group.add(row)
        return row

    def entry(self, group, section, field, title, parse=str, show=str, then=None):
        """A text row that saves when applied. A value the model refuses is marked, not saved."""
        row = Adw.EntryRow(title=title, text=show(getattr(getattr(self.settings, section), field)),
                           show_apply_button=True)

        def apply(row):
            ok = self.update(section, field, parse(row.get_text()), then)
            (row.remove_css_class if ok else row.add_css_class)("error")
            if ok:
                row.set_text(show(getattr(getattr(self.settings, section), field)))
        row.connect("apply", apply)
        group.add(row)
        return row

    def link(self, group, title, subtitle, action, icon="go-next-symbolic"):
        row = Adw.ActionRow(title=title, subtitle=subtitle, activatable=True, use_markup=False)
        row.add_suffix(Gtk.Image(icon_name=icon))
        row.connect("activated", lambda *_: action())
        group.add(row)
        return row

    def key_rows(self, add, ident, label):
        """Save, replace or remove one API key. The window never reads a key back."""
        status = Adw.ActionRow(title="API Key", subtitle="Checking the keyring…", use_markup=False)
        remove = Gtk.Button(label="Remove", valign=Gtk.Align.CENTER, visible=False,
                            css_classes=["flat", "destructive-action"])
        status.add_suffix(remove)
        entry = Adw.PasswordEntryRow(title="New API key", show_apply_button=True,
                                     sensitive=credentials.available())

        def show(saved):
            if self._closed:
                return
            status.set_subtitle("Saved in your keyring" if saved else
                                "No key saved" if credentials.available() else
                                "Install libsecret and a keyring service to save keys")
            remove.set_visible(saved)

        def stored(error):
            if self._closed:
                return
            if error:
                self.toast(error)
            else:
                self.toast("Key saved in your keyring")
                show(True)

        def apply(row):
            secret = row.get_text()
            row.set_text("")
            credentials.store(ident, label, secret, stored)

        def removed(error):
            if self._closed:
                return
            self.toast(error or "Key removed")
            show(bool(error))

        entry.connect("apply", apply)
        remove.connect("clicked", lambda *_: credentials.clear(ident, removed))
        credentials.has(ident, show)
        add(status)
        add(entry)

    # Pages

    def general(self, page):
        group = Adw.PreferencesGroup(title="Behavior")
        page.add(group)
        self.background_row(group)
        self.switch(group, "general", "notify", "Notify When Hidden",
                    "Shows a notification when a reply finishes")
        self.launcher_rows(page)
        if self.desktop.extension != "not-applicable":
            self.extension_row(page)
        agents = Adw.PreferencesGroup(title="Agent")
        page.add(agents)
        self.link(agents, "Agents and Models", "Choose an agent, sign in and pick a default model",
                  lambda: self.close_then(self.app.show_setup))

        self.project_folders(page)

        shortcuts = Adw.PreferencesGroup(title="Shortcuts")
        page.add(shortcuts)
        self.link(shortcuts, "Keyboard Shortcuts", "Ctrl+?",
                  lambda: self.close_then(self.app.show_shortcuts))

        checks = doctor.report().get("checks", [])
        health = Adw.PreferencesGroup(title="Diagnostics")
        page.add(health)
        if not checks:
            health.add(Adw.ActionRow(title="No Problems Found",
                                     subtitle="Desktop libraries and portals are in place"))
        for code in checks:
            health.add(Adw.ActionRow(title=code.replace("_", " ").capitalize(), use_markup=False,
                                     subtitle=doctor.FIXES.get(code, "Check your installation.")))

    def background_row(self, group):
        row = Adw.SwitchRow(title="Run in Background", subtitle="Opens instantly",
                            active=desktops.autostart_path().is_file())

        def changed(row, _):
            try:
                desktops.set_autostart(row.get_active())
            except OSError as error:
                self.toast(f"Could not change autostart: {error.strerror}")
        row.connect("notify::active", changed)
        group.add(row)

    def launcher_rows(self, page):
        """The launcher, its shortcut, and what only matters while it is on."""
        general = self.settings.general
        group = Adw.PreferencesGroup(title="Launcher")
        page.add(group)
        about = "A small window that opens over your other apps"
        use = Adw.SwitchRow(title="Use Launcher", subtitle=about, active=general.launcher)
        group.add(use)
        key = self.key_row(group)
        stay = "pinned" if "pin" in self.desktop.features else "kept open"
        hide = self.switch(group, "general", "dismiss", "Hide on Focus Loss",
                           f"Hides when you switch apps, unless {stay}")
        slow = desktops.backend().slow

        def show():
            for row in (key, hide):
                row.set_visible(general.launcher)
            if hasattr(self, "extension"):
                self.show_extension()

        def changed(row, _):
            on = row.get_active()

            def done(result):
                if self._closed:
                    return
                use.set_sensitive(True)
                self.fail(use, "" if result.ok else result.message, about)
                if on:
                    self.show_key(result.accel, "" if result.ok else result.message)
                elif self.desktop.shortcut_mode != "direct":
                    snippet = desktops.snippet("<Alt>space")
                    place = (f"your {config_name(self.desktop)}" if snippet.kind == "config"
                             else f"{self.desktop.name}’s settings")
                    self.toast(f"A key in {place} will now open the app window")
            if slow:
                use.set_sensitive(False)
                if on:
                    self.key_busy()
            if not self.app.set_launcher(on, done):
                self.toast(SAVE_FAILED)
            show()
        use.connect("notify::active", changed)
        show()

    def fail(self, row, message, subtitle=""):
        """Say on the row itself why a change didn't happen, or go back to its usual subtitle."""
        row.set_subtitle(message or subtitle)
        (row.add_css_class if message else row.remove_css_class)("failed")
        announce(row, message)

    def key_row(self, group):
        self.key = row = Adw.ActionRow(title="Shortcut", use_markup=False)
        self.key_value = Adw.Bin(valign=Gtk.Align.CENTER)
        self.accel = ""
        row.add_suffix(self.key_value)
        group.add(row)
        if self.desktop.shortcut_mode != "direct":
            snippet = desktops.snippet("<Alt>space")
            if snippet.kind == "command":
                row.set_subtitle(f"Give the command {snippet.text} a key in {self.desktop.name}’s settings")
                self.key_value.set_child(copy_button(lambda: snippet.text))
                return row
            row.set_subtitle(f"Add a key in your {config_name(self.desktop)}")
            open_dialog = lambda *_: SnippetDialog().present(self)
        else:
            def recorded(accel):
                if accel == self.accel:
                    return
                self.key_busy()
                done = lambda result: self._closed or self.show_key(result.accel, "" if result.ok else result.message)
                desktops.bind(accel, done) if accel else desktops.unbind(done)

            def open_dialog(*_):
                KeyRecorder(recorded, current=self.accel, clearable=bool(self.accel)).present(self)
            desktops.run(lambda: desktops.bindings().get("toggle", ""), lambda accel:
                         self._closed or self.show_key(accel if isinstance(accel, str) else ""))
        row.set_activatable(True)
        row.add_suffix(Gtk.Image(icon_name="go-next-symbolic", accessible_role=Gtk.AccessibleRole.PRESENTATION))
        row.connect("activated", open_dialog)
        return row

    def show_key(self, accel, message=""):
        """The shortcut that is really set now, and why it isn't the one just asked for."""
        if self.desktop.shortcut_mode != "direct":
            return
        self.accel = accel
        self.key.set_sensitive(True)
        self.key_value.set_child(keycaps(accel) if accel else Gtk.Label(label="Not Set", css_classes=["dim-label"]))
        self.fail(self.key, message)
        self.app.update_tool_tips()

    def key_busy(self):
        if self.desktop.shortcut_mode == "direct":
            self.key.set_sensitive(False)
            self.key_value.set_child(Adw.Spinner())
            self.fail(self.key, "", "Setting…")
            announce(self.key, "Setting the shortcut…")

    def extension_row(self, page):
        group = Adw.PreferencesGroup(title="GNOME")
        page.add(group)
        if self.desktop.extension == "missing":
            group.add(Adw.ActionRow(title="Shell Extension", use_markup=False,
                                    subtitle="Not installed. Reinstall Gnopilot to add it."))
            return
        self.extension = row = Adw.SwitchRow(title="Shell Extension", active=desktops.extension_enabled(),
                                             sensitive=self.desktop.extension in ("available", "enabled"))

        def changed(row, _):
            desktops.set_extension(row.get_active())
            self.desktop = desktops.current()
            self.show_extension()
            # GNOME Shell starts an extension it already knows within a moment; a new one waits for the next login.
            GLib.timeout_add(700, recheck)

        def recheck():
            if not self._closed:
                self.desktop = desktops.current()
                self.show_extension()
                self.app.sync_features()
            return False
        row.connect("notify::active", changed)
        group.add(row)
        self.show_extension()

    def show_extension(self):
        state = self.desktop.extension
        if state == "unsupported-version":
            versions = (desktops.extension_metadata() or {}).get("shell-version", ())
            text = ("Needs GNOME " + " or ".join(map(str, versions)) if versions
                    else "Doesn’t support this version of GNOME")
        elif state == "blocked":
            text = "Turn on extensions in GNOME first"
        elif self.desktop.extension_pending:
            text = "Sign out to start it"
        else:
            text = extension_text(self.settings.general.launcher)
        self.extension.set_subtitle(text)

    def project_folders(self, page):
        from .desktop import background  # It imports this module.
        from .welcome import folder_status, pick_folder
        group = Adw.PreferencesGroup(title="Project Folders",
                                     description="Chats are grouped by the projects in these folders")
        page.add(group)
        rows = []

        def save(folders):
            changed = getattr(self.app, "projects_changed", None)
            self.update("general", "project_folders", folders, changed)
            fill()

        def fill():
            while rows:
                group.remove(rows.pop())
            folders = self.settings.general.project_folders
            if not folders:
                rows.append(Adw.ActionRow(title="No Folders", subtitle="Add the folders where you keep your projects",
                                          use_markup=False))
            for path in folders:
                row = Adw.ActionRow(title=shorten_home(path), title_lines=1, tooltip_text=path, use_markup=False)
                remove = Gtk.Button(label="Remove", valign=Gtk.Align.CENTER, css_classes=["flat"])
                remove.update_property([Gtk.AccessibleProperty.LABEL], [f"Remove {shorten_home(path)}"])
                remove.connect("clicked", lambda *_, path=path: save(
                    [other for other in self.settings.general.project_folders if other != path]))
                row.add_suffix(remove)
                background(lambda path=path: folder_status(path), row.set_subtitle, lambda _error: None)
                rows.append(row)
            for row in rows:
                group.add(row)

        def chosen(path):
            folders = self.settings.general.project_folders
            if path in folders:
                self.toast("This folder is already in the list")
            else:
                save([*folders, path])
        add = Gtk.Button(label="Add Folder…", valign=Gtk.Align.CENTER, css_classes=["flat"])
        add.connect("clicked", lambda *_: pick_folder(self.app.window, chosen, self.toast))
        group.set_header_suffix(add)
        fill()

    def appearance(self, page):
        def halves(*modes):
            return lambda: [(self.colours(self.settings.appearance.theme, dark), dark) for dark in modes]

        def chosen_theme(ident):
            self.update("appearance", "theme", ident, self.app.style)
            for preview in self.previews:
                preview.queue_draw()

        style = Adw.PreferencesGroup(title="Style")
        page.add(style)
        styles = self.choices((("system", "Follow System", halves(False, True)),
                               ("light", "Light", halves(False)),
                               ("dark", "Dark", halves(True))),
                              self.settings.appearance.style, (140, 88),
                              lambda ident: self.update("appearance", "style", ident, self.app.style))
        styles.add_css_class("card")
        style.add(styles)

        themes = Adw.PreferencesGroup(title="Theme", description="Applies to Gnopilot only")
        page.add(themes)
        current = lambda ident: lambda: [(self.colours(ident, self.manager.get_dark()), self.manager.get_dark())]
        themes.add(self.choices([(ident, name, current(ident)) for ident, (name, _, _) in THEMES.items()],
                                self.settings.appearance.theme, (118, 74), chosen_theme))

        motion = Adw.PreferencesGroup(title="Motion")
        page.add(motion)
        system_motion = Gtk.Settings.get_default().get_property("gtk-enable-animations")
        self.switch(motion, "appearance", "animate", "Animations",
                    "Opening transitions, message motion and Pip" if system_motion
                    else "Turned off in your desktop’s settings", self.app.update_motion)

    def colours(self, theme, dark):
        """A theme's window, sidebar, card and accent colours; Adwaita keeps the system accent."""
        window, sidebar, card, accent = palette(theme, dark)
        return window, sidebar, card, self.manager.get_accent_color_rgba() if theme == DEFAULT_THEME else accent

    def choices(self, items, selected, size, chosen):
        drawn = []
        for ident, name, halves in items:
            preview = WindowPreview(halves, *size)
            self.previews.append(preview)
            drawn.append((ident, preview, name))
        grid = choice_grid(drawn, selected, chosen)
        grid.add_css_class("appearance-choices")
        return grid

    def layout(self, page):
        column = Adw.PreferencesGroup(title="Conversation")
        page.add(column)
        self.spin(column, "layout", "reading_width", "Reading Width",
                  "Widest the conversation column grows, in pixels", step=20,
                  then=lambda: self.app.set_reading_width(self.settings.layout.reading_width))

        sides = Adw.PreferencesGroup(title="Side Panels")
        page.add(sides)

        self.combo(sides, "layout", "context_panel", "Show Workspace",
                   {None: "With Attachments", True: "Always", False: "Never"},
                   then=lambda: hasattr(self.app, "apply_context_panel") and self.app.apply_context_panel())

        window = Adw.PreferencesGroup(title="Window")
        page.add(window)

        def reset_size():
            if hasattr(self.app, "reset_app_size"):
                saved = self.app.reset_app_size()
            else:
                layout = self.settings.layout
                layout.width, layout.height = WINDOW_SIZE
                layout.maximized = False
                saved = self.app.save_settings(failure=None)
            self.toast("Window size reset" if saved else SAVE_FAILED)
        self.link(window, "Reset Window Size", f"{WINDOW_SIZE[0]} × {WINDOW_SIZE[1]}", reset_size,
                  "view-refresh-symbolic")

    def agents(self, page):
        setup = Adw.PreferencesGroup(title="Agents")
        page.add(setup)
        self.link(setup, "Account and Setup", "Install, sign in, choose a model and a working folder",
                  lambda: self.close_then(self.app.show_setup))

        connection = Adw.PreferencesGroup(title="Connection",
                                          description="Applies to the next request")

        def apply():
            agents = self.settings.agents
            for _ in self.app.each_chat():
                self.app.backend.timeout, self.app.backend.stop_grace = agents.timeout, agents.stop_grace
        page.add(connection)
        self.spin(connection, "agents", "timeout", "Response Timeout",
                  "Seconds to wait for an agent to start or answer a request", then=apply)
        self.spin(connection, "agents", "stop_grace", "Stop Grace Period",
                  "Seconds an agent gets to stop before it is closed", then=apply)

    def providers(self, page):
        self.provider_page = page
        self.provider_groups = []
        self.fill_providers()

    def fill_providers(self):
        page = self.provider_page
        for group in self.provider_groups:
            page.remove(group)
        intro = Adw.PreferencesGroup(
            title="Your Providers",
            description="Each provider appears as an agent. Chat only: API providers can't run tools. "
                        "Keys are stored in your keyring and never shown again.")
        self.provider_groups = [intro]
        page.add(intro)
        if not self.settings.provider:
            intro.add(Adw.ActionRow(title="No Providers Yet", subtitle="Add one below", use_markup=False))
        for ident, provider in self.settings.provider.items():
            row = Adw.ExpanderRow(title=provider.name, subtitle=f"{PROVIDER_KINDS[provider.kind][0]} · "
                                  f"{', '.join(provider.models)}", use_markup=False)
            intro.add(row)
            self.provider_rows(row, ident, provider)
        add = Adw.PreferencesGroup(title="New Provider")
        self.provider_groups.append(add)
        page.add(add)
        self.provider_form(add)

    def sync_provider(self, ident, removed=False):
        register_providers(self.settings.provider)
        agent_id = PROVIDER_PREFIX + ident
        if hasattr(self.app, "catalogs"):
            if self.app.catalogs.pop(agent_id, None) is not None:
                from .onboarding import catalog_path, save_catalogs
                try:
                    save_catalogs(catalog_path(), self.app.catalogs)
                except OSError:
                    pass
        backend = getattr(self.app, "backend", None)
        if not removed and backend and backend.instance_id == agent_id:
            from .agents import DRIVERS
            if agent_id in DRIVERS:
                backend.driver = DRIVERS[agent_id]
            if backend.is_unused_warm():
                backend.close()
        if hasattr(self.app, "update_agent_button"):
            self.app.update_agent_button()

    def provider_rows(self, row, ident, provider):
        def save(entry, field, value):
            current = self.settings.provider[ident]
            data = current.model_dump() | {field: value}
            try:
                updated = Provider.model_validate(data)
            except ValidationError as error:
                entry.add_css_class("error")
                self.toast(first_error(error))
                return
            entry.remove_css_class("error")
            self.settings.provider[ident] = updated
            row.set_title(updated.name)
            row.set_subtitle(f"{PROVIDER_KINDS[updated.kind][0]} · {', '.join(updated.models)}")
            entry.set_text(", ".join(updated.models) if field == "models" else str(getattr(updated, field)))
            self.sync_provider(ident)
            if not self.app.save_settings(failure=None):
                self.toast(SAVE_FAILED)

        for field, title, show, parse in (("name", "Name", str, str),
                                          ("base_url", "Address", str, str),
                                          ("models", "Models, First Is the Default", ", ".join, words)):
            entry = Adw.EntryRow(title=title, text=show(getattr(provider, field)), show_apply_button=True)
            entry.connect("apply", lambda e, f=field, p=parse: save(e, f, p(e.get_text())))
            row.add_row(entry)
        self.key_rows(row.add_row, credentials.provider_id(ident), provider.name)
        remove = Gtk.Button(label="Remove", valign=Gtk.Align.CENTER,
                            css_classes=["destructive-action"], tooltip_text="Remove Provider")
        remove.update_property([Gtk.AccessibleProperty.LABEL], [f"Remove {provider.name}"])
        remove.connect("clicked", lambda *_: self.remove_provider(ident))
        row.add_suffix(remove)

    def provider_form(self, group):
        kinds = list(PROVIDER_KINDS)
        kind = Adw.ComboRow(title="Kind", model=Gtk.StringList.new([PROVIDER_KINDS[k][0] for k in kinds]))
        name = Adw.EntryRow(title="Name")
        address = Adw.EntryRow(title="Address")
        models = Adw.EntryRow(title="Models, First Is the Default")
        secret = Adw.PasswordEntryRow(title="API Key", sensitive=credentials.available())

        def kind_changed(*_):
            label, url, model = PROVIDER_KINDS[kinds[kind.get_selected()]]
            name.set_text(label if not name.get_text() or name.get_text() in
                          (v[0] for v in PROVIDER_KINDS.values()) else name.get_text())
            address.set_text(url)
            models.set_text(model)
        kind.connect("notify::selected", kind_changed)
        kind_changed()
        for row in (kind, name, address, models, secret):
            group.add(row)

        def add(*_):
            if not button.get_sensitive():
                return
            ident = self.provider_ident(name.get_text())
            try:
                provider = Provider(name=name.get_text().strip(), kind=kinds[kind.get_selected()],
                                    base_url=address.get_text(), models=words(models.get_text()))
            except ValidationError as error:
                self.toast(first_error(error))
                return
            key = secret.get_text()
            secret.set_text("")
            self.settings.provider[ident] = provider
            self.sync_provider(ident)
            if not self.app.save_settings(failure=None):
                self.toast(SAVE_FAILED)
            if key:
                button.set_sensitive(False)

                def done(error):
                    if self._closed:
                        return
                    self.toast(error or f"{provider.name} added. Key saved.")
                    self.fill_providers()
                credentials.store(credentials.provider_id(ident), provider.name, key, done)
            else:
                self.toast(f"{provider.name} added. Add its API key before chatting.")
                self.fill_providers()
        button = Gtk.Button(label="Add Provider", valign=Gtk.Align.CENTER,
                            css_classes=["suggested-action"])
        button.connect("clicked", add)
        group.set_header_suffix(button)

    def provider_ident(self, name):
        base = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")[:30] or "provider"
        base = base if SLUG.match(base) else "provider"
        ident, n = base, 2
        while ident in self.settings.provider:
            ident, n = f"{base}-{n}", n + 1
        return ident

    def remove_provider(self, ident):
        if self.app.backend.instance_id == PROVIDER_PREFIX + ident and not self.app.local_only:
            self.toast("Switch to another agent before removing the one in use.")
            return
        provider = self.settings.provider.pop(ident)
        self.settings.agent.pop(f"api-{ident}", None)
        self.sync_provider(ident, removed=True)
        if not self.app.save_settings(failure=None):
            self.toast(SAVE_FAILED)
        credentials.clear(credentials.provider_id(ident),
                          lambda error: (not self._closed) and self.toast(error or f"{provider.name} and its key removed"))
        self.fill_providers()

    def replies(self, page):
        visuals = Adw.PreferencesGroup(title="Visual Replies")
        page.add(visuals)
        checking = None

        def refresh():
            nonlocal checking
            host = self.app.card_host
            interactive.set_sensitive(self.settings.replies.visuals)
            if not self.settings.replies.visuals:
                subtitle = "Requires visual replies"
            elif not self.settings.replies.interactive:
                subtitle = "Run illustrations only when you choose"
            elif host.checking:
                subtitle = "Checking the interactive sandbox…"
                if checking is None:
                    checking = GLib.timeout_add(300, poll)
            elif not host.ready:
                subtitle = "Unavailable until the WebKit sandbox passes its checks"
            elif host.advertised():
                subtitle = "Run sandboxed illustrations only when you choose"
            else:
                subtitle = "Sandbox ready. This agent cannot supply new illustrations"
            interactive.set_subtitle(subtitle)

        def poll():
            nonlocal checking
            checking = None
            refresh()
            return False

        def changed():
            host = self.app.card_host
            if not host.enabled():
                host.stop()
            elif not host.ready:
                host.probe()
            refresh()

        self.switch(visuals, "replies", "visuals", "Request Visual Replies",
                    "Ask for native tables, bar charts and steps", changed)
        interactive = self.switch(visuals, "replies", "interactive", "Allow Interactive Illustrations",
                                  then=changed)
        self.switch(visuals, "replies", "display_bridge", "Local Visuals Bridge",
                    "Experimental: lets supported agents draw visuals through a local server")
        refresh()
        self.connect("closed", lambda *_: checking and GLib.source_remove(checking))

        instructions = Adw.PreferencesGroup(
            title="Custom Instructions",
            description="Sent to the agent at the start of each new chat")
        page.add(instructions)
        text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=10, bottom_margin=10,
                            left_margin=12, right_margin=12, accepts_tab=False, height_request=110,
                            css_classes=["card", "instructions"])
        text.get_buffer().set_text(self.settings.replies.instructions)
        save = Gtk.Button(label="Save", valign=Gtk.Align.CENTER, css_classes=["flat"])
        save.connect("clicked", lambda *_: self.update("replies", "instructions", buffer_text(text))
                     and self._last_saved and self.toast("Instructions saved. New chats use them."))
        instructions.set_header_suffix(save)
        instructions.add(text)

        tools = Adw.PreferencesGroup(title="Tool Output")
        page.add(tools)
        self.spin(tools, "replies", "tool_output_limit", "Characters Kept per Tool",
                  "Longer output keeps its start and end", step=1000)

    def voice(self, page):
        engine = Adw.PreferencesGroup(title="Transcribe With",
                                      description="Recordings stay on this computer unless you choose a service")
        page.add(engine)
        toggles = Adw.ToggleGroup(valign=Gtk.Align.CENTER, homogeneous=True)
        toggles.add(Adw.Toggle(name="local", label="This Computer"))
        toggles.add(Adw.Toggle(name="hosted", label="Hosted Service"))
        toggles.set_active_name(self.settings.voice.engine)
        engine.add(toggles)

        absent = Adw.PreferencesGroup(title="On This Computer")
        page.add(absent)
        self.voice_row(absent)

        local = Adw.PreferencesGroup(title="On This Computer")
        page.add(local)
        self.entry(local, "voice", "model", "Model")
        self.combo(local, "voice", "device", "Device", {"cpu": "Processor", "cuda": "NVIDIA GPU", "auto": "Automatic"})
        self.combo(local, "voice", "precision", "Precision",
                   {"int8": "int8 (fastest)", "int8_float16": "int8 + float16",
                    "float16": "float16", "float32": "float32"})
        self.spin(local, "voice", "beam_size", "Beam Size", "Higher is slower and a little more accurate")

        hosted = Adw.PreferencesGroup(title="Hosted Service",
                                      description="Any OpenAI-compatible /audio/transcriptions endpoint. "
                                                  "Use https, or http only for a service on this computer.")
        page.add(hosted)
        self.entry(hosted, "voice", "endpoint", "Endpoint URL")
        self.entry(hosted, "voice", "hosted_model", "Model")
        self.key_rows(hosted.add, credentials.VOICE, "Dictation")

        common = Adw.PreferencesGroup(title="Recording")
        page.add(common)
        self.entry(common, "voice", "language", "Language Code, Empty to Detect", parse=str.strip)
        self.spin(common, "voice", "max_seconds", "Maximum Length", "Seconds before recording stops", step=5)

        settings = self.settings

        def show(*_):
            hosted_on = settings.voice.engine == "hosted"
            local.set_visible(not hosted_on and voice_installed())
            absent.set_visible(not hosted_on and not voice_installed())
            hosted.set_visible(hosted_on)
        toggles.connect("notify::active-name", lambda group, _: self.update(
            "voice", "engine", group.get_active_name(), show))
        voice_install.listeners.append(show)
        self.connect("closed", lambda *_: voice_install.listeners.remove(show))
        show()

    def voice_row(self, group):
        """Install Voice Typing here, for anyone who said no to it in the tour."""
        row = Adw.ActionRow(title="Voice Typing", use_markup=False)
        button = Gtk.Button(valign=Gtk.Align.CENTER)
        button.connect("clicked", lambda *_: voice_install.start())
        progress = Gtk.ProgressBar(valign=Gtk.Align.CENTER, width_request=120)
        progress.update_property([Gtk.AccessibleProperty.LABEL], ["Installing Voice Typing"])
        row.add_suffix(progress)
        row.add_suffix(button)
        group.add(row)

        def show():
            running, uv = voice_install.running, bool(find_uv())
            row.set_subtitle(voice_install.step if running else "Needs uv to install" if not uv else
                             "Setup failed. Check your connection." if voice_install.failed else
                             "Downloads a speech model")
            progress.set_visible(running)
            progress.set_fraction(voice_install.fraction)
            button.set_visible(not running)
            button.set_sensitive(uv)
            button.set_label("Try Again" if voice_install.failed else "Install")
            if running or voice_install.failed:
                announce(row, row.get_subtitle())
        voice_install.listeners.append(show)
        self.connect("closed", lambda *_: voice_install.listeners.remove(show))
        show()

    def privacy(self, page):
        paste = Adw.PreferencesGroup(title="Paste Protection",
                                     description="Gnopilot won’t paste answers straight into these apps. "
                                                 "It offers to copy instead")
        page.add(paste)
        paste.set_visible("paste" in self.desktop.features)
        self.entry(paste, "capture", "protected_apps", "App Names, Separated by Commas",
                   parse=words, show=", ".join)

        files = Adw.PreferencesGroup(title="Find Files")
        page.add(files)
        folder = Adw.ActionRow(title="Search In", use_markup=False,
                               subtitle=self.settings.capture.files_root or "Home folder")
        choose = Gtk.Button(label="Choose…", valign=Gtk.Align.CENTER)
        reset = Gtk.Button(label="Reset", valign=Gtk.Align.CENTER, css_classes=["flat"],
                           visible=bool(self.settings.capture.files_root))

        def set_root(path):
            self.update("capture", "files_root", path)
            folder.set_subtitle(path or "Home folder")
            reset.set_visible(bool(path))

        def chosen(dialog, result):
            try:
                picked = dialog.select_folder_finish(result)
            except GLib.Error:
                return
            if picked and picked.get_path():
                set_root(picked.get_path())
        choose.connect("clicked", lambda *_: Gtk.FileDialog(title="Search In").select_folder(
            self.app.window, None, chosen))
        reset.connect("clicked", lambda *_: set_root(""))
        folder.add_suffix(choose)
        folder.add_suffix(reset)
        files.add(folder)

        stored = Adw.PreferencesGroup(title="What Gnopilot Keeps")
        page.add(stored)
        settings_row = Adw.ActionRow(title="Settings", subtitle=str(self.app.preferences_path),
                                     use_markup=False, subtitle_selectable=True)
        open_folder = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER,
                                 tooltip_text="Open Folder", css_classes=["flat"])
        open_folder.connect("clicked", lambda *_: Gtk.FileLauncher.new(
            Gio.File.new_for_path(str(self.app.preferences_path))).open_containing_folder(self.app.window, None, None))
        settings_row.add_suffix(open_folder)
        stored.add(settings_row)
        stored.add(Adw.ActionRow(title="Chats", use_markup=False,
                                 subtitle="Each agent keeps its own conversations. Gnopilot keeps a local "
                                          "index of chat titles and topics, not messages"))
        stored.add(Adw.ActionRow(title="API Keys", use_markup=False,
                                 subtitle="In your keyring only, never in settings or logs"))


def buffer_text(view):
    buffer = view.get_buffer()
    return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False).strip()
