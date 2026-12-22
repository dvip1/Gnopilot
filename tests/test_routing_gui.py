#!/usr/bin/python3
"""Chats find their project in the real window: the sidebar, a new chat's folder, and following tools."""
from contextlib import closing
import os
from pathlib import Path
import sys
import tempfile
import time
import traceback
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests import test_launcher as tests  # noqa: E402
from gnopilot.launcher import Launcher, Hermes, GLib  # noqa: E402
from gnopilot.projects import project_key  # noqa: E402


def groups(app):
    out, index = {}, 0
    while (row := app.chat_list.get_row_at_index(index)) is not None:
        out[row.group_title] = row.group_count
        index += 1
    return out


def run():
    tmp = tempfile.TemporaryDirectory()
    code = Path(tmp.name).resolve() / "Projects"
    for name in ("cts-logger/.git", "KLog/.git", "notes-only"):
        (code / name).mkdir(parents=True)
    (code / "KLog/a.py").touch()
    app = Launcher()
    app.set_application_id("io.github.Gnopilot.RoutingTest")
    app.backend = Hermes(app.event, [*tests.command(), "/", "/"])
    app.bridge = Mock()
    failures = []

    def until(test):
        end = time.monotonic() + 8
        while not test():
            assert time.monotonic() < end, "timed out"
            yield

    def exercise():
        yield from until(lambda: app.window and app.window.get_mapped())
        app.set_app_mode(True)
        instance = app.backend.instance_id
        app.update_index(instance, [
            {"sessionId": sid, "title": title, "cwd": str(cwd), "updatedAt": f"2026-01-0{i}T00:00:00+00:00"}
            for i, (sid, title, cwd) in enumerate((
                ("a", "One", code / "cts-logger"), ("b", "Two", code / "cts-logger/src"), ("c", "Three", "/tmp"),
                ("d", "Fix the crash in KLog", "/tmp"), ("e", "Plain", code / "notes-only")), 1)])
        assert groups(app)["cts-logger"] == 2 and "notes-only" not in groups(app), groups(app)

        # Choosing the project folder finds the ones without Git, and names in titles.
        app.settings.general.project_folders = [str(code)]
        app.projects_changed()
        yield from until(lambda: "KLog" in groups(app))
        places = {s["sessionId"]: app.chat_project(s) for s in app.sessions}
        assert groups(app)["KLog"] == 1 and places["c"] is None, groups(app)

        # A new chat starts in the project its first message names.
        app.fill("what is in cts-logger?")
        app.submit_prompt()
        yield from until(lambda: app.approvals)
        app.decide(None, next(iter(app.approvals)), False)
        yield from until(lambda: not app.busy)
        assert app.backend.cwd == str(code / "cts-logger"), app.backend.cwd
        assert app.app_title.get_subtitle() == "cts-logger"
        yield from until(lambda: groups(app)["cts-logger"] == 3)

        # The fixture uses one session name for every chat.
        with closing(app.index._open()) as db, db:
            db.execute("DELETE FROM chats WHERE sessionId = 'test'")
        app.sessions = app.index.recent()

        # Without a name it starts in scratch, and moves once the tools settle on a project.
        app.new_chat()
        assert app.app_title.get_subtitle() == "Automatic Topic"
        app.fill("hi")
        app.submit_prompt()
        yield from until(lambda: not app.busy)
        assert app.backend.cwd == str(app.scratch_dir()) and app.app_title.get_subtitle() == "General"
        read = {"status": "completed", "kind": "read", "rawInput": {"file_path": str(code / "KLog/a.py")}}
        app.follow_workspace_tool(read)
        app.follow_workspace_tool(read)
        for _ in range(8):
            yield
        assert app._agent_workspace is None
        app.follow_workspace_tool(read)
        yield from until(lambda: app._agent_workspace == code / "KLog")
        assert app.app_title.get_subtitle() == "KLog" and groups(app)["KLog"] == 2, groups(app)
        # One look elsewhere does not move it.
        app.follow_workspace_tool({"status": "completed", "kind": "execute",
                                   "rawInput": {"command": f"cd {code}/cts-logger && ls"}})
        for _ in range(8):
            yield
        assert app._agent_workspace == code / "KLog"

        # The user's own choice wins, survives more tool calls, and can be undone.
        app.apply_space(None)
        assert app.app_title.get_subtitle() == "General" and groups(app)["KLog"] == 1, groups(app)
        for _ in range(5):
            app.follow_workspace_tool(read)
        for _ in range(8):
            yield
        assert app.app_title.get_subtitle() == "General" and groups(app)["KLog"] == 1, groups(app)
        app.apply_space(project_key(code / "cts-logger"))
        assert app.app_title.get_subtitle() == "cts-logger" and groups(app)["cts-logger"] == 3, groups(app)

        # The + beside a project starts a chat there.
        app.new_chat_in_space(project_key(code / "KLog"))
        assert app.backend.cwd == str(code / "KLog") and app.app_title.get_subtitle() == "KLog"
        app.open_space_popover(app.app_title)
        yield
        app.close_space_popover()

    steps = exercise()

    def advance():
        try:
            next(steps)
            return True
        except StopIteration:
            print("PASS routing")
        except Exception:
            traceback.print_exc()
            failures.append(1)
        app.quit()
        return False

    GLib.timeout_add(20, advance)
    GLib.timeout_add_seconds(40, lambda: (failures.append("timeout"), app.quit()))
    app.run(["gnopilot"])
    app.backend.close()
    tmp.cleanup()
    sys.stdout.flush()
    os._exit(bool(failures))


if __name__ == "__main__":
    run()
