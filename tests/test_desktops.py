"""Desktop detection, global shortcuts and the launcher setting. Every backend runs against a fake or temporary files."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib  # noqa: E402

from gnopilot import appmode, desktops, launcher  # noqa: E402
from gnopilot.settings import Settings  # noqa: E402

COMMAND = "/usr/bin/gnopilot"
ROOT = Path(__file__).resolve().parents[1]


class Folders(unittest.TestCase):
    """Data and config folders of their own."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name, folder in (("get_user_data_dir", "data"), ("get_user_config_dir", "config")):
            mocked = patch.object(desktops.GLib, name, return_value=str(self.root / folder))
            mocked.start()
            self.addCleanup(mocked.stop)
        mocked = patch.object(desktops.GLib, "get_system_data_dirs", return_value=[str(self.root / "system")])
        mocked.start()
        self.addCleanup(mocked.stop)


class Detection(unittest.TestCase):
    def test_desktops(self):
        for value, ident in (("GNOME", "gnome"), ("ubuntu:GNOME", "gnome"), ("pop:GNOME", "gnome"), ("KDE", "kde"),
                             ("X-Cinnamon", "cinnamon"), ("COSMIC", "cosmic"), ("XFCE", "xfce"), ("MATE", "mate"),
                             ("niri", "niri"), ("Hyprland", "hyprland"), ("sway", "sway"), ("LXQt", "other"), ("", "other")):
            self.assertEqual(desktops.detect({"XDG_CURRENT_DESKTOP": value}), ident)
        self.assertEqual(desktops.detect({"XDG_SESSION_DESKTOP": "plasma"}), "kde")
        self.assertEqual(desktops.detect({"NIRI_SOCKET": "/x"}), "niri")
        # A nested or inherited socket doesn't outrank what the session says.
        self.assertEqual(desktops.detect({"XDG_CURRENT_DESKTOP": "KDE", "SWAYSOCK": "/x"}), "kde")
        self.assertEqual(desktops.detect({"XDG_CURRENT_DESKTOP": "GNOME", "GNOPILOT_DESKTOP": "mate"}), "mate")

    def test_details(self):
        self.assertEqual(desktops.current({}).name, "your desktop")
        self.assertEqual(desktops.current({"XDG_CURRENT_DESKTOP": "LXQt"}).name, "LXQt")
        host = desktops.current({"XDG_CURRENT_DESKTOP": "niri", "XDG_SESSION_TYPE": "wayland"})
        self.assertEqual((host.shortcut_mode, host.extension, host.features), ("manual", "not-applicable", {"recenter"}))
        # Xfce grabs shortcuts itself on X11 only.
        self.assertEqual(desktops.backend("xfce", "wayland").mode(), "manual")
        budgie = desktops.current({"XDG_CURRENT_DESKTOP": "Budgie:GNOME"})
        self.assertEqual((budgie.id, budgie.name, budgie.extension), ("gnome", "Budgie", "not-applicable"))


class Extension(Folders):
    def state(self, version, enabled=(), info=None, blocked=False):
        def call(path, interface, method, *_):
            return version if method == "Get" else info
        with patch.object(desktops, "_shell_version", None), patch.object(desktops, "shell_call", call), \
                patch.object(desktops, "extension_enabled", lambda: bool(enabled)), \
                patch.object(desktops, "shell_settings", return_value=Mock(get_boolean=lambda _: blocked)):
            return desktops.extension_state()

    def test_states(self):
        self.assertEqual(self.state("51.2"), ("missing", False))
        folder = self.root / "system/gnome-shell/extensions" / desktops.EXTENSION
        folder.mkdir(parents=True)
        (folder / "metadata.json").write_text('{"shell-version": ["51"]}')
        self.assertEqual(self.state("51.2"), ("available", False))
        self.assertEqual(self.state("50.1"), ("unsupported-version", False))
        self.assertEqual(self.state("51.2", [1]), ("enabled", False))
        self.assertEqual(self.state("51.2", [1], {"state": 1.0}), ("enabled", True))
        # Nothing to wait for while GNOME has every extension turned off.
        self.assertEqual(self.state("51.2", [1], {"state": 2.0}, blocked=True), ("blocked", False))

    def test_advice_fits_the_desktop(self):
        for state, words in (("not-applicable", "Only available on GNOME"), ("available", "Enable"), ("missing", "Install"),
                             ("enabled", "Log out"), ("unsupported-version", "doesn’t support")):
            with patch.object(desktops, "current", return_value=SimpleNamespace(extension=state)):
                self.assertIn(words, desktops.extension_advice())


class Commands(unittest.TestCase):
    def test_ours(self):
        for command, name in ((COMMAND, "toggle"), (COMMAND + " --screen", "screen"),
                              ('/usr/bin/python3 "/home/x y/.local/share/gnopilot/launcher.py" --selection', "selection"),
                              (f'/usr/bin/python3 "{ROOT}/launcher.py"', "toggle"),
                              ("/usr/bin/python3 /opt/game/launcher.py", None), ("gnopilot-backup", None),
                              ("firefox gnopilot", None), ('broken "', None), ("", None)):
            self.assertEqual(desktops.ours(command), name, command)

    def test_the_packaged_command(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "bin").mkdir()
            (root / "bin/gnopilot").touch(0o755)
            (root / "sbin").symlink_to("bin")
            for name in ("bin", "sbin"):
                with patch.object(sys, "argv", [f"{folder}/{name}/gnopilot"]):
                    self.assertEqual(desktops.launch_command(), f"{folder}/bin/gnopilot")

    def test_autostart_ends_with_the_program(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(desktops.GLib, "get_user_config_dir", return_value=folder):
            for command, line in ((sys.executable, True), ("/nowhere/gnopilot", False)):
                with patch.object(desktops, "launch_command", return_value=command):
                    desktops.set_autostart(True)
                self.assertEqual(f"TryExec={command}\n" in desktops.autostart_path().read_text(), line)

    def test_snippets(self):
        python = '/usr/bin/python3 "/home/x/gnopilot/launcher.py"'
        with patch.object(desktops, "launch_command", return_value=python), tempfile.TemporaryDirectory() as folder:
            def snippet(ident, **env):
                return desktops.snippet("<Alt>space", {"GNOPILOT_DESKTOP": ident, "XDG_CONFIG_HOME": folder, **env})
            text, where = niri = snippet("niri")
            self.assertEqual(text, 'Alt+space { spawn "/usr/bin/python3" "/home/x/gnopilot/launcher.py"; }')
            self.assertEqual((where, niri.kind, niri.file),
                             (f"{folder}/niri/config.kdl, inside binds {{ }}", "config", "config.kdl"))
            self.assertEqual(snippet("sway").text, "bindsym Mod1+space exec " + python)
            self.assertTrue(snippet("hyprland").text.startswith('hl.bind("ALT + space", hl.dsp.exec_cmd("'))
            (Path(folder) / "hypr").mkdir()
            (Path(folder) / "hypr/hyprland.conf").touch()
            self.assertEqual(snippet("hyprland").text, "bind = ALT, space, exec, " + python)
            self.assertIn('key="A-space"', snippet("other", LABWC_PID="1").text)
            other = snippet("other")
            self.assertEqual((other.text, other.kind, other.file), (python, "command", None))


class Memory(desktops.Direct):
    """A desktop that keeps its shortcuts in this process."""

    def __init__(self, system=None, custom=None):
        super().__init__("memory")
        self.system, self.custom, self.mine, self.broken = dict(system or {}), dict(custom or {}), {}, False

    def bindings(self):
        return {name: accel for name, (_, accel, _) in self.mine.items()}

    def conflicts(self, accel):
        return ([desktops.Conflict(name) for name, key in self.custom.items() if desktops.same(key, accel)]
                + [desktops.Conflict(name, False, name) for name, key in self.system.items() if desktops.same(key, accel)])

    def store(self, wanted):
        if self.broken and wanted.get("toggle", ("", "", ""))[1] == "<Super>b":
            raise OSError("disk full")
        self.mine = dict(wanted)

    def release(self, accel, token):
        self.system[token] = ""

    def restore(self, accel, token):
        self.system[token] = self.system[token] or accel


class SharedSteps(Folders):
    def test_takes_and_returns_the_desktops_own_key(self):
        host = Memory(system={"Window Menu": "<Alt>space", "Runner": "<Super>r"})
        result = host.bind("<Alt>space", COMMAND)
        self.assertEqual((result.ok, result.accel, result.released), (True, "<Alt>space", ("Window Menu",)))
        self.assertEqual(host.system["Window Menu"], "")
        # Pressing on with the same key keeps it; another key returns it.
        self.assertTrue(host.bind("<Alt>space", COMMAND).ok)
        self.assertEqual(host.system["Window Menu"], "")
        self.assertTrue(host.bind("<Super>r", COMMAND).ok)
        self.assertEqual(host.system, {"Window Menu": "<Alt>space", "Runner": ""})
        self.assertTrue(host.unbind().ok)
        self.assertEqual(host.system, {"Window Menu": "<Alt>space", "Runner": "<Super>r"})
        self.assertFalse(host.record.exists())

    def test_never_replaces_another_app(self):
        host = Memory(custom={"Terminal": "<Super>t"})
        host.bind("<Super>g", COMMAND)
        result = host.bind("<Super>t", COMMAND)
        self.assertEqual((result.ok, result.accel, result.message), (False, "<Super>g", "Already used by “Terminal”"))
        self.assertEqual(host.bindings(), {"toggle": "<Super>g"})

    def test_failure_puts_everything_back(self):
        host = Memory(system={"Browser": "<Super>b"})
        host.bind("<Super>g", COMMAND)
        host.broken = True
        result = host.bind("<Super>b", COMMAND)
        self.assertEqual((result.ok, result.accel, result.message), (False, "<Super>g", "The shortcut could not be changed: disk full."))
        self.assertEqual(host.system, {"Browser": "<Super>b"})

    def test_a_failed_removal_says_why_in_a_sentence(self):
        for error, words in ((OSError(13, "Permission denied"), "The shortcut could not be changed: Permission denied."),
                             (GLib.Error("GDBus.Error:x.y: boom"), "The desktop did not accept the change.")):
            host = Memory()
            host.bind("<Super>g", COMMAND)
            with patch.object(host, "store", side_effect=error):
                result = host.unbind()
            self.assertEqual((result.ok, result.accel), (False, "<Super>g"))
            self.assertTrue(result.message.startswith(words) and result.message.endswith("."), result.message)

    def test_captures_only_with_the_copilot_key(self):
        host = Memory(custom={"Other": "<Alt><Shift><Super>F23"})
        host.bind("<Shift><Super>F23", COMMAND)
        self.assertEqual(host.bindings(), {"toggle": "<Shift><Super>F23", "selection": "<Ctrl><Shift><Super>F23"})
        self.assertEqual(host.mine["selection"][2], COMMAND + " --selection")
        host.bind("<Super>g", COMMAND)
        self.assertEqual(host.bindings(), {"toggle": "<Super>g"})

    def test_refuses_a_key_it_could_not_check(self):
        host = Memory(custom={"Terminal": "<Super>t"})
        host.bind("<Super>g", COMMAND)
        with patch.object(host, "conflicts", side_effect=GLib.Error("timed out")):
            result = host.bind("<Super>t", COMMAND)
        self.assertEqual((result.ok, result.accel, host.bindings()), (False, "<Super>g", {"toggle": "<Super>g"}))
        self.assertIn("couldn’t say whether this key is already in use", result.message)
        # A capture key that can't be checked is no different.
        real = host.conflicts
        with patch.object(host, "conflicts", side_effect=lambda accel: real(accel) if "Ctrl" not in accel
                          else (_ for _ in ()).throw(GLib.Error("timed out"))):
            self.assertFalse(host.bind("<Shift><Super>F23", COMMAND).ok)
        self.assertEqual(host.bindings(), {"toggle": "<Super>g"})

    def test_refuses_what_is_not_a_combination(self):
        for accel in ("", "g", "<Super>", "nonsense"):
            self.assertFalse(Memory().bind(accel, COMMAND).ok, accel)

    def test_remember_and_rebind(self):
        host, loop, got = Memory(), GLib.MainLoop(), []

        def done(result):
            got.append(result)
            loop.quit()

        def wait(call, *args, **kwargs):
            call(*args, **kwargs)
            loop.run()
            return got[-1]
        with patch.object(desktops, "backend", lambda *_: host), \
                patch.object(desktops, "launch_command", return_value=COMMAND):
            self.assertTrue(wait(desktops.bind, "<Super>g", done).ok)
            self.assertTrue(wait(desktops.unbind, done, remember=True).ok)
            self.assertEqual((desktops.bindings(), desktops.remembered()), ({}, {"toggle": "<Super>g"}))
            self.assertEqual(wait(desktops.rebind, done).accel, "<Super>g")
            # "No Shortcut" is a choice: turning the launcher off and on doesn't bring the key back.
            wait(desktops.unbind, done)
            wait(desktops.unbind, done, remember=True)
            result = wait(desktops.rebind, done)
            self.assertEqual((result.ok, result.accel, desktops.bindings()), (True, "", {}))
            # A shortcut deleted in the desktop's own settings stays deleted, whether it was set again or not.
            wait(desktops.bind, "<Super>g", done)
            wait(desktops.unbind, done, remember=True)
            wait(desktops.rebind, done)
            self.assertFalse(desktops.remembered_path().exists())
            host.mine = {}
            desktops.write_json(desktops.remembered_path(), {"toggle": "<Super>g"})
            wait(desktops.unbind, done, remember=True)
            self.assertEqual((wait(desktops.rebind, done).accel, desktops.bindings()), ("", {}))
            host.slow, host.broken = True, True
            self.assertEqual(wait(desktops.bind, "<Super>b", done).message,
                             "The shortcut could not be changed: disk full.")


class Cosmic(Folders):
    TEXT = '''// mine: { not a map }
{
    (modifiers: [Super], key: "t", description: Some("Term, {x}")): Spawn("alacritty -e \\"a, b\\""),
    /* off */
    (modifiers: [Super, Shift], key: "Escape"): Disable,
    (modifiers: [Super]): System(Launcher)
}
'''

    def setUp(self):
        super().setUp()
        self.host = desktops.Cosmic("cosmic")
        defaults = self.root / "system" / self.host.folder / "defaults"
        defaults.parent.mkdir(parents=True)
        defaults.write_text('{ (modifiers: [Super], key: "space"): System(InputSourceSwitch), }')

    def write(self, text):
        self.host.file.parent.mkdir(parents=True, exist_ok=True)
        self.host.file.write_text(text)

    def test_new_file(self):
        self.assertEqual([(str(c), c.blocking) for c in self.host.conflicts("<Super>space")], [("Input Source Switch", False)])
        self.assertTrue(self.host.bind("<Super>space", '/usr/bin/python3 "/a b/gnopilot/launcher.py"').ok)
        self.assertIn('(modifiers: [Super], key: "space", description: Some("Gnopilot")): '
                      'Spawn("/usr/bin/python3 \\"/a b/gnopilot/launcher.py\\""),', self.host.file.read_text())
        self.assertEqual(self.host.bindings(), {"toggle": "<Super>space"})

    def test_other_entries_and_comments_survive(self):
        self.write(self.TEXT)
        self.assertEqual(self.host.conflicts("<Super>t"), ["Term, {x}"])
        self.assertFalse(self.host.bind("<Super>t", COMMAND).ok)
        self.assertEqual(self.host.file.read_text(), self.TEXT)
        self.assertTrue(self.host.bind("<Shift><Super>F23", COMMAND).ok)
        self.assertEqual(len(desktops.ron_entries(self.host.file.read_text())), 6)
        self.assertTrue(self.host.unbind().ok)
        self.assertEqual(self.host.file.read_text(), self.TEXT)

    def test_a_disabled_default_comes_back(self):
        self.write(self.TEXT)
        self.assertTrue(self.host.bind("<Super><Shift>Escape", COMMAND).ok)
        self.assertNotIn("Disable", self.host.file.read_text())
        self.host.unbind()
        self.assertEqual({(key, value) for _, _, key, value in desktops.ron_entries(self.host.file.read_text())},
                         {(key, value) for _, _, key, value in desktops.ron_entries(self.TEXT)})

    def test_unreadable_defaults_are_no_free_key(self):
        next(self.root.glob("system/**/defaults")).write_text("{ (modifiers: [Super]")
        result = self.host.bind("<Super>space", COMMAND)
        self.assertEqual((result.ok, self.host.file.exists()), (False, False))
        self.assertIn("can’t be read", result.message)

    def test_unreadable_file_is_left_alone(self):
        for text in ("{ (modifiers: [Super]", "[1, 2]", "{ nonsense }", "{}}"):
            self.write(text)
            result = self.host.bind("<Super>g", COMMAND)
            self.assertFalse(result.ok, text)
            self.assertIn("left alone", result.message)
            self.assertEqual(self.host.file.read_text(), text)


class Xfce(Folders):
    def setUp(self):
        super().setUp()
        self.store = {"/commands/custom/override": True, "/commands/custom/<Super>e": "thunar",
                      "/xfwm4/custom/<Alt>space": "popup_menu_key", "/commands/custom/<Super>r/startup-notify": True}

        def call(_self, method, signature=None, args=(), **_):
            if method == "GetAllProperties":
                return ({name: value for name, value in self.store.items() if name.startswith(args[1] + "/")},)
            if method == "SetProperty":
                self.store[args[1]] = args[2].unpack()
            elif method == "ResetProperty":
                for name in [n for n in self.store if n == args[1] or args[2] and n.startswith(args[1] + "/")]:
                    del self.store[name]
        for name, value in (("call", call), ("running", lambda _: True)):
            mocked = patch.object(desktops.Xfce, name, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.host = desktops.Xfce("xfce")

    def test_round_trip(self):
        before = dict(self.store)
        result = self.host.bind("<Alt>space", COMMAND)
        self.assertEqual((result.ok, result.released), (True, ("Window Menu",)))
        self.assertEqual(self.store["/commands/custom/<Alt>space"], COMMAND)
        self.assertNotIn("/xfwm4/custom/<Alt>space", self.store)
        self.assertEqual(self.host.bind("<Super>e", COMMAND).message, "Already used by “thunar”")
        self.host.unbind()
        self.assertEqual(self.store, before)

    def test_no_answer_is_no_free_key(self):
        real = desktops.Xfce.call

        def call(host, method, signature=None, args=(), **more):
            if args and args[1] == "/xfwm4/custom":
                raise GLib.Error("timed out")
            return real(host, method, signature, args, **more)
        with patch.object(desktops.Xfce, "call", call):
            result = self.host.bind("<Alt>space", COMMAND)
        self.assertFalse(result.ok)
        self.assertIn("couldn’t say", result.message)
        self.assertNotIn("/commands/custom/<Alt>space", self.store)

    def test_nothing_to_remove_without_the_service(self):
        saved = self.root / "config/xfce4/xfconf/xfce-perchannel-xml/xfce4-keyboard-shortcuts.xml"
        with patch.object(desktops.Xfce, "running", lambda _: False), \
                patch.object(desktops.Xfce, "call", side_effect=GLib.Error("gone")):
            self.assertTrue(self.host.unbind().ok)
            saved.parent.mkdir(parents=True)
            saved.write_text('<property name="&lt;Super&gt;e" type="string" value="thunar"/>')
            self.assertTrue(self.host.unbind().ok)
            saved.write_text('<property name="&lt;Super&gt;g" type="string" value="/usr/bin/gnopilot"/>')
            self.assertEqual(self.host.unbind().message, "Xfce’s settings service isn’t running.")

    def test_waits_for_xfce_to_set_up_its_shortcuts(self):
        del self.store["/commands/custom/override"]
        self.assertEqual(self.host.mode(), "manual")
        self.assertFalse(self.host.bind("<Super>g", COMMAND).ok)


class Kde(Folders):
    def setUp(self):
        super().setUp()
        self.actions = {("org.kde.krunner.desktop", "_launch"): [0x08000020], ("org.kde.konsole.desktop", "_launch"): [0x10000054]}

        def call(host, method, signature=None, args=(), path=None, interface=None):
            if method == "shortcutKeys":
                return ([([key, 0, 0, 0],) for key in self.actions.get(tuple(args[0][:2]), [])],)
            if method == "globalShortcutsByKey":
                return ([(action, "", component, component.split(".")[2], "", "", [], [])
                         for (component, action), keys in self.actions.items() if args[0][0][0] in keys],)
            if method == "setForeignShortcutKeys":
                self.actions[tuple(args[0][:2])] = [key[0][0] for key in args[1]]
            elif method == "doRegister":
                self.assertTrue((self.root / "data/kglobalaccel" / args[0][0]).is_file())
            elif method == "getComponent":
                if not any(component == args[0] for component, _ in self.actions):
                    raise GLib.Error("GDBus.Error:org.kde.kglobalaccel.NoSuchComponent: gone")
                return ("/component/x",)
            elif method == "unregister":
                self.actions.pop(tuple(args), None)
        for name, value in (("call", call), ("running", lambda _: True)):
            mocked = patch.object(desktops.Kde, name, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.host = desktops.Kde("kde")

    def test_round_trip(self):
        before = dict(self.actions)
        self.assertEqual([(str(c), c.blocking) for c in self.host.conflicts("<Alt>space")], [("krunner", False)])
        self.assertTrue(self.host.bind("<Alt>space", "/usr/bin/gnopilot").ok)
        self.assertEqual(self.host.bindings(), {"toggle": "<Alt>space"})
        self.assertEqual(self.actions["org.kde.krunner.desktop", "_launch"], [])
        self.assertIn("Exec=/usr/bin/gnopilot\n", self.host.file("toggle").read_text())
        self.assertEqual(self.host.bind("<Super>t", COMMAND).message, "Already used by “konsole”")
        self.assertTrue(self.host.unbind().ok)
        self.assertEqual(self.actions, before)
        self.assertFalse(self.host.file("toggle").exists())

    def test_no_answer_is_no_free_key(self):
        real = desktops.Kde.call

        def call(host, method, *args, **more):
            if method == "globalShortcutsByKey":
                raise GLib.Error("timed out")
            return real(host, method, *args, **more)
        with patch.object(desktops.Kde, "call", call):
            result = self.host.bind("<Super>t", COMMAND)
        self.assertEqual((result.ok, self.host.file("toggle").exists()), (False, False))
        self.assertIn("KDE Plasma couldn’t say", result.message)

    def test_a_command_the_person_changed_is_theirs(self):
        self.host.bind("<Super>g", COMMAND)
        file = self.host.file("toggle")
        theirs = file.read_text().replace("Exec=" + COMMAND, "Exec=firefox")
        file.write_text(theirs)
        self.assertEqual(self.host.bindings(), {})
        self.assertFalse(self.host.bind("<Super>g", COMMAND).ok)
        self.assertTrue(self.host.bind("<Super>j", COMMAND).ok)
        self.assertEqual((file.read_text(), self.host.bindings()), (theirs, {"toggle": "<Super>j"}))
        self.assertEqual(self.host.file("toggle").name, "io.github.Gnopilot.toggle-2.desktop")
        self.assertTrue(self.host.unbind().ok)
        self.assertEqual((file.read_text(), len(list(file.parent.iterdir()))), (theirs, 1))
        self.assertIn((file.name, "_launch"), self.actions)

    def test_without_the_service(self):
        with patch.object(desktops.Kde, "running", lambda _: False):
            self.assertTrue(self.host.unbind().ok)  # Nothing was ever set.
        self.host.bind("<Alt>space", "/usr/bin/gnopilot")
        with patch.object(desktops.Kde, "running", lambda _: False):
            self.assertFalse(self.host.unbind().ok)
            self.assertTrue(self.host.file("toggle").exists())

    def test_qt_keys(self):
        for accel, code in (("<Alt>space", 0x08000020), ("<Super>g", 0x10000047), ("<Shift><Super>F23", 0x13000046),
                            ("<Ctrl><Alt>Return", 0x0d000004), ("<Super>period", 0x1000002e)):
            self.assertEqual(desktops.qt_key(accel), code, accel)
            self.assertTrue(desktops.same(desktops.qt_accel(code), accel), accel)
        with self.assertRaises(ValueError):
            desktops.qt_key("<Shift><Super>1")


class Mate(unittest.TestCase):
    def test_a_folder_the_person_took_over_is_left_alone(self):
        values = {"gnopilot": {"action": "firefox", "binding": "<Mod4>b", "name": "Browser"}}

        def entry(_host, ident):
            stored = values.setdefault(ident, {})
            return SimpleNamespace(get_string=lambda key: stored.get(key, ""), set_string=stored.__setitem__,
                                   reset=lambda key: stored.pop(key, None),
                                   get_value=lambda key: GLib.Variant("s", stored.get(key, "")))
        with patch.object(desktops.Mate, "entry", entry), patch.object(desktops.shutil, "which", return_value=None):
            host = desktops.Mate("mate")
            theirs = dict(values["gnopilot"])
            host.store({"toggle": ("Gnopilot", "<Super>g", COMMAND)})
            self.assertEqual(values["gnopilot"], theirs)
            self.assertEqual(host.mine(), {"toggle": "gnopilot-2"})
            host.store({})
            self.assertEqual((values["gnopilot"], host.mine()), (theirs, {}))


class Gnome(unittest.TestCase):
    """In a process of its own, with settings in memory."""

    START = """
from gi.repository import Gio
from gnopilot import desktops as d, shortcuts as s
menu = lambda: list(Gio.Settings.new('org.gnome.desktop.wm.keybindings').get_strv('activate-window-menu'))
root = Gio.Settings.new(s.SCHEMA)
def entry(path): return Gio.Settings.new_with_path(s.SCHEMA + '.custom-keybinding', path)
def put(path, name, command, binding):
    for key, value in (('name', name), ('command', command), ('binding', binding)): entry(path).set_string(key, value)
def read(path): return [entry(path).get_string(key) for key in ('name', 'command', 'binding')]
APP = '/usr/bin/gnopilot'
OLD = '/usr/bin/python3 "/home/x/.local/share/gnopilot/launcher.py"'
"""

    def run_code(self, code):
        source = desktops.Gio.SettingsSchemaSource.get_default()
        if not source or not source.lookup(desktops.MEDIA_KEYS, True) or not source.lookup(
                "org.gnome.desktop.wm.keybindings", True):
            self.skipTest("GNOME's keyboard schemas aren't installed")
        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, "HOME": home, "XDG_DATA_HOME": home + "/data", "XDG_CONFIG_HOME": home + "/config",
                   "GSETTINGS_BACKEND": "memory", "GNOPILOT_DESKTOP": "gnome", "PYTHONPATH": str(ROOT)}
            done = subprocess.run([sys.executable, "-c", self.START + code], env=env, capture_output=True, text=True,
                                  timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_entries_the_person_took_over_are_left_alone(self):
        self.run_code("""
shot = s.capture_path('screen')
put(s.TOGGLE, 'Browser', 'firefox', '<Super>b'); put(shot, 'Notes', 'notes', '<Super>j')
root.set_strv(s.KEY, [s.TOGGLE, shot])
theirs = read(s.TOGGLE), read(shot)
assert d.bindings() == {} and s.gnome_bindings() == {}
assert d.conflicts('<Super>b') == ['Browser'] and d.conflicts('<Super>b')[0].blocking
assert d.remove(remember=True).ok and d.remembered() == {}
assert root.get_strv(s.KEY) == [s.TOGGLE, shot]
assert not d.apply('<Super>b', APP).ok
assert d.apply('<Shift><Super>F23', APP).ok and len(d.bindings()) == 3
assert (read(s.TOGGLE), read(shot)) == theirs and len(root.get_strv(s.KEY)) == 5
assert d.apply('<Super>g', APP).ok and d.bindings() == {'toggle': '<Super>g'}
assert len(root.get_strv(s.KEY)) == 3
assert d.remove().ok and root.get_strv(s.KEY) == [s.TOGGLE, shot] and (read(s.TOGGLE), read(shot)) == theirs
""")

    def test_a_failure_puts_everything_back(self):
        self.run_code("""
before = menu()
assert '<Alt>space' in before
# The record can't be written: nothing may be released.
s.released_path().mkdir(parents=True)
result = d.apply('<Alt>space', APP)
assert not result.ok and result.message.endswith('.') and menu() == before and d.bindings() == {}, result
s.released_path().rmdir()
# The last step fails, after a shortcut was set before.
assert d.apply('<Alt>space', APP).ok and '<Alt>space' not in menu()
real, calls = d.write_json, []
def write(path, value):
    calls.append(value)
    if len(calls) == 2: raise OSError(28, 'No space left on device')
    real(path, value)
d.write_json = write
wm = Gio.Settings.new('org.gnome.desktop.wm.keybindings')
assert '<Super>space' in wm.get_strv('switch-input-source')
result = d.apply('<Super>space', APP)
assert not result.ok and result.accel == '<Alt>space', result
assert '<Super>space' in wm.get_strv('switch-input-source') and '<Alt>space' not in menu()
d.write_json = real
assert d.remove().ok and sorted(menu()) == sorted(before)
""")

    def test_captures_of_another_install_follow_the_toggle(self):
        self.run_code("""
assert d.apply('<Shift><Super>F23', OLD).ok and len(d.bindings()) == 3
assert d.apply('<Super>g', APP).ok
assert d.bindings() == {'toggle': '<Super>g'} and root.get_strv(s.KEY) == [s.TOGGLE], d.bindings()
assert d.apply('<Shift><Super>F23', OLD).ok and d.apply('<Shift><Super>F23', APP).ok
assert read(s.capture_path('screen'))[1] == APP + ' --screen' and len(root.get_strv(s.KEY)) == 3
""")

    def test_removing_before_an_uninstall(self):
        self.run_code("""
import subprocess, sys, pathlib
before = menu()
assert d.apply('<Alt>space', APP).ok
d.set_autostart(True)
assert d.autostart_path().is_file() and d.remove_everywhere() == []
assert sorted(menu()) == sorted(before) and d.bindings() == {} and not d.autostart_path().exists()
# The command itself, without a display.
import os
env = {k: v for k, v in os.environ.items() if k not in ('DISPLAY', 'WAYLAND_DISPLAY')}
done = subprocess.run([sys.executable, os.environ['PYTHONPATH'] + '/launcher.py', '--remove-shortcuts'],
                      env=env, capture_output=True, text=True, timeout=30)
assert done.returncode == 0 and 'removed' in done.stdout, done
""")

    def test_round_trip(self):
        source = desktops.Gio.SettingsSchemaSource.get_default()
        if not source or not source.lookup(desktops.MEDIA_KEYS, True) or not source.lookup(
                "org.gnome.desktop.wm.keybindings", True):
            self.skipTest("GNOME's keyboard schemas aren't installed")
        code = """
from gi.repository import Gio
from gnopilot import desktops as d
from gnopilot.shortcuts import SCHEMA, KEY
menu = lambda: Gio.Settings.new('org.gnome.desktop.wm.keybindings').get_strv('activate-window-menu')
root = Gio.Settings.new(SCHEMA)
other = '/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom0/'
item = Gio.Settings.new_with_path(SCHEMA + '.custom-keybinding', other)
item.set_string('name', 'Notes'); item.set_string('command', 'notes'); item.set_string('binding', '<Super>j')
root.set_strv(KEY, [other])
before = menu()
assert '<Alt>space' in before
found = d.conflicts('<Alt>space')
assert found == ['Window Menu'] and not found[0].blocking
result = d.apply('<Alt>space', '/usr/bin/gnopilot')
assert result.ok and result.released == ('Window Menu',), result
assert d.bindings() == {'toggle': '<Alt>space'} and '<Alt>space' not in menu()
result = d.apply('<Super>j', '/usr/bin/gnopilot')
assert not result.ok and 'Notes' in result.message and result.accel == '<Alt>space', result
assert d.remove(remember=True).ok and d.bindings() == {} and sorted(menu()) == sorted(before)
assert root.get_strv(KEY) == [other] and d.remembered() == {'toggle': '<Alt>space'}
assert d.apply('<Shift><Super>F23', '/usr/bin/gnopilot').ok and len(d.bindings()) == 3
"""
        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, "HOME": home, "XDG_DATA_HOME": home + "/data", "XDG_CONFIG_HOME": home + "/config",
                   "GSETTINGS_BACKEND": "memory", "GNOPILOT_DESKTOP": "gnome", "PYTHONPATH": str(ROOT)}
            done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)


class Setup(unittest.TestCase):
    """./setup against settings in a file, so that several runs see the same desktop."""

    def setUp(self):
        source = desktops.Gio.SettingsSchemaSource.get_default()
        if not source or not source.lookup(desktops.MEDIA_KEYS, True):
            self.skipTest("GNOME's keyboard schemas aren't installed")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "system").mkdir()
        self.env = {"PATH": f"{self.root}/bin:/usr/bin", "LANG": "C.UTF-8", "HOME": tmp.name,
                    "XDG_DATA_HOME": tmp.name + "/data", "XDG_CONFIG_HOME": tmp.name + "/config",
                    "XDG_STATE_HOME": tmp.name + "/state", "XDG_DATA_DIRS": f"{tmp.name}/system:/usr/share",
                    "XDG_RUNTIME_DIR": tmp.name, "DBUS_SESSION_BUS_ADDRESS": f"unix:path={tmp.name}/none",
                    "GSETTINGS_BACKEND": "keyfile", "GNOPILOT_DESKTOP": "gnome", "PYTHONPATH": str(ROOT)}

    def run_it(self, *argv, answer=None):
        command = [sys.executable, "-B", str(ROOT / "setup"), *argv]
        if answer is not None:  # A terminal, so that it asks.
            command = [sys.executable, "-c", "import pty, sys, os; sys.exit(os.waitstatus_to_exitcode("
                       "pty.spawn(sys.argv[1:])))", *command]
        done = subprocess.run(command, env=self.env, input=answer, stdin=subprocess.DEVNULL if answer is None else None,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def python(self, code):
        done = subprocess.run([sys.executable, "-B", "-c", Gnome.START + code], env=self.env, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def bindings(self):
        return json.loads(self.python("import json; print(json.dumps(d.bindings()))"))

    def settings(self, text):
        path = self.root / "config/gnopilot/settings.ini"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[general]\n" + text)

    def test_the_first_install_sets_the_copilot_key(self):
        self.run_it()
        self.assertEqual(len(self.bindings()), 3)
        self.run_it()
        self.assertEqual(len(self.bindings()), 3)

    def test_an_upgrade_with_the_launcher_off_sets_nothing(self):
        self.run_it("--key", "<Alt>space")
        self.python("d.remove(remember=True)")
        self.settings("launcher=false\n")
        self.assertIn("turned off", self.run_it())
        self.assertNotIn("Which key", self.run_it(answer="\n"))
        self.assertEqual(self.bindings(), {})
        # The app still brings the key back once the launcher is on.
        self.assertEqual(self.python("print(d.remembered()['toggle'])"), "<Alt>space")
        self.run_it("--key", "<Super>g")
        self.assertEqual(self.bindings(), {"toggle": "<Super>g"})

    def test_enter_keeps_no_shortcut(self):
        self.settings("welcomed=true\n")
        self.assertIn("No global shortcut (current)", self.run_it(answer="\n"))
        self.assertEqual(self.bindings(), {})
        self.run_it()
        self.assertEqual(self.bindings(), {})

    def test_no_key_removes_the_shortcut_it_gives_the_key_back_from(self):
        self.run_it("--key", "<Alt>space")
        self.assertEqual(self.python("print('<Alt>space' in menu())"), "False")
        self.run_it("--no-key")
        self.assertEqual((self.bindings(), self.python("print('<Alt>space' in menu(), root.get_strv(s.KEY))")),
                         ({}, "True []"))

    def test_an_entry_the_person_took_over(self):
        self.python("put(s.TOGGLE, 'Browser', 'firefox', '<Super>b'); root.set_strv(s.KEY, [s.TOGGLE])")
        self.run_it("--key", "<Super>g")
        self.assertEqual(self.bindings(), {"toggle": "<Super>g"})
        self.run_it("--uninstall")
        self.assertEqual(self.python("print(read(s.TOGGLE), root.get_strv(s.KEY) == [s.TOGGLE])"),
                         "['Browser', 'firefox', '<Super>b'] True")

    def test_uninstall_leaves_the_packages_extension_on(self):
        tool, log = self.root / "bin/gnome-extensions", self.root / "log"
        tool.parent.mkdir()
        tool.write_text(f'#!/bin/sh\necho "$@" >> {log}\n')
        tool.chmod(0o755)
        shared = self.root / "system/gnome-shell/extensions/gnopilot@local"
        shared.mkdir(parents=True)
        (shared / "metadata.json").write_text("{}")
        self.run_it("--no-key", "--extension")
        self.run_it("--uninstall")
        self.assertFalse(log.exists())
        (shared / "metadata.json").unlink()
        self.run_it("--no-key", "--extension")
        self.run_it("--uninstall")
        self.assertIn("disable gnopilot@local", log.read_text())


class Placement(unittest.TestCase):
    def test_x11_is_recognised_by_what_it_can_do(self):
        # PyGObject calls it GdkX11Toplevel, or X11Toplevel once GdkX11 is loaded.
        surface = type("GdkX11Toplevel", (), {"get_xid": lambda self: 1})()
        window, wayland = Mock(), Mock()
        window.get_surface.return_value = surface
        wayland.get_surface.return_value = type("GdkWaylandToplevel", (), {})()
        with patch.dict(os.environ), patch.object(appmode, "recenter_x11", return_value=True) as move, \
                patch.object(appmode, "detect", return_value="mate") as desktop:
            os.environ.pop("NIRI_SOCKET", None)
            self.assertTrue(appmode.recenter(window, 700, 300))
            move.assert_called_once_with(surface, 700, 300)
            self.assertFalse(appmode.recenter(wayland, 700, 300))
            desktop.return_value = "gnome"
            self.assertFalse(appmode.recenter(window, 700, 300))


class LauncherSetting(unittest.TestCase):
    def app(self, on=True, **values):
        app = SimpleNamespace(settings=Settings(), window=Mock(), app_mode=False, preferences_path="/nowhere",
                              set_app_mode=Mock(), update_tool_tips=Mock(), **values)
        app.settings.general.launcher = on
        return app

    def test_saved_only_when_off(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.ini"
            settings = Settings.load(path)
            self.assertTrue(settings.general.launcher)
            settings.general.launcher = False
            settings.save(path)
            self.assertFalse(Settings.load(path).general.launcher)

    def test_turning_it_off_and_on(self):
        app, done = self.app(), Mock()
        app.settings = Mock(general=SimpleNamespace(launcher=True))
        app.app_mode = app.modal = False
        app.sync_fullscreen, app.dialog_visible = Mock(), Mock(return_value=None)
        app.leave_launcher = lambda: launcher.Launcher.leave_launcher(app)
        with patch.object(launcher.desktops, "unbind") as unbind, patch.object(launcher.desktops, "rebind") as rebind:
            launcher.Launcher.set_launcher(app, False, done)
            app.set_app_mode.assert_called_once_with(True)
            self.assertTrue(unbind.call_args.kwargs["remember"])
            rebind.assert_not_called()
            unbind.call_args.args[0]("result")
            done.assert_called_once_with("result")
            launcher.Launcher.set_launcher(app, True)
            rebind.assert_called_once()
        self.assertTrue(app.settings.general.launcher)

    def test_no_way_back_to_the_launcher_when_off(self):
        app = self.app(on=False)
        app.app_mode = True
        launcher.AppMode.set_app_mode(app, False)
        self.assertTrue(app.app_mode)
        app.window.set_content.assert_not_called()

    def test_activation_never_hides_the_app_window_when_off(self):
        for on, minimized in ((True, 1), (False, 0)):
            app = self.app(on, initial_request=None, welcome=None, needs_welcome=lambda: False, present_launcher=Mock())
            app.app_mode = True
            app.window.is_suspended.return_value = False
            launcher.Launcher.do_activate(app)
            self.assertEqual(app.window.minimize.call_count, minimized)
            self.assertEqual(app.present_launcher.call_count, 1 - minimized)

    def test_welcome_only_for_new_people(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            app = SimpleNamespace(preferences_path=root / "config/gnopilot/settings.ini")
            app.load_settings = lambda: Settings.load(app.preferences_path)
            with patch.dict(os.environ), patch.object(launcher.GLib, "get_user_state_dir", return_value=folder), \
                    patch.object(launcher, "global_bindings", return_value={}) as here, \
                    patch.object(launcher, "gnome_bindings", return_value={}) as gnome:
                os.environ.pop("GNOPILOT_NO_WELCOME", None)
                needs = lambda: launcher.Launcher.needs_welcome(app)  # noqa: E731
                self.assertTrue(needs())
                for bound in (here, gnome):
                    bound.return_value = {"toggle": ("<Super>g", None)}
                    self.assertFalse(needs())
                    bound.return_value = {}
                chats = root / "gnopilot/history-v1.sqlite3"
                chats.parent.mkdir()
                chats.touch()
                self.assertFalse(needs())
                chats.unlink()
                Settings().save(app.preferences_path)
                self.assertFalse(needs())


class Shipped(unittest.TestCase):
    def test_package_files_agree(self):
        spec = (ROOT / "packaging/gnopilot.spec").read_text()
        from gnopilot.doctor import VERSION
        self.assertRegex(spec, rf"(?m)^Version:\s+{VERSION}$")
        self.assertNotRegex(spec, r"(?m)^Requires:.*gnome-shell")
        license = "<project_license>GPL-3.0-or-later</project_license>"
        self.assertIn(license, (ROOT / "packaging/io.github.Gnopilot.metainfo.xml").read_text())
        self.assertTrue(json.loads((ROOT / "extension/metadata.json").read_text())["shell-version"])


if __name__ == "__main__":
    unittest.main()
