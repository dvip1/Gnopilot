"""First-run welcome, in the style of GNOME Tour: the launcher and its shortcut, agents, projects and extras.

Everything per-user that a system package can't do as root happens here: the global shortcut
(freeing a key of the desktop's own if needed), autostart, the Shell extension and Voice Typing.
Opened again with --welcome, it starts from what is set up now and changes only what is changed.
"""
import os
from pathlib import Path
import shlex

from gi.repository import Adw, Gdk, GLib, Gtk

from . import companion, desktops
from .agents import DRIVERS, PROVIDER_PREFIX
from .desktop import background
from .onboarding import spawn_reaped, terminal_wrap
from .previews import CHOICE_CSS, ModePreview, choice_grid
from .setup_ui import (CSS as SETUP_CSS, KeyRecorder, SnippetBox, announce, config_name, copy_button,
                       extension_text, find_uv, keycaps, voice_install, voice_installed)
from .shortcuts import KEY_CHOICES, binding_label, copilot_binding
from .spaces import shorten_home

HELLO, LAUNCHER, SHORTCUT, TRY, AGENTS, PROJECTS, EXTRAS, DONE = (
    "hello", "launcher", "shortcut", "try", "agents", "projects", "extras", "done")
STUCK_SECONDS = 8  # Then the test page says what to do if the key didn't arrive.
MAX_SUGGESTIONS = 6

CSS = """
.welcome-arrow { min-width: 48px; min-height: 48px; }
.welcome-list { min-width: 420px; }
.welcome-keys { padding: 8px; border-radius: 12px; transition: background 250ms; }
.welcome-keys.success { background: color-mix(in srgb, var(--success-bg-color) 30%, transparent); }
.welcome-list row.failed .subtitle { color: var(--error-color); opacity: 1; }
.welcome-note { min-height: 18px; }
"""
_css_installed = False


def install_css():
    global _css_installed
    if _css_installed:
        return
    provider = Gtk.CssProvider()
    provider.load_from_string(CSS + SETUP_CSS + CHOICE_CSS + companion.CSS)
    display = Gdk.Display.get_default()
    Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    Gtk.IconTheme.get_for_display(display).add_search_path(str(companion.ICONS))
    _css_installed = True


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


class Welcome(Adw.Window):
    def __init__(self, app):
        install_css()
        super().__init__(application=app, title="Welcome to Gnopilot", default_width=760, default_height=540)
        self.add_css_class("welcome")
        self.set_size_request(600, 400)  # Room for the arrows beside the lists.
        self.app = app
        self.desktop = desktops.current()
        self.launcher = app.settings.general.launcher
        self.config = self.desktop.shortcut_mode != "direct" and desktops.snippet("<Alt>space").kind == "config"
        self.applied = ""  # The shortcut that is set now, as far as we can tell.
        self.binding = "" if self.desktop.shortcut_mode == "direct" else "<Alt>space"
        self.custom = None
        self.chose_key = self.closed = self.busy = self.loading = False
        self.agent = app.settings.general.agent
        self.installing = False
        self.tried = False
        self.stuck_timer = None

        self.carousel = Adw.Carousel(interactive=False, allow_scroll_wheel=False, allow_mouse_drag=False,
                                     allow_long_swipes=False, hexpand=True, vexpand=True)
        self.pages = {name: build() for name, build in (
            (HELLO, self.welcome_page), (LAUNCHER, self.launcher_page), (SHORTCUT, self.shortcut_page),
            (TRY, self.try_page), (AGENTS, self.agents_page), (PROJECTS, self.projects_page),
            (EXTRAS, self.extras_page), (DONE, self.done_page))}
        self.page = HELLO
        self.sync_pages()

        self.back = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Previous", halign=Gtk.Align.START,
                               valign=Gtk.Align.CENTER, margin_start=24,
                               css_classes=["circular", "welcome-arrow"])
        self.back.connect("clicked", lambda *_: self.step(-1))
        self.forward = Gtk.Button(icon_name="go-next-symbolic", tooltip_text="Next", halign=Gtk.Align.END,
                                  valign=Gtk.Align.CENTER, margin_end=24,
                                  css_classes=["circular", "suggested-action", "welcome-arrow"])
        self.forward.update_property([Gtk.AccessibleProperty.LABEL], ["Next"])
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
        self.go(HELLO, animate=False)
        self.find_projects()
        self.load_keys()
        voice_install.listeners.append(self.voice_changed)

    # Pages

    def welcome_page(self):
        return page("Welcome to Gnopilot", "Your AI agents, together on your desktop", icon="io.github.Gnopilot",
                    child=pill("Get Started", lambda: self.step(1)))

    def launcher_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        box.append(choice_grid(((True, ModePreview(True), "Use the Launcher", "Expands when you need room"),
                                (False, ModePreview(False), "App Window Only", "Opens like any other app")),
                               self.launcher, self.choose_launcher))
        self.launcher_note = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, visible=False,
                                       css_classes=["error", "caption"])
        box.append(self.launcher_note)
        return page("Launcher", "A small window that opens over whatever you’re doing", child=box, compact=True)

    def shortcut_page(self):
        self.key_rows = {}  # Accelerator, "custom" or "" for no shortcut: (row, check, subtitle).
        if self.desktop.shortcut_mode == "direct":
            return self.direct_page()
        if self.config:
            box = SnippetBox(self.binding, self.manual_key)
            box.set_size_request(420, -1)
            box.set_halign(Gtk.Align.CENTER)
            return page("Shortcut", f"Add this to your {config_name(self.desktop)}", icon="input-keyboard-symbolic",
                        child=Adw.Clamp(child=box, maximum_size=420, unit=Adw.LengthUnit.PX), compact=True)
        command = desktops.snippet("<Alt>space").text
        listbox = boxed_list()
        row = Adw.ActionRow(title=command, use_markup=False, title_selectable=True, css_classes=["monospace"])
        row.add_suffix(copy_button(lambda: command))
        listbox.append(row)
        if self.desktop.settings_command:
            settings = Adw.ButtonRow(title="Open Keyboard Settings")
            settings.connect("activated", self.open_settings)
            listbox.append(settings)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, css_classes=["tight"])
        box.append(listbox)
        box.append(Gtk.Label(label="Or open the launcher from your apps", css_classes=["dim-label", "caption"]))
        return page("Shortcut", f"Give this command a key in {self.desktop.name}’s settings",
                    icon="input-keyboard-symbolic", child=Adw.Clamp(child=box, maximum_size=420, unit=Adw.LengthUnit.PX), compact=True)

    def direct_page(self):
        listbox = boxed_list()
        self.key_group = None
        for label, accel in KEY_CHOICES[:3]:
            self.key_row(listbox, label, accel or copilot_binding())
        self.custom_label = Gtk.Label(css_classes=["dim-label"])
        self.key_row(listbox, "Custom…", "custom").add_suffix(self.custom_label)
        self.key_row(listbox, "No Shortcut", "", "Open the launcher from your apps")
        # No icon here: the five rows need its room.
        return page("Shortcut", "Choose a key to show the launcher", child=listbox, compact=True)

    def key_row(self, listbox, title, key, subtitle=""):
        check = Gtk.CheckButton(group=self.key_group, valign=Gtk.Align.CENTER, can_target=key != "custom")
        self.key_group = self.key_group or check
        row = Adw.ActionRow(title=title, subtitle=subtitle, use_markup=False)
        row.add_prefix(check)
        if key == "custom":
            row.set_activatable(True)
            check.set_focusable(False)
            row.connect("activated", lambda *_: KeyRecorder(self.recorded, current=self.applied).present(self))
        else:
            row.set_activatable_widget(check)
            check.connect("toggled", self.key_toggled, key)
        listbox.append(row)
        self.key_rows[key] = [row, check, subtitle]
        return row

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
        self.try_hint = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, margin_top=18,
                                  css_classes=["dim-label", "caption", "welcome-note"])
        box.append(self.try_hint)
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
        self.folders_ready = self.folders_touched = False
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
                    child=Adw.Clamp(child=self.folder_list, maximum_size=420, unit=Adw.LengthUnit.PX), compact=True)

    def extras_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        listbox = boxed_list()
        self.extension = None
        if self.desktop.extension in ("available", "enabled"):
            self.extension = Adw.SwitchRow(title="Shell Extension", subtitle=extension_text(self.launcher),
                                           active=desktops.extension_enabled())
            self.extension.connect("notify::active", lambda row, _: desktops.set_extension(row.get_active()))
            listbox.append(self.extension)
        auto = Adw.SwitchRow(title="Run in Background", subtitle="Opens instantly",
                             active=desktops.autostart_path().is_file())
        auto.connect("notify::active", self.autostart_toggled)
        listbox.append(auto)
        has_voice = voice_installed()
        can_install = has_voice or bool(find_uv())
        self.voice = Adw.SwitchRow(title="Voice Typing", active=has_voice, sensitive=can_install and not has_voice and not voice_install.running,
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

    def route(self):
        """The pages to show. Without the launcher there is no key to choose, and without a key none to try."""
        testable = bool(self.binding) and (self.desktop.shortcut_mode == "direct" or self.config)
        keys = [SHORTCUT, *([TRY] if testable else [])] if self.launcher else []
        return [HELLO, LAUNCHER, *keys, AGENTS, PROJECTS, EXTRAS, DONE]

    def sync_pages(self):
        """Add and remove carousel pages to match route(). Only pages after the one on screen ever change."""
        route = self.route()
        for name, widget in self.pages.items():
            if widget.get_parent() is not None and name not in route:
                self.carousel.remove(widget)
        for index, name in enumerate(route):
            if self.pages[name].get_parent() is None:
                self.carousel.insert(self.pages[name], index)

    def step(self, by):
        route = self.route()
        self.go(route[max(0, min(len(route) - 1, route.index(self.page) + by))])

    def go(self, name, animate=True):
        if self.page == PROJECTS != name:
            self.save_folders()
        if self.stuck_timer:
            GLib.source_remove(self.stuck_timer)
            self.stuck_timer = None
        if name == TRY:
            self.show_try()
        if name == DONE:
            self.done_status.set_description(self.done_text())
        self.page = name
        self.carousel.scroll_to(self.pages[name], animate)
        self.sync_arrows()

    def sync_arrows(self):
        waiting = self.busy or self.installing
        between = self.page not in (HELLO, DONE)
        self.back.set_visible(between and not waiting)
        self.forward.set_visible(between)
        self.forward.set_sensitive(not waiting)

    def next(self):
        if self.busy or self.installing or self.page == SHORTCUT and self.loading:
            return
        if self.page == LAUNCHER and self.launcher != self.app.settings.general.launcher:
            return self.apply_launcher()
        changed = self.binding != self.applied and not desktops.same(self.binding, self.applied)
        if self.page == SHORTCUT and self.desktop.shortcut_mode == "direct" and changed:
            return self.apply_shortcut()
        if self.page == EXTRAS and self.voice.get_active() and not voice_installed():
            return self.install_voice()
        self.step(1)

    def key(self, _controller, keyval, _keycode, state):
        if state & Gtk.accelerator_get_default_mod_mask():
            return False
        if keyval in (Gdk.KEY_Right, Gdk.KEY_Page_Down) and self.forward.get_visible():
            self.next()
            return True
        if keyval in (Gdk.KEY_Left, Gdk.KEY_Page_Up) and self.back.get_visible():
            self.step(-1)
            return True
        return False

    def wait(self, text):
        """Hold the tour while the desktop changes a shortcut. KDE takes about a second."""
        self.busy = bool(text)
        if text:
            self.forward.set_child(Adw.Spinner(width_request=16, height_request=16, halign=Gtk.Align.CENTER,
                                               valign=Gtk.Align.CENTER))
            announce(self.forward, text)
        else:
            self.forward.set_icon_name("go-next-symbolic")
        self.sync_arrows()
        if not text:
            self.forward.grab_focus()  # It couldn't keep the focus while insensitive.

    # Launcher

    def choose_launcher(self, on):
        self.launcher = on
        self.launcher_note.set_visible(False)
        if self.extension is not None:
            self.extension.set_subtitle(extension_text(on))
        self.sync_pages()

    def apply_launcher(self):
        def done(result):
            if self.closed:
                return
            self.wait("")
            if self.launcher:
                self.load_keys()  # A shortcut that was there before is back.
            if result.ok:
                self.step(1)
                return
            # The choice is saved, so pressing Next again goes on.
            self.launcher_note.set_label(result.message)
            self.launcher_note.set_visible(True)
            announce(self, result.message)
        self.wait("Changing the shortcut…")
        self.app.set_launcher(self.launcher, done)

    # Shortcut

    def load_keys(self):
        """Find the shortcut that is set, and what uses the others. This can take a moment on KDE."""
        if self.desktop.shortcut_mode != "direct":
            return
        presets = [key for key in self.key_rows if key not in ("custom", "")]
        self.loading = True

        def look():
            return desktops.bindings().get("toggle", ""), {key: desktops.conflicts(key) for key in presets}

        def found(answer):
            if not self.closed:
                self.show_keys(*(answer if isinstance(answer, tuple) else ("", {})))
        desktops.run(look, found)

    def show_keys(self, current, conflicts):
        self.applied, self.loading = current, False
        free = {}
        for key, used in conflicts.items():
            blocked = next((name for name in used if name.blocking), None)
            mine = desktops.same(key, current)
            self.key_text(key, "Current shortcut" if mine else desktops.CONFLICT_WARNING.format(blocked) if blocked
                          else f"Replaces {used[0]}" if used else "")
            self.key_rows[key][0].set_sensitive(mine or blocked is None)
            if blocked is None:
                free[key] = not used
        if self.custom:
            self.key_text("custom", "Current shortcut" if desktops.same(self.custom, current) else "")
        if self.chose_key:
            return
        if current:
            preset = next((key for key in conflicts if desktops.same(key, current)), None)
            if preset is None:
                self.set_custom(current)
                self.key_text("custom", "Current shortcut")
            pick = preset or "custom"
        elif self.app.settings.general.welcomed:
            pick = ""  # Set up before without one, so that was the choice.
        else:
            # A key nothing needs, or else one the desktop can spare. Few keyboards have a Copilot key.
            usual = [key for key in free if binding_label(key) != "Copilot"]
            pick = next((key for key in usual if free[key]), usual[0] if usual else "")
        self.key_rows[pick][1].set_active(True)
        self.binding = self.custom if pick == "custom" else pick
        self.chose_key = False  # That was us, not the person.
        self.sync_pages()

    def key_text(self, key, text, failed=False):
        row = self.key_rows[key][0]
        row.set_subtitle(text)
        (row.add_css_class if failed else row.remove_css_class)("failed")
        if not failed:
            self.key_rows[key][2] = text

    def picked(self):
        return next((key for key, (_, check, _) in self.key_rows.items() if check.get_active()), None)

    def key_toggled(self, check, key):
        if check.get_active():
            self.choose_key(key)

    def choose_key(self, accel):
        self.chose_key = True
        self.binding = accel
        for key, (_, _, text) in self.key_rows.items():
            self.key_text(key, text)  # Clears an earlier failure.
        self.sync_pages()

    def set_custom(self, accel):
        self.custom = accel
        self.custom_label.set_label(binding_label(accel))

    def recorded(self, accel):
        preset = next((key for key in self.key_rows if key not in ("custom", "") and desktops.same(key, accel)), None)
        if preset:
            self.key_rows[preset][1].set_active(True)
            return
        self.set_custom(accel)
        self.key_text("custom", "Current shortcut" if desktops.same(accel, self.applied) else "")
        self.key_rows["custom"][1].set_active(True)
        self.choose_key(accel)

    def manual_key(self, accel):
        self.binding = accel

    def apply_shortcut(self):
        wanted = self.binding

        def done(result):
            if self.closed:
                return
            self.wait("")
            self.applied = result.accel
            if result.ok:
                self.load_keys()
                self.step(1)
                return
            self.key_text(self.picked(), result.message, failed=True)
            announce(self, result.message)
        self.wait("Setting the shortcut…" if wanted else "Removing the shortcut…")
        desktops.bind(wanted, done) if wanted else desktops.unbind(done)

    def open_settings(self, *_):
        try:
            spawn_reaped(self.desktop.settings_command)
        except OSError:
            self.toast("Could not open the keyboard settings")

    def show_try(self):
        self.tried = False
        self.try_title.set_label("Try It")
        self.try_text.set_label(f"Press {binding_label(self.binding)}")
        self.try_hint.set_label("")
        self.try_keys.remove_css_class("success")
        while child := self.try_keys.get_first_child():
            self.try_keys.remove(child)
        self.try_keys.append(keycaps(self.binding))

        def stuck():
            self.stuck_timer = None
            if not self.tried:
                self.try_hint.set_label("Nothing happened? " + self.try_advice())
                announce(self, self.try_hint.get_label())
            return GLib.SOURCE_REMOVE
        self.stuck_timer = GLib.timeout_add_seconds(STUCK_SECONDS, stuck)

    def try_advice(self):
        if not self.config:
            return "Go back and choose another key"
        file = desktops.snippet(self.binding).file
        name = {"config": self.desktop.name, "rc.xml": "labwc"}.get(file)
        return f"Reload {name} and press it again" if name else f"Save {file} and press it again"

    def shortcut_pressed(self):
        """The global shortcut reached the app while the welcome is open."""
        if self.page == TRY and not self.tried:
            self.tried = True
            self.try_title.set_label("It Works")
            self.try_text.set_label("The launcher will open from any app")
            self.try_hint.set_label("")
            self.try_keys.add_css_class("success")
            self.try_pip.perk()
            announce(self, "It works")
        self.present()

    def done_text(self):
        """How to open Gnopilot from now on."""
        if not self.launcher or TRY not in self.route():
            text = "Open it from your apps whenever you need it"
        elif self.config and not self.tried:
            text = f"Press {binding_label(self.binding)} once it’s in your {config_name(self.desktop)}"
        else:
            text = f"Press {binding_label(self.binding)} whenever you need it"
        if self.extension is not None and desktops.current().extension_pending:
            text += "\nSign out once to start the Shell extension"
        return text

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
        if self.page == PROJECTS and self.folders_touched:
            self.save_folders()
        self.stop()
        return False

    def stop(self):
        self.closed = True
        if self.stuck_timer:
            GLib.source_remove(self.stuck_timer)
            self.stuck_timer = None
        if self.voice_changed in voice_install.listeners:
            voice_install.listeners.remove(self.voice_changed)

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
            desktops.set_autostart(row.get_active())
        except OSError as error:
            self.toasts.add_toast(Adw.Toast(title=f"Could not change autostart: {error.strerror}", use_markup=False))

    def install_voice(self):
        self.installing = True
        voice_install.start()

    def voice_changed(self):
        running = voice_install.running
        self.progress_label.set_label(voice_install.step)
        self.progress.set_fraction(voice_install.fraction)
        for widget in (self.progress_label, self.progress):
            widget.set_visible(running)
        self.voice.set_sensitive(not running and not voice_installed())
        if running:
            announce(self, voice_install.step)
            self.sync_arrows()
            return
        waiting, self.installing = self.installing, False
        if voice_installed():
            self.voice.set_subtitle("Installed")
            if waiting:
                self.step(1)
        else:
            self.voice.set_active(False)
            self.toast("Voice setup failed. Check your connection and try again.")
        self.sync_arrows()

    def finish(self):
        self.stop()
        self.app.welcome_finished(self.agent)
        self.destroy()
