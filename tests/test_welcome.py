"""The welcome tour on each desktop, and project folders in it and in Preferences. Nothing real is changed."""
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import sys

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from gnopilot import desktops, preferences, setup_ui, welcome  # noqa: E402
from gnopilot.launcher import Launcher  # noqa: E402
from gnopilot.settings import Settings  # noqa: E402
from tests.fakes import GNOME, KRUNNER, Fake, desktop  # noqa: E402


def settle(until=lambda: False, seconds=1):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not until():
        GLib.MainContext.default().iteration(False)
        time.sleep(.002)


def shown(widget, kind):
    out = [widget] if isinstance(widget, kind) else []
    child = widget.get_first_child()
    while child:
        out += shown(child, kind)
        child = child.get_next_sibling()
    return out


@unittest.skipUnless(Gdk.Display.get_default(), "requires a display")
class ProjectFolderTests(unittest.TestCase):
    def setUp(self):
        Adw.init()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "settings.ini"
        self.found = [(Path("/x/Projects"), 40), (Path("/x/Projects/fun"), 12), (Path("/x/src"), 11), (Path("/x/old"), 2)]
        module = SimpleNamespace(suggest_folders=Mock(side_effect=lambda: self.found),
                                 count_projects=Mock(return_value=3))
        mocked = patch.dict(sys.modules, {"gnopilot.projects": module})
        mocked.start()
        self.addCleanup(mocked.stop)
        self.module = module

    def tour(self, saved=()):
        settings = Settings.load(self.path)
        settings.general.project_folders = list(saved)
        app = SimpleNamespace(settings=settings, preferences_path=self.path, projects_changed=Mock(),
                              welcome_finished=Mock())
        with patch.object(welcome.Adw.Window, "__init__",
                          lambda self, application=None, **props: Gtk.Window.__init__(self, **props)):
            window = welcome.Welcome(app)
        self.addCleanup(window.destroy)
        return window, app

    def at_projects(self, window):
        window.present()
        settle(window.get_mapped)
        window.go(welcome.PROJECTS, animate=False)
        settle(lambda: window.page == welcome.PROJECTS and window.folders_ready)
        self.assertEqual(window.page, welcome.PROJECTS)

    def checked(self, window):
        return [path for path, check in window.folders.items() if check.get_active()]

    def test_best_suggestions_are_saved_on_leaving(self):
        window, app = self.tour()
        self.at_projects(window)
        # A folder inside a chosen one adds nothing by itself, and a weak one is left to the user.
        self.assertEqual(self.checked(window), ["/x/Projects", "/x/src"])
        self.assertEqual(len(window.folders), 4)
        window.add_folder("/x/Projects")
        window.add_folder("/x/Projects/other")
        self.assertEqual(len(window.folders), 5)
        window.next()
        self.assertEqual(Settings.load(self.path).general.project_folders,
                         ["/x/Projects", "/x/src", "/x/Projects/other"])
        app.projects_changed.assert_called_once_with()

    def test_saved_folders_are_the_only_ones_checked(self):
        window, app = self.tour(["/y/mine", "/x/old"])
        self.at_projects(window)
        self.assertEqual(self.checked(window), ["/y/mine", "/x/old"])
        self.assertEqual(len(window.folders), 5)
        window.next()
        app.projects_changed.assert_not_called()

    def test_choosing_none_saves_an_empty_list(self):
        window, app = self.tour(["/y/mine"])
        self.at_projects(window)
        window.folders["/y/mine"].set_active(False)
        window.go(welcome.AGENTS)
        self.assertEqual(Settings.load(self.path).general.project_folders, [])
        app.projects_changed.assert_called_once_with()

    def test_leaving_before_the_search_ends_keeps_the_setting(self):
        self.module.suggest_folders.side_effect = lambda: time.sleep(.6) or self.found
        window, app = self.tour()
        window.present()
        settle(window.get_mapped)
        window.go(welcome.PROJECTS, animate=False)
        settle(lambda: window.page == welcome.PROJECTS, .4)
        window.next()
        app.projects_changed.assert_not_called()
        window.close()
        settle(seconds=.7)
        self.assertEqual(window.folders, {})

    def test_failed_search_and_no_suggestions_still_offer_add(self):
        self.module.suggest_folders.side_effect = OSError("no")
        window, _ = self.tour()
        self.at_projects(window)
        self.assertEqual(window.folders, {})
        self.assertEqual([row.get_title() for row in shown(window.folder_list, Adw.ButtonRow)], ["Add Folder…"])

    def test_dialog_cancel_and_remote_folders(self):
        chosen, failed = Mock(), Mock()
        with patch.object(welcome.Gtk, "FileDialog") as dialog:
            welcome.pick_folder(None, chosen, failed)
            picked = dialog.return_value.select_folder.call_args.args[2]
        source = Mock()
        source.select_folder_finish.side_effect = GLib.Error("dismissed")
        picked(source, None)
        chosen.assert_not_called()
        failed.assert_not_called()
        source.select_folder_finish.side_effect = None
        source.select_folder_finish.return_value.get_path.return_value = None
        picked(source, None)
        failed.assert_called_once()
        source.select_folder_finish.return_value.get_path.return_value = "/x/Projects/"
        picked(source, None)
        chosen.assert_called_once_with("/x/Projects")

    def test_preferences_add_and_remove(self):
        settings = Settings.load(self.path)
        settings.general.project_folders = ["/x/a", "/x/b"]
        pref = SimpleNamespace(settings=settings, toast=Mock(), app=SimpleNamespace(
            window=None, projects_changed=Mock(), save_settings=lambda failure: settings.save(self.path) or True))
        pref.update = lambda *args: preferences.Preferences.update(pref, *args)
        page = Adw.PreferencesPage()
        preferences.Preferences.project_folders(pref, page)

        def button(label):
            return next(b for b in shown(page, Gtk.Button) if b.get_label() == label)
        button("Remove").emit("clicked")
        self.assertEqual(Settings.load(self.path).general.project_folders, ["/x/b"])
        with patch.object(welcome.Gtk, "FileDialog") as dialog:
            button("Add Folder…").emit("clicked")
            picked = dialog.return_value.select_folder.call_args.args[2]
        source = Mock()
        source.select_folder_finish.return_value.get_path.return_value = "/x/c"
        picked(source, None)
        picked(source, None)
        self.assertEqual(settings.general.project_folders, ["/x/b", "/x/c"])
        pref.toast.assert_called_once()
        self.assertEqual(pref.app.projects_changed.call_count, 2)


@unittest.skipUnless(Gdk.Display.get_default(), "requires a display")
class SetupTourTests(unittest.TestCase):
    """The tour on each kind of desktop, with stand-in shortcut backends."""

    def setUp(self):
        Adw.init()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "settings.ini"
        module = SimpleNamespace(suggest_folders=lambda: [], count_projects=lambda path: 0)
        self.host = None
        self.addCleanup(self.leave)
        for mocked in (patch.dict(sys.modules, {"gnopilot.projects": module}),
                       patch.object(desktops, "data_dir", lambda: Path(self.tmp.name)),
                       patch.object(welcome, "voice_installed", lambda: False)):
            mocked.start()
            self.addCleanup(mocked.stop)

    def leave(self):
        host, self.host = self.host, None
        if host:
            host.__exit__()

    def tour(self, ident, fake=None, on=True, welcomed=False, **extension):
        self.leave()  # One desktop at a time.
        self.host = desktop(ident, fake, **extension)
        self.host.__enter__()
        settings = Settings.load(self.path)
        settings.general.launcher, settings.general.welcomed = on, welcomed
        app = SimpleNamespace(settings=settings, preferences_path=self.path, window=None, welcome_finished=Mock())
        app.set_launcher = Mock(side_effect=lambda on, done: Launcher.set_launcher(app, on, done))
        with patch.object(welcome.Adw.Window, "__init__",
                          lambda self, application=None, **props: Gtk.Window.__init__(self, **props)):
            window = welcome.Welcome(app)
        self.addCleanup(window.destroy)
        self.addCleanup(window.stop)
        window.present()
        settle(lambda: window.get_mapped() and not window.loading)
        return window, app

    def walk(self, window):
        """Press Next to the end and return the pages seen."""
        seen = [window.page]
        window.step(1)
        while window.page != welcome.DONE and len(seen) < 12:
            seen.append(window.page)
            window.next()
            settle(lambda: not window.busy)
        return seen + [window.page]

    def test_every_desktop_with_and_without_the_launcher(self):
        rest = [welcome.AGENTS, welcome.PROJECTS, welcome.EXTRAS, welcome.DONE]
        for ident, fake, keys in (("gnome", Fake(own=GNOME), 2), ("kde", Fake("kde", own=KRUNNER), 2),
                                  ("niri", None, 2), ("sway", None, 2), ("hyprland", None, 2), ("other", None, 1)):
            with self.subTest(ident):
                window, app = self.tour(ident, fake)
                self.assertEqual(self.walk(window), [welcome.HELLO, welcome.LAUNCHER,
                                                     *(welcome.SHORTCUT, welcome.TRY)[:keys], *rest])
                app.set_launcher.assert_not_called()  # It was on already.
                self.assertEqual(self.pages(window), window.route())
                window.stop()
                window, app = self.tour(ident, fake)
                window.choose_launcher(False)
                self.assertEqual(self.walk(window), [welcome.HELLO, welcome.LAUNCHER, *rest])
                self.assertFalse(Settings.load(self.path).general.launcher)
                self.assertEqual(window.done_status.get_description(), "Open it from your apps whenever you need it")
                Settings().save(self.path)
                window.stop()

    def pages(self, window):
        shown = [window.carousel.get_nth_page(i) for i in range(window.carousel.get_n_pages())]
        return [next(name for name, page in window.pages.items() if page is widget) for widget in shown]

    def test_first_run_picks_a_key_that_is_free_and_binds_it_once(self):
        for ident, fake, expected in (
                ("gnome", Fake(own=GNOME), "<Alt>space"), ("kde", Fake("kde", own=KRUNNER), "<Super>space"),
                ("gnome", Fake(own=GNOME, taken={"<Alt>space": "Quick Notes"}), "<Super>space")):
            window, _ = self.tour(ident, fake)
            self.assertTrue(desktops.same(window.binding, expected), (ident, window.binding))
            self.assertEqual(fake.calls, [])  # Nothing is bound until Next.
            window.go(welcome.SHORTCUT, animate=False)
            window.next()
            settle(lambda: not window.busy)
            self.assertEqual([call[0] for call in fake.calls], ["bind"])
            self.assertEqual(window.page, welcome.TRY)
            window.step(-1)
            settle(lambda: not window.loading)
            window.next()
            self.assertEqual(len(fake.calls), 1)
            window.stop()

    def test_a_key_another_app_uses_cannot_be_chosen(self):
        window, _ = self.tour("gnome", Fake(taken={"<Alt>space": "Quick Notes"}))
        row = window.key_rows["<Alt>space"][0]
        self.assertFalse(row.get_sensitive())
        self.assertIn("Quick Notes", row.get_subtitle())

    def test_reopening_changes_nothing(self):
        for keys, picked in (({"toggle": "<Alt>space"}, "<Alt>space"), ({"toggle": "<Ctrl><Alt>g"}, "custom"),
                             ({}, "")):
            with self.subTest(keys):
                fake = Fake("kde", keys, own=KRUNNER)
                window, app = self.tour("kde", fake, welcomed=True)
                self.assertEqual(window.picked(), picked)
                self.walk(window)
                self.assertEqual((fake.calls, fake.keys), ([], keys))
                app.set_launcher.assert_not_called()
                self.assertFalse(self.path.exists())
                window.stop()
        window, app = self.tour("kde", Fake("kde"), on=False, welcomed=True)
        self.assertNotIn(welcome.SHORTCUT, self.walk(window))
        app.set_launcher.assert_not_called()

    def test_failed_bind_stays_on_the_page_and_says_why(self):
        fake = Fake(keys={"toggle": "<Ctrl><Alt>g"}, own=GNOME, refuse="Already used by “Quick Notes”")
        window, _ = self.tour("gnome", fake, welcomed=True)
        window.go(welcome.SHORTCUT, animate=False)
        window.key_rows["<Alt>space"][1].set_active(True)
        window.next()
        settle(lambda: not window.busy)
        row = window.key_rows["<Alt>space"][0]
        self.assertEqual((window.page, row.get_subtitle()), (welcome.SHORTCUT, fake.refuse))
        self.assertTrue(row.has_css_class("failed"))
        self.assertEqual(window.applied, "<Ctrl><Alt>g")
        # Going back to the key that is still set needs no change.
        window.key_rows["custom"][1].set_active(True)
        window.choose_key(window.custom)
        self.assertFalse(row.has_css_class("failed"))
        calls = len(fake.calls)
        window.next()
        self.assertEqual((window.page, len(fake.calls)), (welcome.TRY, calls))

    def test_no_shortcut_removes_the_key(self):
        fake = Fake(keys={"toggle": "<Alt>space"})
        window, _ = self.tour("gnome", fake, welcomed=True)
        window.go(welcome.SHORTCUT, animate=False)
        window.key_rows[""][1].set_active(True)
        window.next()
        settle(lambda: not window.busy)
        self.assertEqual((fake.calls, window.page), ([("unbind",)], welcome.AGENTS))

    def test_launcher_choice_removes_and_restores_the_key(self):
        fake = Fake("kde", {"toggle": "<Ctrl><Alt>g"})
        window, _ = self.tour("kde", fake, welcomed=True)
        window.go(welcome.LAUNCHER, animate=False)
        window.choose_launcher(False)
        window.next()
        settle(lambda: not window.busy)
        self.assertEqual((fake.keys, window.page), ({}, welcome.AGENTS))
        window.step(-1)
        window.choose_launcher(True)
        window.next()
        settle(lambda: not window.busy and not window.loading)
        self.assertEqual((window.page, window.picked(), window.custom), (welcome.SHORTCUT, "custom", "<Ctrl><Alt>g"))

    def test_launcher_key_that_will_not_go_is_explained_once(self):
        fake = Fake("kde", {"toggle": "<Alt>space"}, refuse="Could not change the shortcut")
        window, _ = self.tour("kde", fake, welcomed=True)
        window.go(welcome.LAUNCHER, animate=False)
        window.choose_launcher(False)
        window.next()
        settle(lambda: not window.busy)
        self.assertEqual(window.page, welcome.LAUNCHER)
        self.assertTrue(window.launcher_note.get_visible())
        self.assertEqual(window.launcher_note.get_label(), fake.refuse)
        window.next()
        self.assertEqual(window.page, welcome.AGENTS)

    def test_config_snippet_follows_the_key(self):
        window, _ = self.tour("niri")
        box = shown(window.pages[welcome.SHORTCUT], setup_ui.SnippetBox)[0]
        box.show_key("<Super>g")
        self.assertEqual(window.binding, "<Super>g")
        self.assertIn("Super+G", box.code.get_label().replace("Mod+g", "Super+G").replace("Super+g", "Super+G"))
        self.assertFalse(box.hint.get_visible())
        window.go(welcome.DONE, animate=False)
        self.assertEqual(window.done_status.get_description(), "Press Super+G once it’s in your niri config")
        window, _ = self.tour("sway")
        box = shown(window.pages[welcome.SHORTCUT], setup_ui.SnippetBox)[0]
        self.assertEqual(box.hint.get_label(), "Then reload Sway")

    def test_extension_row_and_sign_out(self):
        for state, running, row, pending in (("available", False, True, False), ("enabled", True, True, False),
                                             ("enabled", False, True, True), ("blocked", False, False, False),
                                             ("missing", False, False, False), ("not-applicable", False, False, False)):
            with self.subTest(state=state, running=running):
                window, _ = self.tour("gnome", Fake(), extension=state, running=running)
                self.assertEqual(window.extension is not None, row)
                self.assertEqual("Sign out" in window.done_text(), pending)
                desktops.set_extension.assert_not_called()
                window.stop()

    def test_recorder(self):
        done = Mock()
        fake = Fake(own={"<Super>v": "Notification List"}, taken={"<Ctrl><Alt>x": "Quick Notes"})
        window, _ = self.tour("gnome", fake)
        recorder = setup_ui.KeyRecorder(done, clearable=True)
        recorder.present(window)
        settle(recorder.get_mapped)
        mods = Gdk.ModifierType
        press = lambda key, state=mods(0): recorder.pressed(None, key, 0, state)  # noqa: E731
        self.assertTrue(press(Gdk.KEY_g))
        self.assertIn("Include", recorder.prompt.get_label())
        press(Gdk.KEY_x, mods.CONTROL_MASK | mods.ALT_MASK)
        settle(lambda: recorder.accel)
        self.assertFalse(recorder.replace.get_visible())
        press(Gdk.KEY_v, mods.SUPER_MASK)
        settle(recorder.replace.get_visible)
        self.assertEqual(recorder.prompt.get_label(), "Used by Notification List")
        self.assertIs(window.get_focus(), recorder.replace)
        for key in (Gdk.KEY_Tab, Gdk.KEY_Return, Gdk.KEY_space):
            self.assertFalse(press(key))
        done.assert_not_called()
        recorder.replace.emit("clicked")
        done.assert_called_once_with("<Super>v")
        recorder = setup_ui.KeyRecorder(done, clearable=True)
        recorder.present(window)
        settle(recorder.get_mapped)
        press(Gdk.KEY_BackSpace)
        done.assert_called_with("")

    def test_interrupted_voice_install_is_not_installed(self):
        python = Path(self.tmp.name) / "python"
        python.touch()
        install = setup_ui.VoiceInstall()
        steps = lambda *_: [("Failing", ["/bin/false"])]  # noqa: E731
        with patch.object(setup_ui, "whisper_python", lambda: str(python)), \
                patch.object(setup_ui, "find_uv", lambda: "/bin/true"), \
                patch.object(setup_ui, "voice_install_steps", steps):
            self.assertTrue(setup_ui.voice_installed())
            install.start()
            settle(lambda: not install.running)
            self.assertTrue(install.failed)
            self.assertFalse(setup_ui.voice_installed())
            with patch.object(setup_ui, "voice_install_steps", lambda *_: [("Fine", ["/bin/true"])]):
                install.start()
                settle(lambda: not install.running)
            self.assertFalse(install.failed)
            self.assertTrue(setup_ui.voice_installed())


class ProjectFolderSetting(unittest.TestCase):
    def test_only_absolute_folders_load_and_missing_ones_stay(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.ini"
            path.write_text("[general]\nproject-folders=/no/such/drive;relative;/a/b/;/a/b;;\n")
            settings = Settings.load(path)
            self.assertEqual(settings.general.project_folders, ["/no/such/drive", "/a/b"])
            settings.general.project_folders = ["/semi;colon", "/ü"]
            settings.save(path)
            self.assertEqual(Settings.load(path).general.project_folders, ["/semi;colon", "/ü"])


if __name__ == "__main__":
    unittest.main()
