"""Desktop agent selection and setup. Agents handle all credential entry."""
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import threading
import time

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from .agents import (DRIVERS, PROVIDER_PREFIX, auth_method_kind, driver_icon, driver_name,
                     register_providers)
from .backend import Hermes
from .settings import AgentPrefs, write_private
from . import doctor
from .tabs import in_front


def terminal_command(driver, extra_args=None):
    command = driver.resolve_cli()
    args = tuple(extra_args) if extra_args is not None else driver.login
    if not command or not args:
        return []
    return terminal_wrap((*command, *args))


def terminal_wrap(argv):
    for binary, separator in (("ptyxis", "--"), ("gnome-terminal", "--"), ("xdg-terminal-exec", None),
                              ("konsole", "-e"), ("xfce4-terminal", "-x"), ("mate-terminal", "-x"),
                              ("cosmic-term", "--"), ("kgx", "--"), ("ghostty", "-e"), ("kitty", None),
                              ("alacritty", "-e"), ("foot", None), ("xterm", "-e")):
        path = shutil.which(binary)
        if path:
            return [path, *([separator] if separator else []), *argv]
    return []


# Per-agent chat preferences, saved under [agent:<id>] and applied when a chat starts.
PREFERENCES = (("model", "Model"), ("thought_level", "Thinking"), ("mode", "Mode"))
REFRESH_SECONDS = 3600
SEARCHABLE = 5  # Longer model lists get a search field.
PLURAL = {"model": "models", "thought_level": "thought_levels", "mode": "modes"}


def agent_catalog():
    """What the person can choose, in order: agent CLIs, API providers, then local actions only."""
    return {**{key: driver.name for key, driver in DRIVERS.items() if key != "fake"}, "local": "Local"}


def catalog_path():
    return Path(GLib.get_user_state_dir()) / "gnopilot" / "agent-catalog.json"


def clean_catalog(raw):
    """Keep only the choice names an agent advertised: string maps and current values."""
    if not isinstance(raw, dict):
        return {}
    entry = {}
    for plural in PLURAL.values():
        options = raw.get(plural)
        if isinstance(options, dict):
            options = {k: v for k, v in options.items() if isinstance(k, str) and k and isinstance(v, str)}
            if options:
                entry[plural] = options
    for key in (*PLURAL, "model_config"):
        if isinstance(raw.get(key), str):
            entry[key] = raw[key]
    return entry if any(plural in entry for plural in PLURAL.values()) else {}


def load_catalogs(path):
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {agent: entry for agent, raw in data.items()
            if isinstance(agent, str) and (entry := clean_catalog(raw))}


def save_catalogs(path, catalogs):
    """Write the model lists privately and atomically, in each agent's own order. They never hold
    credentials or chats."""
    write_private(path, json.dumps(catalogs, indent=1))


def spawn_reaped(argv, env=None, cwd=None):
    proc = subprocess.Popen(argv, env=env, cwd=cwd)
    threading.Thread(target=proc.wait, daemon=True).start()
    return proc


class Onboarding:
    def init_agents(self):
        self.agent_dialog = None
        self.agent_picker = None
        self._agent_picker_scroll = None
        self._agent_picker_toasts = None
        self.visual_bridge = None
        self.auth_link = None
        self.picker_rows = {}
        self._model_spinner = None
        self._auth_row = None
        self._auth_link_button = None
        self._auth_copy_button = None
        self._auth_cancel_button = None
        self._auth_toast = None
        self._cwd_row = None
        self._cwd_reset_button = None
        self.catalogs = load_catalogs(catalog_path())
        self._refresher = None
        self._refreshed = {}
        register_providers(self.settings.provider)
        self.local_only = self.settings.general.local_only
        default = self.settings.general.agent
        if default in DRIVERS and default != self.backend.instance_id and not self.backend.command:
            self.backend = self.make_backend(default)
        self.backend.terminal = bool(terminal_command(self.backend.driver))
        self.backend.timeout = self.backend.timeout if self.backend.command else self.settings.agents.timeout
        self.backend.stop_grace = self.settings.agents.stop_grace
        self.backend.preferred_config = self.agent_preferences(self.backend.instance_id)

    def make_backend(self, agent):
        agents = self.settings.agents
        backend = Hermes(self.event, driver=agent, terminal=bool(terminal_command(DRIVERS[agent])),
                         timeout=agents.timeout, stop_grace=agents.stop_grace)
        backend.preferred_config = self.agent_preferences(agent)
        return backend

    def agent_preferences(self, agent):
        prefs = self.settings.agent.get(agent.replace(":", "-"), AgentPrefs())
        return {key: value for key, value in prefs.model_dump().items() if value}

    def save_preference(self, category, value):
        """Remember a chat setting for this agent; it applies to every new chat."""
        self.backend.preferred_config[category] = value
        prefs = self.settings.agent.setdefault(self.backend.instance_id.replace(":", "-"), AgentPrefs())
        setattr(prefs, category, value)
        self.save_settings("Could not save this setting. It applies to this session only.")

    def persist_agent(self):
        self.settings.general.local_only = self.local_only
        self.settings.general.agent = self.backend.instance_id
        self.save_settings("Could not save the agent preference. It applies to this session only.")

    def select_agent(self, agent, restoring=False):
        if self.navigation_blocked("switching agents"):
            return False
        if agent not in agent_catalog():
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
        self.dismiss_auth_toast()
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

    # Model lists the agents advertised, remembered across restarts

    def store_catalog(self, snapshot, agent=None):
        agent = agent or self.backend.instance_id
        entry = clean_catalog(snapshot)
        # Compared as text, because the order of the models matters too.
        if not entry or json.dumps(self.catalogs.get(agent)) == json.dumps(entry):
            return
        self.catalogs[agent] = entry
        try:
            save_catalogs(catalog_path(), self.catalogs)
        except OSError:
            pass  # The choices still show for this session.
        self.update_agent_button()
        if self.agent_picker is not None and agent == self.backend.instance_id:
            self.fill_agent_picker()

    def _cli_build(self):
        """What identifies the installed CLI, so an update is noticed at once."""
        cli = self.backend.driver.resolve_cli()
        try:
            path = Path(cli[0]).resolve()
            return str(path), path.stat().st_mtime_ns
        except (IndexError, OSError):
            return None

    def refresh_catalog(self):
        """Ask an agent CLI for its current models when the picker opens: an update may have added some.

        It uses a connection of its own, so it cannot delay a message or touch the open chat. Only the
        built-in adapters can list models without creating a session; others update when a chat starts."""
        agent = self.backend.instance_id
        if self.local_only or self.backend.unavailable or self.backend.command or not self.backend.driver.native:
            return
        build = self._cli_build()
        last_build, checked = self._refreshed.get(agent, (None, 0))
        if agent in self.catalogs and build == last_build and time.monotonic() - checked < REFRESH_SECONDS:
            return
        if self._refresher is not None:
            if self._refresher.instance_id == agent:
                return
            self.stop_refresh()

        def event(kind, value):
            if kind == "catalog":
                self.store_catalog(value, agent)

        def finished(kind, detail):
            if self._refresher is not worker:
                return
            if kind == "done":
                self._refreshed[agent] = build, time.monotonic()
            # A failed check keeps the saved list; signing in and errors are reported by the chat itself.
            self._refresher = None
            self._sync_model_spinner()
            GLib.idle_add(worker.close)
        worker = Hermes(event, driver=agent, timeout=self.settings.agents.timeout)
        self._refresher = worker
        worker.probe(finished)
        self._sync_model_spinner()

    def stop_refresh(self):
        worker, self._refresher = self._refresher, None
        if worker is not None:
            worker.close()

    def _sync_model_spinner(self):
        if self._model_spinner is not None:
            self._model_spinner.set_visible(self._refresher is not None
                                            and self._refresher.instance_id == self.backend.instance_id)

    def agent_choices(self):
        """What the pill and the picker offer: the live chat's choices, else this agent's cached
        list with the saved preferences applied. Never starts a session."""
        status = self.backend.status
        live = bool(status.models or status.config_options)
        if live:
            choices = {"models": status.models, "model": status.model,
                       "thought_levels": status.thought_levels, "thought_level": status.thought_level,
                       "modes": status.modes, "mode": status.mode}
            if "model" in status.config_options:
                choices["model"] = status.config_options["model"]["current"] or status.model
        else:
            cached = self.catalogs.get(self.backend.instance_id, {})
            choices = {}
            for key, plural in PLURAL.items():
                options = cached.get(plural, {})
                saved = self.backend.preferred_config.get(key)
                choices[plural] = options
                choices[key] = saved if saved in options else cached.get(key, "")
        choices["live"] = live
        return choices

    # The composer's agent pill and its centered picker

    def build_agent_button(self):
        content = Gtk.Box(spacing=4)
        self.agent_icon = Gtk.Image(pixel_size=18, css_classes=["agent-icon"], margin_end=2)
        content.append(self.agent_icon)
        self.agent_label = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, max_width_chars=18)
        self.agent_thinking_label = Gtk.Label(visible=False, css_classes=["dim-label"])
        content.append(self.agent_label)
        content.append(self.agent_thinking_label)
        content.append(Gtk.Image(icon_name="pan-down-symbolic", pixel_size=12))
        self.agent_button = Gtk.Button(child=content, valign=Gtk.Align.CENTER,
                                      css_classes=["flat", "agent-pill"], focus_on_click=False)
        self.agent_button.connect("clicked", lambda *_: self.open_agent_picker())
        self.update_agent_button()
        return self.agent_button

    def open_agent_picker(self):
        if self.agent_picker is not None:
            self.agent_picker.present()
            return
        if self.modal or self.window.get_visible_dialog() is not None:
            return
        # A transient window can be centered by the compositor even when the compact
        # launcher is only one composer high.
        picker = Adw.Window(title="Agent and Model", transient_for=self.window, modal=True,
                            destroy_with_parent=True, default_width=480, default_height=600,
                            resizable=False)
        picker.add_css_class("agent-picker")  # css_classes= would drop the window's own colours.
        header = Adw.HeaderBar(title_widget=Adw.WindowTitle(title="Agent and Model"),
                               show_start_title_buttons=False)
        self._agent_picker_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                                       vexpand=True)
        view = Adw.ToolbarView(content=self._agent_picker_scroll)
        view.add_top_bar(header)
        self._agent_picker_toasts = Adw.ToastOverlay(child=view, css_classes=["agent-picker-surface"])
        self._agent_picker_toasts.set_overflow(Gtk.Overflow.HIDDEN)
        picker.set_content(self._agent_picker_toasts)
        picker.connect("close-request", self._agent_picker_closed)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._agent_picker_key)
        picker.add_controller(keys)
        self.agent_picker = picker
        self.open_modal(picker)
        self.fill_agent_picker(focus_key="model")
        picker.present()
        self.refresh_catalog()

    def _agent_picker_key(self, controller, keyval, keycode, state):
        search = self.picker_rows.get("search")
        if keyval == Gdk.KEY_Escape and search is not None and search.get_text():
            search.set_text("")
            return True
        if keyval == Gdk.KEY_Escape or (keyval == Gdk.KEY_w and state & Gdk.ModifierType.CONTROL_MASK):
            self.close_agent_picker()
            return True
        return False

    def close_agent_picker(self):
        if self.agent_picker is not None:
            self.agent_picker.close()

    def _agent_picker_closed(self, picker):
        self.agent_picker = None
        self._agent_picker_scroll = None
        self._agent_picker_toasts = None
        self._model_spinner = None
        self.stop_refresh()
        self.picker_rows.clear()
        self.close_modal(picker)

        def restore():
            if (self.window and self.window.get_visible()
                    and self.agent_picker is None
                    and not self.agent_dialog and not self.modal):
                self.editor.grab_focus()
            return False
        GLib.idle_add(restore)
        return False

    def _picker_notice(self, message):
        if self._agent_picker_toasts is not None:
            self._agent_picker_toasts.add_toast(Adw.Toast(title=message, use_markup=False))
        else:
            self.notice(message)

    def update_agent_button(self):
        backend = self.backend
        status = backend.status
        details = []
        thinking = ""
        model = ""
        if self.local_only:
            title = "Local"
            details.append("Local actions only")
        elif backend.unavailable:
            title = "Set Up Agent"
            details.append("Choose an agent")
        elif status.auth == "unauthenticated":
            title = "Sign In"
            details.append(f"Sign in to {backend.driver.name}")
        else:
            # The pill names what changes answers most: the model and how hard it thinks.
            choices = self.agent_choices()
            model = choices["models"].get(choices["model"], choices["model"]) if choices["model"] else ""
            thinking = choices["thought_levels"].get(choices["thought_level"], choices["thought_level"])
            title = model or backend.driver.name
            details.append(backend.driver.name)
            if model:
                details.append(model)
            if thinking:
                details.append("Thinking: " + thinking)
            if choices["mode"]:
                details.append("Mode: " + choices["modes"].get(choices["mode"], choices["mode"]))
        self.agent_label.set_label(title)
        # The quick launcher stays plain; the app window names the agent with its icon.
        known = getattr(self, "app_mode", False) and not self.local_only and not backend.unavailable
        self.agent_icon.set_from_icon_name(driver_icon(backend.instance_id) if known else "")
        self.agent_icon.set_visible(known)
        if model and thinking:
            self.agent_thinking_label.set_label("· " + thinking)
            self.agent_thinking_label.set_visible(True)
        else:
            self.agent_thinking_label.set_label("")
            self.agent_thinking_label.set_visible(False)
        summary = " · ".join(details)
        self.agent_button.set_tooltip_text(f"{summary}\nAgent and Model")
        self.agent_button.update_property([Gtk.AccessibleProperty.LABEL],
                                          [f"{summary}. Agent and Model"])
        if getattr(self, "empty_chat", None) is not None and self.root.has_css_class("starting"):
            self.sync_empty_chat(True)

    def _picker_focus_key(self):
        if self.agent_picker is None or not self.picker_rows:
            return None
        focus = self.agent_picker.get_focus()
        if focus is None:
            return None
        for key, widget in self.picker_rows.items():
            if focus is widget or focus.is_ancestor(widget):
                return key
        return None

    def _focus_picker_section(self, key, choices):
        target = None
        if key == "model" and "model" in self.picker_rows:
            rows = self.picker_rows["model"]
            current = choices.get("model") if choices else None
            for row in rows:
                if row.value == current:
                    target = row
                    break
            if target is None:
                target = rows.get_row_at_index(0)
        elif key in ("thought_level", "mode", "agent") and key in self.picker_rows:
            target = self.picker_rows[key]
        elif key in self.picker_rows:
            target = self.picker_rows[key]
        if target is None or not target.get_sensitive():
            return

        def focus():
            if self.agent_picker is not None and target.get_mapped():
                grab()
            return False

        def grab():
            if isinstance(target, Gtk.SearchEntry):
                target.get_delegate().grab_focus_without_selecting()  # Keep typing where it was.
            else:
                target.grab_focus()

        grab()
        GLib.idle_add(focus)

    def fill_agent_picker(self, focus_key=None):
        picker = self.agent_picker
        if picker is None or not in_front(self):
            return
        if focus_key is None and picker.get_visible():
            focus_key = self._picker_focus_key()
            if focus_key == "load":
                focus_key = "model"
        search = self.picker_rows.get("search")
        query = (search.get_text(), search.get_position()) if search is not None and focus_key != "agent" else ("", 0)
        if search is not None:
            search.set_key_capture_widget(None)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24,
                      margin_start=24, margin_end=24, margin_top=12, margin_bottom=24)
        self._agent_picker_scroll.set_child(box)
        self.picker_rows = {}
        self._model_spinner = None

        def group(title="", description=""):
            made = Adw.PreferencesGroup(title=title, description=description)
            box.append(made)
            return made

        def model_group():
            made = group("Model")
            self._model_spinner = Adw.Spinner(tooltip_text="Checking for New Models", visible=False)
            made.set_header_suffix(self._model_spinner)
            self._sync_model_spinner()
            return made

        backend = self.backend
        busy = self.busy or bool(backend.pending and not backend.warming)
        current = "local" if self.local_only else self.backend.instance_id
        agent = self.picker_row("agent", "Agent", agent_catalog(), current, self.pick_agent)
        agent.set_sensitive(not busy)
        group(description="Changes are available when this reply finishes" if busy else "").add(agent)
        choices = None
        if not self.local_only and not backend.unavailable:
            choices = self.agent_choices()
            if choices["models"]:
                rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, sensitive=not busy, css_classes=["boxed-list"])
                first = None
                for value, name in choices["models"].items():
                    row = Adw.ActionRow(title=name, tooltip_text=value, use_markup=False, activatable=True)
                    row.value = value
                    # The row does the work, so it stays one stop for the keyboard.
                    row.radio = Gtk.CheckButton(active=value == choices["model"], can_target=False,
                                                can_focus=False, valign=Gtk.Align.CENTER)
                    if first is None:
                        first = row.radio
                    else:
                        row.radio.set_group(first)
                    row.add_prefix(row.radio)
                    rows.append(row)
                rows.connect("row-activated", lambda _, row: self.choose_setting("model", row.value))
                self.picker_rows["model"] = rows
                models = model_group()
                scroll = Gtk.ScrolledWindow(child=rows, propagate_natural_height=True, max_content_height=260,
                                            hscrollbar_policy=Gtk.PolicyType.NEVER,
                                            overflow=Gtk.Overflow.HIDDEN)
                scroll.add_css_class("card")
                scroll.add_css_class("model-list")
                if len(choices["models"]) > SEARCHABLE:
                    # A steady height, so the rows below do not jump while typing.
                    scroll.set_max_content_height(240)
                    scroll.set_min_content_height(240)
                    models.add(self.model_search(rows, scroll, *query))
                else:
                    models.add(scroll)
            settings = [(key, title) for key, title in (("thought_level", "Thinking"), ("mode", "Mode"))
                        if choices[PLURAL[key]]]
            if settings:
                extra = group()
                for key, title in settings:
                    row = self.picker_row(key, title, choices[PLURAL[key]], choices[key],
                                          lambda value, k=key: self.choose_setting(k, value))
                    row.set_sensitive(not busy)
                    extra.add(row)
            if not any(choices[plural] for plural in PLURAL.values()):
                model_group().add(self.load_models_row())
        signed_out = not self.local_only and backend.status.auth == "unauthenticated"
        title = "Sign In" if signed_out else "Set Up Agent" if backend.unavailable and not self.local_only \
            else "Account and Setup"
        setup = Adw.ActionRow(title=title, activatable=True)
        setup.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        setup.connect("activated", lambda *_: (self.close_agent_picker(), self.show_setup()))
        self.picker_rows["setup"] = setup
        group().add(setup)
        picker.set_default_size(480, 700 if "search" in self.picker_rows else 600)
        if focus_key:
            self._focus_picker_section(focus_key, choices)

    def model_search(self, rows, scroll, text="", position=0):
        """The model list with a search field above it. Typing anywhere in the picker searches."""
        entry = Gtk.SearchEntry(placeholder_text="Search Models", text=text, sensitive=rows.get_sensitive())
        entry.set_position(position)
        entry.update_property([Gtk.AccessibleProperty.LABEL], ["Search Models"])
        entry.set_key_capture_widget(self.agent_picker)
        stack = Gtk.Stack()
        stack.add_named(scroll, "models")
        stack.add_named(Gtk.Label(label="No Models Found", css_classes=["dim-label"]), "none")

        def matches(row):
            name = f"{row.get_title()} {row.value}".casefold()
            return all(word in name for word in entry.get_text().casefold().split())

        def first():
            return next((row for row in rows if matches(row)), None)

        def refilter(*_):
            rows.invalidate_filter()
            stack.set_visible_child_name("models" if first() else "none")

        def choose(*_):
            refilter()  # Enter can arrive before the delayed search-changed.
            if entry.get_text().strip() and (row := first()):
                self.choose_setting("model", row.value)

        def key(_, keyval, *rest):
            if keyval == Gdk.KEY_Down:
                refilter()
                if row := first():
                    row.grab_focus()
                    return True
            return False
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", key)
        entry.add_controller(keys)
        rows.set_filter_func(matches)
        entry.connect("search-changed", refilter)
        entry.connect("activate", choose)
        refilter()
        self.picker_rows["search"] = entry
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(entry)
        box.append(stack)
        return box

    def picker_row(self, key, title, options, current, choose):
        """One setting out of several, as the menu row GNOME uses for it."""
        values = list(options)
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new([str(options[value]) for value in values]))
        row.values = values
        row.current = current
        row.set_selected(values.index(current) if current in values else Gtk.INVALID_LIST_POSITION)

        def changed(*_):
            index = row.get_selected()
            if not 0 <= index < len(values) or values[index] == row.current:
                return
            if choose(values[index]) is False:
                # Refused: show the old choice again.
                row.set_selected(values.index(row.current) if row.current in values else Gtk.INVALID_LIST_POSITION)
            else:
                row.current = values[index]
        row.connect("notify::selected", changed)
        self.picker_rows[key] = row
        return row

    def load_models_row(self):
        note = Adw.ActionRow(title="Agent Default", use_markup=False,
                             subtitle="Models appear after the first chat, or load them now")
        button = Gtk.Button(label="Load Models", valign=Gtk.Align.CENTER,
                            tooltip_text="Ask the Agent for Its Models Without Starting a Chat")
        note.add_suffix(button)
        self.picker_rows["load"] = button

        def loaded(kind, detail):
            if kind == "error":
                note.set_subtitle(detail or "Could not load models. Try again after signing in")
                button.set_label("Try Again")
                button.set_sensitive(True)
                self.update_agent_button()
            elif self.agent_picker is not None:
                self.fill_agent_picker(focus_key="model")

        def load(*_):
            if not self.backend.probe(loaded):
                note.set_subtitle("The agent is busy. Try again in a moment")
                return
            button.set_label("Loading…")
            button.set_sensitive(False)
        button.connect("clicked", load)
        return note

    def pick_agent(self, key):
        driver = DRIVERS.get(key)
        if driver and not driver.resolve() and not (key == self.backend.instance_id and self.backend.command):
            # Installing an agent is a setup task with its own instructions.
            self.close_agent_picker()
            self.show_setup()
            return False
        if not self.select_agent(key):
            return False
        self.fill_agent_picker(focus_key="agent")
        self.refresh_catalog()
        return True

    def choose_setting(self, category, value):
        """Apply a model, thinking or mode choice now when a chat is open, and for every new chat."""
        backend = self.backend
        if backend.session:
            def applied(kind, detail):
                self.update_agent_button()
                if kind == "error":
                    self._picker_notice(detail or "The agent rejected this setting.")
                if self.agent_picker is not None:
                    self.fill_agent_picker(focus_key=category)
            if self.busy or backend.pending:
                self._picker_notice("Wait for the agent to finish, then try again.")
                return False
            if category == "model":
                started = backend.set_model(value, applied)
            else:
                started = backend.set_config_option(category, value, applied)
            if not started:
                self._picker_notice("The agent cannot change this right now.")
                return False
        self.save_preference(category, value)
        self.update_agent_button()
        picker_rows = getattr(self, "picker_rows", None) or {}
        if category == "model" and "model" in picker_rows:
            for row in picker_rows["model"]:
                row.radio.set_active(row.value == value)
        return True

    # Sign-in links printed by the agent

    def dismiss_auth_toast(self):
        toast, self._auth_toast = self._auth_toast, None
        if toast is not None:
            toast.dismiss()

    def show_auth_link(self, url):
        self.auth_link = url
        if self.agent_dialog:
            if self._auth_row:
                self._auth_row.set_visible(True)
                self._auth_row.set_subtitle("Open the link, or copy it into the browser you use for this account.")
                self._auth_link_button.set_visible(True)
                self._auth_copy_button.set_visible(True)
            self.dismiss_auth_toast()
            toast = Adw.Toast(title="Sign-in link ready", button_label="Copy Link", timeout=0, use_markup=False)
            toast.connect("button-clicked", lambda *_: self.copy_link(url))
            toast.connect("dismissed", lambda t: setattr(self, "_auth_toast", None) if self._auth_toast is t else None)
            self._auth_toast = toast
            self.agent_dialog.add_toast(toast)
        else:
            self.offer_action("Finish signing in to the agent in your browser.", "Open sign-in link",
                              lambda: self.open_link(url), ("Copy link", lambda: self.copy_link(url)))

    def copy_link(self, url):
        self.window.get_clipboard().set(url)
        if self.agent_dialog:
            self.agent_dialog.add_toast(Adw.Toast(title="Link copied. Paste it into your browser.", use_markup=False))

    def copy_link_button(self, url_getter):
        button = Gtk.Button(label="Copy Link", valign=Gtk.Align.CENTER, css_classes=["flat"],
                            tooltip_text="Copy the Sign-In Link to Paste into Any Browser")
        timer = [None]

        def restore():
            timer[0] = None
            button.set_label("Copy Link")
            return False

        def cancel_timer(*_):
            if timer[0] is not None:
                GLib.source_remove(timer[0])
                timer[0] = None

        def copied(*_):
            url = url_getter()
            if not url:
                return
            self.copy_link(url)
            button.set_label("Copied")
            cancel_timer()
            timer[0] = GLib.timeout_add(1400, restore)
        button.connect("clicked", copied)
        button.connect("unmap", cancel_timer)
        return button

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
        dialog = self.agent_dialog = Adw.PreferencesDialog(title="Account and Setup",
                                                          content_width=520, content_height=560)
        self.open_modal(dialog)
        page = Adw.PreferencesPage(title="Setup")
        dialog.add(page)
        checks = doctor.report().get("checks", [])
        if checks:
            dep_group = Adw.PreferencesGroup(title="System Dependencies")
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
        for key in agent_catalog():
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
            kind = "API provider" if key.startswith(PROVIDER_PREFIX) else "Installed"
            subtitle = "In Use" if current else kind
        else:
            subtitle = driver.install_hint or f"Install {driver.name} using its official instructions, then retry."
        row = Adw.ActionRow(title=driver.name if driver else "Local Actions Only", subtitle=subtitle,
                            use_markup=False)
        if current and available:
            row.add_suffix(Gtk.Image(icon_name="object-select-symbolic", css_classes=["accent"],
                                     tooltip_text="In Use"))
            return row
        if driver and not available and driver.install:
            show_cmd = Gtk.Button(label="Show Command", valign=Gtk.Align.CENTER, css_classes=["flat"])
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
            self.agent_dialog.add_toast(Adw.Toast(title=f"Command copied: {cmd}", use_markup=False))

    def run_install_command(self, _, driver):
        if not driver.install:
            return
        argv = terminal_wrap(driver.install)
        if not argv:
            if self.agent_dialog:
                self.agent_dialog.add_toast(Adw.Toast(title="No terminal found. Run: " + shlex.join(driver.install), use_markup=False))
            return
        try:
            spawn_reaped(argv, env=driver.environment(), cwd=Path.home())
        except OSError:
            if self.agent_dialog:
                self.agent_dialog.add_toast(Adw.Toast(title="Cannot start Terminal. Run: " + shlex.join(driver.install), use_markup=False))
            return
        if self.agent_dialog:
            self.agent_dialog.add_toast(Adw.Toast(title="Install started in Terminal. Choose Retry when finished.", use_markup=False))

    def setup_closed(self, dialog):
        self.dismiss_auth_toast()
        self.agent_dialog = self._auth_row = self._auth_cancel_button = None
        self._auth_link_button = self._auth_copy_button = None
        self._cwd_row = self._cwd_reset_button = None
        self.dialog_closed(dialog)

    def choose_agent(self, _, key):
        if key != "local" and not DRIVERS[key].resolve():
            self.agent_dialog.add_toast(Adw.Toast(title="CLI still missing. Check installation and PATH.", use_markup=False))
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
            self.dismiss_auth_toast()
            self.update_agent_button()
            update_auth_row()
            if kind == "error":
                message = detail
            elif backend.status.auth == "unauthenticated":
                message = "Signed out"
            else:
                message = "Agent updated"
            if self.agent_dialog:
                self.agent_dialog.add_toast(Adw.Toast(title=message, use_markup=False))
            else:
                self.notice(message)

        # Chat settings: what the agent advertises for this chat, remembered for new chats.
        chat = Adw.PreferencesGroup(title=backend.driver.name)
        if status.models or status.thought_levels or status.modes or self.catalogs.get(backend.instance_id):
            chat.set_description("Changes apply now and to new chats.")
        page.add(chat)
        saved = backend.preferred_config
        choices = self.agent_choices()
        if choices["models"]:
            chat.add(self.choice_row("model", "Model", choices["models"], choices["model"]))
        else:
            hint = "Choices appear once a chat starts, or use Load models in the composer’s agent menu."
            if saved.get("model"):
                hint = f"Saved choice: {saved['model']}. " + hint
            chat.add(Adw.ActionRow(title="Agent Default", subtitle=hint, use_markup=False))
        if choices["thought_levels"]:
            chat.add(self.choice_row("thought_level", "Thinking", choices["thought_levels"],
                                     choices["thought_level"]))
        if choices["modes"]:
            chat.add(self.choice_row("mode", "Mode", choices["modes"], choices["mode"]))
        cwd_row = Adw.ActionRow(title="Working Folder", use_markup=False,
                                subtitle=backend.selected_cwd or "Scratch space (default)")
        choose_dir = Gtk.Button(label="Choose…", valign=Gtk.Align.CENTER, sensitive=not backend.session)
        reset_dir = Gtk.Button(label="Reset", valign=Gtk.Align.CENTER, css_classes=["flat"],
                               visible=bool(backend.selected_cwd and not backend.session))

        def reset_working_dir(*_):
            backend.set_cwd(None)
            self.active_space = None
            if hasattr(self, "sync_workspace") and not backend.session and not backend.loading:
                self.sync_workspace(cwd=backend.cwd, is_replay=False, explicit_cwd=True)
            if hasattr(self, "update_space_ui"):
                self.update_space_ui()
            cwd_row.set_subtitle("Scratch space (default)")
            reset_dir.set_visible(False)

        reset_dir.connect("clicked", reset_working_dir)
        choose_dir.connect("clicked", lambda *_: self.choose_working_dir(cwd_row, reset_dir))
        cwd_row.add_suffix(choose_dir)
        cwd_row.add_suffix(reset_dir)
        self._cwd_row, self._cwd_reset_button = cwd_row, reset_dir
        chat.add(cwd_row)

        # Account: the agent's CLI keeps every credential.
        account = Adw.PreferencesGroup(title="Account")
        page.add(account)
        signed_out = status.auth == "unauthenticated"
        auth_status_row = Adw.ActionRow(title="Signing in…", subtitle="Continue in your browser, or cancel",
                                        visible=backend.pending == "authenticate", use_markup=False)
        link_btn = Gtk.Button(label="Open Link", valign=Gtk.Align.CENTER, visible=bool(self.auth_link))
        link_btn.connect("clicked", lambda *_: self.auth_link and self.open_link(self.auth_link))
        copy_btn = self.copy_link_button(lambda: self.auth_link)
        copy_btn.set_visible(bool(self.auth_link))
        auth_status_row.add_suffix(copy_btn)
        auth_status_row.add_suffix(link_btn)
        cancel_btn = Gtk.Button(label="Cancel", valign=Gtk.Align.CENTER, css_classes=["flat"])

        def cancel_auth(*_):
            self.auth_link = None
            self.dismiss_auth_toast()
            backend.cancel_auth()
            update_auth_row()

        cancel_btn.connect("clicked", cancel_auth)
        auth_status_row.add_suffix(cancel_btn)
        account.add(auth_status_row)
        self._auth_row, self._auth_link_button, self._auth_copy_button = auth_status_row, link_btn, copy_btn
        self._auth_cancel_button = cancel_btn

        def update_auth_row():
            signing_in = backend.pending == "authenticate"
            auth_status_row.set_visible(signing_in)
            link_btn.set_visible(signing_in and bool(self.auth_link))
            copy_btn.set_visible(signing_in and bool(self.auth_link))

        def auth(method):
            self.auth_link = None
            self.dismiss_auth_toast()
            if not backend.authenticate(method, completed):
                completed("error", "Sign-in unavailable. Retry when the agent is ready.")
            else:
                update_auth_row()

        sign_in = Adw.ExpanderRow(title="Sign In" if signed_out else "Sign-In Options",
                                  subtitle="Credentials stay with the agent’s CLI",
                                  expanded=signed_out, use_markup=False)

        options = []

        def option(title, subtitle, action=None, command=None):
            row = Adw.ActionRow(title=title, subtitle=subtitle, use_markup=False, subtitle_lines=3)
            if action:
                row.set_activatable(True)
                row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
                row.connect("activated", lambda *_: action())
            elif command:
                copy = Gtk.Button(label="Copy Command", valign=Gtk.Align.CENTER, css_classes=["flat"])
                copy.connect("clicked", lambda *_: (self.window.get_clipboard().set(command),
                                                    self.agent_dialog and self.agent_dialog.add_toast(
                                                        Adw.Toast(title="Command copied. Run it in a terminal.", use_markup=False))))
                row.add_suffix(copy)
            sign_in.add_row(row)
            options.append(row)

        def terminal_hint(command, can_open):
            if can_open:
                return (f"Opens Terminal and runs {command}. Finish in the browser it opens, or copy the "
                        "link it prints into any browser. Then choose Retry Connection.")
            return f"Run {command} in a terminal, then choose Retry Connection."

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
                    command = shlex.join((*(backend.driver.resolve_cli() or backend.driver.command), *args))
                    can_open = bool(terminal_command(backend.driver, args))
                    option("Sign in using Terminal", terminal_hint(command, can_open),
                           (lambda a=args: self.open_login(a)) if can_open else None, command)
            else:
                cli_only.append(name)
        if backend.driver.login and not terminal_shown:
            command = shlex.join((*(backend.driver.resolve_cli() or backend.driver.command), *backend.driver.login))
            can_open = bool(terminal_command(backend.driver))
            option("Sign in using Terminal", terminal_hint(command, can_open),
                   (lambda: self.open_login(backend.driver.login)) if can_open else None, command)
        if cli_only:
            # API keys and cloud projects are read from the agent's environment, never typed here.
            option("Credential fields unavailable",
                   f"Set up {', '.join(cli_only)} in the {backend.driver.name} CLI, then retry.")
        if options:
            account.add(sign_in)
        retry = Adw.ActionRow(title="Retry Connection", subtitle="After installing or signing in",
                              use_markup=False, activatable=True)
        retry.add_suffix(Gtk.Image(icon_name="view-refresh-symbolic"))
        retry.connect("activated", lambda *_: self.retry_agent())
        account.add(retry)
        if backend.driver.native or backend.driver.id == "agy":
            usage = Adw.ActionRow(title="Subscription Usage", subtitle="Refresh to check available limits",
                                  use_markup=False, activatable=True)
            usage.add_suffix(Gtk.Image(icon_name="view-refresh-symbolic"))

            def refreshed(kind, detail):
                usage.set_sensitive(True)
                usage.set_subtitle("\n".join(detail) if kind == "usage" and detail else
                                   str(detail) if kind == "error" else "No subscription limits reported.")
                return False

            def refresh_usage(*_):
                if backend.refresh_usage(refreshed):
                    usage.set_sensitive(False)
                    usage.set_subtitle("Checking usage…")
                else:
                    usage.set_subtitle("Connect to the agent and wait for the current request to finish.")

            usage.connect("activated", refresh_usage)
            account.add(usage)
        if status.can_logout and not signed_out:
            sign_out = Adw.ButtonRow(title=f"Sign Out of {backend.driver.name}", use_markup=False)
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

        def changed(*_):
            index = row.get_selected()
            value = keys[index] if 0 <= index < len(keys) else None
            if value is None or value == chosen[0]:
                return
            if not self.choose_setting(category, value):
                if chosen[0] in keys:
                    row.set_selected(keys.index(chosen[0]))
                self.agent_dialog.add_toast(Adw.Toast(title="Wait for the agent to finish, then try again", use_markup=False))
                return
            chosen[0] = value

        row.connect("notify::selected", changed)
        return row

    def sign_out(self, completed):
        if self.backend.session:
            self.agent_dialog.add_toast(Adw.Toast(title="Start a new chat before signing out", use_markup=False))
            return
        if not self.backend.logout(completed):
            completed("error", "Sign out unavailable. Retry when the agent is ready.")
            return
        if self.agent_dialog:
            self.agent_dialog.close()

    def choose_working_dir(self, row, reset_btn=None):
        dialog = Gtk.FileDialog(title="Choose Working Folder")

        def picked(dlg, result):
            try:
                folder = dlg.select_folder_finish(result)
                path = folder.get_path() if folder else None
                if path:
                    self.backend.set_cwd(path)
                    if hasattr(self, "sync_workspace") and not self.backend.session and not self.backend.loading:
                        self.sync_workspace(cwd=self.backend.cwd, is_replay=False, explicit_cwd=True)
                    from .spaces import infer_space_from_cwd
                    if hasattr(self, "scratch_dir"):
                        self.active_space = infer_space_from_cwd(self.scratch_dir(), self.backend.selected_cwd)
                        if hasattr(self, "update_space_ui"):
                            self.update_space_ui()
                    row.set_subtitle(self.backend.selected_cwd)
                    if reset_btn is not None:
                        reset_btn.set_visible(bool(self.backend.selected_cwd and not self.backend.session))
            except GLib.Error:
                pass
        dialog.select_folder(self.window, None, picked)

    def retry_agent(self):
        if self.backend.session:
            if self.agent_dialog:
                self.agent_dialog.add_toast(Adw.Toast(title="Start a new chat before reconnecting", use_markup=False))
            return
        self.backend.close()
        self.backend.warm()
        self.update_agent_button()
        self.agent_dialog.close()

    def open_login(self, extra_args=None):
        if self.backend.session:
            self.agent_dialog.add_toast(Adw.Toast(title="Start a new chat before terminal sign-in"))
            return
        argv = terminal_command(self.backend.driver, extra_args)
        if not argv:
            return
        self.backend.close()
        try:
            spawn_reaped(argv, env=self.backend.driver.environment(), cwd=Path.home())
        except OSError:
            self.agent_dialog.add_toast(Adw.Toast(title="Cannot start Terminal. Run the command shown."))
            return
        toast = Adw.Toast(title="Finish signing in from Terminal, then retry", button_label="Retry Connection",
                          timeout=0)
        toast.connect("button-clicked", lambda *_: self.agent_dialog and self.retry_agent())
        self.agent_dialog.add_toast(toast)
