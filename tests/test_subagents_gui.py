#!/usr/bin/python3
"""Subagents in the real window: the line in the chat, the live page, stopping, and turns an agent starts itself."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import traceback
from unittest.mock import Mock


def agent():
    """A scripted native agent. A file named after a step lets it go on."""
    folder, session = Path(sys.argv[2]), sys.argv[3]

    def emit(**message):
        print(json.dumps(dict(jsonrpc="2.0", **message)), flush=True)

    def update(what, **data):
        emit(method="session/update", params=dict(sessionId=session, update=dict(sessionUpdate=what, **data)))

    def sub(ident, **data):
        update("subagent_update", provider="claude", parentSessionId=session, subagentId=ident, itemType="report", **data)

    def say(text):
        update("agent_message_chunk", content=dict(type="text", text=text))

    def tool(ident, status, **call):
        return dict(id=ident, kind="tool", call=dict(toolCallId=ident, status=status, **call))
    allowed = None
    for line in sys.stdin:
        msg = json.loads(line)
        method, ident = msg.get("method"), msg.get("id")
        if method == "initialize":
            emit(id=ident, result=dict(protocolVersion=1, agentCapabilities={
                "loadSession": True, "sessionCapabilities": {"list": {}, "close": {}},
                "_meta": {"gnopilot": {"subagents": True, "auth": "authenticated"}}}))
        elif method == "session/new":
            emit(id=ident, result=dict(sessionId=session))
        elif method == "session/list":
            emit(id=ident, result={"sessions": []})
        elif method == "session/prompt":
            text = msg["params"]["prompt"][0]["text"].partition("\n")[0]
            if text == "many":
                for n in range(8):
                    sub(f"m{n}", status="running", title=f"Part {n + 1}")
                    sub(f"m{n}", status="completed", message="Done")
                emit(id=ident, result=dict(stopReason="end_turn"))
                continue
            say("I will split this up.")
            sub("a", status="running", title="Review the installer", agentType="Explore", canStop=True,
                prompt="Read the installer and list every way it can leave files behind.\n" + "Check each step twice.\n" * 9)
            sub("b", status="running", title="Read GNOME schemas", agentType="general-purpose", canStop=True,
                prompt="List the schemas", model="claude-haiku-5-5")
            sub("a", progress="Reading installer.py", tokens=18145, steps=[
                dict(id="t1", kind="text", text="I will start with the installer."),
                tool("r1", "completed", title="Read", kind="read", rawInput={"file_path": "/x/installer.py"}, rawOutput="ok"),
                tool("r2", "in_progress", title="pytest -q", kind="execute", rawInput={"command": "pytest -q"})])
            while not (folder / "finish").exists():
                time.sleep(.02)
            sub("n", status="completed", title="Look closer", parentSubagentId="a", message="Nothing")
            sub("a", status="completed", canStop=False, message="Two files can be **left behind**:\n\n- `a.desktop`\n- `b.svg`",
                steps=[tool("r2", "failed", rawOutput="1 failed"),
                       dict(id="t2", kind="text", text="Two files can be **left behind**:\n\n- `a.desktop`\n- `b.svg`")])
            say("The installer review is in.")
            emit(id=ident, result=dict(stopReason="end_turn"))
        elif method == "session/subagent_stop":
            assert msg["params"]["subagentId"] == "b"
            emit(id=ident, result={})
            emit(id="background-1", method="session/request_permission", params=dict(
                sessionId=session, toolCall=dict(title="gsettings list-schemas", toolCallId="g", subagent="Read GNOME schemas",
                                                 rawInput={"command": "gsettings list-schemas"}, kind="execute"),
                options=[dict(kind="allow_once", optionId="allow"), dict(kind="reject_once", optionId="deny")]))
        elif ident == "background-1":
            allowed = msg["result"]["outcome"]["optionId"]
            sub("b", status="interrupted", canStop=False)
            update("turn_started")
            say(f"The other one was stopped ({allowed}).")
            while not (folder / "rest").exists():
                time.sleep(.02)
            update("turn_finished", stopReason="end_turn")


if __name__ == "__main__" and sys.argv[1:2] == ["agent"]:
    agent()
    sys.exit()

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gnopilot.answers import AnswerView, Tool, ToolRun  # noqa: E402
from gnopilot.launcher import Adw, Gdk, Gio, GLib, Hermes, Launcher  # noqa: E402
from gnopilot.subagents_ui import SubagentGroup, SubagentRow  # noqa: E402
from tests.test_tabs_gui import picture  # noqa: E402


def children(widget):
    child = widget.get_first_child()
    while child:
        yield child
        child = child.get_next_sibling()


def run():
    tmp = tempfile.TemporaryDirectory()
    folder = Path(tmp.name).resolve()
    app = Launcher()
    app.set_application_id("io.github.Gnopilot.SubagentTest")
    app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
    serial = iter(range(1, 50))

    def make_backend(_agent=None):
        return Hermes(app.event, [sys.executable, str(Path(__file__).resolve()), "agent", str(folder), f"s{next(serial)}"],
                      driver="claude")
    app.backend = make_backend()
    app.make_backend = make_backend
    app.bridge = Mock()
    app.send_notification = Mock()
    failures = []

    def until(test, what="timed out"):
        end = time.monotonic() + 8
        while not test():
            assert time.monotonic() < end, what() if callable(what) else what
            yield

    def settle(ms=300):
        end = time.monotonic() + ms / 1000
        yield from until(lambda: time.monotonic() > end)

    def groups():
        return [child for child in children(app.thread) if isinstance(child, SubagentGroup)]

    def exercise():
        yield from until(lambda: app.window and app.window.get_mapped())
        if os.environ.get("LIGHT"):
            Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        pane = app.workspace
        app.fill("Check the release")
        app.submit_prompt()
        yield from until(lambda: groups() and len(groups()[0].rows) == 2 and groups()[0].rows["a"].record.steps)
        group = groups()[0]
        yield from settle()
        picture(app, "compact")
        order = [type(child) for child in children(app.thread)]
        assert order.index(AnswerView) < order.index(SubagentGroup) and ToolRun not in order, order
        assert group.rows["a"].get_subtitle() == "Reading installer.py"
        assert group.rows["b"].get_subtitle() == "Working…"
        assert app.status.get_label() == "Waiting for 2 subagents", app.status.get_label()
        assert app.running_subagents() == 2

        # Its line opens the app window on what it does, live.
        group.rows["a"].emit("activated")
        yield from until(lambda: app.app_mode and app.window.get_width() >= 640)
        page = pane.subagent_detail
        yield from settle(700)
        assert pane.views.get_visible_child_name() == "subagents" and page.ident == "a" and page.get_mapped()
        assert pane.title_widget.get_title() == "Review the installer", pane.title_widget.get_title()
        assert pane.views.get_page(pane.subagents_stack).get_badge_number() == 2
        assert pane.stop_button.get_visible() and page.task_more.get_visible()
        assert not page.result_group.get_visible()
        assert [type(row) for row in page.step_rows.values()][1:] == [Tool, Tool]
        command = page.step_rows["r2"]
        assert command.outcome() == "running"
        picture(app, "running")
        assert page.task.get_text().count("\n") == 2 and page.task.get_text().endswith("…"), page.task.get_text()
        page.task_more.emit("clicked")
        assert not page.task_more.get_visible() and page.task.get_text().count("\n") >= 9

        # The same rows change in place when it finishes; its last message becomes the result.
        (folder / "finish").touch()
        yield from until(lambda: not app.busy)
        yield from settle()
        assert page.step_rows["r2"] is command and command.outcome() == "failed"
        assert page.result_group.get_visible() and "t2" not in page.step_rows and "t1" in page.step_rows
        assert not pane.stop_button.get_visible() and "Completed" in pane.title_widget.get_subtitle()
        assert group.rows["a"].get_subtitle() == "Two files can be left behind:", group.rows["a"].get_subtitle()
        assert "n" not in group.rows, "a nested subagent is only in the panel"
        picture(app, "finished")
        pane.go_back()
        yield from settle()
        assert pane.subagents_stack.get_visible_child_name() == "list"
        assert set(pane._subagent_rows) == {"a", "b", "n"}
        assert isinstance(app.window.get_focus(), SubagentRow) and app.window.get_focus()._subagent_id == "a"
        picture(app, "list")

        # One still works although the reply is finished, so closing its tab asks first.
        assert app.running_subagents() == 1 and not app.busy
        first = app.front
        app.quick_key(Gdk.KEY_t, Gdk.ModifierType.CONTROL_MASK)
        yield from settle()
        assert app.front is not first and pane.subagents_stack.get_visible_child_name() == "empty"
        assert pane.views.get_page(pane.subagents_stack).get_badge_number() == 0
        app.close_tabs([first])
        yield from settle()
        assert len(app.chats) == 2 and app.modal, "a running subagent is work too"
        dialog = app.window.get_visible_dialog()
        assert "1 subagent is still working" in dialog.get_body(), dialog.get_body()
        dialog.close()
        yield from settle()
        app.select_tab(first)
        yield from settle()

        # Stop it alone. Its question arrives with no reply running, and names who asks.
        pane.open_subagent("b")
        assert pane.stop_button.get_visible()
        pane.stop_button.emit("clicked")
        yield from until(lambda: app.approvals)
        yield from settle()
        assert not app.busy
        texts, stack = [], [app.permissions]
        while stack:
            widget = stack.pop()
            if hasattr(widget, "get_label") and widget.get_label():
                texts.append(widget.get_label())
            stack.extend(children(widget))
        assert any("Asked by the subagent “Read GNOME schemas”" in text for text in texts), texts
        picture(app, "asks")
        key = next(iter(app.approvals))
        app.decide(None, key, True)

        # The agent goes on by itself, and that reply works like any other.
        yield from until(lambda: app.busy, "the agent's own turn shows as work")
        yield from until(lambda: app.last_answer or app._turn_chunks)
        assert app.button.get_icon_name() == "media-playback-stop-symbolic"
        (folder / "rest").touch()
        yield from until(lambda: not app.busy)
        yield from settle()
        assert app.last_answer == "The other one was stopped (allow).", app.last_answer
        assert group.rows["b"].get_subtitle() == "Stopped" and app.running_subagents() == 0
        assert pane.views.get_page(pane.subagents_stack).get_badge_number() == 0
        picture(app, "woke")

        # Many at once fold, and the rest opens in place.
        app.fill("many")
        app.submit_prompt()
        yield from until(lambda: len(groups()) == 2 and not app.busy)
        group = groups()[1]
        assert group.more.get_visible() and group.more.get_title() == "Show 3 More"
        yield from settle(900)
        picture(app, "many")
        end = app.adj.get_upper() - app.adj.get_page_size()
        assert app.adj.get_value() >= end - 2, (app.follow, app.adj.get_value(), end)
        group.more.emit("activated")
        assert not group.more.get_visible() and all(row.get_visible() for row in group.rows.values())

        # A question goes away with the subagent that asked it.
        report = dict(itemType="report", subagentId="q", title="Asker")
        app.event("subagent", (app.backend.instance_id, app.backend.session, dict(report, status="running")))
        ask = dict(sessionId=app.backend.session, toolCall=dict(title="ls", subagent="Asker", subagentId="q"),
                   options=[dict(kind="allow_once", optionId="allow")])
        app.backend._incoming("session/request_permission", "background-9", ask)
        assert app.approvals and app.permissions.get_visible()
        app.backend._incoming("session/update", None, dict(sessionId=app.backend.session, update=dict(
            sessionUpdate="permission_withdrawn", requestId="background-9")))
        assert not app.approvals and not app.permissions.get_visible()
        app.event("subagent", (app.backend.instance_id, app.backend.session, dict(report, status="interrupted")))

        # A turn that starts while a setting is changed is shown afterwards, whole.
        backend = app.backend
        backend.pending = "session/set_model"

        def update(what, **data):
            backend._incoming("session/update", None, dict(sessionId=backend.session, update=dict(sessionUpdate=what, **data)))
        update("turn_started")
        update("agent_message_chunk", content=dict(type="text", text="Held back"))
        assert not app.busy
        backend.pending = None
        backend.receive(backend.process, {})
        assert app.busy and backend.waking
        update("turn_finished", stopReason="end_turn")
        assert not app.busy and app.last_answer == "Held back", app.last_answer

        # News of another chat's subagent is not shown here, and one that had two names has one row.
        count = len(groups())
        app.event("subagent", ("agy", "elsewhere", dict(report, status="running")))
        assert len(groups()) == count
        for data in (dict(subagentId="pending:c", callId="c", itemType="collabAgentToolCall", callStatus="inProgress"),
                     dict(subagentId="kid", callId="s", itemType="subAgentActivity", activityKind="started"),
                     dict(subagentId="kid", callId="c", itemType="collabAgentToolCall", callStatus="completed"),
                     dict(subagentId="kid", itemType="report", status="completed")):
            app.event("subagent", (backend.instance_id, backend.session, data))
        last = groups()[-1]
        assert "pending:c" not in last.rows and "kid" in last.rows
        assert sum(isinstance(row, SubagentRow) for row in children(last.list)) == len(last.rows)

        # Starting over leaves a chat with running subagents alone.
        app.event("subagent", (backend.instance_id, backend.session, dict(report, status="running")))
        working, tabs = app.front, len(app.chats)
        app.new_chat()
        assert app.front is not working and len(app.chats) == tabs + 1
        app.select_tab(working)
        app.event("subagent", (backend.instance_id, backend.session, dict(report, status="completed")))
        yield from settle()

        # A lost agent takes its subagents along.
        backend = app.backend
        app.event("subagent", (backend.instance_id, backend.session, dict(
            itemType="report", subagentId="late", status="running", title="Late")))
        assert app.running_subagents() == 1
        session = backend.session
        backend._helped = True
        backend._incoming("session/request_permission", "background-10", dict(ask, sessionId=session))
        assert app.approvals
        backend.close()
        assert pane.subagent_store.get("claude", session, "late").status == "interrupted"
        assert not app.approvals and not app.permissions.get_visible(), "nobody is left to hear the answer"

    steps = exercise()

    def step():
        try:
            next(steps)
            return True
        except StopIteration:
            pass
        except Exception as error:
            traceback.print_exc()
            picture(app, "failure")
            failures.append(error)
        app.quit()
        return False

    app.connect_after("activate", lambda *_: GLib.timeout_add(15, step))
    GLib.timeout_add_seconds(45, lambda: failures.append(AssertionError("timed out")) or app.quit())
    app.run([])
    for chat in list(app.chats):
        chat.state["backend"].close()
    tmp.cleanup()
    if failures:
        raise failures[0]
    print("subagents ok")


if __name__ == "__main__":
    run()
