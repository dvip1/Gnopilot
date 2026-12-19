"""Desktop agent selection and setup. Agents handle all credential entry."""
from pathlib import Path
import shlex
import shutil
import subprocess
import threading

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from agents import DRIVERS, auth_method_kind, driver_name, environment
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


# Per-agent chat preferences, saved under [agent:<id>] and applied when a chat starts.
PREFERENCES = (("model", "Model"), ("thought_level", "Thinking"), ("mode", "Mode"))


def spawn_reaped(argv, env=None, cwd=None):
    proc = subprocess.Popen(argv, env=env, cwd=cwd)
    threading.Thread(target=proc.wait, daemon=True).start()
    return proc


class Onboarding:
    def init_agents(self):
        self.agent_dialog = None
        self.visual_bridge = None
        self.auth_link = None
        self._auth_row = None
        self.local_only = self.get_setting("local-only", False)
        try:
            default = self.config.get_string("settings", "agent")
        except GLib.Error:
            default = "hermes"
        if default in ("hermes", "agy") and default != self.backend.instance_id and not self.backend.command:
            self.backend = self.make_backend(default)
        self.backend.terminal = bool(terminal_command(self.backend.driver))
        self.backend.preferred_config = self.agent_preferences(self.backend.instance_id)

    def make_backend(self, agent):
        backend = Hermes(self.event, driver=agent, terminal=bool(terminal_command(DRIVERS[agent])))
        backend.preferred_config = self.agent_preferences(agent)
        return backend

    def agent_preferences(self, agent):
        prefs = {}
        for key, _ in PREFERENCES:
            try:
                value = self.config.get_string(f"agent:{agent}", key)
            except GLib.Error:
                continue
            if value:
                prefs[key] = value
        return prefs

    def save_preference(self, category, value):
        """Remember a chat setting for this agent; it applies to every new chat."""
        self.backend.preferred_config[category] = value
        self.config.set_string(f"agent:{self.backend.instance_id}", category, value)
        self.save_config("Could not save this setting. It applies to this session only.")

    def save_config(self, failure):
        try:
            self.preferences_path.parent.mkdir(parents=True, exist_ok=True)
            self.config.save_to_file(str(self.preferences_path))
        except (OSError, GLib.Error):
            self.notice(failure)

    def persist_agent(self):
        self.config.set_boolean("settings", "local-only", self.local_only)
        self.config.set_string("settings", "agent", self.backend.instance_id)
        self.save_config("Could not save the agent preference. It applies to this session only.")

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
        self.auth_link = None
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
                # Warming reports "ready", which imports this agent's chats into the sidebar.
                self.backend.warm()
        self.update_agent_button()
        self.update_pip()
        return True

    def import_agent_chats(self):
        """List a newly selected agent's chats once it is ready, so the sidebar shows them at once."""
        backend = self.backend
        if (self.local_only or self.busy or backend.instance_id in self.imported
                or getattr(backend, "chats_requested", False) or not backend.status.can_list):
            return
        backend.chats_requested = True
        self.load_sessions()

    # The composer's agent pill

    def build_agent_button(self):
        content = Gtk.Box(spacing=4)
        self.agent_label = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, max_width_chars=22)
        content.append(self.agent_label)
        content.append(Gtk.Image(icon_name="pan-down-symbolic", pixel_size=12))
        self.agent_button = Gtk.Button(child=content, css_classes=["flat", "agent-pill"],
                                       valign=Gtk.Align.CENTER, focus_on_click=False)
        self.agent_button.connect("clicked", lambda *_: self.show_setup())
        self.update_agent_button()
        return self.agent_button

    def update_agent_button(self):
        backend = self.backend
        status = backend.status
        details = []
        if self.local_only or backend.unavailable:
            title = "Set up"
            details.append("Choose an agent")
        elif status.auth == "unauthenticated":
            title = "Sign in"
            details.append(f"Sign in to {backend.driver.name}")
        else:
            # The pill names what changes answers most: the model, else the agent.
            model = status.models.get(backend.model, backend.model) if backend.model else ""
            title = model or backend.driver.name
            details.append(backend.driver.name)
            if model:
                details.append(model)
            if status.thought_level:
                details.append("Thinking: " + status.thought_levels.get(status.thought_level, status.thought_level))
            if status.mode:
                details.append("Mode: " + status.modes.get(status.mode, status.mode))
        self.agent_label.set_label(title)
        summary = " · ".join(details)
        self.agent_button.set_tooltip_text(f"{summary}\nAgents and models")
        self.agent_button.update_property([Gtk.AccessibleProperty.LABEL], [f"{summary}. Agents and models"])

    # Sign-in links printed by the agent

    def show_auth_link(self, url):
        self.auth_link = url
        if self.agent_dialog:
            if self._auth_row:
                self._auth_row.set_subtitle("Open the sign-in link to continue in your browser.")
                self._auth_link_button.set_visible(True)
            toast = Adw.Toast(title="Sign-in link ready", button_label="Open", timeout=0)
            toast.connect("button-clicked", lambda *_: self.open_link(url))
            self.agent_dialog.add_toast(toast)
        else:
            self.offer_action("Finish signing in to the agent in your browser.", "Open sign-in link",
                              lambda: self.open_link(url))

    def open_link(self, url):
        def launched(launcher, result):
            try:
                launcher.launch_finish(result)
            except GLib.Error as exc:
                self.window.get_clipboard().set(url)
                self.notice(f"Could not open the browser ({exc.message}). Link copied.")
        Gtk.UriLauncher.new(url).launch(self.window, None, launched)

    # Setup dialog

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
        agents = Adw.PreferencesGroup(title="Agent",
                                      description="Switching starts a new chat. Your draft stays.")
        page.add(agents)
        for key in ("hermes", "agy", "local"):
            agents.add(self.agent_row(key))
        if not self.local_only:
            self.agent_options(page)
        dialog.connect("closed", self.setup_closed)
        dialog.present(self.window)

    def agent_row(self, key):
        driver = DRIVERS.get(key)
        current = self.local_only if not driver else not self.local_only and key == self.backend.instance_id
        available = not driver or bool(driver.resolve()) or (current and bool(self.backend.command))
        if not driver:
            subtitle = "Capture, find files and calculate without an agent"
        elif available:
            subtitle = "In use" if current else "Installed"
        else:
            subtitle = driver.install_hint or f"Install {driver.name} using its official instructions, then retry."
        row = Adw.ActionRow(title=driver.name if driver else "Local actions only", subtitle=subtitle,
                            use_markup=False)
        if current and available:
            row.add_suffix(Gtk.Image(icon_name="object-select-symbolic", css_classes=["accent"],
                                     tooltip_text="In use"))
            return row
        if driver and not available and driver.install:
            show_cmd = Gtk.Button(label="Show command", valign=Gtk.Align.CENTER, css_classes=["flat"])
            show_cmd.connect("clicked", self.show_install_command, driver)
            row.add_suffix(show_cmd)
            install_btn = Gtk.Button(label="Install", valign=Gtk.Align.CENTER)
            install_btn.connect("clicked", self.run_install_command, driver)
            row.add_suffix(install_btn)
        button = Gtk.Button(label="Use" if available else "Retry", valign=Gtk.Align.CENTER)
        button.connect("clicked", self.choose_agent, key)
        row.add_suffix(button)
        row.set_activatable_widget(button)
        return row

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
        self.agent_dialog = self._auth_row = None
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

        def completed(kind, detail):
            self.update_agent_button()
            update_auth_row()
            if kind == "error":
                message = detail
            elif backend.status.auth == "unauthenticated":
                message = "Signed out"
            else:
                message = "Agent updated"
            if self.agent_dialog:
                self.agent_dialog.add_toast(Adw.Toast(title=message))
            else:
                self.notice(message)

        # Chat settings: what the agent advertises for this chat, remembered for new chats.
        chat = Adw.PreferencesGroup(title=backend.driver.name)
        if status.models or status.thought_levels or status.modes:
            chat.set_description("Changes apply now and to new chats.")
        page.add(chat)
        saved = backend.preferred_config
        if status.models:
            current = backend.model
            if "model" in status.config_options:
                current = status.config_options["model"]["current"] or current
            chat.add(self.choice_row("model", "Model", status.models, current))
        else:
            hint = "Choices appear once a chat starts."
            if saved.get("model"):
                hint = f"Saved choice: {saved['model']}. " + hint
            chat.add(Adw.ActionRow(title="Agent default", subtitle=hint, use_markup=False))
        if status.thought_levels:
            chat.add(self.choice_row("thought_level", "Thinking", status.thought_levels, status.thought_level))
        if status.modes:
            chat.add(self.choice_row("mode", "Mode", status.modes, status.mode))
        cwd_row = Adw.ActionRow(title="Working folder", use_markup=False,
                                subtitle=backend.selected_cwd or "Scratch space (default)")
        choose_dir = Gtk.Button(label="Choose…", valign=Gtk.Align.CENTER, sensitive=not backend.session)
        choose_dir.connect("clicked", lambda *_: self.choose_working_dir(cwd_row))
        cwd_row.add_suffix(choose_dir)
        if backend.selected_cwd and not backend.session:
            reset_dir = Gtk.Button(label="Reset", valign=Gtk.Align.CENTER, css_classes=["flat"])
            reset_dir.connect("clicked", lambda *_: (backend.set_cwd(None), cwd_row.set_subtitle("Scratch space (default)")))
            cwd_row.add_suffix(reset_dir)
        chat.add(cwd_row)

        # Account: the agent's CLI keeps every credential.
        account = Adw.PreferencesGroup(title="Account")
        page.add(account)
        signed_out = status.auth == "unauthenticated"
        auth_status_row = Adw.ActionRow(title="Signing in…", subtitle="Continue in your browser, or cancel.",
                                        visible=backend.pending == "authenticate", use_markup=False)
        link_btn = Gtk.Button(label="Open link", valign=Gtk.Align.CENTER, visible=bool(self.auth_link))
        link_btn.connect("clicked", lambda *_: self.auth_link and self.open_link(self.auth_link))
        auth_status_row.add_suffix(link_btn)
        cancel_btn = Gtk.Button(label="Cancel", valign=Gtk.Align.CENTER, css_classes=["flat"])
        cancel_btn.connect("clicked", lambda *_: (backend.cancel_auth(), update_auth_row()))
        auth_status_row.add_suffix(cancel_btn)
        account.add(auth_status_row)
        self._auth_row, self._auth_link_button = auth_status_row, link_btn

        def update_auth_row():
            signing_in = backend.pending == "authenticate"
            auth_status_row.set_visible(signing_in)
            link_btn.set_visible(signing_in and bool(self.auth_link))

        def auth(method):
            self.auth_link = None
            if not backend.authenticate(method, completed):
                completed("error", "Sign-in unavailable. Retry when the agent is ready.")
            else:
                update_auth_row()

        sign_in = Adw.ExpanderRow(title="Sign in" if signed_out else "Sign-in options",
                                  subtitle="Credentials stay with the agent’s CLI.",
                                  expanded=signed_out, use_markup=False)

        def option(title, subtitle, action=None):
            row = Adw.ActionRow(title=title, subtitle=subtitle, use_markup=False)
            if action:
                row.set_activatable(True)
                row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
                row.connect("activated", lambda *_: action())
            sign_in.add_row(row)

        terminal_shown = False
        cli_only = []
        for method in status.auth_methods:
            kind = auth_method_kind(method)
            name = str(method.get("name") or method["id"])
            if kind == "agent":
                option("Sign in with " + name, "Continue in your browser", lambda m=method["id"]: auth(m))
            elif kind == "terminal":
                raw_args = method.get("args")
                args = tuple(a for a in raw_args if isinstance(a, str)) if isinstance(raw_args, list) else backend.driver.login
                if args:
                    terminal_shown = True
                    command = shlex.join((*backend.driver.command, *args))
                    option("Sign in using Terminal", command,
                           (lambda a=args: self.open_login(a)) if terminal_command(backend.driver, args) else None)
            else:
                cli_only.append(name)
        if backend.driver.login and not terminal_shown:
            command = shlex.join((*backend.driver.command, *backend.driver.login))
            option("Sign in using Terminal", command,
                   (lambda: self.open_login(backend.driver.login)) if terminal_command(backend.driver) else None)
        if cli_only:
            # API keys and cloud projects are read from the agent's environment, never typed here.
            option("Credential fields unavailable",
                   f"Set up {', '.join(cli_only)} in the {backend.driver.name} CLI, then retry.")
        account.add(sign_in)
        retry = Adw.ActionRow(title="Retry connection", subtitle="After installing or signing in.",
                              use_markup=False, activatable=True)
        retry.add_suffix(Gtk.Image(icon_name="view-refresh-symbolic"))
        retry.connect("activated", lambda *_: self.retry_agent())
        account.add(retry)
        if status.can_logout and not signed_out:
            sign_out = Adw.ButtonRow(title=f"Sign out of {backend.driver.name}", use_markup=False)
            sign_out.add_css_class("destructive-action")
            sign_out.connect("activated", lambda *_: self.sign_out(completed))
            account.add(sign_out)

    def choice_row(self, category, title, options, current):
        """A compact picker for one agent setting. A change applies now and is saved for new chats."""
        keys = list(options)
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new([options[k] for k in keys]),
                           use_subtitle=False)
        if current in keys:
            row.set_selected(keys.index(current))
        chosen = [current]

        def applied(kind, detail):
            # The row already shows the choice; only a failure needs words.
            self.update_agent_button()
            if kind == "error":
                if self.agent_dialog:
                    self.agent_dialog.add_toast(Adw.Toast(title=detail or "The agent rejected this setting."))
                else:
                    self.notice(detail or "The agent rejected this setting.")

        def changed(*_):
            index = row.get_selected()
            value = keys[index] if 0 <= index < len(keys) else None
            if value is None or value == chosen[0]:
                return
            backend = self.backend
            if category == "model":
                started = backend.set_model(value, applied)
            else:
                started = backend.set_config_option(category, value, applied)
            if not started:
                if chosen[0] in keys:
                    row.set_selected(keys.index(chosen[0]))
                self.agent_dialog.add_toast(Adw.Toast(title="Wait for the agent to finish, then try again."))
                return
            chosen[0] = value
            self.save_preference(category, value)

        row.connect("notify::selected", changed)
        return row

    def sign_out(self, completed):
        if self.backend.session:
            self.agent_dialog.add_toast(Adw.Toast(title="Start a new chat before signing out."))
            return
        if not self.backend.logout(completed):
            completed("error", "Sign out unavailable. Retry when the agent is ready.")
            return
        if self.agent_dialog:
            self.agent_dialog.close()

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
