"""Desktop agent selection and setup. Agents handle all credential entry."""
from pathlib import Path
import shlex
import shutil
import subprocess
import threading

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from agents import DRIVERS, driver_name, environment
from backend import Hermes
import doctor


def terminal_command(driver, extra_args=None):
    command = driver.resolve()
    args = tuple(extra_args) if extra_args is not None else driver.login
    if not command or not args:
        return []
    return terminal_wrap((*command, *args))


def terminal_wrap(argv):
    for binary, separator in (("ptyxis", "--"), ("gnome-terminal", "--"), ("xdg-terminal-exec", None)):
        path = shutil.which(binary)
        if path:
            return [path, *([separator] if separator else []), *argv]
    return []


def spawn_reaped(argv, env=None, cwd=None):
    proc = subprocess.Popen(argv, env=env, cwd=cwd)
    threading.Thread(target=proc.wait, daemon=True).start()
    return proc


class Onboarding:
    def init_agents(self):
        self.agent_dialog = None
        self.visual_bridge = None
        self.local_only = self.get_setting("local-only", False)
        try:
            default = self.config.get_string("settings", "agent")
        except GLib.Error:
            default = "hermes"
        if default in ("hermes", "agy") and default != self.backend.instance_id and not self.backend.command:
            self.backend = self.make_backend(default)
        self.backend.terminal = bool(terminal_command(self.backend.driver))

    def make_backend(self, agent):
        return Hermes(self.event, driver=agent, terminal=bool(terminal_command(DRIVERS[agent])))

    def persist_agent(self):
        self.config.set_boolean("settings", "local-only", self.local_only)
        self.config.set_string("settings", "agent", self.backend.instance_id)
        try:
            self.preferences_path.parent.mkdir(parents=True, exist_ok=True)
            self.config.save_to_file(str(self.preferences_path))
        except (OSError, GLib.Error):
            self.notice("Could not save the agent preference. It applies to this session only.")

    def select_agent(self, agent, restoring=False):
        if self.navigation_blocked("switching agents"):
            return False
        if agent not in ("hermes", "agy", "local"):
            if restoring:
                self.offer_action(f"{driver_name(agent)} is no longer available. Start a new chat to continue.",
                                  "Start new chat", self.new_chat)
            else:
                self.notice("This agent is unavailable. Choose another agent to start a new chat.")
            return False
        local = agent == "local"
        if local == self.local_only and (local or agent == self.backend.instance_id):
            return True
        backend = self.backend if local else self.make_backend(agent)
        if not local and backend.unavailable:
            if restoring:
                self.offer_action(f"{backend.driver.name} is not installed. Reinstall it or start a new chat.",
                                  "Start new chat", self.new_chat)
            else:
                self.notice(f"Install {backend.driver.name} and retry. Your draft is unchanged.")
            return False
        snapshot = self.draft_snapshot()
        self.backend.close()
        self.backend = backend
        self.local_only = local
        if not restoring:
            self.reset()
            text, cursor, bound, items = snapshot
            self.items[:] = items
            self.draw_chips()
            self.fill(text)
            self.buffer.select_range(self.buffer.get_iter_at_offset(cursor),
                                     self.buffer.get_iter_at_offset(bound))
            self.persist_agent()
            if not local:
                self.backend.warm()
        self.update_agent_button()
        self.update_pip()
        return True

    def build_agent_button(self):
        self.agent_button = Gtk.Button(css_classes=["flat"], valign=Gtk.Align.CENTER)
        self.agent_label = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, max_width_chars=14)
        self.agent_button.set_child(self.agent_label)
        self.agent_button.connect("clicked", lambda *_: self.show_setup())
        self.update_agent_button()
        return self.agent_button

    def update_agent_button(self):
        backend = self.backend
        if self.local_only or backend.unavailable:
            title = "Set up"
        elif backend.status.auth == "unauthenticated":
            title = "Sign in"
        else:
            title = backend.driver.name
            if backend.model:
                title += " · " + backend.status.models.get(backend.model, backend.model)
        self.agent_label.set_label(title)
        self.agent_button.set_tooltip_text(f"{title} · Agents and models")
        self.agent_button.update_property([Gtk.AccessibleProperty.LABEL], [f"{title}, agents and models"])

    def show_setup(self):
        if self.agent_dialog or self.navigation_blocked("opening setup"):
            return
        if not self.app_mode:
            self.set_app_mode(True)
        dialog = self.agent_dialog = Adw.PreferencesDialog(title="Agents and models",
                                                          content_width=520, content_height=560)
        self.open_modal(dialog)
        page = Adw.PreferencesPage(title="Setup")
        dialog.add(page)
        checks = doctor.report().get("checks", [])
        if checks:
            dep_group = Adw.PreferencesGroup(title="System dependencies")
            page.add(dep_group)
            for code in checks:
                dep_group.add(Adw.ActionRow(
                    title=code.replace("_", " ").capitalize(),
                    subtitle=doctor.FIXES.get(code, "Check your installation."),
                    use_markup=False,
                ))
        devices = Adw.PreferencesGroup(title="Choose an agent",
            description="Switching starts a new chat and keeps your draft here until you send it.")
        page.add(devices)
        for key in ("hermes", "agy", "local"):
            driver = DRIVERS.get(key)
            current = self.local_only if not driver else not self.local_only and key == self.backend.instance_id
            available = not driver or bool(driver.resolve()) or (current and bool(self.backend.command))
            subtitle = ("Capture, find files and calculate without an agent" if not driver else
                        "Installed" if available else (
                            driver.install_hint or f"Install {driver.name} using its official instructions, then retry."))
            row = Adw.ActionRow(title=driver.name if driver else "Use local actions", subtitle=subtitle,
                                use_markup=False)
            devices.add(row)
            if driver and not available and driver.install:
                show_cmd = Gtk.Button(label="Show command", valign=Gtk.Align.CENTER, css_classes=["flat"])
                show_cmd.connect("clicked", self.show_install_command, driver)
                row.add_suffix(show_cmd)
                install_btn = Gtk.Button(label="Install", valign=Gtk.Align.CENTER)
                install_btn.connect("clicked", self.run_install_command, driver)
                row.add_suffix(install_btn)
            button = Gtk.Button(label="Selected" if current and available else "Use" if available else "Retry",
                                valign=Gtk.Align.CENTER, sensitive=not (current and available))
            button.connect("clicked", self.choose_agent, key)
            row.add_suffix(button)
            row.set_activatable_widget(button)
        if not self.local_only:
            self.agent_options(page)
        dialog.connect("closed", self.setup_closed)
        dialog.present(self.window)

    def show_install_command(self, _, driver):
        cmd = shlex.join(driver.install)
        if self.agent_dialog:
            self.window.get_clipboard().set(cmd)
            self.agent_dialog.add_toast(Adw.Toast(title=f"Command copied: {cmd}"))

    def run_install_command(self, _, driver):
        if not driver.install:
            return
        argv = terminal_wrap(driver.install)
        if not argv:
            if self.agent_dialog:
                self.agent_dialog.add_toast(Adw.Toast(title="No terminal found. Run: " + shlex.join(driver.install)))
            return
        try:
            spawn_reaped(argv, env=environment(), cwd=Path.home())
        except OSError:
            if self.agent_dialog:
                self.agent_dialog.add_toast(Adw.Toast(title="Cannot start Terminal. Run: " + shlex.join(driver.install)))
            return
        if self.agent_dialog:
            self.agent_dialog.add_toast(Adw.Toast(title="Install started in Terminal. Choose Retry when finished."))

    def setup_closed(self, dialog):
        self.agent_dialog = None
        self.dialog_closed(dialog)

    def choose_agent(self, _, key):
        if key != "local" and not DRIVERS[key].resolve():
            self.agent_dialog.add_toast(Adw.Toast(title="CLI still missing. Check installation and PATH."))
            return
        if key == self.backend.instance_id and not self.local_only:
            self.backend.warm()
        elif not self.select_agent(key):
            return
        self.agent_dialog.close()

    def agent_options(self, page):
        backend = self.backend
        status = backend.status
        group = Adw.PreferencesGroup(title=backend.driver.name,
            description="Sign in through the agent. Credentials stay with its CLI.")
        page.add(group)

        def option(title, subtitle, action=None):
            row = Adw.ActionRow(title=title, subtitle=subtitle, use_markup=False)
            if action:
                row.set_activatable(True)
                row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
                row.connect("activated", lambda *_: action())
            group.add(row)

        def completed(kind, detail):
            self.update_agent_button()
            update_auth_row()
            message = detail if kind == "error" else "Agent updated"
            if self.agent_dialog:
                self.agent_dialog.add_toast(Adw.Toast(title=message))
            else:
                self.notice(message)

        auth_status_row = Adw.ActionRow(title="Signing in…", subtitle="Continue in the agent’s browser or cancel.",
                                        visible=backend.pending == "authenticate", use_markup=False)
        cancel_btn = Gtk.Button(label="Cancel", valign=Gtk.Align.CENTER)
        cancel_btn.connect("clicked", lambda *_: backend.cancel_auth())
        auth_status_row.add_suffix(cancel_btn)
        group.add(auth_status_row)

        def update_auth_row():
            auth_status_row.set_visible(backend.pending == "authenticate")

        def auth(method):
            if not backend.authenticate(method, completed):
                completed("error", "Sign-in unavailable. Retry when the agent is ready.")
            else:
                update_auth_row()

        terminal_shown = False
        for method in status.auth_methods:
            mtype = method.get("type", "agent")
            if mtype == "agent":
                option("Sign in with " + str(method.get("name") or method["id"]),
                       "Continue in the agent’s browser", lambda m=method["id"]: auth(m))
            elif mtype == "terminal":
                raw_args = method.get("args")
                args = tuple(a for a in raw_args if isinstance(a, str)) if isinstance(raw_args, list) else backend.driver.login
                if args:
                    terminal_shown = True
                    command = shlex.join((*backend.driver.command, *args))
                    option("Sign in using Terminal", command,
                           (lambda a=args: self.open_login(a)) if terminal_command(backend.driver, args) else None)
            elif mtype == "env_var":
                option("Credential fields unavailable", "Configure credentials directly in the CLI.")
        if backend.driver.login and not terminal_shown:
            command = shlex.join((*backend.driver.command, *backend.driver.login))
            option("Sign in using Terminal", command,
                   (lambda: self.open_login(backend.driver.login)) if terminal_command(backend.driver) else None)
        if not status.models:
            option("Agent default", "Model choices appear when the agent provides them during a chat.")
        for key, title in status.models.items():
            def change(model=key):
                if backend.set_model(model, completed):
                    self.agent_dialog.close()
                else:
                    completed("error", "This model is no longer available.")
            option(title, "Current model" if key == backend.model else "Use in this chat",
                   None if key == backend.model else change)
        cwd_label = backend.selected_cwd or "Scratch space (default)"
        cwd_row = Adw.ActionRow(title="Working folder for new chats", subtitle=cwd_label, use_markup=False)
        choose_dir = Gtk.Button(label="Choose…", valign=Gtk.Align.CENTER, sensitive=not backend.session)
        choose_dir.connect("clicked", lambda *_: self.choose_working_dir(cwd_row))
        cwd_row.add_suffix(choose_dir)
        if backend.selected_cwd and not backend.session:
            reset_dir = Gtk.Button(label="Reset", valign=Gtk.Align.CENTER, css_classes=["flat"])
            reset_dir.connect("clicked", lambda *_: (backend.set_cwd(None), cwd_row.set_subtitle("Scratch space (default)")))
            cwd_row.add_suffix(reset_dir)
        group.add(cwd_row)
        option("Retry connection", "Check the CLI after installation or sign-in.", self.retry_agent)

    def choose_working_dir(self, row):
        dialog = Gtk.FileDialog(title="Choose working folder")
        def picked(dlg, result):
            try:
                folder = dlg.select_folder_finish(result)
                path = folder.get_path() if folder else None
                if path:
                    self.backend.set_cwd(path)
                    row.set_subtitle(self.backend.selected_cwd)
            except GLib.Error:
                pass
        dialog.select_folder(self.window, None, picked)

    def retry_agent(self):
        if self.backend.session:
            if self.agent_dialog:
                self.agent_dialog.add_toast(Adw.Toast(title="Start a new chat before reconnecting."))
            return
        self.backend.close()
        self.backend.warm()
        self.update_agent_button()
        self.agent_dialog.close()

    def open_login(self, extra_args=None):
        if self.backend.session:
            self.agent_dialog.add_toast(Adw.Toast(title="Start a new chat before terminal sign-in."))
            return
        argv = terminal_command(self.backend.driver, extra_args)
        if not argv:
            return
        self.backend.close()
        try:
            spawn_reaped(argv, env=environment(), cwd=Path.home())
        except OSError:
            self.agent_dialog.add_toast(Adw.Toast(title="Cannot start Terminal. Run the command shown."))
            return
        self.agent_dialog.add_toast(Adw.Toast(title="After signing in, choose Retry connection."))
