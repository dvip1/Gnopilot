"""First-run welcome, in the style of GNOME Tour: shortcut, a live test, agents and extras.

Everything per-user that a system package can't do as root happens here: the GNOME
shortcut (freeing a built-in key if needed), autostart, the Shell extension and dictation.
"""
import os
from pathlib import Path
import shlex

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import companion
from .actions import voice_install_steps, whisper_python
from .agents import DRIVERS, PROVIDER_PREFIX
from .desktop import background
from .onboarding import spawn_reaped, terminal_wrap
from .shortcuts import (KEY_CHOICES, apply_toggle, binding_label, copilot_binding, data_dir,
                        global_bindings, launch_command, system_conflicts, system_name)
from .spaces import shorten_home

EXTENSION = "gnopilot@local"
DESKTOP_ID = "io.github.Gnopilot.desktop"
SHELL_SCHEMA = "org.gnome.shell"
SHORTCUT, TRY, AGENTS, PROJECTS, EXTRAS, DONE = 1, 2, 3, 4, 5, 6
MAX_SUGGESTIONS = 6

CSS = """
.welcome-arrow { min-width: 48px; min-height: 48px; }
.welcome-list { min-width: 420px; }
.welcome-keys { padding: 8px; border-radius: 12px; transition: background 250ms; }
.welcome-keys.success { background: color-mix(in srgb, var(--success-bg-color) 30%, transparent); }
"""
_css_installed = False


def install_css():
    global _css_installed
    if _css_installed:
        return
    provider = Gtk.CssProvider()
    provider.load_from_string(CSS + companion.CSS)
    display = Gdk.Display.get_default()
    Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    Gtk.IconTheme.get_for_display(display).add_search_path(str(companion.ICONS))
    _css_installed = True


def shell_settings():
    source = Gio.SettingsSchemaSource.get_default()
    return Gio.Settings.new(SHELL_SCHEMA) if source and source.lookup(SHELL_SCHEMA, True) else None


def extension_available():
    roots = [GLib.get_user_data_dir(), *GLib.get_system_data_dirs()]
    return any((Path(root) / "gnome-shell/extensions" / EXTENSION / "metadata.json").is_file() for root in roots)


def extension_enabled():
    shell = shell_settings()
    return bool(shell) and EXTENSION in shell.get_strv("enabled-extensions")


def set_extension(on):
    """GNOME Shell loads newly enabled extensions at the next login."""
    shell = shell_settings()
    if shell is None:
        return
    enabled = [u for u in shell.get_strv("enabled-extensions") if u != EXTENSION]
    disabled = [u for u in shell.get_strv("disabled-extensions") if u != EXTENSION]
    (enabled if on else disabled).append(EXTENSION)
    shell.set_strv("enabled-extensions", enabled)
    shell.set_strv("disabled-extensions", disabled)
    Gio.Settings.sync()


def autostart_path():
    return Path(GLib.get_user_config_dir()) / "autostart" / DESKTOP_ID


def set_autostart(on):
    path = autostart_path()
    if not on:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    command = launch_command().replace("%", "%%")
    path.write_text("[Desktop Entry]\nType=Application\nName=Gnopilot\n"
                    "Comment=Fast desktop launcher for AI agents\nIcon=io.github.Gnopilot\n"
                    f"Terminal=false\nCategories=Utility;\nExec={command} --background\n")


def voice_installed():
    return Path(whisper_python()).is_file()


def count_text(count):
    return "No projects found" if not count else "1 project" if count == 1 else f"{count} projects"


def folder_status(path):
    """What a project folder holds, in words. Reads the disk, so run it in the background."""
    from .projects import count_projects
    return count_text(count_projects(Path(path))) if os.path.isdir(path) else "Folder not found"


def pick_folder(window, chosen, failed):
    """Ask for a folder and pass its absolute path to chosen. Cancelling does nothing."""
    def picked(dialog, result):
        try:
            folder = dialog.select_folder_finish(result)
        except GLib.Error:
            return
        path = folder.get_path() if folder else None
        if path is None or not path.isprintable():
            failed("Choose a folder on this computer")
        else:
            chosen(os.path.normpath(path))
    Gtk.FileDialog(title="Add Folder", accept_label="Add").select_folder(window, None, picked)


def boxed_list():
    return Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list", "welcome-list"],
                       halign=Gtk.Align.CENTER)


def pill(label, callback):
    button = Gtk.Button(label=label, halign=Gtk.Align.CENTER, css_classes=["pill", "suggested-action"])
    button.connect("clicked", lambda *_: callback())
    return button


def page(title, description, child=None, icon=None, paintable=None, compact=False):
    status = Adw.StatusPage(title=title, description=description, hexpand=True, vexpand=True)
    if compact:
        status.add_css_class("compact")
    if icon:
        status.set_icon_name(icon)
    if paintable:
        status.set_paintable(paintable)
    if child:
        status.set_child(child)
    return status


class ShortcutDialog(Adw.Dialog):
    """Record a key combination, like GNOME Settings' Set Shortcut dialog."""

    def __init__(self, window, done):
        super().__init__(title="Set Shortcut", content_width=360)
        self.window, self.done = window, done
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=18, margin_bottom=30,
                       margin_start=24, margin_end=24)
        body.append(Gtk.Image(icon_name="input-keyboard-symbolic", pixel_size=64, css_classes=["dim-label"]))
        self.prompt = Gtk.Label(label="Press your keyboard shortcut…", wrap=True)
        body.append(self.prompt)
        body.append(Gtk.Label(label="Press Esc to cancel", css_classes=["dim-label", "caption"]))
        view = Adw.ToolbarView(content=body)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.pressed)
        self.add_controller(keys)
        # Let keys GNOME would act on, such as Alt+Space, reach this dialog while it is open.
        self.connect("map", lambda *_: self.inhibit(True))
        self.connect("closed", lambda *_: self.inhibit(False))

    def inhibit(self, on):
        surface = self.window.get_surface()
        if isinstance(surface, Gdk.Toplevel):
            if on:
                surface.inhibit_system_shortcuts(None)
            else:
                surface.restore_system_shortcuts()

    def pressed(self, _controller, keyval, _keycode, state):
        mods = state & Gtk.accelerator_get_default_mod_mask()
        if keyval == Gdk.KEY_Escape and not mods:
            self.close()
            return True
        keyval = Gdk.keyval_to_lower(keyval)
        if not Gtk.accelerator_valid(keyval, mods):
            return True  # A modifier on its own: wait for the rest of the combination.
        if not mods & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK):
            self.prompt.set_label("Include Ctrl, Alt or Super")
            return True
        accel = Gtk.accelerator_name(keyval, mods)
        self.close()
        self.done(accel)
        return True


class Welcome(Adw.Window):
    def __init__(self, app):
        install_css()
        super().__init__(application=app, title="Welcome to Gnopilot", default_width=760, default_height=540)
        self.add_css_class("welcome")
        self.set_size_request(600, 400)  # Room for the arrows beside the lists.
        self.app = app
        self.applied = None
        self.custom = None
        current = global_bindings().get("toggle", (None, None))[0]
        presets = [(label, accel or copilot_binding()) for label, accel in KEY_CHOICES[:3]]
        self.binding = current or presets[0][1]
        if current and not any(Gtk.accelerator_parse(current) == Gtk.accelerator_parse(a) for _, a in presets):
            self.custom = current
        self.agent = app.settings.general.agent
        self.installing = False
        self.tried = False

        self.carousel = Adw.Carousel(interactive=False, allow_scroll_wheel=False, allow_mouse_drag=False,
                                     allow_long_swipes=False, hexpand=True, vexpand=True)
        for build in (self.welcome_page, lambda: self.shortcut_page(presets), self.try_page,
                      self.agents_page, self.projects_page, self.extras_page, self.done_page):
            self.carousel.append(build())

        self.back = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Previous", halign=Gtk.Align.START,
                               valign=Gtk.Align.CENTER, margin_start=24,
                               css_classes=["circular", "welcome-arrow"])
        self.back.connect("clicked", lambda *_: self.go(self.index - 1))
        self.forward = Gtk.Button(icon_name="go-next-symbolic", tooltip_text="Next", halign=Gtk.Align.END,
                                  valign=Gtk.Align.CENTER, margin_end=24,
                                  css_classes=["circular", "suggested-action", "welcome-arrow"])
        self.forward.connect("clicked", lambda *_: self.next())
        overlay = Gtk.Overlay(child=self.carousel)
        overlay.add_overlay(self.back)
        overlay.add_overlay(self.forward)
        self.toasts = Adw.ToastOverlay(child=overlay)

        header = Adw.HeaderBar(show_title=False, css_classes=["flat"])
        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(header)
        view.add_bottom_bar(Adw.CarouselIndicatorDots(carousel=self.carousel, margin_bottom=12))
        self.set_content(view)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.key)
        self.add_controller(keys)
        self.connect("close-request", self.closing)
        self.go(0, animate=False)
        self.find_projects()

    # Pages

    def welcome_page(self):
        return page("Welcome to Gnopilot", "Your AI agents, one shortcut away", icon="io.github.Gnopilot",
                    child=pill("Get Started", lambda: self.go(SHORTCUT)))

    def shortcut_page(self, presets):
        listbox = boxed_list()
        group = None
        self.key_rows = []
        for label, accel in presets:
            check = Gtk.CheckButton(group=group, valign=Gtk.Align.CENTER)
            group = group or check
            row = Adw.ActionRow(title=label, activatable_widget=check, use_markup=False)
            conflicts = system_conflicts(accel)
            if conflicts:
                row.set_subtitle("Replaces " + system_name(*conflicts[0][:2]))
            row.add_prefix(check)
            check.set_active(Gtk.accelerator_parse(accel) == Gtk.accelerator_parse(self.binding))
            check.connect("toggled", self.preset_toggled, accel)
            listbox.append(row)
            self.key_rows.append(check)
        self.custom_check = Gtk.CheckButton(group=group, valign=Gtk.Align.CENTER, can_target=False)
        self.custom_check.set_active(self.custom is not None)
        self.custom_label = Gtk.Label(label=binding_label(self.custom) if self.custom else "",
                                      css_classes=["dim-label"])
        custom = Adw.ActionRow(title="Custom…", activatable=True, use_markup=False)
        custom.add_prefix(self.custom_check)
        custom.add_suffix(self.custom_label)
        custom.connect("activated", lambda *_: ShortcutDialog(self, self.recorded).present(self))
        listbox.append(custom)
        return page("Shortcut", "Choose a key to show Gnopilot", icon="input-keyboard-symbolic", child=listbox,
                    compact=True)

    def try_page(self):
        # Pip takes the icon's place, so it can hop when the shortcut arrives.
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER,
                      hexpand=True, vexpand=True)
        self.try_pip = companion.Pip("idle", 112)
        self.try_pip.set_margin_bottom(28)
        box.append(self.try_pip)
        self.try_title = Gtk.Label(css_classes=["title-1"], margin_bottom=12)
        box.append(self.try_title)
        self.try_text = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, margin_bottom=24)
        box.append(self.try_text)
        self.try_keys = Gtk.Box(halign=Gtk.Align.CENTER, css_classes=["welcome-keys"])
        box.append(self.try_keys)
        return box

    def agents_page(self):
        listbox = boxed_list()
        group = None
        found = False
        for key, driver in DRIVERS.items():
            if key == "fake" or key.startswith(PROVIDER_PREFIX):
                continue
            installed = bool(driver.resolve())
            row = Adw.ActionRow(title=driver.name, subtitle="Installed" if installed else "Not installed",
                                use_markup=False)
            if installed:
                check = Gtk.CheckButton(group=group, valign=Gtk.Align.CENTER)
                group = group or check
                check.set_active(key == self.agent or not found and self.agent not in DRIVERS)
                if check.get_active():
                    self.agent = key
                check.connect("toggled", lambda c, k=key: c.get_active() and setattr(self, "agent", k))
                row.add_prefix(check)
                row.set_activatable_widget(check)
                found = True
            elif driver.install:
                button = Gtk.Button(label="Install…", valign=Gtk.Align.CENTER)
                button.connect("clicked", self.install_agent, driver)
                row.add_suffix(button)
            listbox.append(row)
        description = "Found on this computer" if found else "Install one, or use Gnopilot for local actions"
        return page("Agents", description, icon="utilities-terminal-symbolic", child=listbox,
                    compact=True)

    def projects_page(self):
        self.folders = {}  # Path: its check button.
        self.folders_ready = self.folders_touched = self.closed = False
        self.folder_list = boxed_list()
        self.folder_list.set_halign(Gtk.Align.FILL)  # Long paths shorten instead of widening the list.
        self.folder_loading = Adw.ActionRow(title="Looking for Projects…", use_markup=False)
        self.folder_loading.add_prefix(Adw.Spinner())
        self.folder_list.append(self.folder_loading)
        add = Adw.ButtonRow(title="Add Folder…", start_icon_name="list-add-symbolic")
        add.connect("activated", lambda *_: pick_folder(self, self.add_folder, self.toast))
        self.folder_list.append(add)
        for path in self.app.settings.general.project_folders:
            self.folder_row(path, True)
        return page("Projects", "Choose the folders where you keep your projects", icon="folder-symbolic",
                    child=Adw.Clamp(child=self.folder_list, maximum_size=420), compact=True)

    def extras_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        listbox = boxed_list()
        if extension_available():
            ext = Adw.SwitchRow(title="Shell Extension", subtitle="Takes effect after logging out",
                                active=extension_enabled())
            ext.connect("notify::active", lambda row, _: set_extension(row.get_active()))
            listbox.append(ext)
        auto = Adw.SwitchRow(title="Run in Background", subtitle="Opens instantly",
                             active=autostart_path().is_file())
        auto.connect("notify::active", self.autostart_toggled)
        listbox.append(auto)
        has_voice = voice_installed()
        can_install = has_voice or bool(GLib.find_program_in_path("uv"))
        self.voice = Adw.SwitchRow(title="Voice Typing", active=has_voice, sensitive=can_install and not has_voice,
                                   subtitle="Installed" if has_voice else
                                   "Downloads a speech model" if can_install else "Needs uv to install")
        listbox.append(self.voice)
        box.append(listbox)
        self.progress_label = Gtk.Label(xalign=0, css_classes=["dim-label", "caption"], visible=False)
        self.progress = Gtk.ProgressBar(visible=False)
        box.append(self.progress_label)
        box.append(self.progress)
        return page("Extras", "You can change these later", icon="preferences-other-symbolic", child=box,
                    compact=True)

    def done_page(self):
        self.done_status = page("All Set", "", icon="io.github.Gnopilot", child=pill("Done", self.finish))
        return self.done_status

    # Navigation

    @property
    def index(self):
        return round(self.carousel.get_position())

    def go(self, index, animate=True):
        index = max(0, min(DONE, index))
        if self.index == PROJECTS != index:
            self.save_folders()
        if index == TRY:
            self.show_try()
        if index == DONE:
            label = binding_label(self.applied or self.binding)
            self.done_status.set_description(f"Press {label} whenever you need it")
        self.carousel.scroll_to(self.carousel.get_nth_page(index), animate)
        self.back.set_visible(0 < index < DONE and not self.installing)
        self.forward.set_visible(0 < index < DONE)
        self.forward.set_sensitive(not self.installing)

    def next(self):
        index = self.index
        if index == SHORTCUT and not self.apply_shortcut():
            return
        if index == EXTRAS and self.voice.get_active() and not voice_installed():
            self.install_voice()
            return
        self.go(index + 1)

    def key(self, _controller, keyval, _keycode, state):
        if state & Gtk.accelerator_get_default_mod_mask():
            return False
        if keyval in (Gdk.KEY_Right, Gdk.KEY_Page_Down) and self.forward.get_visible() and not self.installing:
            self.next()
            return True
        if keyval in (Gdk.KEY_Left, Gdk.KEY_Page_Up) and self.back.get_visible():
            self.go(self.index - 1)
            return True
        return False

    # Shortcut

    def preset_toggled(self, check, accel):
        if check.get_active():
            self.binding = accel

    def recorded(self, accel):
        self.custom = self.binding = accel
        self.custom_label.set_label(binding_label(accel))
        self.custom_check.set_active(True)

    def apply_shortcut(self):
        if self.applied == self.binding:
            return True
        try:
            apply_toggle(self.binding)
        except (ValueError, GLib.Error) as error:
            self.toasts.add_toast(Adw.Toast(title=str(error), use_markup=False))
            return False
        self.applied = self.binding
        return True

    def show_try(self):
        self.tried = False
        label = binding_label(self.applied or self.binding)
        self.try_title.set_label("Try It")
        self.try_text.set_label(f"Press {label}")
        self.try_keys.remove_css_class("success")
        while child := self.try_keys.get_first_child():
            self.try_keys.remove(child)
        self.try_keys.append(Adw.ShortcutLabel(accelerator=self.applied or self.binding)
                             if label != "Copilot" else Gtk.Label(label="Copilot", css_classes=["title-3"]))

    def shortcut_pressed(self):
        """The GNOME shortcut reached the app while the welcome is open."""
        if self.index == TRY and not self.tried:
            self.tried = True
            self.try_title.set_label("It Works")
            self.try_text.set_label("Gnopilot will open from any app")
            self.try_keys.add_css_class("success")
            self.try_pip.perk()
        self.present()

    # Projects

    def toast(self, title):
        self.toasts.add_toast(Adw.Toast(title=title, use_markup=False))

    def folder_row(self, path, active, status=None):
        """One folder to choose, above the button that adds another."""
        check = Gtk.CheckButton(active=active, valign=Gtk.Align.CENTER)
        row = Adw.ActionRow(title=shorten_home(path), subtitle=status or "", activatable_widget=check,
                            title_lines=1, tooltip_text=path, use_markup=False)
        row.add_prefix(check)
        check.connect("toggled", self.folder_toggled)
        self.folder_list.insert(row, len(self.folders))
        self.folders[path] = check
        if status is None:
            background(lambda: folder_status(path), row.set_subtitle, lambda _error: None)
        return row

    def folder_toggled(self, *_):
        self.folders_touched = True

    def find_projects(self):
        def suggest():
            from .projects import suggest_folders
            return suggest_folders()
        background(suggest, self.show_suggestions, lambda _error: self.show_suggestions([]))

    def show_suggestions(self, found):
        if self.closed:
            return
        self.folder_list.remove(self.folder_loading)
        # Saved or hand-picked folders are a decision already; otherwise preselect the clear winners.
        decided = self.folders_touched or bool(self.folders)
        best = max((count for _, count in found), default=0)
        for path, count in found[:MAX_SUGGESTIONS]:
            name = os.path.normpath(path)
            if name in self.folders:
                continue
            inside = any(check.get_active() and Path(other) in Path(name).parents
                         for other, check in self.folders.items())
            self.folder_row(name, not decided and not inside and count >= max(2, best / 4), count_text(count))
        self.folders_ready = True

    def add_folder(self, path):
        self.folders_touched = True
        if path in self.folders:
            self.folders[path].set_active(True)
            self.toast("This folder is already in the list")
            return
        self.folder_row(path, True)

    def save_folders(self):
        """Keep the choice on leaving the page. Leaving before the search ends decides nothing."""
        if not (self.folders_ready or self.folders_touched):
            return
        general = self.app.settings.general
        chosen = [path for path, check in self.folders.items() if check.get_active()]
        if chosen == general.project_folders:
            return
        general.project_folders = chosen
        try:
            self.app.settings.save(self.app.preferences_path)
        except OSError:
            self.toast("Could not save your project folders")
        if hasattr(self.app, "projects_changed"):
            self.app.projects_changed()

    def closing(self, *_):
        self.closed = True
        if self.index == PROJECTS and self.folders_touched:
            self.save_folders()
        return False

    # Agents and extras

    def install_agent(self, _button, driver):
        argv = terminal_wrap(driver.install)
        command = shlex.join(driver.install)
        try:
            if not argv:
                raise OSError
            spawn_reaped(argv, env=driver.environment(), cwd=Path.home())
        except OSError:
            self.get_clipboard().set(command)
            self.toasts.add_toast(Adw.Toast(title=f"Command copied: {command}", use_markup=False))
            return
        self.toasts.add_toast(Adw.Toast(title="Installing in Terminal. Reopen this tour with --welcome after.",
                                        use_markup=False))

    def autostart_toggled(self, row, _):
        try:
            set_autostart(row.get_active())
        except OSError as error:
            self.toasts.add_toast(Adw.Toast(title=f"Could not change autostart: {error.strerror}", use_markup=False))

    def install_voice(self):
        self.installing = True
        self.voice.set_sensitive(False)
        self.progress.set_visible(True)
        self.progress_label.set_visible(True)
        self.pulse = GLib.timeout_add(120, lambda: self.progress.pulse() or True)
        self.go(EXTRAS, animate=False)
        self.run_steps(voice_install_steps(data_dir() / "voice"))

    def run_steps(self, steps):
        if not steps:
            return self.voice_finished(True)
        title, argv = steps[0]
        self.progress_label.set_label(title + "…")
        try:
            process = Gio.Subprocess.new(argv, Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE)
        except GLib.Error:
            return self.voice_finished(False)
        process.wait_check_async(None, self.step_done, steps[1:])

    def step_done(self, process, result, rest):
        try:
            process.wait_check_finish(result)
        except GLib.Error:
            return self.voice_finished(False)
        self.run_steps(rest)

    def voice_finished(self, ok):
        GLib.source_remove(self.pulse)
        self.installing = False
        self.progress.set_visible(False)
        self.progress_label.set_visible(False)
        if ok:
            self.voice.set_subtitle("Installed")
            self.go(DONE)
        else:
            self.voice.set_active(False)
            self.voice.set_sensitive(True)
            self.toasts.add_toast(Adw.Toast(title="Voice setup failed. Check your connection and try again.",
                                            use_markup=False))
            self.go(EXTRAS, animate=False)

    def finish(self):
        self.closed = True
        self.app.welcome_finished(self.agent)
        self.destroy()
