"""Set-up pieces the welcome tour and Preferences share: keys, config snippets and Voice Typing."""
import os
from pathlib import Path
import shutil

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import desktops
from .actions import voice_install_steps, whisper_python
from .shortcuts import binding_label

MANUAL_KEY = "<Alt>space"  # The key a config snippet starts with.
CSS = """
/* A status page spreads out any box inside a clamp. These set their own spacing. */
.tight { border-spacing: 0; }
.snippet-path { padding: 6px 6px 6px 14px; min-height: 34px; }
.snippet-text { padding: 14px; }
"""


def keycaps(accel):
    """The keys of a shortcut as keycaps, in the words used elsewhere: "Space" and "Copilot", not a symbol or F23."""
    from .desktop import _Shortcut
    label = binding_label(accel)
    names = [*label[:-1].split("+")[:-1], "+"] if label.endswith("++") else label.split("+")
    box = _Shortcut(valign=Gtk.Align.CENTER)
    for name in names:
        box.append(Gtk.Label(label=name, css_classes=["keycap"]))
    box.update_property([Gtk.AccessibleProperty.LABEL], [label])
    return box


def announce(widget, text):
    """Say something to screen readers that only changed on screen."""
    if text:
        widget.announce(text, Gtk.AccessibleAnnouncementPriority.MEDIUM)


def extension_text(launcher):
    """What the GNOME extension adds. Keeping the launcher open works without it, so that isn't named."""
    return ("Adds a top bar icon, always-on-top and pasting" if launcher
            else "Adds a top bar icon and pasting into apps")


# Desktops whose shortcuts live in a config file, or in settings we can't write

def config_name(desktop):
    """"niri config", or just "config" when the desktop has no name of its own."""
    return "config" if desktop.name == "your desktop" else f"{desktop.name} config"


def reload_hint(desktop, file):
    """niri and Hyprland notice a saved config. Sway and labwc have to be told."""
    name = {"config": desktop.name, "rc.xml": "labwc"}.get(file)
    return f"Then reload {name}" if name else ""


def copy_button(text):
    """A Copy button that says so. text is a function, read when it is pressed."""
    button = Gtk.Button(label="Copy", valign=Gtk.Align.CENTER)

    def copy(_):
        button.get_clipboard().set(text())
        button.set_label("Copied")
        announce(button, "Copied")
        GLib.timeout_add_seconds(2, lambda: button.set_label("Copy") or False)
    button.connect("clicked", copy)
    return button


class SnippetBox(Gtk.Box):
    """The key to use, and the config line that sets it."""

    def __init__(self, accel=MANUAL_KEY, changed=lambda accel: None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12, css_classes=["tight"])
        self.changed = changed
        self.keys = Adw.Bin(valign=Gtk.Align.CENTER)
        key = Adw.ActionRow(title="Key", activatable=True, use_markup=False)
        key.add_suffix(self.keys)
        key.add_suffix(Gtk.Image(icon_name="go-next-symbolic", accessible_role=Gtk.AccessibleRole.PRESENTATION))
        key.connect("activated", lambda *_: KeyRecorder(self.show_key, manual=True).present(self))
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        rows.append(key)
        self.append(rows)

        self.path = Gtk.Label(xalign=0, hexpand=True, wrap=True, wrap_mode=2, css_classes=["dim-label", "caption"])
        top = Gtk.Box(spacing=12, css_classes=["snippet-path"])
        top.append(self.path)
        top.append(copy_button(self.text))
        self.code = Gtk.Label(xalign=0, wrap=True, wrap_mode=2, selectable=True, focusable=False,
                              css_classes=["monospace", "snippet-text"])
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["card", "tight"])
        card.append(top)
        card.append(Gtk.Separator())
        card.append(self.code)
        self.append(card)
        self.hint = Gtk.Label(css_classes=["dim-label", "caption"], visible=False)
        self.append(self.hint)
        self.show_key(accel)

    def text(self):
        return self.snippet.text

    def show_key(self, accel):
        self.accel = accel
        self.snippet = desktops.snippet(accel)
        self.keys.set_child(keycaps(accel))
        self.path.set_label(self.snippet.path_hint)
        self.code.set_label(self.snippet.text)
        hint = reload_hint(desktops.current(), self.snippet.file)
        self.hint.set_label(hint)
        self.hint.set_visible(bool(hint))
        self.changed(accel)


class SnippetDialog(Adw.Dialog):
    def __init__(self):
        super().__init__(title="Shortcut", content_width=440)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=10, margin_bottom=24,
                       margin_start=24, margin_end=24)
        body.append(Gtk.Label(label=f"Add this to your {config_name(desktops.current())}", wrap=True,
                              css_classes=["dim-label"]))
        self.box = SnippetBox()
        body.append(self.box)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(
            child=body, hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True))
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)


# Recording a key

class KeyRecorder(Adw.Dialog):
    """Record a key combination, like GNOME Settings' Set Shortcut dialog.

    done(accel) gets a key nothing else needs, or one the person agreed to replace. manual skips that
    check, on desktops where we can't see it. With clearable, Backspace calls done("") for no shortcut.
    """

    def __init__(self, done, *, manual=False, current="", clearable=False):
        super().__init__(title="Set Shortcut", content_width=360)
        self.done, self.manual, self.current, self.clearable = done, manual, current, clearable
        self.accel = None  # What was pressed, once something else turns out to use it.
        self.surface = None
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=18, margin_bottom=30,
                       margin_start=24, margin_end=24)
        self.picture = Adw.Bin(height_request=64)
        self.icon = Gtk.Image(icon_name="input-keyboard-symbolic", pixel_size=64, css_classes=["dim-label"],
                              accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.picture.set_child(self.icon)
        body.append(self.picture)
        self.prompt = Gtk.Label(label="Press your keyboard shortcut…", wrap=True, justify=Gtk.Justification.CENTER)
        body.append(self.prompt)
        self.help = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, css_classes=["dim-label", "caption"],
                              label="Press Esc to cancel" + (" or Backspace for no shortcut" if clearable else ""))
        body.append(self.help)
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel)
        self.replace = Gtk.Button(label="Replace", css_classes=["suggested-action"], visible=False)
        self.replace.connect("clicked", lambda *_: self.accept(self.accel))
        header.pack_end(self.replace)
        view = Adw.ToolbarView(content=body)
        view.add_top_bar(header)
        self.set_child(view)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.pressed)
        self.add_controller(keys)
        # Let keys the desktop would act on, such as Alt+Space, reach this dialog while it is open.
        self.connect("map", lambda *_: self.inhibit(True))
        self.connect("closed", lambda *_: self.inhibit(False))

    def inhibit(self, on):
        if on:
            root = self.get_root()
            self.surface = root.get_surface() if root else None
            if isinstance(self.surface, Gdk.Toplevel):
                self.surface.inhibit_system_shortcuts(None)
        elif isinstance(self.surface, Gdk.Toplevel):
            self.surface.restore_system_shortcuts()
            self.surface = None

    def say(self, text):
        self.prompt.set_label(text)
        announce(self, text)

    def pressed(self, _controller, keyval, _keycode, state):
        mods = state & Gtk.accelerator_get_default_mod_mask()
        plain = not mods & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK)
        if keyval == Gdk.KEY_Escape and not mods:
            self.close()
            return True
        if self.accel and plain and keyval in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab, Gdk.KEY_Return,
                                               Gdk.KEY_KP_Enter, Gdk.KEY_space):
            return False  # There is a choice to make now, so these work the buttons.
        if keyval == Gdk.KEY_BackSpace and not mods and self.clearable:
            self.accept("")
            return True
        keyval = Gdk.keyval_to_lower(keyval)
        if not Gtk.accelerator_valid(keyval, mods):
            return True  # A modifier on its own: wait for the rest of the combination.
        if plain:
            self.say("Include Ctrl, Alt or Super")
            return True
        accel = Gtk.accelerator_name(keyval, mods)
        if self.manual or desktops.same(accel, self.current):
            self.accept(accel)
        else:
            desktops.run(lambda: desktops.conflicts(accel), lambda found: self.checked(accel, found))
        return True

    def checked(self, accel, found):
        if not self.get_mapped():
            return
        if not isinstance(found, list) or not found:  # Not knowing is no reason to refuse; bind() checks again.
            self.accept(accel)
            return
        self.accel = accel
        used = next((name for name in found if name.blocking), None)
        self.picture.set_child(keycaps(accel))
        self.picture.get_child().set_halign(Gtk.Align.CENTER)
        self.replace.set_visible(used is None)
        self.help.set_label("Press another shortcut" if used else "Replace it, or press another shortcut")
        self.say(desktops.CONFLICT_WARNING.format(used) if used else f"Used by {found[0]}")
        if used is None:
            self.replace.grab_focus()

    def accept(self, accel):
        self.close()
        self.done(accel)


# Voice Typing

def find_uv():
    """uv, also where its own installer puts it: a desktop session's PATH often leaves that out."""
    return shutil.which("uv") or shutil.which("uv", path=os.pathsep.join(
        str(Path.home() / folder) for folder in (".local/bin", ".cargo/bin")))


def unfinished_path():
    return desktops.data_dir() / "voice-unfinished"


def voice_installed():
    return Path(whisper_python()).is_file() and not unfinished_path().exists()


class VoiceInstall:
    """The one Voice Typing install that can run. It carries on when the window showing it closes.

    Listeners are called with no arguments whenever step, running or failed changes.
    """

    def __init__(self):
        self.step, self.fraction, self.failed, self.running = "", 0, False, False
        self.listeners = []

    def changed(self):
        for listener in list(self.listeners):
            listener()

    def start(self):
        uv = find_uv()
        if self.running or not uv:
            return
        self.running, self.failed = True, False
        marker = unfinished_path()
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
        except OSError:
            return self.finish(False)
        steps = [(title, [uv if word == "uv" else word for word in argv])
                 for title, argv in voice_install_steps(desktops.data_dir() / "voice")]
        self.run(steps, len(steps))

    def run(self, steps, total):
        if not steps:
            unfinished_path().unlink(missing_ok=True)
            return self.finish(True)
        title, argv = steps[0]
        self.step, self.fraction = title + "…", (total - len(steps) + .5) / total
        self.changed()
        try:
            process = Gio.Subprocess.new(argv, Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE)
        except GLib.Error:
            return self.finish(False)

        def ended(process, result):
            try:
                process.wait_check_finish(result)
            except GLib.Error:
                return self.finish(False)
            self.run(steps[1:], total)
        process.wait_check_async(None, ended)

    def finish(self, ok):
        self.running, self.failed, self.step = False, not ok, ""
        self.changed()


voice_install = VoiceInstall()
