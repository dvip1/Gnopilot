"""GNOME-wide commands and focused-window shortcuts."""
import json
import os
from pathlib import Path
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
KEY = "custom-keybindings"
BASE = "/" + SCHEMA.replace(".", "/") + "/" + KEY + "/gnopilot"
LEGACY_BASE = "/" + SCHEMA.replace(".", "/") + "/" + KEY + "/hermes-launcher"
TOGGLE = BASE + "/"
LEGACY_TOGGLE = LEGACY_BASE + "/"
# Suffix, display name, extra modifier on the physical Copilot key.
CAPTURES = (("selection", "Attach Selected Text", "Ctrl"),
            ("screen", "Capture Screen", "Alt"))

LOCAL = {
    "selection": ("Shift+Ctrl+S", "<Shift><Ctrl>s"),
    "screen": ("Shift+Ctrl+A", "<Shift><Ctrl>a"),
    "window": ("Shift+Ctrl+W", "<Shift><Ctrl>w"),
    "clipboard": ("Shift+Ctrl+V", "<Shift><Ctrl>v"),
    "attach": ("Ctrl+O", "<Ctrl>o"),
    "history": ("Ctrl+F", "<Ctrl>f"),
    "pin": ("Shift+Ctrl+P", "<Shift><Ctrl>p"),
    # Ctrl+P opens the workspace Files tab in the app window (compact mode keeps it free).
    "browse": ("Ctrl+P", "<Ctrl>p"),
    "preferences": ("Ctrl+,", "<Ctrl>comma"),
    "voice": ("Ctrl+Space", "<Ctrl>space"),
    "new": ("Ctrl+N", "<Ctrl>n"),
    # Tabs exist in the app window only.
    "newtab": ("Ctrl+T", "<Ctrl>t"),
    "closetab": ("Ctrl+W", "<Ctrl>w"),
    "reopentab": ("Shift+Ctrl+T", "<Shift><Ctrl>t"),
    "stop": ("Ctrl+.", "<Ctrl>period"),
    "quit": ("Ctrl+Q", "<Ctrl>q"),
    "fullscreen": ("F11", "F11"),
    "expand": ("Ctrl+E", "<Ctrl>e"),
    "shortcuts": ("Ctrl+?", "<Ctrl>question"),
}
# The Keyboard Shortcuts window, in reading order. "slash" opens quick actions from the composer.
# Items are (name, title) or (name, title, subtitle); "pin" and "browse" are deliberately distinct keys.
GROUPS = (
    ("Compose", (("quick", "Quick Actions"), ("shell", "Run a Command"), ("newline", "New Line"),
                 ("attach", "Choose Files"),
                 ("selection", "Attach Selected Text"), ("clipboard", "Attach Clipboard Text"),
                 ("screen", "Capture Screen"), ("window", "Attach Window Title"),
                 ("voice", "Dictate While Held"))),
    ("Chat", (("new", "New Chat"), ("history", "Search Chats"),
                      ("stop", "Stop Reply"), ("expand", "Switch Window Mode"),
                      ("fullscreen", "Fullscreen"), ("pin", "Pin Window", "Launcher only"))),
    ("App Window", (("newtab", "New Tab"), ("closetab", "Close Tab"), ("reopentab", "Reopen Closed Tab"),
                    ("nexttab", "Next Tab"), ("browse", "Browse Files"))),
    ("General", (("preferences", "Preferences"), ("shortcuts", "Keyboard Shortcuts"),
                 ("escape", "Hide or Dismiss"), ("quit", "Quit"))),
)
# Keys shown in the dialog that are handled directly by widgets instead of LOCAL.
# GTK 4.24 renders "Escape" as Escape and "<Shift>Return" as Shift+↵ in Adw.ShortcutsItem.
DISPLAY = {"shell": "exclam", "nexttab": "<Ctrl>Tab", "newline": "<Shift>Return", "escape": "Escape"}
QUICK = "slash"
KEYS = {tuple(Gtk.accelerator_parse(accel)[1:]): name for name, (_, accel) in LOCAL.items()}
KEYS[(Gdk.KEY_question, Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK)] = "shortcuts"


def local_action(key, mods):
    return KEYS.get((Gdk.keyval_to_lower(key), mods & Gtk.accelerator_get_default_mod_mask()))


def capture_path(name, base=BASE):
    return base + "-" + name + "/"


def is_copilot(binding):
    # Don't layer new global combinations onto a user's unrelated custom key.
    return any(Gtk.accelerator_parse(binding) == Gtk.accelerator_parse("<Shift><Super>" + key)
               for key in ("F23", "XF86TouchpadOff"))


def capture_label(binding, modifier):
    parsed = Gtk.accelerator_parse(binding)
    if not parsed[0]:
        return binding
    for key in ("F23", "XF86TouchpadOff"):
        if parsed == Gtk.accelerator_parse(f"<{modifier}><Shift><Super>{key}"):
            return modifier + "+Copilot"
    return Gtk.accelerator_get_label(*parsed[1:])


# Choices offered by ./setup. None stands for the detected Copilot mapping.
KEY_CHOICES = (("Copilot Key", None), ("Alt+Space", "<Alt>space"),
               ("Super+Space", "<Super>space"), ("Ctrl+Alt+Space", "<Ctrl><Alt>space"))
# GNOME's own keybinding lists, which grab a key before custom shortcuts see it.
SYSTEM_SCHEMAS = ("org.gnome.desktop.wm.keybindings", "org.gnome.shell.keybindings",
                  "org.gnome.mutter.keybindings", "org.gnome.mutter.wayland.keybindings",
                  "org.gnome.settings-daemon.plugins.media-keys")


def normalize_accel(text):
    """Accept GTK accelerators ('<Alt>space') and plain labels ('Alt+Space', 'copilot')."""
    text = (text or "").strip()
    if not text or text.startswith("<") or "+" not in text:
        return text
    *mods, key = [part.strip() for part in text.split("+")]
    aliases = {"ctrl": "Ctrl", "control": "Ctrl", "alt": "Alt", "shift": "Shift",
               "super": "Super", "win": "Super", "meta": "Super"}
    if not key or any(m.lower() not in aliases for m in mods):
        return text
    if len(key) > 1 and Gdk.keyval_from_name(key) == Gdk.KEY_VoidSymbol:
        key = key.lower()
    elif len(key) == 1:
        key = key.lower()
    return "".join("<" + aliases[m.lower()] + ">" for m in mods) + key


def system_conflicts(binding):
    """Built-in GNOME keybindings that use binding, as [(schema, key, accel)]."""
    parsed = Gtk.accelerator_parse(binding)
    source = Gio.SettingsSchemaSource.get_default()
    if not parsed[0] or source is None:
        return []
    found = []
    for schema_id in SYSTEM_SCHEMAS:
        schema = source.lookup(schema_id, True)
        if schema is None:
            continue
        settings = Gio.Settings.new(schema_id)
        for name in schema.list_keys():
            if schema.get_key(name).get_value_type().dup_string() != "as":
                continue
            for accel in settings.get_strv(name):
                if Gtk.accelerator_parse(accel) == parsed:
                    found.append((schema_id, name, accel))
    return found


# Friendlier names for the GNOME keybindings a toggle key most often replaces.
SYSTEM_NAMES = {"activate-window-menu": "Window Menu", "switch-input-source": "Switch Input Source",
                "toggle-overview": "Activities Overview", "toggle-message-tray": "Notification List"}


def system_name(schema_id, name):
    if name in SYSTEM_NAMES:
        return SYSTEM_NAMES[name]
    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup(schema_id, True) if source else None
    summary = schema.get_key(name).get_summary() if schema and schema.has_key(name) else ""
    return summary or name.replace("-", " ").title()


def copilot_binding():
    """The accelerator the Copilot key sends on this keyboard."""
    display = Gdk.Display.get_default()
    symbol = "F23"
    if display:
        success, _, vals = display.map_keycode(201)
        if success and vals and Gdk.keyval_name(vals[0]) == "XF86TouchpadOff":
            symbol = "XF86TouchpadOff"
    return "<Shift><Super>" + symbol


def shell_quote_arg(value):
    """Quote one argument for a GNOME custom shortcut command, the way ./setup always has."""
    text = str(value)
    if any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise ValueError(f"Unsupported control character in path: {text!r}")
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
    return '"' + escaped + '"'


def data_dir():
    return Path(GLib.get_user_data_dir()) / "gnopilot"


def released_path():
    """GNOME keybindings given up for the toggle key, so uninstall can give them back."""
    return data_dir() / "released-keybindings.json"


def read_released():
    try:
        return [tuple(item) for item in json.loads(released_path().read_text())]
    except (OSError, ValueError, TypeError):
        return []


def launch_command():
    """The command a GNOME shortcut runs to reach this launcher."""
    script = Path(sys.argv[0]).absolute() if sys.argv and sys.argv[0] else None
    if script and script.name != "launcher.py" and os.access(script, os.X_OK) and script.parent.name == "bin":
        return str(script)  # A packaged /usr/bin/gnopilot entry point.
    if not script or script.name != "launcher.py":
        installed = data_dir() / "launcher.py"
        script = installed if installed.exists() else Path(__file__).resolve().parents[1] / "launcher.py"
    python = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable
    return python + " " + shell_quote_arg(script)


def apply_toggle(binding, command=None):
    """Point Gnopilot's GNOME shortcut at binding, freeing a built-in GNOME key if needed.

    Returns the names of the GNOME keybindings released. Raises ValueError when another
    custom shortcut already uses the key.
    """
    parsed = Gtk.accelerator_parse(binding)
    if not parsed[0] or not parsed[1]:
        raise ValueError("Not a key combination")
    command = command or launch_command()
    settings = Gio.Settings.new(SCHEMA)
    paths = list(settings.get_strv(KEY))
    entry = lambda location: Gio.Settings.new_with_path(SCHEMA + ".custom-keybinding", location)
    ours = {TOGGLE, *(capture_path(n) for n, _, _ in CAPTURES)}
    for location in paths:
        if location not in ours and Gtk.accelerator_parse(entry(location).get_string("binding")) == parsed:
            raise ValueError(f"Already used by “{entry(location).get_string('name') or 'another shortcut'}”")
    # Give back keys released for an earlier choice, then release this one's.
    conflicts = system_conflicts(binding)
    previous = read_released()
    conflicts += [item for item in previous if item not in conflicts and Gtk.accelerator_parse(item[2]) == parsed]
    for schema_id, name, accel in previous:
        if (schema_id, name, accel) in conflicts:
            continue
        keys = Gio.Settings.new(schema_id)
        current = list(keys.get_strv(name))
        if accel not in current:
            keys.set_strv(name, current + [accel])
    for schema_id, name, accel in conflicts:
        keys = Gio.Settings.new(schema_id)
        keys.set_strv(name, [a for a in keys.get_strv(name) if a != accel])
    record = released_path()
    if conflicts:
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps(sorted(conflicts)))
        record.chmod(0o600)
    else:
        record.unlink(missing_ok=True)

    toggle = entry(TOGGLE)
    toggle.set_string("name", "Gnopilot")
    toggle.set_string("command", command)
    toggle.set_string("binding", binding)
    if TOGGLE not in paths:
        paths.append(TOGGLE)
    # The Ctrl and Alt capture keys only make sense layered on the physical Copilot key.
    for name, title, modifier in CAPTURES:
        location = capture_path(name)
        item = entry(location)
        if not is_copilot(binding):
            if location in paths and item.get_string("command") == command + " --" + name:
                paths.remove(location)
            continue
        accel = "<" + modifier + ">" + binding
        taken = any(p != location and Gtk.accelerator_parse(entry(p).get_string("binding"))
                    == Gtk.accelerator_parse(accel) for p in paths)
        if taken:
            continue
        item.set_string("name", "Gnopilot — " + title)
        item.set_string("command", command + " --" + name)
        item.set_string("binding", accel)
        if location not in paths:
            paths.append(location)
    settings.set_strv(KEY, paths)
    Gio.Settings.sync()
    return [system_name(s, n) for s, n, _ in conflicts]


def binding_label(binding):
    if is_copilot(binding):
        return "Copilot"
    parsed = Gtk.accelerator_parse(binding)
    return Gtk.accelerator_get_label(*parsed[1:]) if parsed[0] else binding


def global_bindings():
    """The global shortcuts GNOME actually has, as {name: (binding, modifier)}. Empty without the schema."""
    source = Gio.SettingsSchemaSource.get_default()
    if (source is None or source.lookup(SCHEMA, True) is None
            or source.lookup(SCHEMA + ".custom-keybinding", True) is None):
        return {}
    try:
        paths = Gio.Settings.new(SCHEMA).get_strv(KEY)
        found = {}
        for name, path, modifier in (("toggle", TOGGLE, None),
                                     *((n, capture_path(n), m) for n, _, m in CAPTURES)):
            if path not in paths:
                continue
            binding = Gio.Settings.new_with_path(SCHEMA + ".custom-keybinding", path).get_string("binding")
            if binding:
                found[name] = binding, modifier
        return found
    except Exception:  # A broken or foreign settings schema must never block the launcher.
        return {}


def configured():
    """The global shortcuts as {name: label}, naming the Copilot key where it is used."""
    return {name: capture_label(binding, modifier) if modifier else binding_label(binding)
            for name, (binding, modifier) in global_bindings().items()}


def shortcuts_dialog():
    """Every shortcut, read-only. Global ones are changed in GNOME Settings → Keyboard."""
    dialog = Adw.ShortcutsDialog()
    found = global_bindings()
    if found:
        section = Adw.ShortcutsSection(title="From any app")
        titles = {"toggle": "Show Gnopilot", **{name: title for name, title, _ in CAPTURES}}
        for name, (binding, modifier) in found.items():
            label = capture_label(binding, modifier) if modifier else binding_label(binding)
            copilot = "Copilot" in label
            section.add(Adw.ShortcutsItem(title=titles[name], subtitle=label if copilot else "",
                                          accelerator=binding))
        dialog.add(section)
    for title, items in GROUPS:
        section = Adw.ShortcutsSection(title=title)
        for entry in items:
            name, item_title, *rest = entry
            accelerator = (QUICK if name == "quick" else
                           DISPLAY[name] if name in DISPLAY else LOCAL[name][1])
            kwargs = {"subtitle": rest[0]} if rest else {}
            section.add(Adw.ShortcutsItem(title=item_title, accelerator=accelerator, **kwargs))
        dialog.add(section)
    return dialog


def action_tip(title, name, found=None):
    """A tooltip naming the keys that work right now: the local key, then any global shortcut."""
    keys = [LOCAL[name][0]] if name in LOCAL else []
    if found and name in found:
        keys.append(found[name] + " from any app")
    return f"{title} ({' · '.join(keys)})" if keys else title
