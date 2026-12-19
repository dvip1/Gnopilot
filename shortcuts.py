"""GNOME-wide commands and focused-window shortcuts."""
from gi.repository import Gdk, Gio, Gtk

SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
KEY = "custom-keybindings"
BASE = "/" + SCHEMA.replace(".", "/") + "/" + KEY + "/hermes-launcher"
TOGGLE = BASE + "/"
# Suffix, display name, extra modifier on the physical Copilot key.
CAPTURES = (("selection", "Attach selection", "Ctrl"),
            ("screen", "Capture screen", "Alt"))

LOCAL = {
    "selection": ("Alt+S", "<Alt>s"),
    "screen": ("Alt+A", "<Alt>a"),
    "window": ("Alt+W", "<Alt>w"),
    "clipboard": ("Alt+V", "<Alt>v"),
    "attach": ("Ctrl+O", "<Ctrl>o"),
    "history": ("Ctrl+H", "<Ctrl>h"),
    "pin": ("Ctrl+P", "<Ctrl>p"),
    "preferences": ("Ctrl+,", "<Ctrl>comma"),
    "voice": ("Ctrl+Space", "<Ctrl>space"),
    "new": ("Ctrl+N", "<Ctrl>n"),
    "stop": ("Ctrl+.", "<Ctrl>period"),
    "quit": ("Ctrl+Q", "<Ctrl>q"),
    "fullscreen": ("F11", "F11"),
    "expand": ("Ctrl+E", "<Ctrl>e"),
}
KEYS = {tuple(Gtk.accelerator_parse(accel)[1:]): name for name, (_, accel) in LOCAL.items()}


def local_action(key, mods):
    return KEYS.get((Gdk.keyval_to_lower(key), mods & Gtk.accelerator_get_default_mod_mask()))


def capture_path(name):
    return BASE + "-" + name + "/"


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


def binding_label(binding):
    if is_copilot(binding):
        return "Copilot"
    parsed = Gtk.accelerator_parse(binding)
    return Gtk.accelerator_get_label(*parsed[1:]) if parsed[0] else binding


def configured():
    """The global Hermes shortcuts GNOME actually has, as {name: label}. Empty without the schema."""
    source = Gio.SettingsSchemaSource.get_default()
    if source is None or source.lookup(SCHEMA, True) is None:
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
                found[name] = capture_label(binding, modifier) if modifier else binding_label(binding)
        return found
    except Exception:  # A broken or foreign settings schema must never block the launcher.
        return {}


def empty_hint(found):
    """One line for the start view naming only shortcuts that work right now."""
    parts = []
    if "toggle" in found:
        parts.append(found["toggle"] + " opens Hermes")
    for name, text in (("selection", "attaches selected text"), ("screen", "captures the screen")):
        if name in found:
            parts.append(f"{found[name]} {text} from any app")
        else:
            parts.append(f"{LOCAL[name][0]} {text}")
    parts.append(LOCAL["voice"][0] + " dictates")
    return " · ".join(parts)
