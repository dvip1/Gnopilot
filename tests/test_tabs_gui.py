#!/usr/bin/python3
"""Several chats at once in the real window: each tab keeps its own agent, draft, replies and project."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import traceback
from unittest.mock import Mock


def agent():
    """A scripted agent: "wait NAME" replies once the file NAME exists, "ask" wants permission first."""
    session, folder = sys.argv[2], Path(sys.argv[3])

    def emit(**message):
        print(json.dumps(dict(jsonrpc="2.0", **message)), flush=True)

    def update(what, **data):
        emit(method="session/update", params=dict(sessionId=session, update=dict(sessionUpdate=what, **data)))
    prompt = None
    for line in sys.stdin:
        msg = json.loads(line)
        method, ident = msg.get("method"), msg.get("id")
        if method == "initialize":
            emit(id=ident, result=dict(protocolVersion=1, agentCapabilities={
                "loadSession": True, "sessionCapabilities": {"list": {}}}))
        elif method == "session/new":
            emit(id=ident, result=dict(sessionId=session))
        elif method == "session/list":
            emit(id=ident, result={"sessions": []})
        elif method == "session/load":
            session = msg["params"]["sessionId"]
            update("user_message_chunk", content=dict(type="text", text="Earlier question"))
            update("agent_message_chunk", content=dict(type="text", text=f"Earlier reply in {session}"))
            emit(id=ident, result={})
        elif method == "session/prompt":
            prompt = ident
            text = msg["params"]["prompt"][0]["text"].partition("\n")[0]
            if text.startswith("ask"):
                emit(id="ask", method="session/request_permission", params=dict(
                    sessionId=session, toolCall=dict(title="Example", toolCallId="t"),
                    options=[dict(kind="allow_once", optionId="yes"), dict(kind="reject_once", optionId="no")]))
                continue
            if text.startswith("wait"):
                update("tool_call", title="Edit a.py", kind="edit", toolCallId="e", status="in_progress")
                while not (folder / text.split()[1]).exists():
                    time.sleep(.02)
            update("agent_message_chunk", content=dict(type="text", text=f"Reply from {session}"))
            emit(id=ident, result=dict(stopReason="end_turn"))
        elif ident == "ask":
            update("agent_message_chunk", content=dict(type="text", text="Answered " + session))
            emit(id=prompt, result=dict(stopReason="end_turn"))


if __name__ == "__main__" and sys.argv[1:2] == ["agent"]:
    agent()
    sys.exit()

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gnopilot.answers import AnswerView  # noqa: E402
from gnopilot.history import identity  # noqa: E402
from gnopilot.launcher import Gdk, Gio, GLib, Hermes, Launcher  # noqa: E402

CTRL, SHIFT = Gdk.ModifierType.CONTROL_MASK, Gdk.ModifierType.SHIFT_MASK


def picture(app, name):
    """Save the window when TAB_SHOTS names a folder; for looking at, not for checking."""
    from gi.repository import Graphene, Gtk
    folder = os.environ.get("TAB_SHOTS")
    if not folder:
        return
    width, height = app.window.get_width(), app.window.get_height()
    shot = Gtk.Snapshot()
    Gtk.WidgetPaintable(widget=app.window).snapshot(shot, width, height)
    node = shot.to_node()
    if node is None:
        return  # The window is between two layouts.
    app.window.get_native().get_renderer().render_texture(
        node, Graphene.Rect().init(0, 0, width, height)).save_to_png(f"{folder}/{name}.png")


def replies(chat):
    out, child = [], chat.state["thread"].get_first_child()
    while child:
        if isinstance(child, AnswerView):
            out.append(child.text if hasattr(child, "text") else str(child))
        child = child.get_next_sibling()
    return out


def sections(app):
    out, index = [], 0
    while (row := app.chat_list.get_row_at_index(index)) is not None:
        entry = (row.group_section, row.group_title, row.group_collapsed)
        if entry not in out:
            out.append(entry)
        index += 1
    return out


def new_app(folder, code, numbers):
    app = Launcher()
    app.set_application_id("io.github.Gnopilot.TabsTest")
    app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)

    def make_backend(_agent=None):
        return Hermes(app.event, [sys.executable, str(Path(__file__).resolve()), "agent",
                                  f"s{next(numbers)}", str(folder)])
    app.backend = make_backend()
    app.make_backend = make_backend
    app.bridge = Mock()
    app.send_notification = Mock()
    return app


def run():
    tmp = tempfile.TemporaryDirectory()
    folder = Path(tmp.name).resolve()
    code = folder / "Projects"
    for name in ("cts-logger", "KLog", "Gnopilot"):
        (code / name / ".git").mkdir(parents=True)
    numbers = iter(range(1, 100))
    app = new_app(folder, code, numbers)
    failures = []

    def until(test, what="timed out"):
        end = time.monotonic() + 8
        while not test():
            assert time.monotonic() < end, what() if callable(what) else what
            yield

    def settle(ms=250):
        end = time.monotonic() + ms / 1000
        yield from until(lambda: time.monotonic() > end)

    def send(text):
        app.fill(text)
        app.submit_prompt()

    def exercise():
        yield from until(lambda: app.window and app.window.get_mapped())
        assert not app.quick_key(Gdk.KEY_t, CTRL) and len(app.chats) == 1, "the launcher has no tabs"
        app.settings.general.project_folders = [str(code)]
        app.set_app_mode(True)
        app.projects_changed()
        yield from until(lambda: app._projects_scanned)
        first = app.front
        assert not app.tab_bar.get_tabs_revealed()

        # A tab at work keeps working while another one is used.
        send("wait one in cts-logger")
        yield from until(lambda: app.backend.session and app.tools)
        root = app.workspace.root.resolved
        assert root == code / "cts-logger", root
        assert app.quick_key(Gdk.KEY_t, CTRL)
        second = app.front
        assert second is not first and len(app.chats) == 2 and not app.busy and first.state["busy"]
        assert app.backend is not first.state["backend"] and app.editor.get_buffer() is app.buffer
        assert [key for key, state in app.open_states().items() if state == "work"], "listed while it works"
        assert app.project_list.get_visible() and not app.start_list.get_visible()
        yield from settle()
        assert first.page.get_loading() and not second.page.get_loading()
        assert first.page.get_title() == "cts-logger", first.page.get_title()
        assert ("Open", "cts-logger", False) in sections(app), sections(app)
        assert second.page.get_title() == "New Chat" and app.app_title.get_title() == "New Chat"
        assert app.tab_bar.get_tabs_revealed()
        picture(app, "new")
        app.fill("half a draft")

        # Its reply lands in its own thread, and only marks the tab here.
        (folder / "one").touch()
        yield from until(lambda: not first.state["busy"])
        assert first.state["last_answer"] == "Reply from s1", first.state["last_answer"]
        assert app.history.get_visible() is False and app.input() == "half a draft" and app.last_answer == ""
        yield from settle()
        assert first.unread and app.tab_state(first) == "new" and first.page.get_needs_attention()
        assert first.page.get_icon() is not None and not first.page.get_loading()
        assert app.app_title.get_title() == "New Chat" and app.window.pip_state == "idle", app.window.pip_state
        assert app.workspace.root.resolved != code / "cts-logger", "the panel stays with this tab"
        assert app.window.get_focus() is app.editor or app.window.get_focus().is_ancestor(app.root)

        # Two tabs asking for permission: each answer goes to its own agent.
        app.pick_project(code / "KLog")
        assert app.app_title.get_subtitle() == "KLog"
        send("ask here")
        yield from until(lambda: app.approvals)
        app.select_tab(first)
        assert app.front is first and not first.unread and not app.approvals
        assert app.workspace.root.resolved == code / "cts-logger" and app.app_title.get_subtitle() == "cts-logger"
        send("ask there")
        yield from until(lambda: app.approvals)
        assert second.state["approvals"] and len(app.approvals) == 1
        yield from settle()
        assert second.page.get_title() == "KLog" and app.tab_state(second) == "ask"
        picture(app, "permission")
        app.decide(None, next(iter(app.approvals)), True)
        yield from until(lambda: not first.state["busy"])
        assert app.last_answer == "Answered s1" and second.state["busy"] and second.state["approvals"]
        app.select_tab(second)
        assert app.approvals and app.permissions.get_visible()
        app.decide(None, next(iter(app.approvals)), True)
        yield from until(lambda: not app.busy)
        assert app.last_answer == "Answered s2", app.last_answer

        # The sidebar leads with the open projects.
        app.draw_chats()
        opened = [title for section, title, closed in sections(app) if section == "Open"]
        assert opened == ["cts-logger"], sections(app)  # The heading sits on the first of them.
        assert [t for _, t, closed in sections(app) if not closed] == ["cts-logger", "KLog"], sections(app)

        # Opening a chat while this one works puts it in a new tab; open chats are only switched to.
        send("wait two")
        yield from until(lambda: app.backend.pending == "session/prompt" and app.tools)
        row = next(s for s in app.sessions if identity(s)[1] == "s1")
        app.open_session(row)
        assert app.front is first and len(app.chats) == 2
        app.update_index(app.backend.instance_id, [{"sessionId": "old", "title": "Old chat",
                                                    "cwd": str(code / "KLog"), "updatedAt": "2026-01-01T00:00:00+00:00"}])
        old = next(s for s in app.sessions if s["sessionId"] == "old")
        app.select_tab(second)
        app.open_session(old)
        third = app.front
        assert third not in (first, second) and second.state["busy"] and len(app.chats) == 3
        yield from until(lambda: not app.busy)
        assert app.last_answer == "Earlier reply in old", app.last_answer
        yield from settle()

        # Two tabs in one project say so, by name and with a banner that leads to the busy one.
        assert third.page.get_title() == "KLog: Old chat", third.page.get_title()
        assert app.tab_banner.get_revealed() and app.tab_banner.get_title() == "Another tab is changing files in KLog"
        picture(app, "same-project")
        app.tab_banner.emit("button-clicked")
        assert app.front is second

        # Closing a working tab asks first; Cancel keeps it.
        app.quick_key(Gdk.KEY_w, CTRL)
        yield from until(lambda: app.window.get_visible_dialog())
        alert = app.window.get_visible_dialog()
        assert "still working in KLog" in alert.get_body(), alert.get_body()
        yield from settle()
        picture(app, "close")
        alert.close()
        yield from until(lambda: not app.window.get_visible_dialog())
        assert second in app.chats and second.state["busy"]
        process = second.state["backend"].process
        app.quick_key(Gdk.KEY_w, CTRL)
        yield from until(lambda: app.window.get_visible_dialog())
        app.window.get_visible_dialog().emit("response", "close")
        app.window.get_visible_dialog().force_close()
        yield from until(lambda: second not in app.chats)
        yield from until(lambda: process.poll() is not None, "the agent of a closed tab stops")
        assert any(identity(s)[1] == "s2" for s in app.sessions), "a closed chat stays in the sidebar"

        # An idle tab closes at once and comes back with its session and draft.
        app.select_tab(third)
        app.fill("unsent words")
        app.close_tabs([third])
        yield from until(lambda: third not in app.chats)
        assert app.front is first and len(app.chats) == 1
        assert app.quick_key(Gdk.KEY_t, CTRL | SHIFT)
        yield from until(lambda: not app.busy)
        assert app.input() == "unsent words" and app.last_answer == "Earlier reply in old", app.input()
        app.buffer.set_text("")

        # The launcher shows the selected chat alone; the others wait.
        app.set_app_mode(False)
        assert app.window.get_content() is app.root and len(app.chats) == 2
        yield from settle(100)
        app.set_app_mode(True)
        assert app.root.get_parent() is app.clamp

        # A narrow window counts the tabs instead.
        yield from settle(400)  # Growing from the launcher passes through narrow widths.
        app.window.unmaximize()
        yield from until(lambda: not app.window.is_maximized())
        yield from settle()
        app.window.set_default_size(640, 700)
        yield from until(lambda: app.app_layout.get_collapsed() and app.window.get_width() < 700)
        assert app.tab_count.get_visible() and not app.tab_bar.get_visible()
        yield from settle()
        picture(app, "narrow")
        app.show_open_chats()
        yield from settle(400)
        picture(app, "overview")
        app.open_chats.force_close()
        yield from settle()
        app.window.set_default_size(1200, 780)
        yield from until(lambda: not app.app_layout.get_collapsed())
        yield from settle()
        assert app.tab_bar.get_visible() and not app.tab_count.get_visible()
        saved = json.loads(app._tabs_path().read_text())
        assert [key[1] for key in saved] == ["s1", "old"], saved

        # Dragging changes only the order; closing the last but one hides the bar and forgets the list.
        app.close_tabs([first])
        yield from until(lambda: first not in app.chats)
        yield from settle()
        assert json.loads(app._tabs_path().read_text()) == [] and not app.tab_bar.get_tabs_revealed()
        app._tabs_path().write_text(json.dumps(saved))
        app.quit()

    def restarted():
        yield from until(lambda: again.window and again.window.get_mapped())
        again.settings.general.project_folders = [str(code)]
        again.load_sessions()
        again.set_app_mode(True)
        assert len(again.chats) == 3 and again.front is again.chats[0], len(again.chats)
        assert not any(chat.state["backend"].process for chat in again.chats[1:]), "no agent starts by itself"
        yield from until(lambda: [c.page.get_title() for c in again.chats[1:]] == ["cts-logger", "KLog"],
                         lambda: [c.page.get_title() for c in again.chats])
        yield from settle()
        picture(again, "restored")
        again.select_tab(again.chats[2])
        yield from until(lambda: not again.busy and again.last_answer)
        assert again.last_answer == "Earlier reply in old"
        again.quit()

    def drive(target, steps):
        def step():
            try:
                next(steps)
                return True
            except StopIteration:
                return False
            except BaseException as error:
                failures.append(error)
                traceback.print_exc()
                target.quit()
                return False
        GLib.timeout_add(10, step)

    drive(app, exercise())
    app.run([])
    if not failures:
        again = new_app(folder, code, numbers)
        drive(again, restarted())
        again.run([])
    if failures:
        sys.exit(1)
    print("tabs ok")


if __name__ == "__main__":
    run()
