"""Tool calls in plain words."""
import unittest

from gnopilot.activity import describe, done_alone, duration, one_line, summarize, tool_kind


def call(title, kind=None, **raw):
    return {"title": title, "kind": kind, "rawInput": raw}


class Activity(unittest.TestCase):
    def test_phrases(self):
        for value, doing, done in (
            (call("Read", file_path="/x/a.py"), "Reading a.py", "Read a.py"),
            (call("Read a.py", "read", path="/x/a.py"), "Reading a.py", "Read a.py"),
            (call("Grep", pattern="needle"), "Searching for “needle”", "Searched for “needle”"),
            (call("Edit", "edit", file_path="b.py"), "Editing b.py", "Edited b.py"),
            (call("WebFetch", url="https://developer.gnome.org/hig/"), "Opening developer.gnome.org",
             "Opened developer.gnome.org"),
            (call("WebSearch", query="gtk"), "Searching the web for “gtk”", "Searched the web for “gtk”"),
            (call("Task", description="Check Keys"), "Starting Check Keys", "Started Check Keys"),
            (call("ls -la", "execute", command="ls  -la"), "Running ls -la", "ls -la"),
            (call("TodoWrite"), "TodoWrite", "TodoWrite"),
            ({}, "Tool", "Tool"),
        ):
            with self.subTest(value):
                self.assertEqual(describe(value)[1:], (doing, done))

    def test_untrusted_shapes(self):
        for raw in (None, [], 3, {"command": 4}, {"path": None}, {"command": ["ok", 2]}):
            describe({"title": None, "rawInput": raw, "locations": "x", "content": [None, 3]})
        self.assertEqual(tool_kind({"title": "Move", "kind": "unknown"}), "other")

    def test_shell_wrapper_is_hidden(self):
        self.assertEqual(one_line("/bin/bash -lc 'git status'"), "git status")
        self.assertEqual(one_line("echo 'unterminated"), "echo 'unterminated")
        self.assertEqual(done_alone(call("x", command="make\n  test")), "Ran make test")

    def test_summary(self):
        read = [call("Read", file_path=path) for path in ("a", "b", "a")]
        run = call("Bash", command="ls")
        self.assertEqual(summarize(read), "Read 2 files")
        self.assertEqual(summarize([run, *read, call("Grep", pattern="x")]),
                         "Read 2 files, searched once, ran 1 command")
        many = [*read, call("Grep", pattern="x"), call("Edit", file_path="c"), run, call("Todo")]
        self.assertEqual(summarize(many), "Read 2 files, searched once, edited 1 file, 2 more")
        files = {"title": "File changes", "kind": "edit", "locations": [{"path": "a"}, {"path": "b"}]}
        self.assertEqual(summarize([files]), "Edited 2 files")
        self.assertEqual(done_alone(files), "Edited 2 files")

    def test_duration(self):
        self.assertEqual([duration(4.9), duration(125)], ["4 s", "2 min 5 s"])


if __name__ == "__main__":
    unittest.main()
