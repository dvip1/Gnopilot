"""What this desktop can do for Gnopilot, and its global shortcut, on every supported desktop.

Each backend writes the desktop's own custom shortcuts, in the place its settings app does, so the
person can see and change them there. A shortcut of another app is never replaced. A key the desktop
itself uses can be freed; it is recorded and given back by unbind(). Compositor config files are
written by hand, so they are never edited: snippet() returns text to paste.

No widgets here, and no GTK import until a key has to be parsed, so doctor can use this too.
"""
from dataclasses import dataclass
import itertools
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import tempfile
import threading
import time
from xml.sax.saxutils import quoteattr

from gi.repository import Gio, GLib

EXTENSION = "gnopilot@local"
DESKTOP_ID = "io.github.Gnopilot.desktop"
SHELL_SCHEMA = "org.gnome.shell"
MEDIA_KEYS = "org.gnome.settings-daemon.plugins.media-keys"
FEATURES = frozenset({"pin", "context", "paste", "recenter", "topbar"})
CONFLICT_WARNING = "Already used by “{}”"
NAMES = {"gnome": "GNOME", "kde": "KDE Plasma", "cinnamon": "Cinnamon", "cosmic": "COSMIC", "xfce": "Xfce",
         "mate": "MATE", "niri": "niri", "hyprland": "Hyprland", "sway": "Sway", "other": "your desktop"}  # Each reads well inside a sentence.
# Words of XDG_CURRENT_DESKTOP and XDG_SESSION_DESKTOP, lower case.
WORDS = {"gnome": "gnome", "kde": "kde", "plasma": "kde", "x-cinnamon": "cinnamon", "cinnamon": "cinnamon",
         "cosmic": "cosmic", "xfce": "xfce", "mate": "mate", "niri": "niri", "hyprland": "hyprland", "sway": "sway"}
SOCKETS = (("NIRI_SOCKET", "niri"), ("HYPRLAND_INSTANCE_SIGNATURE", "hyprland"), ("SWAYSOCK", "sway"))
SETTINGS_COMMANDS = {
    "gnome": ["gnome-control-center", "keyboard"], "kde": ["systemsettings", "kcm_keys"],
    "cinnamon": ["cinnamon-settings", "keyboard"], "cosmic": ["cosmic-settings", "keyboard", "shortcuts"],
    "xfce": ["xfce4-keyboard-settings"], "mate": ["mate-keybinding-properties"]}


@dataclass(frozen=True)
class Desktop:
    id: str
    name: str
    shortcut_mode: str = "manual"
    # "available", "enabled", "blocked" (GNOME has all extensions turned off), "unsupported-version",
    # "missing" or "not-applicable".
    extension: str = "not-applicable"
    # What works right now. "pin" is staying above other windows; pinning against focus loss always works.
    features: frozenset = frozenset()
    settings_command: list | None = None
    session: str = ""  # "wayland", "x11" or "" when unknown.
    extension_pending: bool = False  # Turned on, but GNOME Shell loads it only at the next login.


@dataclass(frozen=True)
class Result:
    ok: bool
    accel: str = ""  # What is really set now.
    message: str = ""  # Why it failed, in words for the person. Empty on success.
    released: tuple = ()  # Names of the desktop's own shortcuts that gave up this key.


class Conflict(str):
    """The name of what uses a key. Blocking means another app has it, so bind() will refuse."""

    def __new__(cls, name, blocking=True, token=None):
        self = super().__new__(cls, name)
        self.blocking, self.token = blocking, token
        return self


class Snippet(tuple):
    """(text, path_hint). kind is "config" for lines of a config file, "command" for a bare command.

    file is that config file's short name, such as "config.kdl", or None for a command.
    """

    def __new__(cls, text, path_hint, file=None):
        self = super().__new__(cls, (text, path_hint))
        self.text, self.path_hint, self.file = text, path_hint, file
        self.kind = "config" if file else "command"
        return self


# Which desktop this is

def detect(env=None):
    env = os.environ if env is None else env
    forced = env.get("GNOPILOT_DESKTOP", "").lower()
    if forced in NAMES:
        return forced
    for name in ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP"):
        words = [word.strip().lower() for word in env.get(name, "").split(":")]
        for word in words:
            if word in WORDS:
                return WORDS[word]
    return next((ident for name, ident in SOCKETS if env.get(name)), "other")


def current(env=None):
    """This desktop, as it is right now. Set GNOPILOT_DESKTOP to an id to try another one."""
    env = os.environ if env is None else env
    ident = detect(env)
    words = [word for word in env.get("XDG_CURRENT_DESKTOP", "").split(":") if word]
    name = NAMES[ident]
    if ident == "other" and words:
        name = words[0]
    # Budgie and others name GNOME too: they share its shortcuts, but have no GNOME Shell.
    shell = ident == "gnome" and "budgie" not in [word.lower() for word in words]
    if ident == "gnome" and not shell:
        name = "Budgie"
    session = env.get("XDG_SESSION_TYPE", "")
    if session not in ("wayland", "x11"):
        session = "wayland" if env.get("WAYLAND_DISPLAY") else "x11" if env.get("DISPLAY") else ""
    command = SETTINGS_COMMANDS.get(ident)
    extension, loaded = extension_state() if shell else ("not-applicable", False)
    features = FEATURES if loaded else frozenset()
    if ident == "niri" or session == "x11" and ident != "gnome":
        features = frozenset({"recenter"})
    return Desktop(ident, name, backend(ident, session).mode(), extension, features,
                   command if command and shutil.which(command[0]) else None, session,
                   extension == "enabled" and not loaded)


# Per-user pieces: the GNOME extension and autostart

def shell_settings():
    source = Gio.SettingsSchemaSource.get_default()
    return Gio.Settings.new(SHELL_SCHEMA) if source and source.lookup(SHELL_SCHEMA, True) else None


def extension_metadata():
    """The installed extension's metadata; GNOME Shell prefers the user's own copy, too."""
    for root in (GLib.get_user_data_dir(), *GLib.get_system_data_dirs()):
        try:
            data = json.loads((Path(root) / "gnome-shell/extensions" / EXTENSION / "metadata.json").read_bytes())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    return None


def extension_advice():
    """Why a feature of the GNOME extension isn't there, and what to do about it."""
    state = current().extension
    if state == "not-applicable":
        return "Only available on GNOME, with the Gnopilot extension."
    if state == "unsupported-version":
        return "The Gnopilot extension doesn’t support this version of GNOME yet."
    if state == "missing":
        return "Install the Gnopilot GNOME extension for window context."
    if state == "blocked":
        return "Extensions are turned off in GNOME. Turn them on in the Extensions app."
    if state == "enabled":
        return "Log out and back in to finish turning on the Gnopilot GNOME extension."
    return "Enable the Gnopilot GNOME extension for window context."


def extension_available():
    return extension_metadata() is not None


def extension_enabled():
    shell = shell_settings()
    return (bool(shell) and EXTENSION in shell.get_strv("enabled-extensions")
            and EXTENSION not in shell.get_strv("disabled-extensions"))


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


def shell_call(path, interface, method, params, reply):
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        return bus.call_sync("org.gnome.Shell", path, interface, method, params, GLib.VariantType(reply),
                             Gio.DBusCallFlags.NO_AUTO_START, 500, None).unpack()[0]
    except GLib.Error:
        return None


_shell_version = None


def shell_version():
    """GNOME Shell's major version, or None when it isn't running."""
    global _shell_version
    if _shell_version is None:
        found = shell_call("/org/gnome/Shell", "org.freedesktop.DBus.Properties", "Get",
                           GLib.Variant("(ss)", ("org.gnome.Shell", "ShellVersion")), "(v)")
        _shell_version = str(found).split(".")[0] if found else None
    return _shell_version


def extension_state():
    """(Desktop.extension, whether GNOME Shell is running it now)."""
    metadata = extension_metadata()
    if metadata is None:
        return "missing", False
    version = shell_version()
    supported = [str(item).split(".")[0] for item in metadata.get("shell-version", ())]
    if version and version not in supported:
        return "unsupported-version", False
    shell = shell_settings()
    if shell and shell.get_boolean("disable-user-extensions"):
        return "blocked", False
    if not extension_enabled():
        return "available", False
    info = shell_call("/org/gnome/Shell", "org.gnome.Shell.Extensions", "GetExtensionInfo",
                      GLib.Variant("(s)", (EXTENSION,)), "(a{sv})")
    return "enabled", bool(info) and info.get("state") == 1  # ExtensionState.ACTIVE


def autostart_path():
    return Path(GLib.get_user_config_dir()) / "autostart" / DESKTOP_ID


def set_autostart(on):
    path = autostart_path()
    if not on:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    command = launch_command()
    # Desktops skip the entry once this program is gone, as after removing the package.
    program = shlex.split(command)[-1]
    check = "TryExec=" + program.replace("\\", "\\\\") + "\n" if os.access(program, os.X_OK) else ""
    command = command.replace("%", "%%")
    path.write_text("[Desktop Entry]\nType=Application\nName=Gnopilot\n"
                    "Comment=Your AI agents, together on your desktop\nIcon=io.github.Gnopilot\n"
                    f"Terminal=false\nCategories=Utility;\n{check}Exec={command} --background\n")


# Keys and commands

def launch_command():
    from .shortcuts import launch_command as command
    return command()


def data_dir():
    return Path(GLib.get_user_data_dir()) / "gnopilot"


def captures():
    from .shortcuts import CAPTURES
    return CAPTURES


def toolkit():
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, Gtk
    return Gdk, Gtk


def parse(accel):
    """(keyval, modifiers) of an accelerator, or None. Desktops also write Mod1 and Mod4."""
    Gdk, Gtk = toolkit()
    ok, key, mods = Gtk.accelerator_parse((accel or "").replace("<Mod4>", "<Super>").replace("<Mod1>", "<Alt>"))
    return (Gdk.keyval_to_lower(key), int(mods)) if ok and key else None


def canonical(accel):
    """The same keys, written as GTK writes them."""
    from gi.repository import Gdk
    parsed = parse(accel)
    return toolkit()[1].accelerator_name(parsed[0], Gdk.ModifierType(parsed[1])) if parsed else ""


def same(first, second):
    parsed = parse(first)
    return parsed is not None and parsed == parse(second)


def split(accel):
    """({"Super", "Ctrl", "Alt", "Shift"} in use, X key name)."""
    Gdk, _ = toolkit()
    parsed = parse(accel)
    if parsed is None:
        raise ValueError("Not a key combination")
    key, mods = parsed
    masks = (("Super", Gdk.ModifierType.SUPER_MASK), ("Ctrl", Gdk.ModifierType.CONTROL_MASK),
             ("Alt", Gdk.ModifierType.ALT_MASK), ("Shift", Gdk.ModifierType.SHIFT_MASK))
    return [name for name, mask in masks if mods & int(mask)], Gdk.keyval_name(key)


def ours(command):
    """The Gnopilot shortcut a command belongs to ("toggle" or a capture), or None if it isn't ours."""
    try:
        words = shlex.split(command or "")
    except ValueError:
        return None
    name = "toggle"
    if words and words[-1] in {"--" + capture for capture, _, _ in captures()}:
        name = words.pop()[2:]
    if len(words) == 1 and Path(words[0]).name == "gnopilot":
        return name
    if len(words) == 2 and Path(words[0]).name.startswith("python"):
        script = Path(words[1])
        if script.name == "launcher.py" and (script.parent.name == "gnopilot"
                                             or (script.parent / "gnopilot/launcher.py").is_file()):
            return name
    return None


def pretty(name):
    """'popup_menu_key' and 'InputSourceSwitch' in words."""
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name.removesuffix("_key"))
    return re.sub(r"[-_]+", " ", text).strip().title()


def write_json(path, value):
    from .settings import write_private
    write_private(path, json.dumps(value) + "\n")


def read_json(path, default):
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


# Backends

class Manual:
    """The person adds the shortcut: paste a snippet, or enter the command in their keyboard settings."""
    slow = False

    def __init__(self, ident="other"):
        self.id = ident

    def mode(self):
        return "manual"

    def problem(self):
        """Why shortcuts can't be set from here right now, or ""."""
        return ""

    def bindings(self):
        return {}

    def conflicts(self, accel):
        """What uses accel. Raises OSError, ValueError or GLib.Error if that can't be found out."""
        return []

    def bind(self, accel, command, keep=None):
        return Result(False, message="Add the shortcut in your desktop’s own settings.")

    def unbind(self):
        return Result(True)


class Direct(Manual):
    """Shared steps for desktops whose shortcuts we can set. Subclasses only read and write entries."""

    def mode(self):
        return "direct" if not self.problem() else "manual"

    @property
    def record(self):
        """Desktop shortcuts that gave up their key: [[accel, token], …]."""
        return data_dir() / f"released-{self.id}.json"

    def give_back(self, keep=None):
        """Restore released keys, except those still needed for keep. Returns what stays recorded."""
        left = []
        for accel, token in read_json(self.record, []):
            if keep and same(accel, keep):
                left.append([accel, token])
            else:
                self.restore(accel, token)
        if left:
            write_json(self.record, left)
        else:
            self.record.unlink(missing_ok=True)
        return left

    def bind(self, accel, command, keep=None):
        problem = self.problem()
        if problem:
            return Result(False, self.bindings().get("toggle", ""), problem)
        if parse(accel) is None or not split(accel)[0]:
            return Result(False, self.bindings().get("toggle", ""), "Not a key combination")
        before = self.bindings()
        wanted = {"toggle": ("Gnopilot", accel, command)}
        try:
            found = self.conflicts(accel)
            for conflict in found:
                if conflict.blocking:
                    return Result(False, before.get("toggle", ""), CONFLICT_WARNING.format(conflict))
            for name, title, extra in self.wanted_captures(accel, keep):
                if all(not used.blocking and used.token is None for used in self.conflicts(extra)):
                    wanted[name] = ("Gnopilot — " + title, extra, command + " --" + name)
        except (OSError, ValueError, GLib.Error) as error:
            return Result(False, before.get("toggle", ""), str(error) if isinstance(error, ValueError) else
                          f"{NAMES.get(self.id, 'The desktop')} couldn’t say whether this key is already in use, "
                          "so nothing was changed. Try again, or use its keyboard settings.")
        try:
            # Recorded before it is released, so a crash in between can still be undone.
            tokens = [conflict.token for conflict in found if conflict.token is not None]
            if tokens:
                write_json(self.record, read_json(self.record, []) + [[accel, token] for token in tokens])
            for token in tokens:
                self.release(accel, token)
            self.store(wanted)
            now = self.bindings().get("toggle", "")
            if not same(now, accel):
                raise GLib.Error("the shortcut did not change")
            self.give_back(accel)
        except (OSError, ValueError, GLib.Error) as error:
            self.undo(before, command)
            return Result(False, self.bindings().get("toggle", ""), explain(error, NAMES.get(self.id, "")))
        return Result(True, now, released=tuple(str(conflict) for conflict in found))

    def wanted_captures(self, accel, keep):
        from .shortcuts import is_copilot
        for name, title, modifier in captures():
            if keep is not None:
                if keep.get(name):
                    yield name, title, keep[name]
            elif is_copilot(accel):  # Ctrl and Alt only make sense layered on the Copilot key.
                yield name, title, f"<{modifier}>{accel}"

    def undo(self, before, command):
        titles = {"toggle": "Gnopilot", **{name: "Gnopilot — " + title for name, title, _ in captures()}}
        try:
            self.store({name: (titles[name], key, command + ("" if name == "toggle" else " --" + name))
                        for name, key in before.items()})
            self.give_back(before.get("toggle"))
        except (OSError, ValueError, GLib.Error):
            pass  # The record stays, so the next unbind() tries again.

    def untouched(self):
        """Nothing of ours can be set, as far as can be seen while problem() applies."""
        return False

    def unbind(self):
        problem = self.problem()
        if problem and not self.record.exists() and self.untouched():
            return Result(True)
        if problem:
            return Result(False, self.bindings().get("toggle", ""), problem)
        try:
            self.store({})
            self.give_back()
        except (OSError, ValueError, GLib.Error) as error:
            return Result(False, self.bindings().get("toggle", ""), explain(error, NAMES.get(self.id, "")))
        return Result(True)

    # What a subclass provides: bindings(), conflicts() and these.

    def store(self, wanted):
        """Make wanted, {name: (title, accel, command)}, the only shortcuts of ours."""
        raise NotImplementedError

    def release(self, accel, token):
        """Take accel away from one of the desktop's own shortcuts."""

    def restore(self, accel, token):
        """Give accel back, unless it is there already."""


def explain(error, desktop=""):
    """What went wrong, as a sentence for the person."""
    if isinstance(error, ValueError):
        return str(error)
    reason = getattr(error, "strerror", None) or (str(error) if type(error) is OSError else "")
    if reason:
        return f"The shortcut could not be changed: {reason}."
    return f"{desktop or 'The desktop'} did not accept the change. Try again, or use its keyboard settings."


class Gnome(Direct):
    """Settings → Keyboard → Custom Shortcuts. The code is in shortcuts.py, shared with ./setup."""

    def problem(self):
        source = Gio.SettingsSchemaSource.get_default()
        if source and source.lookup(MEDIA_KEYS, True) and source.lookup(MEDIA_KEYS + ".custom-keybinding", True):
            return ""
        return "GNOME’s keyboard settings aren’t installed."

    def bindings(self):
        from .shortcuts import gnome_bindings
        return {name: accel for name, (accel, _) in gnome_bindings().items()}

    def conflicts(self, accel):
        from .shortcuts import custom_conflicts, system_conflicts, system_name
        if self.problem() or parse(accel) is None:
            return []
        return ([Conflict(name) for name in custom_conflicts(accel)]
                + [Conflict(system_name(schema, name), False) for schema, name, _ in system_conflicts(accel)])

    def bind(self, accel, command, keep=None):
        from .shortcuts import apply_toggle
        problem = self.problem()
        if problem:
            return Result(False, message=problem)
        try:
            released = apply_toggle(accel, command, keep)
        except (ValueError, OSError, GLib.Error) as error:
            return Result(False, self.bindings().get("toggle", ""), explain(error, NAMES.get(self.id, "")))
        return Result(True, self.bindings().get("toggle", ""), released=tuple(released))

    def unbind(self):
        from .shortcuts import remove_toggle
        if self.problem():
            return Result(True)
        try:
            remove_toggle()
        except (OSError, GLib.Error) as error:
            return Result(False, self.bindings().get("toggle", ""), explain(error, NAMES.get(self.id, "")))
        return Result(True)


class GSettings(Direct):
    """Desktops that keep both custom and built-in shortcuts in GSettings."""
    parent = child = ""
    system = ()

    def problem(self):
        source = Gio.SettingsSchemaSource.get_default()
        needed = [name for name in (self.parent, self.child) if name]
        if source and all(source.lookup(name, True) for name in needed):
            return ""
        return f"{NAMES[self.id]}’s keyboard settings aren’t installed."

    def untouched(self):
        return True  # Without the desktop's schemas, nothing was ever set through them.

    def entry(self, ident):
        return Gio.Settings.new_with_path(self.child, self.base + ident + "/")

    def accels(self, settings, key):
        """The keys in a setting that holds a list or a single one."""
        value = settings.get_value(key).unpack()
        return value if isinstance(value, list) else [value] if isinstance(value, str) else []

    def mine(self):
        found = {}
        for ident in self.entries():
            name = ours(self.entry(ident).get_string(self.command))
            if name:
                found.setdefault(name, ident)
        return found

    def bindings(self):
        if self.problem():
            return {}
        found = {}
        for name, ident in self.mine().items():
            accel = next((a for a in self.accels(self.entry(ident), "binding") if parse(a)), None)
            if accel:
                found[name] = accel.replace("<Mod4>", "<Super>")
        return found

    def conflicts(self, accel):
        if self.problem() or parse(accel) is None:
            return []
        mine = set(self.mine().values())
        found = []
        for ident in self.entries():
            entry = self.entry(ident)
            if ident not in mine and any(same(a, accel) for a in self.accels(entry, "binding")):
                found.append(Conflict(entry.get_string("name") or entry.get_string(self.command) or "another shortcut"))
        source = Gio.SettingsSchemaSource.get_default()
        for ident in self.system:
            schema = source.lookup(ident, True)
            if schema is None or schema.get_path() is None:
                continue
            settings = Gio.Settings.new(ident)
            for key in schema.list_keys():
                if (schema.get_key(key).get_value_type().dup_string() in ("s", "as") and key != "custom-list"
                        and any(same(a, accel) for a in self.accels(settings, key))):
                    summary = schema.get_key(key).get_summary()
                    title = pretty(key) if not summary or len(summary) > 40 else summary
                    found.append(Conflict(title, False, [ident, key]))
        return found

    def release(self, accel, token):
        settings, key = Gio.Settings.new(token[0]), token[1]
        value = settings.get_value(key).unpack()
        if isinstance(value, list):
            settings.set_strv(key, [a for a in value if not same(a, accel)])
        else:
            settings.set_string(key, "disabled")
        Gio.Settings.sync()

    def restore(self, accel, token):
        source = Gio.SettingsSchemaSource.get_default()
        schema = source.lookup(token[0], True)
        if schema is None or not schema.has_key(token[1]):
            return
        settings, key = Gio.Settings.new(token[0]), token[1]
        value = settings.get_value(key).unpack()
        if isinstance(value, list):
            if not any(same(a, accel) for a in value):
                settings.set_strv(key, value + [accel])
        elif value in ("", "disabled"):  # Otherwise the person has chosen another key since.
            settings.set_string(key, accel)
        if settings.get_value(key).equal(settings.get_default_value(key)):
            settings.reset(key)
        Gio.Settings.sync()


class Cinnamon(GSettings):
    """System Settings → Keyboard → Shortcuts → Custom Shortcuts."""
    parent = "org.cinnamon.desktop.keybindings"
    child = parent + ".custom-keybinding"
    base = "/org/cinnamon/desktop/keybindings/custom-keybindings/"
    command = "command"
    system = (parent, parent + ".wm", parent + ".media-keys")

    def entries(self):
        return [ident for ident in Gio.Settings.new(self.parent).get_strv("custom-list") if ident != "__dummy__"]

    def store(self, wanted):
        parent, mine = Gio.Settings.new(self.parent), self.mine()
        listed = parent.get_strv("custom-list")
        for name, ident in mine.items():
            if name not in wanted:
                for key in ("name", "command", "binding"):
                    self.entry(ident).reset(key)
                listed.remove(ident)
        for name, (title, accel, command) in wanted.items():
            ident = mine.get(name)
            if ident is None:
                # Cinnamon's own settings app only copes with names of the form custom<number>.
                ident = next(f"custom{n}" for n in range(len(listed) + 1) if f"custom{n}" not in listed)
                listed.append(ident)
            entry = self.entry(ident)
            entry.set_string("name", title)
            entry.set_string("command", command)
            entry.set_strv("binding", [accel])
        # Cinnamon re-reads its shortcuts only when this list changes, so its settings app uses this too.
        if listed == parent.get_strv("custom-list"):
            if "__dummy__" in listed:
                listed.remove("__dummy__")
            else:
                listed.append("__dummy__")
        if listed and listed != ["__dummy__"]:
            parent.set_strv("custom-list", listed)
        else:
            parent.reset("custom-list")
        Gio.Settings.sync()


class Mate(GSettings):
    """Control Centre → Keyboard Shortcuts → Custom Shortcuts: every folder under this path is one."""
    child = "org.mate.control-center.keybinding"
    base = "/org/mate/desktop/keybindings/"
    command = "action"
    system = ("org.mate.Marco.global-keybindings", "org.mate.Marco.window-keybindings",
              "org.mate.SettingsDaemon.plugins.media-keys")

    def entries(self):
        # GSettings can't list folders. Ask dconf; without its tool, try the names MATE gives them.
        names = ["gnopilot", *("gnopilot-" + name for name, _, _ in captures())]
        tool = shutil.which("dconf")
        if tool:
            try:
                process = Gio.Subprocess.new([tool, "list", self.base], Gio.SubprocessFlags.STDOUT_PIPE
                                             | Gio.SubprocessFlags.STDERR_SILENCE)
                _, output, _ = process.communicate_utf8(None, None)
                names += [line[:-1] for line in (output or "").splitlines() if line.endswith("/")]
            except GLib.Error:
                pass
        names += [f"{name}-{n}" for name in names[:3] for n in range(2, 6)] + [f"custom{n}" for n in range(50)]
        return [name for name in dict.fromkeys(names) if self.entry(name).get_string("action")]

    def free(self, name):
        """Our usual folder, or a numbered one if the person has pointed that at another program."""
        base = "gnopilot" if name == "toggle" else "gnopilot-" + name
        return next(ident for n in itertools.count(1) for ident in [base if n == 1 else f"{base}-{n}"]
                    if not self.entry(ident).get_string("action"))

    def store(self, wanted):
        mine = self.mine()
        for name, ident in mine.items():
            if name not in wanted:
                for key in ("binding", "action", "name"):
                    self.entry(ident).reset(key)
        for name, (title, accel, command) in wanted.items():
            entry = self.entry(mine.get(name) or self.free(name))
            entry.set_string("name", title)
            entry.set_string("action", command)
            entry.set_string("binding", accel.replace("<Super>", "<Mod4>"))  # MATE never sees <Super> pressed.
        Gio.Settings.sync()


class DBus(Direct):
    slow = True
    service = path = interface = ""

    def call(self, method, signature=None, args=(), path=None, interface=None):
        bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        return bus.call_sync(self.service, path or self.path, interface or self.interface, method,
                             GLib.Variant(signature, args) if signature else None, None,
                             Gio.DBusCallFlags.NONE, 1500, None).unpack()

    def running(self):
        """The service is on the bus, or the bus can start it."""
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION)
            def ask(method, *args):
                return bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", method,
                                     GLib.Variant("(s)", args) if args else None, None, Gio.DBusCallFlags.NONE,
                                     1000, None).unpack()[0]
            return ask("NameHasOwner", self.service) or self.service in ask("ListActivatableNames")
        except GLib.Error:
            return False


class Xfce(DBus):
    """Settings → Keyboard → Application Shortcuts, in the xfconf channel xfsettingsd grabs keys from."""
    service, path, interface = "org.xfce.Xfconf", "/org/xfce/Xfconf", "org.xfce.Xfconf"
    channel = "xfce4-keyboard-shortcuts"
    commands, windows = "/commands/custom/", "/xfwm4/custom/"

    def problem(self):
        if not self.running():
            return "Xfce’s settings service isn’t running."
        try:
            # Until this is set, xfsettingsd replaces everything here with the defaults when it starts.
            if self.properties("/commands/custom").get("/commands/custom/override") is True:
                return ""
        except GLib.Error:
            pass
        return "Xfce’s keyboard settings aren’t running."

    def untouched(self):
        try:
            return not any(ours(command) for command in self.shortcuts(self.commands).values())
        except GLib.Error:
            pass
        # The settings service is down, so look at what it saved.
        saved = Path(GLib.get_user_config_dir()) / f"xfce4/xfconf/xfce-perchannel-xml/{self.channel}.xml"
        try:
            return "gnopilot" not in saved.read_text(errors="replace").lower()
        except FileNotFoundError:
            return True
        except OSError:
            return False

    def properties(self, base):
        try:
            return self.call("GetAllProperties", "(ss)", (self.channel, base))[0]
        except GLib.Error as error:
            if "PropertyNotFound" in error.message or "ChannelNotFound" in error.message:
                return {}
            raise

    def shortcuts(self, base):
        return {name[len(base):]: value for name, value in self.properties(base.rstrip("/")).items()
                if isinstance(value, str) and "/" not in name[len(base):]}

    def bindings(self):
        try:
            return {ours(command): key for key, command in self.shortcuts(self.commands).items() if ours(command)}
        except GLib.Error:
            return {}

    def conflicts(self, accel):
        if parse(accel) is None:
            return []
        found = [Conflict(command) for key, command in self.shortcuts(self.commands).items()
                 if not ours(command) and same(key, accel)]
        names = {"popup_menu_key": "Window Menu"}
        return found + [Conflict(names.get(action, pretty(action)), False, [key, action])
                        for key, action in self.shortcuts(self.windows).items() if same(key, accel)]

    def store(self, wanted):
        keys = {accel: command for _, accel, command in wanted.values()}
        for key, command in self.shortcuts(self.commands).items():
            if ours(command) and keys.get(key) != command:
                self.call("ResetProperty", "(ssb)", (self.channel, self.commands + key, True))
        for accel, command in keys.items():
            self.write(self.commands + accel, GLib.Variant("s", command))
            self.write(self.commands + accel + "/startup-notify", GLib.Variant("b", True))

    def write(self, name, value):
        self.call("SetProperty", "(ssv)", (self.channel, name, value))

    def release(self, accel, token):
        self.call("ResetProperty", "(ssb)", (self.channel, self.windows + token[0], False))

    def restore(self, accel, token):
        if not any(same(key, accel) for key in self.shortcuts(self.windows)):
            self.write(self.windows + token[0], GLib.Variant("s", token[1]))


# Qt's own numbers for the keys whose code isn't simply their character.
QT_KEYS = {"Escape": 0x00, "Tab": 0x01, "BackSpace": 0x03, "Return": 0x04, "KP_Enter": 0x05, "Insert": 0x06,
           "Delete": 0x07, "Pause": 0x08, "Print": 0x09, "Home": 0x10, "End": 0x11, "Left": 0x12, "Up": 0x13,
           "Right": 0x14, "Down": 0x15, "Page_Up": 0x16, "Page_Down": 0x17, "Menu": 0x55,
           **{f"F{n}": 0x2f + n for n in range(1, 36)}, "XF86TouchpadToggle": 0x110, "XF86TouchpadOn": 0x111,
           "XF86TouchpadOff": 0x112}
QT_MODS = {"Super": 0x10000000, "Ctrl": 0x04000000, "Alt": 0x08000000, "Shift": 0x02000000}


def qt_key(accel):
    """An accelerator as Qt's combined key code."""
    Gdk, _ = toolkit()
    mods, name = split(accel)
    if name in QT_KEYS:
        code = 0x01000000 + QT_KEYS[name]
    else:
        code = Gdk.keyval_to_unicode(Gdk.keyval_to_upper(parse(accel)[0]))
        # Shift turns other characters into ones that depend on the keyboard layout.
        if not code or name.startswith("KP_") or "Shift" in mods and not chr(code).isalpha() and code != 0x20:
            raise ValueError("Plasma can’t use this key. Try a letter or a function key.")
    return code + sum(QT_MODS[mod] for mod in mods)


def qt_accel(code):
    Gdk, _ = toolkit()
    mods = "".join(f"<{name}>" for name, mask in QT_MODS.items() if code & mask)
    code &= 0x01ffffff
    names = {0x01000000 + number: name for name, number in QT_KEYS.items()}
    name = names.get(code) or Gdk.keyval_name(Gdk.keyval_to_lower(Gdk.unicode_to_keyval(code)))
    return canonical(mods + name) if name else ""


class Kde(DBus):
    """System Settings → Keyboard → Shortcuts → Commands, through kglobalaccel, as that page does it."""
    service, path, interface = "org.kde.kglobalaccel", "/kglobalaccel", "org.kde.KGlobalAccel"
    # Plasma's own shortcuts, which may be freed. Everything else belongs to an app.
    builtin = frozenset({"kwin", "plasmashell", "ksmserver", "kaccess", "KDE Keyboard Layout Switcher",
                         "org.kde.krunner.desktop"})

    def problem(self):
        return "" if self.running() else "Plasma’s shortcut service isn’t running."

    def component(self, name):
        """Our command's desktop file, or a numbered one if the person has pointed that at another program."""
        for number in itertools.count(1):
            component = f"io.github.Gnopilot.{name}{'' if number == 1 else f'-{number}'}.desktop"
            file = self.folder() / component
            if not file.exists() or ours(self.command(file)) == name:
                return component

    def folder(self):
        return Path(GLib.get_user_data_dir()) / "kglobalaccel"

    def command(self, file):
        try:
            line = next(line for line in file.read_text().splitlines() if line.startswith("Exec="))
        except (OSError, ValueError, StopIteration):
            return ""
        return line[5:].replace("\\\\", "\\").replace("%%", "%")

    def file(self, name):
        return self.folder() / self.component(name)

    def names(self):
        return ["toggle", *(name for name, _, _ in captures())]

    def keys(self, component, action="_launch"):
        found = self.call("shortcutKeys", "(as)", ([component, action, "", ""],))[0]
        return [sequence[0] for sequence in found if sequence[0][0]]

    def set_keys(self, component, action, keys):
        self.call("setForeignShortcutKeys", "(asa(ai))", ([component, action, "", ""], [(key,) for key in keys]))

    def bindings(self):
        found = {}
        for name in self.names():
            if self.file(name).is_file():
                try:
                    keys = self.keys(self.component(name))
                except GLib.Error:
                    continue
                if keys and not keys[0][1]:
                    found[name] = qt_accel(keys[0][0])
        return found

    def conflicts(self, accel):
        try:
            code = qt_key(accel)
        except ValueError:  # bind() says that Plasma can't use this key.
            return []
        infos = self.call("globalShortcutsByKey", "((ai)(i))", (([code, 0, 0, 0],), (0,)))[0]
        mine = {self.component(name) for name in self.names()}
        found = []
        for action, action_name, component, component_name, *_ in infos:
            if component not in mine:
                title = component_name if action == "_launch" or not action_name else action_name
                found.append(Conflict(title or component, component not in self.builtin, [component, action]))
        return found

    def bind(self, accel, command, keep=None):
        try:
            qt_key(accel)
        except ValueError as error:
            return Result(False, self.bindings().get("toggle", ""), str(error))
        return super().bind(accel, command, keep)

    def untouched(self):
        return not any(self.file(name).is_file() for name in self.names())

    def store(self, wanted):
        for name in self.names():
            if name not in wanted:
                self.erase(name)
        for name, (title, accel, command) in wanted.items():
            component, file = self.component(name), self.file(name)
            # As the settings page writes it. The value level of a desktop file escapes backslashes again.
            escaped = command.replace("%", "%%").replace("\\", "\\\\")
            text = (f"[Desktop Entry]\nType=Application\nName={title}\nIcon=io.github.Gnopilot\nExec={escaped}\n"
                    "StartupNotify=false\nX-KDE-GlobalAccel-CommandShortcut=true\n")
            if file.is_file() and file.read_text() != text:
                self.erase(name)  # kglobalaccel reads the file once, so it has to forget the old command.
            if not file.is_file():
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(text)
            # Registering an unnamed action makes kglobalaccel load the desktop file.
            self.call("doRegister", "(as)", ([component, "", title, ""],))
            self.call("unregister", "(ss)", (component, ""))
            self.set_keys(component, "_launch", [[qt_key(accel), 0, 0, 0]])

    def erase(self, name):
        component = self.component(name)
        try:
            path = self.call("getComponent", "(s)", (component,))[0]
            self.call("cleanUp", path=path, interface="org.kde.kglobalaccel.Component")
            self.call("unregister", "(ss)", (component, "_launch"))
            self.file(name).unlink(missing_ok=True)
            for _ in range(20):  # It drops the component when it next saves, half a second later.
                time.sleep(.1)
                self.call("getComponent", "(s)", (component,))
        except GLib.Error as error:
            if "NoSuchComponent" not in error.message and "doesn't exist" not in error.message:
                raise
        self.file(name).unlink(missing_ok=True)

    def release(self, accel, token):
        code = qt_key(accel)
        self.set_keys(*token, [key for key in self.keys(*token) if key != [code, 0, 0, 0]])

    def restore(self, accel, token):
        keys, wanted = self.keys(*token), [qt_key(accel), 0, 0, 0]
        if wanted not in keys:
            self.set_keys(*token, keys + [wanted])


# A small reader for the RON map COSMIC keeps shortcuts in. It splits entries and keeps their text.
RON_SKIP = re.compile(r'"(?:[^"\\]|\\.)*"|r(#*)".*?"\1|\'(?:[^\'\\]|\\.)\'|//[^\n]*|/\*.*?\*/', re.S)


def ron_entries(text):
    """[(start, end, key, value)] of a RON map, where end includes the comma. Raises ValueError."""
    entries, depth, start, colon, index, opened = [], 0, None, None, 0, False
    def finish(end, stop):
        if colon is not None:
            entries.append((start, stop, text[start:colon].strip(), text[colon + 1:end].strip()))
        elif start is not None and text[start:end].strip():
            raise ValueError
    while index < len(text):
        found = RON_SKIP.match(text, index)
        if found:
            if start is None and depth == 1 and not found[0].startswith("/"):
                start = index
            index = found.end()
            continue
        char = text[index]
        if char in "([{":
            if depth == 1 and start is None:
                start = index
            if depth == 0 and char == "{":
                if opened:
                    raise ValueError
                opened = True
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth < 0:
                raise ValueError
            if depth == 0 and opened:
                finish(index, index)
                start = colon = None
        elif depth == 1 and opened:
            if char == ",":
                finish(index, index + 1)
                start = colon = None
            elif char == ":" and colon is None:
                colon = index
            elif start is None and not char.isspace():
                start = index
        index += 1
    if depth or text.strip() and not opened:
        raise ValueError
    return entries


def ron_accel(key):
    mods = re.search(r"modifiers\s*:\s*\[([^\]]*)\]", key)
    name = re.search(r'\bkey\s*:\s*(?:Some\(\s*)?"([^"]*)"', key)
    return "".join(f"<{mod.strip()}>" for mod in (mods[1] if mods else "").split(",") if mod.strip()) + (
        name[1] if name else "")


def ron_command(value):
    found = re.fullmatch(r'Spawn\(\s*("(?:[^"\\]|\\.)*")\s*,?\s*\)', value, re.S)
    try:
        return json.loads(found[1]) if found else ""
    except ValueError:
        return ""


class Cosmic(Direct):
    """Settings → Input Devices → Keyboard → Shortcuts → Custom, in COSMIC's own config folder.

    A custom shortcut covers a default one with the same key, so nothing needs to be released.
    """
    folder = "cosmic/com.system76.CosmicSettings.Shortcuts/v1"

    @property
    def file(self):
        return Path(os.path.realpath(Path(GLib.get_user_config_dir()) / self.folder / "custom"))

    def read(self):
        try:
            text = self.file.read_text()
        except FileNotFoundError:
            return "", []
        except UnicodeDecodeError:
            raise ValueError("COSMIC’s shortcuts file can’t be read, so it was left alone.") from None
        try:
            return text, ron_entries(text)
        except ValueError:
            raise ValueError("COSMIC’s shortcuts file can’t be read, so it was left alone.") from None

    def bindings(self):
        try:
            return {ours(ron_command(value)): canonical(ron_accel(key)) for _, _, key, value in self.read()[1]
                    if ours(ron_command(value))}
        except (OSError, ValueError):
            return {}

    def conflicts(self, accel):
        if parse(accel) is None:
            return []
        for _, _, key, value in self.read()[1]:
            if same(ron_accel(key), accel) and not ours(ron_command(value)):
                if value == "Disable":  # The person turned the default off; ours takes its place.
                    return [Conflict("a shortcut you turned off", False, [key, value])]
                label = re.search(r'description\s*:\s*Some\(\s*"((?:[^"\\]|\\.)*)"', key)
                return [Conflict(label[1] if label else ron_command(value) or self.title(value))]
        roots = (GLib.get_user_config_dir(), *GLib.get_system_data_dirs())
        for root in roots:
            try:
                defaults = ron_entries((Path(root) / self.folder / "defaults").read_text())
            except (FileNotFoundError, NotADirectoryError):
                continue
            except ValueError:
                raise ValueError("COSMIC’s own shortcuts can’t be read, so nothing was changed.") from None
            return [Conflict(self.title(value), False) for _, _, key, value in defaults
                    if same(ron_accel(key), accel)]
        return []

    def title(self, value):
        return pretty(value.replace("System(", "").replace("(", " ").replace(")", " "))

    def edit(self, drop, add):
        text, entries = self.read()
        for start, end, key, value in reversed(entries):
            if drop(key, value):
                lead = len(text[:start].rstrip(" \t"))
                if lead and text[lead - 1] == "\n":
                    start = lead - 1
                text = text[:start] + text[end:]
        if add:
            if not text.strip():
                text = "{\n}\n"
            # After any leading comments and attributes, which may contain brackets themselves.
            index = 0
            while text[index] != "{":
                found = RON_SKIP.match(text, index)
                index = found.end() if found else index + 1
            text = text[:index + 1] + "".join(f"\n    {key}: {value}," for key, value in add) + text[index + 1:]
        ron_entries(text)  # Never write something COSMIC would reject.
        self.write(text)

    def write(self, text):
        file = self.file
        file.parent.mkdir(parents=True, exist_ok=True)
        mode = file.stat().st_mode & 0o777 if file.exists() else 0o644
        # COSMIC watches this folder and skips files with this prefix.
        with tempfile.NamedTemporaryFile("w", dir=file.parent, prefix=".atomicwrite", delete=False) as temp:
            temp.write(text)
        os.chmod(temp.name, mode)
        os.replace(temp.name, file)

    def store(self, wanted):
        add = []
        for title, accel, command in wanted.values():
            mods, name = split(accel)
            quoted = [json.dumps(text, ensure_ascii=False) for text in (name, title, command)]
            add.append((f"(modifiers: [{', '.join(mods)}], key: {quoted[0]}, description: Some({quoted[1]}))",
                        f"Spawn({quoted[2]})"))
        if add or self.bindings():
            self.edit(lambda key, value: ours(ron_command(value)), add)

    def release(self, accel, token):
        self.edit(lambda key, value: [key, value] == token, [])

    def restore(self, accel, token):
        if not any(same(ron_accel(key), accel) for _, _, key, _ in self.read()[1]):
            self.edit(lambda key, value: False, [token])


BACKENDS = {"gnome": Gnome, "kde": Kde, "cinnamon": Cinnamon, "cosmic": Cosmic, "xfce": Xfce, "mate": Mate}


def backend(ident=None, session=None):
    ident = ident or detect()
    if session is None:
        session = os.environ.get("XDG_SESSION_TYPE", "")
    if ident == "xfce" and session == "wayland":
        return Manual(ident)  # xfsettingsd grabs keys on X11 only; on Wayland the compositor has them.
    return BACKENDS.get(ident, Manual)(ident)


# What the app calls

def bindings():
    """Gnopilot's own shortcuts that are set on this desktop, as {"toggle" or a capture: accelerator}."""
    return backend().bindings()


def conflicts(accel):
    """Names of what already uses accel. bind() refuses if any is .blocking, and otherwise replaces them.

    Only a preview: it is also empty if the desktop doesn't answer, but bind() then refuses and says so.
    """
    try:
        return backend().conflicts(accel)
    except (OSError, ValueError, GLib.Error):
        return []


def apply(accel, command=None, keep=None):
    """bind(), but waits. For ./setup and tests; in the app use bind()."""
    with _lock:
        result = backend().bind(accel, command or launch_command(), keep)
        if result.ok:
            remembered_path().unlink(missing_ok=True)  # What is set now counts, also after it is deleted.
        return result


def remove(remember=False):
    """unbind(), but waits."""
    with _lock:
        host = backend()
        found = host.bindings()
        result = host.unbind()
        if result.ok and remember and found.get("toggle"):
            write_json(remembered_path(), found)
        elif result.ok:
            remembered_path().unlink(missing_ok=True)
        return result


def remove_everywhere():
    """Before uninstalling: remove() on every desktop this person used Gnopilot on, and autostart.

    Returns what could not be removed, as sentences.
    """
    here, problems = detect(), []
    for ident, kind in BACKENDS.items():
        host = kind(ident)
        with _lock:
            # Another desktop's service is usually not running here; that matters only if a key was set there.
            result = host.unbind()
        if not result.ok:
            problems.append(result.message if ident == here else
                            f"Sign in to {NAMES[ident]} and run this again to remove its shortcut.")
    remembered_path().unlink(missing_ok=True)
    set_autostart(False)
    return problems


def bind(accel, done):
    """Make accel show Gnopilot. done(Result) is called once, on the main loop."""
    run(lambda: apply(accel), done)


def unbind(done, remember=False):
    """Remove Gnopilot's shortcuts, whenever they were set, and give back any key they took.

    This is "No Shortcut". With remember, for turning the launcher off, rebind() can set them again.
    """
    run(lambda: remove(remember), done)


def remembered():
    """The shortcuts unbind(remember=True) removed, as bindings() returned them."""
    return read_json(remembered_path(), {})


def rebind(done):
    """Set the remembered shortcuts again. Ok with an empty accel when there is nothing to restore."""
    def work():
        found, have = remembered(), bindings()
        if have.get("toggle") or not found.get("toggle"):
            remembered_path().unlink(missing_ok=True)
            return Result(True, have.get("toggle", ""))
        return apply(found["toggle"], keep=found)
    run(work, done)


def remembered_path():
    return data_dir() / "launcher-shortcut.json"


_lock = threading.Lock()


def run(work, done):
    def attempt():
        try:
            return work()
        except Exception as error:  # done must always hear back.
            return Result(False, message=explain(error, NAMES[detect()] if detect() != "other" else ""))

    def report(result):
        done(result)
        return GLib.SOURCE_REMOVE

    if backend().slow:  # D-Bus: never make the window wait for another process.
        threading.Thread(target=lambda: GLib.idle_add(report, attempt()), daemon=True).start()
    else:
        GLib.idle_add(lambda: report(attempt()))


def snippet(accel, env=None):
    """Snippet(text to paste or enter, where it goes) for a shortcut the person adds themselves."""
    env = os.environ if env is None else env
    ident, command = detect(env), launch_command()
    mods, key = split(accel)
    config = env.get("XDG_CONFIG_HOME") or "~/.config"
    if ident == "niri":
        words = " ".join(json.dumps(word, ensure_ascii=False) for word in shlex.split(command))
        return Snippet(f"{'+'.join([*mods, key])} {{ spawn {words}; }}",
                       f"{config}/niri/config.kdl, inside binds {{ }}", "config.kdl")
    if ident == "sway":
        names = {"Super": "Mod4", "Alt": "Mod1"}
        return Snippet(f"bindsym {'+'.join([*(names.get(mod, mod) for mod in mods), key])} exec {command}",
                       f"{config}/sway/config", "config")
    if ident == "hyprland":
        folder = Path(config).expanduser() / "hypr"
        upper = [mod.upper() for mod in mods]
        if (folder / "hyprland.lua").exists() or not (folder / "hyprland.conf").exists():
            quoted = json.dumps(command, ensure_ascii=False)
            return Snippet(f'hl.bind("{" + ".join([*upper, key])}", hl.dsp.exec_cmd({quoted}))',
                           f"{config}/hypr/hyprland.lua", "hyprland.lua")
        return Snippet(f"bind = {' '.join(upper)}, {key}, exec, {command.replace('#', '##')}",
                       f"{config}/hypr/hyprland.conf", "hyprland.conf")
    if env.get("LABWC_PID") or "labwc" in env.get("XDG_CURRENT_DESKTOP", "").lower():
        combo = "-".join([*({"Super": "W", "Ctrl": "C", "Alt": "A", "Shift": "S"}[mod] for mod in mods), key])
        folder = "xfce4/labwc" if ident == "xfce" else "labwc"
        return Snippet(f"<keybind key={quoteattr(combo)}>\n"
                       f"  <action name=\"Execute\" command={quoteattr(command)} />\n</keybind>",
                       f"{config}/{folder}/rc.xml, inside <keyboard>", "rc.xml")
    return Snippet(command, "your desktop’s keyboard settings, as the command of a new shortcut")
