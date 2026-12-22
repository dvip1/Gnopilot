"""Which project a folder, a message or a chat belongs to."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from gnopilot.history import History
from gnopilot.projects import ProjectMap, count_projects, key_project, project_key, scan, suggest_folders
from gnopilot.workspace_tracking import ProjectVotes, tool_mentions, workspace_prompt


class Projects(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / "home"
        self.code = self.home / "Projects"
        home = patch.dict(os.environ, HOME=str(self.home))
        home.start()
        self.addCleanup(home.stop)
        for name in ("cts-logger/.git", "cts-logger/src/deep", "KLog/.git", "todo/.git", "snake_game", "people_counter",
                     "people-counter-platform/.git", "fun/robot/.git", "plain/docs", "mono/packages/ui"):
            (self.code / name).mkdir(parents=True)
        (self.code / "mono/package.json").touch()
        (self.code / "mono/packages/ui/package.json").touch()
        (self.home / "Downloads/tool/.git").mkdir(parents=True)
        (self.home / "scratch").mkdir()

    def map(self, folders=True):
        folders = [self.code] if folders else []
        return ProjectMap(folders, scan(folders), self.home / "scratch")

    def test_scan_groups_plain_folders_and_stops_at_projects(self):
        names = [str(p.relative_to(self.code)) for p in scan([self.code])]
        self.assertEqual(names, ["cts-logger", "fun/robot", "KLog", "mono", "people-counter-platform", "people_counter",
                                 "plain", "snake_game", "todo"])
        self.assertEqual(count_projects(self.code), 9)
        self.assertEqual(scan([self.home / "missing"]), ())

    def test_owner(self):
        known, bare = self.map(), self.map(False)
        code = self.code
        for path, with_folders, without in (
                (code / "cts-logger/src/deep", code / "cts-logger", code / "cts-logger"),
                (code / "fun/robot", code / "fun/robot", code / "fun/robot"),
                (code / "plain/docs", code / "plain", None),
                (code / "mono/packages/ui", code / "mono", None),
                (code / "deleted/src", code / "deleted", None),
                (code, None, None), (self.home, None, None), (self.home / "Downloads", None, None),
                (self.home / "scratch/x", None, None), ("/", None, None), ("/tmp", None, None), ("relative", None, None),
                (None, None, None)):
            with self.subTest(path=path):
                self.assertEqual((known.owner(path), bare.owner(path)), (with_folders, without))

    def test_home_as_a_project_folder_only_takes_real_projects(self):
        projects = ProjectMap([self.home], scan([self.home]))
        self.assertIsNone(projects.owner(self.home / "Documents/letters"))
        self.assertEqual(projects.owner(self.code / "KLog"), self.code / "KLog")
        self.assertNotIn(self.home / "scratch", projects.projects)

    def test_worktree_belongs_to_its_main_repository(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True,
                           capture_output=True)
        main, tree = self.code / "main-repo", self.home / "trees/merman"
        git("init", str(main))
        git("-C", str(main), "commit", "--allow-empty", "-m", "x")
        git("-C", str(main), "worktree", "add", str(tree))
        self.assertEqual(self.map().owner(tree), main)

    def test_messages_that_name_a_project(self):
        projects, code = self.map(), self.code
        for text, name in {
                "fix the login in cts-logger": "cts-logger", "CTS-Logger crashes": "cts-logger",
                "what does KLog do?": "KLog", "open the todo project": "todo", "look at the project called todo": "todo",
                f"check {code}/plain/docs/a.md please": "plain", "~/Projects/KLog: why?": "KLog",
                "run snake_game": "snake_game", "people-counter-platform is slow": "people-counter-platform",
                "add a page for people counter platform": "people-counter-platform",
                "bug in the robot repo": "fun/robot"}.items():
            with self.subTest(text=text):
                self.assertEqual(projects.match(text), code / name)

    def test_messages_that_do_not(self):
        projects = self.map()
        for text in ("make me a snake game in python", "add this to my todo", "write a plain email", "klog of war",
                     "compare cts-logger with KLog", "see https://example.com/cts-logger", "```\ncd cts-logger\n```",
                     "mail me@cts-logger.com", "cts-logger.service failed", "robot vacuums", "", None):
            with self.subTest(text=text):
                self.assertIsNone(projects.match(text))
        twins = ProjectMap([], [Path("/a/api-x"), Path("/b/api-x")])
        self.assertIsNone(twins.match("fix api-x"))
        self.assertEqual(twins.label(Path("/a/api-x")), "a/api-x")

    def test_titles_leave_out_the_notes_added_to_a_prompt(self):
        with tempfile.TemporaryDirectory() as temp:
            history = History(temp)
            history.merge("claude", [
                {"sessionId": "a", "title": "hi\n\n[Gnopilot workspace context]\nFor local project wo"},
                {"sessionId": "b", "title": "\n\n[Gnopilot workspace context]\nFor local"},
                {"sessionId": "c", "title": "two\nlines"}])
            self.assertEqual({r["sessionId"]: r["title"] for r in history.recent()}, {"a": "hi", "b": None, "c": "two lines"})

    def test_suggestions(self):
        (self.home / "random").mkdir()
        self.assertEqual(suggest_folders(self.home, []), [(self.code, 6)])
        used = [str(self.code / "KLog"), str(self.home / "Downloads/tool"), "/nowhere/x"]
        self.assertEqual(suggest_folders(self.home, used)[0], (self.code, 6))

    def test_keys(self):
        self.assertEqual(key_project(project_key(self.code)), self.code)
        for key in ("general", "topic/sub", None):
            self.assertIsNone(key_project(key))

    def test_tools_vote_for_a_project(self):
        read = {"status": "completed", "kind": "read", "rawInput": {"file_path": "/p/a/x.py"}}
        self.assertEqual(tool_mentions(read, "/scratch"), [(Path("/p/a/x.py"), 1)])
        edit = {**read, "kind": "edit"}
        self.assertEqual(max(n for _, n in tool_mentions(edit, "/scratch")), 3)
        ls = {"status": "completed", "kind": "execute", "rawInput": {"command": "ls /p/a/src | grep x > /dev/null"}}
        self.assertIn((Path("/p/a/src"), 1), tool_mentions(ls, "/scratch"))
        self.assertEqual(tool_mentions({**edit, "status": "failed"}, "/scratch"), [])

        votes = ProjectVotes()
        self.assertEqual([votes.add([("a", 1)]) for _ in range(4)], [None, None, "a", None])
        # A chat already in a project needs steady work elsewhere to move.
        votes = ProjectVotes("home")
        self.assertEqual([votes.add([("b", 3)]) for _ in range(3)], [None, None, "b"])
        votes = ProjectVotes()
        self.assertIsNone(votes.add([("a", 3), ("b", 3)]))
        self.assertIsNone(votes.add([(None, 3)]))

    def test_prompt_names_the_project_folders_until_one_is_open(self):
        self.assertIn('"/p"', workspace_prompt(None, ["/p"]))
        self.assertNotIn('keeps projects', workspace_prompt("/p/a", ["/p"]))


if __name__ == "__main__":
    unittest.main()
