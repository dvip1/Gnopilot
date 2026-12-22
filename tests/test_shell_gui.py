#!/usr/bin/python3
"""Shell mode in the real window: "!" in the launcher and the app, tabs, and what the agent is given."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import traceback
from unittest.mock import Mock


def agent():
    """A scripted agent that writes down each prompt, and replays the last one when its chat is reopened."""
    folder = Path(sys.argv[2])

    def emit(**message):
        print(json.dumps(dict(jsonrpc="2.0", **message)), flush=True)

    def update(what, **data):
        emit(method="session/update", params=dict(sessionId="s1", update=dict(sessionUpdate=what, **data)))
    for line in sys.stdin:
        msg = json.loads(line)
        method, ident = msg.get("method"), msg.get("id")
        if method == "initialize":
            emit(id=ident, result=dict(protocolVersion=1, agentCapabilities={
                "loadSession": True, "sessionCapabilities": {"list": {}}}))
        elif method == "session/new":
            emit(id=ident, result=dict(sessionId="s1"))
        elif method == "session/list":
            emit(id=ident, result={"sessions": []})
        elif method == "session/load":
            for block in json.loads((folder / "prompt").read_text()):
                update("user_message_chunk", content=block)
            update("agent_message_chunk", content=dict(type="text", text="Earlier reply"))
            emit(id=ident, result={})
        elif method == "session/prompt":
            (folder / "prompt").write_text(json.dumps(msg["params"]["prompt"]))
            while msg["params"]["prompt"][0]["text"].startswith("wait") and not (folder / "go").exists():
                time.sleep(.02)
            update("agent_message_chunk", content=dict(
                type="text", text="Try this:\n\n```bash\ntouch from-reply\n```\n"))
            emit(id=ident, result=dict(stopReason="end_turn"))


if __name__ == "__main__" and sys.argv[1:2] == ["agent"]:
    agent()
    sys.exit()

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gnopilot import shell  # noqa: E402
from gnopilot.answers import CodeBlock  # noqa: E402
from gnopilot.launcher import Gdk, Gio, GLib, Hermes, Launcher  # noqa: E402
from gnopilot.shell_ui import ShellBlock, ShellRun  # noqa: E402
from gi.repository import Adw, Graphene, Gtk  # noqa: E402

shell.login_shell = lambda: "/bin/bash"


def picture(app, name):
    """Save the window when SHELL_SHOTS names a folder; for looking at, not for checking."""
    folder = os.environ.get("SHELL_SHOTS")
    if not folder:
        return
    width, height = app.window.get_width(), app.window.get_height()
    shot = Gtk.Snapshot()
    Gtk.WidgetPaintable(widget=app.window).snapshot(shot, width, height)
    if (node := shot.to_node()) is not None:
        app.window.get_native().get_renderer().render_texture(
            node, Graphene.Rect().init(0, 0, width, height)).save_to_png(
                f"{folder}/{'dark' if os.environ.get('SHELL_DARK') else 'light'}-{name}.png")


def inside(widget, kind):
    found = [widget] if isinstance(widget, kind) else []
    child = widget.get_first_child()
    while child:
        found += inside(child, kind)
        child = child.get_next_sibling()
    return found


def run():
    tmp = tempfile.TemporaryDirectory()
    folder = Path(tmp.name).resolve()
    code = folder / "Projects"
    for name in ("cts-logger", "KLog"):
        (code / name / ".git").mkdir(parents=True)
    project = code / "cts-logger"
    app = Launcher()
    app.set_application_id("io.github.Gnopilot.ShellTest")
    app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
    app.make_backend = lambda _agent=None: Hermes(app.event, [
        sys.executable, str(Path(__file__).resolve()), "agent", str(folder)])
    app.backend = app.make_backend()
    app.bridge = Mock()
    app.send_notification = Mock()
    failures = []

    def until(test, what="timed out"):
        end = time.monotonic() + 8
        while not test():
            assert time.monotonic() < end, what() if callable(what) else what
            yield

    def settle(ms=250):
        end = time.monotonic() + ms / 1000
        yield from until(lambda: time.monotonic() > end)

    def press(key, mods=0):
        return app.key(None, key, 0, Gdk.ModifierType(mods))

    def write(text):
        for char in text:
            app.buffer.insert_at_cursor(char)

    def runs():
        return [w for w in inside(app.thread, ShellRun)]

    def command(text):
        """Type it as a person would."""
        app.editor.grab_focus()
        write("!" + text)
        assert app.shell_mode and app.input() == text, app.input()
        assert press(Gdk.KEY_Return)
        return runs()[-1]

    def exercise():
        yield from until(lambda: app.window and app.window.get_mapped())
        app.settings.general.project_folders = [str(code)]
        app.projects_changed()
        yield from until(lambda: app._projects_scanned)
        app.pick_project(project)
        app.editor.grab_focus()
        yield from until(lambda: app.window.get_focus() is app.editor)

        # "!" switches the launcher's composer; Escape, Backspace and the mark switch back.
        write("!")
        assert app.shell_mode and app.input() == "" and app.shell_mark.get_visible() and not app.mark.get_visible()
        assert app.shell_hint.get_visible() and not app.hint.get_visible() and not app.slash.get_visible()
        assert app.shell_hint_label.get_label() == "Run a command in cts-logger", app.shell_hint_label.get_label()
        assert app.button.get_tooltip_text() == "Run (Enter)" and not app.button.get_sensitive()
        assert press(Gdk.KEY_Return) and not runs(), "nothing to run"
        yield from settle()
        picture(app, "launcher-empty")
        write("git status --short")
        assert app.button.get_sensitive() and not app.reveal.get_reveal_child()
        yield from settle()
        picture(app, "launcher-typing")
        assert press(Gdk.KEY_Escape) and not app.shell_mode and app.input() == "git status --short"
        assert app.window.get_visible() and app.mark.get_visible() and app.button.get_tooltip_text() == "Send (Enter)"
        app.buffer.set_text("")
        for leave in (lambda: press(Gdk.KEY_BackSpace), lambda: app.shell_mark.emit("clicked")):
            write("!")
            assert app.shell_mode
            leave()
            assert not app.shell_mode and app.hint.get_visible()

        # Only typed first; never by a draft, a picture, an answer's text or a search.
        write("hi")
        app.buffer.place_cursor(app.buffer.get_start_iter())
        write("!")
        assert not app.shell_mode and app.input() == "!hi"
        app.buffer.set_text("")
        app.insert_paste("![a](b.png)")
        assert not app.shell_mode
        app.fill("!sent before")
        assert not app.shell_mode and app.input() == "!sent before"
        app.fill("")
        app.insert_paste("!/usr/bin/true")
        assert app.shell_mode and app.input() == "/usr/bin/true" and not app.reveal.get_reveal_child()

        # Quick actions put the command aside and bring it back as a command.
        app.toggle_menu()
        assert app.reveal.get_reveal_child() and not app.shell_mode
        app.leave_search()
        assert app.shell_mode and app.input() == "/usr/bin/true"
        app.fill("a message")
        assert not app.shell_mode
        app.fill("")

        # A command runs in the project, without starting the agent.
        app.backend.close()
        (project / "a.txt").write_text("")
        first = command("ls; pwd")
        assert not app.shell_mode and app.input() == "" and app.history.get_visible() and not app.busy
        yield from until(lambda: first.command.done and not app.shell_runs)
        assert first.body.get_text() == f"a.txt\n{project}", first.body.get_text()
        assert first.row.get_subtitle() == "Done in cts-logger" and not first.stop.get_visible()
        assert first.summary.get_label() == "2 lines" and first.again.get_visible()
        assert app.title_label.get_label() == "" and app.backend.session is None
        yield from settle(400)
        picture(app, "launcher-done")

        # Its output waits for the next message, where it can be left out.
        assert app.items == [first.item] and isinstance(app.items[0][1], ShellBlock) and first.attach.get_active()
        assert app.items[0][1].content.startswith("$ ls; pwd\nExit code 0, in "), app.items[0][1].content
        first.attach.set_active(False)
        assert app.items == [] and not app.chips.get_visible()
        first.attach.set_active(True)
        assert app.items == [first.item]
        app.remove_item(None, first.item)
        assert not first.attach.get_active() and first.attach.get_tooltip_text() == "Attach to Next Message"

        # Failure is said in words; earlier commands come back with Up.
        bad = command("echo broken >&2; exit 4")
        yield from until(lambda: not app.shell_runs)
        assert bad.row.get_subtitle() == "Failed with exit code 4 in cts-logger", bad.row.get_subtitle()
        assert bad.state_icon.get_icon_name() == "dialog-error-symbolic"
        assert [title for title, _ in app.output_suggestions()] == ["Fix", "Explain"]
        write("!par")
        assert press(Gdk.KEY_Up) and app.input() == "echo broken >&2; exit 4" and app.shell_mode
        assert press(Gdk.KEY_Up) and app.input() == "ls; pwd" and press(Gdk.KEY_Up) and app.input() == "ls; pwd"
        assert press(Gdk.KEY_Down) and press(Gdk.KEY_Down) and app.input() == "par" and app.shell_mode
        press(Gdk.KEY_Escape)
        app.buffer.set_text("")

        # A program that needs a terminal is offered one.
        app.launch_terminal = Mock()
        with_name = shell.terminal_argv
        shell.terminal_argv = lambda where, text=None, preferred=(): ["term", str(where), text]
        screen = command("htop")
        assert screen.command is None and screen.terminal.get_visible() and not app.shell_runs
        yield from settle(400)
        picture(app, "launcher-terminal")
        screen.terminal.emit("clicked")
        app.launch_terminal.assert_called_once_with(["term", str(project), "htop"])
        app.activate_action("open-terminal", None)
        yield from until(lambda: app.launch_terminal.call_count == 2)
        app.launch_terminal.assert_called_with(["term", str(project), None])
        shell.terminal_argv = with_name
        password = command("echo 'sudo: a terminal is required to read the password'; exit 1")
        yield from until(lambda: not app.shell_runs)
        assert password.terminal.get_visible() and "needs a terminal" in password.row.get_subtitle()
        for item in app.output_items():
            app.remove_item(None, item)

        # The app window: the agent gets the output, marked, and the bubble says so.
        app.set_app_mode(True)
        yield from settle(600)
        tests = command("printf 'test_reader.py ........  [ 34%%]\\nFAILED test_views.py::test_login\\n'; exit 1")
        yield from until(lambda: not app.shell_runs)
        yield from settle(400)
        picture(app, "app-failed")
        app.fill("Why does this fail?")
        app.submit_prompt()
        yield from until(lambda: not app.busy)
        sent = json.loads((folder / "prompt").read_text())
        assert sent[0]["text"].startswith("Why does this fail?") and "Gnopilot shell" not in sent[0]["text"]
        assert "FAILED test_views.py" in sent[1]["text"] and "Exit code 1" in sent[1]["text"], sent
        assert not app.items and not tests.attach.get_active()
        assert app.title_label.get_label() == "Why does this fail?", app.title_label.get_label()

        # Edit Prompt brings the output back, also when it is pressed twice.
        for _ in range(2):
            app.reuse_prompt(False)
            assert app.input() == "Why does this fail?" and app.items == [tests.item], app.note.get_label()
        app.fill("")
        app.drop_outputs()

        # A reply's command is only put in the composer.
        block = next(b for b in inside(app.thread, CodeBlock) if b.command.get_visible())
        before = len(runs())
        block.command.emit("clicked")
        assert app.shell_mode and app.input() == "touch from-reply" and len(runs()) == before
        yield from settle()
        picture(app, "app-code")
        assert not (project / "from-reply").exists()
        app.fill("a draft")
        block.command.emit("clicked")
        assert not app.shell_mode and app.input() == "a draft", "a draft is not replaced"
        app.fill("")

        # Live output, then Stop. The agent is not "busy", but the chat can't be cleared.
        live = command("for i in 1 2 3; do echo step $i; done; sleep 60")
        yield from until(lambda: "step 3" in live.body.get_text())
        yield from settle(400)
        picture(app, "app-running")
        _, bounds = live.compute_bounds(app.history)
        assert bounds.get_y() + bounds.get_height() <= app.history.get_height(), "the thread shows the newest command"
        assert app.tab_state(app.front) == "run" and not app.busy and live.stop.get_visible()
        assert app.navigation_blocked("testing") and "Stop the running command" in app.note.get_label()
        assert press(Gdk.KEY_period, Gdk.ModifierType.CONTROL_MASK)
        yield from until(lambda: not app.shell_runs)
        assert live.row.get_subtitle() == "Stopped in cts-logger", live.row.get_subtitle()

        # Long output is shortened and scrolls to the end.
        long = command("seq 60000")
        yield from until(lambda: not app.shell_runs)
        assert long.body.get_text().endswith("60000") and "lines left out" in long.body.get_text()
        assert len(long.body.get_text()) < long.limit + 100 and long.summary.get_label() == "60,000 lines, shortened"
        assert len(app.items) == 2, [name for name, _ in app.items]
        yield from settle(400)
        adjustment = long.scroll.get_vadjustment()
        assert adjustment.get_value() + adjustment.get_page_size() > adjustment.get_upper() - 2
        picture(app, "app-long")
        command("true")
        yield from until(lambda: not app.shell_runs)
        command("echo newest")
        yield from until(lambda: not app.shell_runs)
        assert [name for name, _ in app.items] == ["Output of seq 60000", "Output of true", "Output of echo newest"]
        yield from settle(400)
        picture(app, "app-attached")
        app.items.clear()
        app.draw_chips()

        # Endless output never freezes the window.
        flood, gaps, last = command("yes"), [], time.monotonic()
        end = last + 1.5
        while last < end:
            yield
            now = time.monotonic()
            gaps.append(now - last)
            last = now
        assert flood.body.get_text().startswith("y\n") and max(gaps) < .6, max(gaps)
        flood.stop.emit("clicked")
        yield from until(lambda: not app.shell_runs)

        # An agent's own command is sent alone; the output is no reason to refuse it.
        assert app.output_items() and not app.own_items()
        app.run_action("context")
        yield from until(lambda: not app.busy)
        assert [b["text"] for b in json.loads((folder / "prompt").read_text())] == ["/context"]
        app.fill("")

        # Without an agent commands still run, and there is nobody to give their output to.
        app.local_only = True
        alone = command("echo alone")
        yield from until(lambda: not app.shell_runs)
        assert alone.body.get_text() == "alone" and not app.items and not alone.attach.get_visible()
        app.local_only = False

        # A folder that is gone is said, not run elsewhere.
        app._agent_workspace = str(folder / "gone")
        lost = command("pwd")
        app._agent_workspace = None
        assert lost.command is None and lost.body.get_text() == "Folder unavailable" and not app.shell_runs
        assert lost.row.get_subtitle().startswith("Could not run in") and lost.again.get_visible()

        # The palette offers it too.
        app.run_action("shell")
        assert app.shell_mode
        app.fill("")

        # While the agent works, a command still runs, above the agent's status.
        app.fill("wait for it")
        app.submit_prompt()
        yield from until(lambda: app.backend.pending == "session/prompt")
        assert app.button.get_tooltip_text().startswith("Stop")
        write("!echo beside")
        assert app.button.get_tooltip_text() == "Run (Enter)"
        app.button.emit("clicked")
        assert app.busy and runs()[-1].get_next_sibling() is app.progress
        assert app.button.get_tooltip_text().startswith("Stop")
        yield from until(lambda: not app.shell_runs)
        assert runs()[-1].body.get_text() == "beside" and app.busy
        (folder / "go").touch()
        yield from until(lambda: not app.busy)

        # A command in a background tab stays in its tab and marks it when it ends.
        first_tab = app.front
        slow = command(f"while [ ! -e {folder}/end ]; do sleep .05; done; echo finished")
        app.new_tab()
        second = app.front
        assert second is not first_tab and not app.shell_runs
        app.pick_project(code / "KLog")
        yield from settle()
        assert first_tab.page.get_loading() and app.tab_state(first_tab) == "run"
        items = len(app.items)
        (folder / "end").touch()
        yield from until(lambda: not first_tab.state["shell_runs"])
        yield from settle()
        assert slow.body.get_text() == "finished" and slow.item in first_tab.state["items"]
        assert len(app.items) == items and not runs() and app.tab_state(first_tab) == "ran"
        assert not first_tab.page.get_loading() and first_tab.page.get_needs_attention()

        # Closing a tab with a command running asks, then stops it.
        held = command("sleep 60")
        assert held.folder == code / "KLog"
        pid = held.command.pid
        app.close_tab()
        yield from until(lambda: app.window.get_visible_dialog())
        alert = app.window.get_visible_dialog()
        assert "A command is still running in KLog" in alert.get_body(), alert.get_body()
        assert "sidebar" not in alert.get_body(), "commands alone make no saved chat"
        yield from settle(400)
        picture(app, "close")
        alert.emit("response", "close")
        alert.force_close()
        yield from until(lambda: second not in app.chats)
        yield from until(lambda: not Path(f"/proc/{pid}").exists(), "the command of a closed tab stops")
        assert app.front is first_tab and not first_tab.ran

        # A reopened chat shows the message, not the output sent with it.
        app.items.clear()
        app.draw_chips()
        again = command("echo remember me")
        yield from until(lambda: not app.shell_runs)
        app.fill("What was that?")
        app.submit_prompt()
        yield from until(lambda: not app.busy)
        session = next(s for s in app.sessions if s["sessionId"] == "s1")
        assert "Gnopilot shell" not in session["title"] and "remember" not in session["title"], session["title"]
        assert app.start_new_chat() and not runs()
        assert app.restore(session)
        yield from until(lambda: not app.busy)
        labels = [w.get_label() for w in inside(app.thread, Gtk.Label)]
        assert "What was that?" in labels and "Output of echo remember me" in labels, labels
        assert not any("Gnopilot shell" in text for text in labels)
        assert again.get_root() is None

        # Quitting takes a running command with it.
        last = command("trap '' INT TERM; while :; do sleep 1; done")
        yield from until(lambda: last.command is not None)
        failures.append(last.command)  # Checked after the app has quit.
        app.quit()

    steps = exercise()

    def step():
        try:
            next(steps)
            return True
        except StopIteration:
            return False
        except BaseException:
            traceback.print_exc()
            failures.append(None)
            app.quit()
            return False
    if os.environ.get("SHELL_DARK"):
        Adw.init()
        app.connect("startup", lambda *_: GLib.timeout_add(
            300, lambda: Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)))
    GLib.timeout_add(10, step)
    app.run([])
    assert len(failures) == 1 and failures[0] is not None, "failed"
    assert failures[0].done and not Path(f"/proc/{failures[0].pid}").exists(), "a command outlived the app"
    print("shell ok")


if __name__ == "__main__":
    run()
