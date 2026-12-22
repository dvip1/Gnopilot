"""Project folders in the welcome tour and Preferences. Synthetic folders only."""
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

from gnopilot import preferences, welcome  # noqa: E402
from gnopilot.settings import Settings  # noqa: E402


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
        settle(lambda: window.index == welcome.PROJECTS and window.folders_ready)
        self.assertEqual(window.index, welcome.PROJECTS)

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
        settle(lambda: window.index == welcome.PROJECTS, .4)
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
