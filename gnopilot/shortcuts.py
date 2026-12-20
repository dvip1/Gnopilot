"""GNOME-wide commands and focused-window shortcuts."""
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
KEY = "custom-keybindings"
BASE = "/" + SCHEMA.replace(".", "/") + "/" + KEY + "/gnopilot"
LEGACY_BASE = "/" + SCHEMA.replace(".", "/") + "/" + KEY + "/hermes-launcher"
TOGGLE = BASE + "/"
LEGACY_TOGGLE = LEGACY_BASE + "/"
# Suffix, display name, extra modifier on the physical Copilot key.
CAPTURES = (("selection", "Attach selection", "Ctrl"),
            ("screen", "Capture screen", "Alt"))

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
    "stop": ("Ctrl+.", "<Ctrl>period"),
    "quit": ("Ctrl+Q", "<Ctrl>q"),
    "fullscreen": ("F11", "F11"),
    "expand": ("Ctrl+E", "<Ctrl>e"),
    "shortcuts": ("Ctrl+?", "<Ctrl>question"),
}
# The Keyboard Shortcuts window, in reading order. "slash" opens quick actions from the composer.
# Items are (name, title) or (name, title, subtitle); "pin" and "browse" are deliberately distinct keys.
GROUPS = (
    ("Compose", (("quick", "Quick actions"), ("newline", "New line"), ("attach", "Choose files"),
                 ("selection", "Attach selection"), ("clipboard", "Attach clipboard"),
                 ("screen", "Capture screen"), ("window", "Attach window title"),
                 ("voice", "Dictate while held"))),
    ("Conversation", (("new", "New conversation"), ("history", "Search Chats"),
                      ("stop", "Stop response"), ("expand", "Open in a window or collapse"),
                      ("fullscreen", "Toggle fullscreen"), ("pin", "Pin window", "Launcher only"))),
    ("App window", (("browse", "Browse files"),)),
    ("General", (("preferences", "Preferences"), ("shortcuts", "Keyboard shortcuts"),
                 ("escape", "Hide or dismiss"), ("quit", "Quit"))),
)
# Keys shown in the dialog that are handled directly by widgets instead of LOCAL.
# GTK 4.24 renders "Escape" as Escape and "<Shift>Return" as Shift+↵ in Adw.ShortcutsItem.
DISPLAY = {"newline": "<Shift>Return", "escape": "Escape"}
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
