#!/usr/bin/python3
"""Run headless checks, or pass --gui for a real GTK smoke test."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gnopilot.actions import calculate, files, attachment, skills, hermes_home
from gnopilot.spaces import strip_space_hint


def fake():
    def emit(**message):
        print(json.dumps(dict(jsonrpc="2.0", **message)), flush=True)

    session = "test"

    def update(kind, **data):
        emit(method="session/update", params=dict(sessionId=session,
             update=dict(sessionUpdate=kind, **data)))

    def chunk(text):
        update("agent_message_chunk", content=dict(type="text", text=text))

    for line in sys.stdin:
        msg = json.loads(line)
        method, ident = msg.get("method"), msg.get("id")
        if method == "initialize":
            emit(id=ident, result=dict(protocolVersion=1, agentCapabilities={
                "loadSession": True, "sessionCapabilities": {"list": {}},
                "promptCapabilities": {"image": True}}))
        elif method == "session/new":
            session = "test"
            emit(id=ident, result=dict(sessionId=session, models=dict(currentModelId=sys.argv[2])))
        elif method == "session/list":
            emit(id=ident, result={"sessions": [{"sessionId": "old", "title": "Old chat"}]})
        elif method == "session/load":
            session = msg["params"]["sessionId"]
            if session == "broken":
                emit(id=ident, error=dict(code=-32002, message="Session unavailable."))
                continue
            update("user_message_chunk", content=dict(type="text", text="First question"))
            chunk("Old reply 1")
            update("user_message_chunk", content=dict(type="text", text="Question"))
            chunk("Old reply")
            emit(id=ident, result={})
        elif method == "session/prompt":
            prompt_id = ident
            body = msg["params"]["prompt"][0]["text"]
            text = strip_space_hint(body).partition("\n\n[Launcher GUI formatting preference")[0]
            if len(sys.argv) > 4 and text in ("hi", "work on Gnopilot", "check project changes", "switch to Sample"):
                project = sys.argv[4] if text == "switch to Sample" else sys.argv[3]
                if text in ("work on Gnopilot", "switch to Sample"):
                    update("tool_call", title="pwd -P", toolCallId="pwd", status="in_progress",
                           rawInput={"command": "pwd -P"})
                    update("tool_call_update", toolCallId="pwd", status="completed", rawOutput=project)
                elif text == "check project changes":
                    assert project in body
                    update("tool_call", title="git status", toolCallId="status", status="completed",
                           rawInput={"command": "git status", "cwd": project})
                chunk("Ready. [Project](project.py#L1)" if text == "work on Gnopilot" else "Ready.")
                emit(id=ident, result=dict(stopReason="end_turn"))
                continue
            if text == "visual example":
                assert "hermes-html" in msg["params"]["prompt"][0]["text"]
                chunk("```hermes-html\n<table data-view=\"bars\"><tr><th>Name</th><th>Hours</th></tr>")
                chunk("<tr><td>A</td><td>3</td></tr><tr><td>B</td><td>6</td></tr></table>\n```")
                emit(id=ident, result=dict(stopReason="end_turn"))
                continue
            if text == "attached":
                chunk(json.dumps(msg["params"]["prompt"][1:]))
                emit(id=ident, result=dict(stopReason="end_turn"))
                continue
            chunk("**Hello** ")
            if text == "stop":
                continue
            if text == "exit":
                emit(id=ident, result=dict(stopReason="end_turn"))
                return
            update("tool_call", title="Check", toolCallId="1")
            emit(id="ask", method="session/request_permission", params=dict(
                sessionId=session, toolCall=dict(title="Example"),
                options=[dict(kind="allow_once", optionId="yes"), dict(kind="reject_once", optionId="no")]))
        elif method == "session/cancel":
            emit(id=prompt_id, result=dict(stopReason="cancelled"))
        elif ident == "ask":
            chunk(msg["result"]["outcome"]["optionId"])
            emit(id=prompt_id, result=dict(stopReason="end_turn"))


if __name__ == "__main__" and sys.argv[1:2] == ["fake"]:
    fake()
    sys.exit()

from gnopilot.launcher import companion, Launcher, Hermes, GLib, Gtk, CSS, tool_text, Pango, Gdk, Gio
from gnopilot.answers import reply_files, blocks, markup, visual_data, Visual, CodeBlock, PENDING
from gnopilot.interactive import document_title, CardHost
from gnopilot.desktop import TextBlock, recording_level
from gnopilot.palette import ranked
from gnopilot.shortcuts import LOCAL, KEYS, local_action, capture_label


def command():
    return [sys.executable, str(Path(__file__).resolve()), "fake", "deepseek:deepseek-v4-flash"]


class Shortcuts(unittest.TestCase):
    def test_focused_keys(self):
        alt = Gdk.ModifierType.ALT_MASK
        ctrl = Gdk.ModifierType.CONTROL_MASK
        shift_ctrl = ctrl | Gdk.ModifierType.SHIFT_MASK
        self.assertEqual(set(LOCAL), set(KEYS.values()))
        for name, (_, accelerator) in LOCAL.items():
            valid, key, mods = Gtk.accelerator_parse(accelerator)
            self.assertTrue(valid, accelerator)
            self.assertEqual(local_action(key, mods), name)
        self.assertEqual(local_action(Gdk.KEY_question, shift_ctrl), "shortcuts")
        self.assertEqual(local_action(Gdk.KEY_s, shift_ctrl), "selection")
        self.assertEqual(local_action(Gdk.KEY_a, shift_ctrl), "screen")
        self.assertEqual(local_action(Gdk.KEY_w, shift_ctrl), "window")
        self.assertEqual(local_action(Gdk.KEY_v, shift_ctrl), "clipboard")
        self.assertEqual(local_action(Gdk.KEY_p, shift_ctrl), "pin")
        self.assertEqual(local_action(Gdk.KEY_f, ctrl), "history")
        # HIG: app shortcuts never use Alt, and Print (Ctrl+P) is not Pin.
        for key in (Gdk.KEY_S, Gdk.KEY_A, Gdk.KEY_W, Gdk.KEY_V, Gdk.KEY_f, Gdk.KEY_p):
            self.assertIsNone(local_action(key, alt))
        self.assertEqual(local_action(Gdk.KEY_p, ctrl), "browse")
        self.assertIsNone(local_action(Gdk.KEY_h, ctrl))
        self.assertIsNone(local_action(Gdk.KEY_s, 0))
        self.assertIsNone(local_action(Gdk.KEY_q, alt | shift_ctrl))
        self.assertEqual(capture_label("<Super><Control><Shift>F23", "Ctrl"), "Ctrl+Copilot")

    def test_default_activation(self):
        # A new launcher must be able to activate a pre-upgrade primary
        # process that does not accept GApplication.CommandLine.
        app = Launcher()
        self.assertFalse(app.get_flags() & Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.assertEqual(app.do_handle_local_options(GLib.VariantDict.new(None)), -1)

    def test_local_options(self):
        # Exercise GLib's actual option parsing without requiring a display.
        class Local(Gio.Application):
            do_handle_local_options = Launcher.do_handle_local_options
            do_activate = Launcher.do_activate

            def __init__(self):
                super().__init__(flags=Gio.ApplicationFlags.NON_UNIQUE)
                self.initial_request = None
                self.calls = []
                self.window = None
                self.welcome = None
                Launcher.install_launch_options(self)

            def launch_request(self, request):
                self.calls.append(request)

            def needs_welcome(self):
                return False

            def build(self):
                self.window = True

            def present_launcher(self):
                self.calls.append("toggle")

        for request in ("selection", "screen", "show", "background", "welcome", "toggle"):
            app = Local()
            args = [] if request == "toggle" else ["--" + request]
            self.assertEqual(app.run(["launcher.py", *args]), 0)
            self.assertEqual(app.calls, [request])
            self.assertIsNone(app.initial_request)

    def test_forwarded_commands(self):
        for request in ("selection", "screen", "show", "background"):
            app = Mock()
            app.get_is_remote.return_value = True
            options = GLib.VariantDict.new(None)
            options.insert_value(request, GLib.Variant("b", True))
            self.assertEqual(Launcher.do_handle_local_options(app, options), 0)
            if request == "background":
                app.activate_action.assert_not_called()
            else:
                app.activate_action.assert_called_once_with(request, None)
            app.activate.assert_not_called()

    def test_upgrade_with_older_launcher(self):
        app = Mock()
        app.get_is_remote.return_value = True
        app.has_action.side_effect = lambda name: name == "show"
        options = GLib.VariantDict.new(None)
        options.insert_value("selection", GLib.Variant("b", True))
        from unittest.mock import patch
        with patch("sys.stderr"):
            self.assertEqual(Launcher.do_handle_local_options(app, options), 0)
        app.activate_action.assert_called_once_with("show", None)
        app.activate.assert_not_called()

    def test_wait_for_focus(self):
        app = Mock()
        app.modal = app.screenshot_pending = False
        app.window.get_visible_dialog.return_value = None
        app.window.is_active.return_value = False
        Launcher.capture_context(app, "selection")
        app.present_launcher.assert_called_once()
        app.selection.assert_not_called()
        Launcher.consume_selection(app)
        Launcher.consume_selection(app)
        app.selection.assert_called_once()
        app.window.hide.assert_not_called()
        Launcher.capture_context(app, "screen")
        app.screenshot.assert_called_once()

    def test_pip_priority(self):
        # Argument order: approval, failed, recording, busy, caught, done, offline.
        flags = [True, True, True, True, "caught-img", True, True]
        for i, expected in ((2, "listening"), (0, "attention"), (3, "working"),
                            (4, "caught-img"), (1, "oops"), (5, "done"), (6, "asleep")):
            self.assertEqual(companion.status(*flags), expected)
            flags[i] = False
        self.assertEqual(companion.status(*flags), "idle")

    def test_reduced_motion(self):
        app = Mock()
        app.each_chat = lambda: [app]
        app.sync_motion = lambda enabled: Launcher.sync_motion(app, enabled)
        app.settings.appearance.animate = True
        app.window.get_settings.return_value.get_property.return_value = False
        Launcher.update_motion(app)
        app.root.remove_css_class.assert_called_once_with("motion")
        app.reveal.set_transition_duration.assert_called_once_with(0)
        app.window.get_settings.return_value.get_property.return_value = True
        app.settings.appearance.animate = False
        Launcher.update_motion(app)
        self.assertEqual(app.root.remove_css_class.call_count, 2)

    def test_installer(self):
        # A fresh process keeps all GNOME settings and install files isolated.
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, HOME=home, XDG_DATA_HOME=home + "/share",
                       XDG_CONFIG_HOME=home + "/config", GSETTINGS_BACKEND="memory",
                       DBUS_SESSION_BUS_ADDRESS="unix:path=" + home + "/no-session")
            # Exercise the Hermes skill install path in the private home too.
            env["HERMES_HOME"] = home + "/.hermes"
            result = subprocess.run([sys.executable, "-c", INSTALL_CHECK],
                                    cwd=ROOT, env=env,
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


INSTALL_CHECK = """
import runpy,sys,gi
gi.require_version('Gtk','4.0')
from gi.repository import Gio, Gtk
from gnopilot.shortcuts import SCHEMA, KEY, TOGGLE, capture_path
settings = Gio.Settings.new(SCHEMA)
def read(path):
    return Gio.Settings.new_with_path(SCHEMA+'.custom-keybinding',path)
other = '/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom0/'
settings.set_strv(KEY,[other])
read(other).set_string('binding','<Alt>space')
sys.argv = ['setup', '--key', '<Shift><Super>F23', '--extension', '--autostart', '--interactive']
runpy.run_path('setup')
installed = runpy.run_path('setup')
dest = installed['dest']
assert (dest.parent.parent / '.hermes/skills/generative-ui/SKILL.md').is_file()
assert installed['desktop'].read_text().endswith(' %U'+chr(10))
assert '%U' not in installed['startup'].read_text()
assert (installed['extension'] / 'pip-symbolic.svg').is_file()
icon = dest.parent / installed['app_icon']
assert icon.is_file() and (dest / 'gnopilot/companion.py').is_file()
assert (dest / 'current').is_symlink()
for mod in ('gnopilot/agents.py', 'gnopilot/doctor.py', 'gnopilot/history.py', 'gnopilot/installer.py', 'gnopilot/mcp_bridge.py', 'gnopilot/onboarding.py'):
    assert (dest / mod).is_symlink() and (dest / 'current' / mod).is_file()
assert (dest / 'icons/hicolor/scalable/status/hermes-pip-working-symbolic.svg').is_file()
assert len(settings.get_strv(KEY)) == 4
assert read(TOGGLE).get_string('binding') == '<Shift><Super>F23'
for name, mod in [('selection','Ctrl'),('screen','Alt')]:
    entry = read(capture_path(name))
    assert entry.get_string('command').endswith(' --'+name)
    assert entry.get_string('binding') == '<'+mod+'><Shift><Super>F23'
sys.argv = ['setup','--uninstall']
try:
    runpy.run_path('setup')
except SystemExit:
    pass
assert settings.get_strv(KEY) == [other]
assert not icon.exists() and not list(dest.rglob("*.svg")) and not (dest / 'current').exists()
read(other).set_string('binding','<Ctrl><Shift><Super>F23')
sys.argv = ['setup','--key','<Shift><Super>F23']
runpy.run_path('setup')
assert capture_path('selection') not in settings.get_strv(KEY)
assert read(other).get_string('binding') == '<Ctrl><Shift><Super>F23'
sys.argv = ['setup','--key','<Super>x']
runpy.run_path('setup')
assert settings.get_strv(KEY) == [other,TOGGLE]
"""


class Tests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.loop = GLib.MainLoop()
        self.client = Hermes(self.event, command())
        self.addCleanup(self.client.close)

    def event(self, kind, data):
        self.events.append((kind, data))
        if kind == "approval":
            self.client.decide(data[0], self.allow)
        if kind == "text" and self.prompt == "stop":
            self.client.cancel()
        if kind in ("done", "error", "offline", "sessions"):
            self.loop.quit()

    def turn(self, prompt, allow=False):
        self.prompt = prompt
        self.allow = allow
        self.events.clear()
        self.client.submit(prompt)
        self.wait()
        return self.events

    def wait(self):
        timer = GLib.timeout_add_seconds(4, self.loop.quit)
        self.loop.run()
        if not self.events:
            self.fail("No reply")
        GLib.source_remove(timer)

    def test_followup(self):
        for allow in (False, True):
            events = self.turn("hello", allow)
            self.assertEqual(events[-2:], [("text", "yes" if allow else "no"), ("done", "")])
            self.assertIn(("text", "**Hello** "), events)
            if allow:
                self.assertNotIn("ready", dict(events))

    def test_cancel(self):
        self.assertEqual(self.turn("stop")[-1], ("done", "Stopped."))
        self.assertFalse(self.client.turn_complete)

    def test_hermes_default_model(self):
        events = self.turn("hello")
        self.assertIn(("ready", "deepseek:deepseek-v4-flash"), events)
        self.assertIn(("text", "**Hello** "), events)
        self.assertEqual(events[-1], ("done", ""))

    def test_disconnect(self):
        self.turn("exit")
        self.wait()
        self.assertEqual(self.events[-1][0], "offline")

    def test_history(self):
        self.prompt = "history"
        self.client.browse()
        self.wait()
        self.assertEqual(self.events[-1][1][0]["title"], "Old chat")
        self.client.browse("test")
        self.wait()
        self.assertIn(("replay", ("user_message_chunk", "Question")), self.events)
        self.assertIn(("replay", ("agent_message_chunk", "Old reply")), self.events)
        self.assertEqual(self.client.session, "test")
        self.assertNotIn("ready", dict(self.turn("follow up")))

    def test_attachments(self):
        self.prompt = "attached"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample test.txt"
            path.write_text("sample")
            blocks = [attachment(path)[1], attachment(folder)[1],
                      {"type": "text", "text": "Selection: example"},
                      TextBlock({"type": "text", "text": "Pasted text:\nline 1\nline 2"},
                                "line 1\nline 2", "Pasted text")]
            self.assertIn("%20", blocks[0]["uri"])
            self.client.submit(self.prompt, blocks)
            self.wait()
            self.assertEqual(json.loads(dict(self.events)["text"]), blocks)
            self.assertNotIn("ready", dict(self.turn("follow up")))
            self.assertEqual(self.client.attachments, [])

    def test_attachment_sizes(self):
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "screen.png"
            image.write_bytes(b"a" * 600000)
            self.assertEqual(attachment(image)[1]["type"], "image")
            large = image.rename(Path(folder) / "large.txt")
            self.assertEqual(attachment(large)[1]["type"], "text")
            image.write_bytes(b"x" * 4200000)
            with self.assertRaises(ValueError):
                attachment(image)

    def test_local_math(self):
        self.assertEqual(calculate("(-4 + 6)^3"), "8")
        self.assertEqual(calculate("7/2"), "3.5")
        for text in ("sum([3])", "2**99999", "5j", "True", "x.y", "1/0"):
            with self.assertRaises((ValueError, ArithmeticError)):
                calculate(text)

    def test_file_search(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Downloads" / "Project NOTES.txt"
            path.parent.mkdir()
            path.touch()
            (path.parent / ".notes.txt").touch()
            self.assertEqual(files("find my notes in downloads", folder), [path])
            self.assertEqual(files(" ", folder), [])

    def test_fuzzy_order(self):
        names = ["Screen", "Skill creator", "Scr", "Screenshot", "Clipboard"]
        self.assertEqual(ranked(names, "scr", lambda name: (name,)),
                         ["Scr", "Screen", "Screenshot", "Skill creator"])

    def test_reply_files(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve() / "Budget & plan.xlsx"
            path.touch()
            for ref in (f"`{path}`", f"[Download]({path.as_uri()})", path.as_uri() + "."):
                self.assertEqual(reply_files(blocks(f"Saved {ref} and `{path}`")), [path])
                self.assertEqual(reply_files(blocks(ref)), [path])
            self.assertFalse(reply_files(blocks(f"```sh\n{path.as_uri()}\n```")))
            path.chmod(0o755)
            self.assertFalse(reply_files(blocks(path.as_uri())))
            path.unlink()
            self.assertFalse(reply_files(blocks(path.as_uri())))

    def test_visuals(self):
        self.assertEqual(visual_data("<ol><li>A &amp; B</li></ol>"), ("steps", [["A & B"]]))
        for invalid in ("<script/>", "<ol><li onclick='x'>A</li></ol>", "<ol><li><img/></li></ol>",
                        "<!DOCTYPE ol><ol><li>A</li></ol>", "<ol><li>A</li>" , "<ol>" + "<li>A</li>"*21 + "</ol>"):
            self.assertIsNone(visual_data(invalid))
        table = '<table data-view="bars"><tr><th>A</th><th>B</th></tr><tr><td>X</td><td>2</td></tr></table>'
        self.assertEqual(visual_data(table)[0], "bars")
        self.assertIsNone(visual_data(table.replace(">2<", ">NaN<")))
        self.assertEqual(visual_data(table.replace(' data-view="bars"', ''))[0], "table")

    def test_card_closure(self):
        for fence in ("~~~~", "````"):
            body = "<html>\n```\n~~~\n</html>"
            partial = fence + "hermes-ui\n" + body + "\n" + fence[:-1]
            self.assertIs(list(blocks(partial, streaming=True))[0][0], PENDING)
            self.assertEqual(list(blocks(partial))[0][0], "html")
            self.assertIs(list(blocks(partial + fence[0], streaming=True))[0][0], PENDING)
            self.assertEqual(list(blocks(partial + fence[0])), [("hermes-ui", body)])
        self.assertEqual(document_title("<html><title>A &amp; B</title></html>"), "A & B")
        for body in ("<html>", "<html>\x00</html>", "<html>" + "a" * 131072 + "</html>"):
            self.assertIsNone(document_title(body))

    def test_card_replay(self):
        from hashlib import sha256
        host = CardHost.__new__(CardHost)
        host.ready = True
        host.app = Mock(backend=self.client)
        self.client.session = self.client.loading = "test"
        with tempfile.TemporaryDirectory() as folder:
            host.receipts = Path(folder)
            body = "<html>Example</html>"
            self.assertFalse(host.eligible(body, True))
            self.assertTrue(host.eligible(body, False))
            self.assertTrue(host.eligible(body, True))
            self.assertFalse(host.eligible(body.replace("Example", "Other"), True))
            # Identical session ID and card body on a different agent must not share receipts.
            self.client.instance_id = "agy"
            self.assertFalse(host.eligible(body, True))
            self.assertTrue(host.eligible(body, False))
            self.assertTrue(host.eligible(body, True))
            # Legacy flat receipts apply only to the original Hermes instance.
            legacy_body = "<html>Legacy</html>"
            (host.receipts / sha256(("test\0" + legacy_body).encode()).hexdigest()).touch()
            self.assertFalse(host.eligible(legacy_body, True))
            self.client.instance_id = "hermes"
            self.assertTrue(host.eligible(legacy_body, True))
            # Replay stays eligible even when the Hermes skill file is absent.
            with patch("gnopilot.interactive.skill_file", return_value=Path(folder) / "missing.md"):
                self.assertFalse(host.advertised())
                self.assertTrue(host.eligible(body, True))
            self.client.loading = "other"
            self.assertFalse(host.eligible(body, True))
            host.app.settings.replies.visuals = False
            self.assertFalse(host.eligible(body, False))

    def test_streaming_markdown(self):
        text = "# Example\n- One\n```py\na < b\n"
        self.assertEqual(list(blocks(text)), [(None, "# Example\n- One"), ("py", "a < b\n")])
        self.assertEqual(list(blocks(text + "```\nDone"))[-2:], [("py", "a < b"), (None, "Done")])
        self.assertIn("&lt;demo&gt;", markup("## <demo>"))
        self.assertIn("•", markup("* item"))

    def test_mic_level(self):
        import wave
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "mic.wav"
            self.assertEqual(recording_level(path), 0)
            with wave.open(str(path), "wb") as audio:
                audio.setparams((1, 2, 16000, 0, "NONE", ""))
                audio.writeframes(b"\x00\x20" * 1600)
            self.assertAlmostEqual(recording_level(path), 0.5)
            # Odd-length partial write must stay 2-byte aligned instead of byte-swapping samples.
            with wave.open(str(path), "wb") as audio:
                audio.setparams((1, 2, 16000, 0, "NONE", ""))
                audio.writeframes(b"\x00\x01" * 2000)
            with open(path, "ab") as raw:
                raw.write(b"\x00")
            self.assertLess(recording_level(path), 0.15)

    def test_skills_profile(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as home:
            base = Path(home) / ".hermes"
            (base / "profiles/work/skills/demo").mkdir(parents=True)
            (base / "profiles/work/skills/demo/SKILL.md").write_text("demo")
            (base / "active_profile").write_text("work\n")
            with patch.dict(os.environ, {"HOME": home, "HERMES_HOME": ""}, clear=False):
                self.assertEqual(hermes_home(), base / "profiles/work")
                self.assertEqual(skills(), ["demo"])

    def test_modal_refcount(self):
        from gnopilot.desktop import Desktop
        class Dummy(Desktop):
            def __init__(self):
                self._modals = set()
                self.editor = Mock()
        d = Dummy()
        a, b = object(), object()
        d.open_modal(a)
        d.open_modal(b)
        d.dialog_closed(a)
        self.assertTrue(d.modal)
        d.editor.grab_focus.assert_not_called()
        d.dialog_closed(b)
        self.assertFalse(d.modal)
        d.editor.grab_focus.assert_called_once()

    def test_open_mentioned_revalidates(self):
        from unittest.mock import patch
        from gnopilot.appmode import AppMode
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve() / "report.pdf"
            path.touch()
            path.chmod(0o755)
            app = Mock()
            with patch.object(Gio.AppInfo, "launch_default_for_uri") as launch:
                AppMode.open_mentioned(app, Mock(), path)
                launch.assert_not_called()
                app.notice.assert_called_once()

    def test_backend_malformed_updates(self):
        events = []
        client = Hermes(lambda k, v: events.append((k, v)))
        proc = Mock(pid=-1)
        client.process = proc
        client.session = "s1"
        import queue
        client.outgoing = queue.Queue()
        client.request("session/prompt")
        client.receive(proc, {"method": "session/update", "params": {
            "sessionId": "s1", "update": {"sessionUpdate": "agent_message_chunk", "content": None}}})
        self.assertEqual(events, [("text", "")])
        client.receive(proc, {"id": client.serial, "error": {"code": -1}})
        self.assertEqual(events[-1], ("error", "Agent error."))

    def test_replay_coalescing(self):
        app = Mock()
        app.last_answer = ""
        app._replay_role = None
        app._replay_chunks = []
        app._answer_chunks = []
        app._turn_chunks = []
        app.frame = None
        app.response = None
        app.bubble.side_effect = lambda text, names=(): ("user", text)
        app.answer_view.side_effect = lambda text, replay=False: ("agent", text, replay)
        app._flush_answer = lambda: None
        app._flush_replay = lambda: Launcher._flush_replay(app)
        Launcher.event(app, "replay", ("user_message_chunk", "Hel"))
        Launcher.event(app, "replay", ("user_message_chunk", "lo"))
        Launcher.event(app, "replay", ("user_message_chunk", ""))
        Launcher.event(app, "replay", ("agent_message_chunk", "Wor"))
        Launcher.event(app, "replay", ("agent_message_chunk", "ld"))
        app._flush_replay()
        self.assertEqual([c.args[0] for c in app.add.call_args_list],
                         [("user", "Hello"), ("agent", "World", True)])
        self.assertEqual(app.last_answer, "World")
        Launcher.event(app, "replay", ("user_message_chunk", "Again"))
        Launcher.event(app, "replay", ("agent_message_chunk", "Second"))
        app._flush_replay()
        app.copy_bar.assert_called_once_with("World")
        self.assertEqual(app.last_answer, "Second")

    def test_warm_and_reuse_process(self):
        # 1. Warm-up initializes the process without creating a chat.
        self.events.clear()
        self.client.warm()
        timer = GLib.timeout_add_seconds(4, self.loop.quit)
        def stop_on_ready(kind, data):
            self.events.append((kind, data))
            if kind == "ready":
                self.loop.quit()
        old_event = self.client.event
        self.client.event = stop_on_ready
        self.loop.run()
        GLib.source_remove(timer)
        self.client.event = old_event
        self.assertIsNone(self.client.session)
        self.assertTrue(self.client.is_unused_warm())
        pid = self.client.process.pid

        # 2. list_sessions reuses the warm process without closing it.
        listed = []
        def got_list(kind, data):
            listed.append((kind, data))
            self.loop.quit()
        self.assertTrue(self.client.list_sessions(got_list))
        timer = GLib.timeout_add_seconds(4, self.loop.quit)
        self.loop.run()
        GLib.source_remove(timer)
        self.assertEqual(listed[0][0], "sessions")
        self.assertEqual(self.client.process.pid, pid)

        # 3. First Send creates a session on the warm process.
        events = self.turn("hello", allow=True)
        self.assertEqual(self.client.process.pid, pid)
        self.assertIn("ready", dict(events))
        self.assertFalse(self.client.is_unused_warm())

        # 4. new_session reuses the same warm PID instead of respawning.
        self.client.new_session()
        self.assertEqual(self.client.process.pid, pid)
        # 5. Submitting while new_session is warming attaches to the in-flight request.
        events = self.turn("hello", allow=False)
        self.assertEqual(self.client.process.pid, pid)
        self.assertEqual(events[-2:], [("text", "no"), ("done", "")])

        # 6. browse(session) reuses the same warm PID.
        self.prompt = "history"
        self.events.clear()
        self.client.browse("test")
        self.wait()
        self.assertEqual(self.client.process.pid, pid)
        self.assertIn(("replay", ("agent_message_chunk", "Old reply")), self.events)

    def test_warm_failure_is_silent(self):
        events = []
        client = Hermes(lambda k, v: events.append((k, v)), ["/nonexistent/hermes"])
        client.warm()
        self.assertEqual(events, [])
        self.assertTrue(client.unavailable)

    def test_render(self):
        errors = []
        css = Gtk.CssProvider()
        css.connect("parsing-error", lambda a, b, err: errors.append(err))
        css.load_from_string(CSS + companion.CSS)
        self.assertFalse(errors)
        for sample in ["**<bad>** & `code`", "# Title\n```py\nprint('<>')\n```", "**a `b** c`"]:
            self.assertTrue(Pango.parse_markup(markup(sample), -1, "\x00")[0])
        diff = tool_text(dict(content=[dict(type="diff", path="f", oldText="old", newText="new")]))
        self.assertIn("-old\n+new", diff)


def gui():
    app = Launcher()
    app.set_application_id("io.github.Gnopilot.Test")
    app.backend = Hermes(app.event, command())
    # Keep unrelated focus changes from dismissing the test window.
    app.bridge = Mock()
    app.connect_after("activate", lambda *_: app.pin_icon.set_active(True))
    failures = []

    def exercise():
        try:
            assert app.window.get_visible()
            while not app.window.get_height():
                yield
            # One calm composer card: no starter cards, prose or keycap bar in the start view.
            assert 80 <= app.window.get_height() <= 130, app.window.get_height()
            while app.root.get_opacity() <= 0.95:
                yield
            assert app.root.has_css_class("motion") == bool(
                app.settings.appearance.animate and app.window.get_settings().get_property("gtk-enable-animations"))
            app.fill("")  # Clear any keystrokes received while the test window took focus.
            assert not hasattr(app, "starters") and not hasattr(app, "key_hint")
            assert app.hint.get_label() == "Ask anything…" and app.hint.get_visible()
            assert app.composer.get_last_child().has_css_class("composer-tools")
            # Tool buttons act like their keys and name them.
            assert "Ctrl+O" in app.tool_buttons["attach"].get_tooltip_text()
            assert app.tool_buttons["files"].get_tooltip_text().startswith("Choose Files (Ctrl+O)")
            assert "Shift+Ctrl+V" in app.tool_buttons["clipboard"].get_tooltip_text()
            assert "Shift+Ctrl+S" in app.tool_buttons["selection"].get_tooltip_text()
            assert "Shift+Ctrl+A" in app.tool_buttons["screen"].get_tooltip_text()
            assert app.tool_buttons["history"].get_tooltip_text().startswith("Search Chats (Ctrl+F)")
            assert app.recent.get_visible() and app.expand.get_visible() and app.pin_icon.get_visible()
            assert app.pinned and app.pin_icon.get_active()
            app.pin_icon.emit("clicked")
            assert not app.pinned
            app.pin()
            # The attach menu groups the context actions; expand and pin stay directly on the bar.
            assert app.attach_menu.get_popover() is not None
            assert app.expand.get_parent() is app.pin_icon.get_parent()
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp).resolve() / "Comparison sheet.xlsx"
                path.touch()
                file = Gio.File.new_for_path(str(path))
                app.fill("Review these")
                app.open([file], "")
                assert app.input() == "Review these" and not app.busy
                assert len(app.items) == 1 and app.items[0][0] == path.name
                assert not app.drop_files(None, Gdk.FileList.new_from_list([file]), 0, 0)
                assert len(app.items) == 1
                app.remove_item(None, app.items[0])
                app.fill("")
                app.notice("")
                reply = f"Saved to `{path}`."
                view = app.answer_view()
                view.render(reply, streaming=True)
                assert not view.files
                view.render(reply)
                row = view.files[path]
                with unittest.mock.patch.object(Gio.AppInfo, "launch_default_for_uri") as launch:
                    row.get_first_child().emit("clicked")
                    assert launch.call_args.args[0] == path.as_uri()
                    row.get_last_child().emit("clicked")
                    assert launch.call_args.args[0] == path.parent.as_uri()
                    path.unlink()
                    view.notice = Mock()
                    row.get_first_child().emit("clicked")
                    assert launch.call_count == 2 and view.notice.called
            view = app.answer_view()
            start = "```hermes-html\n<ol><li>One</li>"
            view.render(start, streaming=True)
            assert view.get_first_child().get_text() == "Preparing visual…"
            view.render(start)
            assert isinstance(view.get_first_child(), CodeBlock)
            view.render(start + "</ol>\n```")
            assert isinstance(view.get_first_child(), Visual)
            for attr in ("", ' data-view="bars"'):
                view.render(f"```hermes-html\n<table{attr}><tr><th>A</th><th>B</th></tr>"
                            "<tr><td>X</td><td>2</td></tr></table>\n```")
                assert isinstance(view.get_first_child(), Visual)
                assert view.measure(Gtk.Orientation.VERTICAL, 600).natural > 0
            assert app.window.pip_state == "idle"
            for state in companion.LABELS:
                pip = companion.Pip(state)
                assert pip.get_tooltip_text() == companion.LABELS[state]
                for layer in [*pip, *pip.wing.get_parent()]:
                    if isinstance(layer, Gtk.Image):
                        assert Gtk.IconTheme.get_for_display(app.window.get_display()).has_icon(layer.get_icon_name())
            app.recording = True
            app.update_pip()
            assert app.window.pip_state == "listening"
            pip = app.mark.get_child()
            pip.level(0)
            assert pip.has_css_class("silent")
            pip.level(.25)
            assert pip.mark.get_icon_name() == "hermes-pip-listening-low-symbolic"
            pip.level(.8)
            assert pip.mark.get_icon_name() == "hermes-pip-listening-mark-symbolic"
            app.recording = False
            app.catch_context("caught")
            assert app.window.pip_state == "caught"
            app.catch_context("caught-img")
            assert app.window.pip_state == "caught-img"
            while app.catch_timer:
                yield
            assert app.window.pip_state == "idle"
            ctrl = Gdk.ModifierType.CONTROL_MASK
            plain = Gdk.ModifierType(0)
            app.fill("My draft")
            app.buffer.select_range(app.buffer.get_iter_at_offset(2), app.buffer.get_end_iter())
            app.toggle_menu()
            app.fill("/sshot")
            assert app.rows[0][1] == "/screen"
            app.run_action("open")
            assert app.button.get_tooltip_text() == "Open (Enter)"
            app.fill("/open zzzzzzzzzzzzzzzzzzz")
            assert not app.rows and not app.button.get_sensitive()
            assert app.quick_key(Gdk.KEY_Escape, plain)
            assert app.input() == "My draft" and app.buffer.props.cursor_position == 2
            assert app.buffer.get_has_selection() and not app.reveal.get_reveal_child()
            app.toggle_menu()
            app.run_action("find")
            source = Path(__file__).resolve()
            app.show_rows([(source.name, "local", None)], "Open", paths=[source])
            assert app.attach_hint.get_visible() and app.quick_key(Gdk.KEY_Return, ctrl)
            assert app.items[0][0] == source.name and app.input() == "My draft"
            app.chips.get_first_child().get_last_child().emit("clicked")
            assert not app.items
            app.fill("= 2+2")
            assert app.enter_label.get_text() == "Copy"
            assert app.rows[0][0] == "4"
            app.fill("/open ")
            assert app.rows
            app.fill("/")
            assert len(app.rows) >= 15
            app.fill("")
            app.attach("Test", {"type": "text", "text": "Selection: Example"})
            assert app.suggestions.get_visible()
            assert isinstance(app.chips.get_first_child().get_first_child(), Gtk.MenuButton)
            app.suggestions.get_first_child().emit("clicked")
            assert app.input().startswith("Rewrite") and not app.busy
            assert app.chips.get_visible()
            assert app.chips.get_last_child().has_css_class("pop")
            app.remove_item(None, app.items[0])
            assert not app.chips.get_visible()
            app.buffer.set_text("Check the example")
            app.action()
            assert app.window.pip_state == "working"
            yield
            while not app.approvals:
                yield
            app.run_action("new")
            assert app.busy
            for i in range(3):
                app.event("tool", dict(toolCallId=str(i + 10), status="completed", title="Read"))
            run, card = app.tools["10"]
            assert len(run.cards) >= 3 and run.live[0] == "approval" and not app.progress.get_visible()
            app.event("tool", dict(toolCallId="10", status="failed"))
            assert card.outcome() == "failed" and not app.failed
            app.event("tool", dict(toolCallId="13", status="in_progress", title="Slow"))
            assert app.window.pip_state == "attention"
            app.decide(None, next(iter(app.approvals)), False)
            assert app.window.pip_state == "working"
            while app.busy:
                yield
            # A failed action does not fail the reply, and nothing keeps spinning after it.
            assert app.window.pip_state != "oops" and app.tools["13"][1].outcome() == "unknown"
            assert run.live is None and "1 failed" in run.failures.get_label()
            app.failed = True
            app.slump(True)
            app.update_pip()
            assert app.window.pip_state == "oops"
            app.recording = True
            app.update_pip()
            assert app.window.pip_state == "listening"
            app.recording = False
            app.update_pip()
            assert app.window.pip_state == "oops" and app.oops_timer
            app.recover()
            assert app.window.pip_state == "idle"
            assert app.last_answer == "**Hello** no", app.last_answer
            app.reuse_prompt(False)
            assert app.input() == "Check the example"
            app.fill("Unsent follow-up")
            app.reuse_prompt(True)
            assert not app.busy and app.input() == "Unsent follow-up"
            app.thread.append(app.answer_view("Long reply\n\n" * 90))
            app.expand.emit("clicked")
            while app.adj.get_upper() <= app.adj.get_page_size() or app.adj.get_value() < 24:
                yield
            assert app.history.get_max_content_height() >= app.limit
            app.adj.set_value(0)
            assert app.jump.get_visible()
            app.jump.emit("clicked")
            assert app.follow and not app.jump.get_visible()
            # Expanded: a normal resizable window that keeps the chat and never hides on Escape.
            assert app.app_mode and app.window.get_resizable() and app.window.get_content() is app.app_layout
            assert app.root.get_parent() is app.clamp and not hasattr(app, "handle")
            # The same composer, minus the compact-only controls the window already has.
            assert not (app.recent.get_visible() or app.expand.get_visible() or app.pin_icon.get_visible())
            assert app.agent_button.get_visible() and app.mic_button.get_visible()
            assert app.tool_buttons["attach"].get_visible()
            while app.window.get_width() <= app.launcher_width:
                yield
            assert app.quick_key(Gdk.KEY_e, ctrl) and not app.app_mode
            assert app.window.get_content() is app.root and not app.window.get_resizable()
            assert app.title_label.get_label() and app.heading.get_visible()
            app.run_action("expand")
            assert app.app_mode and app.app_title.get_title() == app.title_label.get_label()
            app.attach("Note", {"type": "text", "text": "Clipboard: Example"})
            assert app.context_box.get_first_child() is not None
            app.remove_item(None, app.items[0])
            app.key(None, Gdk.KEY_Escape, 0, plain)
            assert app.window.get_visible() and app.app_mode
            # Starting and restoring chats must leave the expanded window intact.
            app.window.maximize()
            while not app.window.is_maximized():
                yield
            app.new_chat()
            yield
            assert app.app_mode and app.window.is_maximized()
            assert app.quick_key(Gdk.KEY_F11, plain)
            while not app.window.is_fullscreen():
                yield
            # A chat its agent has no name for goes by its first prompt, in the header and the sidebar.
            app.restore({"instance": app.backend.instance_id, "sessionId": "unnamed", "title": None, "cwd": None})
            assert app.app_title.get_title() == "Untitled Chat"
            while app.busy:
                yield
            assert app.app_title.get_title() == "First question", app.app_title.get_title()
            assert next(s for s in app.sessions if s["sessionId"] == "unnamed")["title"] == "First question"
            assert all(s["title"] for s in app.sessions), app.sessions
            app.new_chat()
            yield
            app.fill("Draft for old chat")
            app.attach("Note", {"type": "text", "text": "Selection: Example"})
            while not any(row.session["sessionId"] == "old" for row in app.chat_list):
                yield
            old = next(row for row in app.chat_list if row.session["sessionId"] == "old")
            app.chat_list.emit("row-activated", old)
            while app.busy:
                yield
            assert app.last_answer == "Old reply"
            action_bars = [w for w in app.thread if w.has_css_class("answer-actions")]
            assert len(action_bars) == 2, len(action_bars)
            assert action_bars[0].get_first_child().get_tooltip_text() == "Copy Earlier Answer"
            assert action_bars[1].get_first_child().get_tooltip_text() == "Copy Answer"
            for bar in action_bars:
                copy = bar.get_first_child()
                assert copy.get_icon_name() == "edit-copy-symbolic"
            assert app.app_mode and app.window.get_content() is app.app_layout
            assert app.input() == "Draft for old chat" and len(app.items) == 1
            assert app.window.is_fullscreen()
            app.activate_action("fullscreen", None)
            while app.window.is_fullscreen():
                yield
            assert app.window.is_maximized()
            app.window.unmaximize()
            while app.window.is_maximized():
                yield
            # Copilot on a minimized app window must remap it (Wayland ignores present() there).
            # Mutter without a keyboard seat never activates any toplevel.
            check_activation = "--seatless" not in sys.argv or app.window.is_active()
            if not check_activation:
                print("Seatless display: verify remap here and activation on real GNOME.")
            app.window.minimize()
            while app.window.is_active():
                yield
            app.present_launcher()
            assert app.window.get_visible() and app.app_mode and app.window.get_content() is app.app_layout
            while not app.window.get_mapped() or (check_activation and not app.window.is_active()):
                yield
            app.window.close()
            assert not app.app_mode and not app.window.get_visible()
            app.activate()
            assert app.window.get_visible() and not app.app_mode
            while app.window.get_width() > app.launcher_width:
                yield
            assert app.quick_key(Gdk.KEY_F11, plain)
            while not app.window.is_fullscreen():
                yield
            assert app.app_mode
            app.quick_key(Gdk.KEY_e, ctrl)
            while app.window.is_fullscreen() or app.window.get_width() > app.launcher_width:
                yield
            assert not app.app_mode
            app.activate()
            assert not app.window.get_visible()
            app.activate()
            app.reset()
            assert not app.history.get_visible()
            app.fill("Follow-up")
            assert app.recent.get_visible()
            app.recent.emit("clicked")
            assert app.reveal.get_reveal_child()
            while not app.rows:
                yield
            app.execute(next(i for i, row in enumerate(app.rows) if row[0] == "Old chat"))
            while app.busy:
                yield
            assert app.last_answer == "Old reply"
            assert app.title_label.get_label() == "Old chat" and app.input() == "Follow-up"
            app.fill("attached")
            app.action()
            while app.busy:
                yield
            app.latest_actions.get_last_child().emit("clicked")
            assert app.busy and app.sent == "attached"
            while app.busy:
                yield
            assert app.window.pip_state == "idle"
            assert app.last_answer == "[]"
            app.fill("attached")
            app.action()
            app.send_notification = Mock()
            app.window.hide()
            while app.busy:
                yield
            assert app.window.pip_state == "done"
            if app.settings.general.notify:
                app.send_notification.assert_called_once()
            app.present_launcher()
            assert app.window.pip_state == "idle"
            app.reset()
            yield
            assert 80 <= app.window.get_height() <= 130, app.window.get_height()
            with unittest.mock.patch.object(app.settings.replies, "visuals", True):
                app.fill("visual example")
                app.action()
                while app.busy:
                    yield
            visual = app.response.get_first_child()
            assert isinstance(visual, Visual)
            bars = [w.get_fraction() for w in visual.get_first_child() if isinstance(w, Gtk.ProgressBar)]
            assert sorted(bars) == [0.5, 1.0]
            app.reset()
            app.backend.command = ["/nonexistent/hermes"]
            app.fill("Unavailable")
            app.action()
            assert app.window.pip_state == "asleep"
        except Exception as exc:
            failures.append(exc)
        app.quit()

    steps = exercise()
    GLib.timeout_add(200, lambda: next(steps, False) is None)
    def timed_out():
        failures.append(TimeoutError(f"GUI stalled at line {steps.gi_frame.f_lineno}, "
                                     f"fullscreen={app.window.is_fullscreen()}, "
                                     f"width={app.window.get_width()}, target={app.launcher_width}"))
        app.quit()
    GLib.timeout_add_seconds(25, timed_out)
    app.run([sys.argv[0]])
    if failures:
        raise failures[0]


if __name__ == "__main__":
    if "--gui" in sys.argv:
        gui()
    else:
        unittest.main()
