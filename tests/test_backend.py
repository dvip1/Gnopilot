"""Isolated ACP contract tests. All drivers use a local scripted agent."""
import json
from pathlib import Path
import queue
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gi.repository import GLib
from gnopilot.agents import DRIVERS, environment
from gnopilot.backend import Hermes, MAX_LINE


def scripted():
    mode = sys.argv[2]
    state = {"m": "a", "t": "high", "mode": "default"}

    def emit(**fields):
        print(json.dumps(dict(jsonrpc="2.0", **fields)), flush=True)

    for line in sys.stdin:
        msg = json.loads(line)
        method, i = msg.get("method"), msg.get("id")
        if method == "initialize":
            if mode == "hang":
                continue
            if mode == "malformed":
                print("[", flush=True)
                continue
            if mode == "oversize":
                print(" " * MAX_LINE, flush=True)
                continue
            caps = dict(sessionCapabilities={"resume": {}, "list": {}, "close": {}},
                        auth={"logout": {}},
                        _meta={"antigravity": {"systemPrompt": {"append": True}}})
            methods = [{"id": "field", "type": "env_var"}, {"id": "gemini-api-key"},
                       {"id": "cli", "type": "terminal", "args": ["--login"]},
                       {"id": "browser", "type": "agent"}]
            emit(id=i, result=dict(protocolVersion=1, agentInfo={"name": "Antigravity ACP Server", "version": "1.6.1"},
                                   agentCapabilities=caps, authMethods=methods))
        elif method == "session/list":
            emit(id=i, result={"sessions": [{"sessionId": "s"}]})
        elif method == "session/resume":
            emit(id=i, result={})
        elif method == "authenticate":
            assert msg["params"] == {"methodId": "browser"}
            if mode == "auth_hang":
                continue
            print("Open the following link to authenticate the ACP server: https://example.com/auth", flush=True)
            emit(id=i, result={})
        elif method == "auth/logout":
            emit(id=i, result={})
        elif method == "session/close":
            emit(id=i, result={})
        elif method == "session/new":
            emit(method="session/update", params=dict(sessionId="s", update=dict(
                 sessionUpdate="available_commands_update", availableCommands=[{"name": "review"}])))
            model = dict(category="model", id="m", currentValue="a",
                         options=[dict(value="a", name="First"), dict(value="b", name="Second")])
            thought = dict(category="thought_level", id="t", currentValue="high",
                           options=[dict(value="low", name="Low"), dict(value="high", name="High")])
            mode_opt = dict(category="mode", id="mode", currentValue="default",
                            options=[dict(value="default", name="Default"), dict(value="plan", name="Plan")])
            emit(id=i, result=dict(sessionId="s", configOptions=[model, thought, mode_opt], cwd=msg["params"]["cwd"]))
        elif method == "session/set_config_option":
            cid = msg["params"]["configId"]
            val = msg["params"]["value"]
            if cid == "m":
                assert val in ("a", "b")
            state[cid] = val
            emit(id=i, result=dict(configOptions=[
                dict(category="model", id="m", currentValue=state["m"],
                     options=[dict(value="a", name="First"), dict(value="b", name="Second")]),
                dict(category="thought_level", id="t", currentValue=state["t"],
                     options=[dict(value="low", name="Low"), dict(value="high", name="High")]),
                dict(category="mode", id="mode", currentValue=state["mode"],
                     options=[dict(value="default", name="Default"), dict(value="plan", name="Plan")]),
            ]))
        elif method == "session/prompt":
            prompt = i
            emit(method="session/update", params=dict(sessionId="s",
                 update=dict(sessionUpdate="session_info_update", title="Example chat")))
            emit(method="session/update", params=dict(sessionId="wrong",
                 update=dict(sessionUpdate="session_info_update", title="Wrong chat")))
            text = msg["params"]["prompt"][0]["text"].splitlines()[0]
            if text == "auth":
                emit(id=i, error=dict(code=-32000))
                continue
            if text == "limit":
                emit(id=i, error=dict(code=-32001, message="Usage limit"))
                continue
            emit(method="session/update", params=dict(sessionId="wrong",
                 update=dict(sessionUpdate="agent_message_chunk", content=dict(text="leak"))))
            emit(method="session/update", params=dict(sessionId="s",
                 update=dict(sessionUpdate="agent_thought_chunk", content=dict(text="reasoning"))))
            emit(method="session/update", params=dict(sessionId="s",
                 update=dict(sessionUpdate="tool_call", title="Test", toolCallId="1")))
            if text == "crash":
                return
            emit(method="session/request_permission", id="p", params=dict(sessionId="s",
                 toolCall=dict(title="Test"), options=[dict(kind="allow_once", optionId="yes")]))
        elif i == "p":
            outcome = msg["result"]["outcome"]
            if text == "cancel":
                assert outcome == dict(outcome="cancelled")
                cancelled = True
            else:
                assert outcome == dict(outcome="selected", optionId="yes")
                emit(id=prompt, result=dict(stopReason="end_turn"))
        elif method == "session/cancel":
            assert cancelled
            if mode == "cancel_hang":
                continue
            emit(id=prompt, result=dict(stopReason="cancelled"))


class Contract(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.events = []

    def client(self, driver="fake", mode="ok"):
        cmd = [sys.executable, str(Path(__file__).resolve()), "scripted", mode]
        c = Hermes(lambda k, v: self.events.append((k, v)), cmd, driver=driver)
        c._scratch = c.cwd = self.folder.name
        self.addCleanup(c.close)
        return c

    def until(self, check):
        end = time.monotonic() + 4
        while not check():
            self.assertLess(time.monotonic(), end, self.events)
            GLib.MainContext.default().iteration(False)
            time.sleep(.002)

    def test_concurrent_list_permissions_and_stale_turn(self):
        for driver in DRIVERS:
            with self.subTest(driver=driver):
                self.events.clear()
                c = self.client(driver)
                c.warm()
                self.until(lambda: c.initialized)
                self.assertIsNone(c.session)
                self.assertFalse(c.status.image)
                self.assertEqual(self.events, [("ready", "")])
                c.submit("cancel")
                self.until(lambda: c.permissions)
                stale = next(iter(c.permissions))
                c.cancel()
                c.list_sessions(c.event)
                self.until(lambda: "sessions" in dict(self.events) and "done" in dict(self.events))
                self.assertIn(("done", "Stopped."), self.events)
                self.assertFalse(c.permissions)
                c.submit("ok")
                self.until(lambda: c.permissions)
                c.decide(stale, True)
                self.assertTrue(c.permissions)
                c.list_sessions(c.event)
                c.decide(next(iter(c.permissions)), True)
                self.until(lambda: c.turn_complete)
                self.assertNotIn("text", dict(self.events))
                self.assertEqual(c.title, "Example chat")
                self.assertIn("review", c.status.commands)
                self.assertEqual(c.status.models, {"a": "First", "b": "Second"})
                self.assertEqual(c.status.thought_levels, {"low": "Low", "high": "High"})
                self.assertEqual(c.status.modes, {"default": "Default", "plan": "Plan"})
                self.assertIn(("thinking", "reasoning"), self.events)
                self.assertFalse(c.set_model("Default", c.event))
                self.assertTrue(c.set_model("b", c.event))
                self.until(lambda: c.model == "b")
                self.assertTrue(c.set_config_option("thought_level", "low", c.event))
                self.until(lambda: c.status.thought_level == "low")
                self.assertTrue(c.set_config_option("mode", "plan", c.event))
                self.until(lambda: c.status.mode == "plan")
                c.new_session()
                self.assertEqual(c.title, "")
                self.assertFalse(c.status.commands)
                c.close()

    def test_auth_resume_image_and_unknown(self):
        c = self.client()
        c.warm()
        self.until(lambda: c.initialized)
        for method in ("cli", "field", "gemini-api-key", "unknown"):
            self.assertFalse(c.authenticate(method, c.event))
        self.assertTrue(c.authenticate("browser", c.event))
        self.until(lambda: c.status.auth == "authenticated")
        self.assertIn(("auth_url", "https://example.com/auth"), self.events)
        self.assertTrue(c.logout(c.event))
        self.until(lambda: c.status.auth == "unauthenticated")
        c.submit("image", [{"type": "image"}])
        self.assertIsNone(c.session)
        self.assertIn("images", self.events[-1][1])
        c.browse("s")
        self.until(lambda: ("resumed", "s") in self.events)
        c.submit("crash")
        self.until(lambda: c.outcome_unknown)
        self.assertIn("Outcome unknown", self.events[-1][1])
        self.assertFalse(c.permissions)
        self.assertFalse(c._requests)

    def test_probe_reads_choices_without_a_chat(self):
        c = self.client()
        results = []
        self.assertTrue(c.probe(lambda kind, detail: results.append(kind)))
        self.assertFalse(c.probe(results.append), "one probe at a time")
        self.until(lambda: results)
        self.assertEqual(results, ["done"])
        # The empty session is closed and forgotten; nothing counts as a chat.
        self.assertIsNone(c.session)
        self.assertFalse(c.used or c.status.models or c.status.config_options)
        self.until(lambda: not c._requests)
        catalog = [value for kind, value in self.events if kind == "catalog"][-1]
        self.assertEqual(catalog["models"], {"a": "First", "b": "Second"})
        self.assertEqual((catalog["model"], catalog["thought_level"], catalog["mode"]), ("a", "high", "default"))
        self.assertEqual(catalog["modes"], {"default": "Default", "plan": "Plan"})
        self.assertNotIn("error", [kind for kind, _ in self.events])
        self.assertTrue(c.is_unused_warm())
        # A probe that cannot finish reports to its caller only.
        self.events.clear()
        hung = self.client(mode="hang")
        failed = []
        self.assertTrue(hung.probe(lambda kind, detail: failed.append((kind, detail))))
        hung.close()
        self.assertEqual(failed, [("error", "Agent closed.")])
        self.assertEqual(self.events, [])

    def test_transport_failures_and_late_reply(self):
        for mode in ("malformed", "oversize", "hang"):
            self.events.clear()
            c = self.client(mode=mode)
            c.submit("ok")
            old = c.process
            if mode == "hang":
                # Trigger the same deadline handler without waiting on real time.
                GLib.source_remove(c._requests[c.serial][1])
                c.timed_out(c.serial)
            self.until(lambda: c.process is None)
            self.assertEqual(self.events[-1][0], "error")
            c.receive(old, {"id": c.serial, "result": {"sessionId": "late"}})
            self.assertIsNone(c.session)
        # A crash is not a missing agent: the next message may start it again.
        c = self.client()
        c.submit("crash")
        self.until(lambda: c.process is None)
        self.assertTrue(c.outcome_unknown)
        self.assertFalse(c.unavailable)
        c.submit("ok")
        self.until(lambda: c.session)
        self.assertFalse(c.unavailable or c.outcome_unknown)
        c.close()
        for text, expected in (("auth", "Sign in to continue."), ("limit", "Usage limit")):
            c = self.client()
            c.submit(text)
            self.until(lambda: c.process is None)
            self.assertEqual(self.events[-1], ("error", expected))

    def test_queue_overflow(self):
        c = self.client(mode="hang")
        c.submit("ok")
        c.outgoing.put_nowait(None)
        c.outgoing = queue.Queue(1)
        c.outgoing.put_nowait(None)
        c.send(method="session/list")
        self.assertIsNone(c.process)
        self.assertFalse(c._requests)
        with patch("gnopilot.backend.MAX_BUFFER", 1):
            c = self.client()
            c.submit("ok")
            self.until(lambda: c.process is None)
            self.assertFalse(c._requests)

    def test_hang_cancel_auth_cancel_and_cwd(self):
        # Prompt hang during cancel triggers _cancel_timeout -> disconnect + outcome_unknown.
        c = self.client(mode="cancel_hang")
        c.submit("cancel")
        self.until(lambda: c.permissions)
        c.cancel()
        self.assertTrue(c.stopping and c._cancel_timer)
        GLib.source_remove(c._cancel_timer)
        c._cancel_timeout(c.process, c.turn_id)
        self.assertIsNone(c.process)
        self.assertTrue(c.outcome_unknown)
        self.assertIn("Outcome unknown", self.events[-1][1])

        # Auth cancellation works cleanly and unauthenticated state survives warm() reconnect.
        self.events.clear()
        c = self.client(mode="auth_hang")
        c.warm()
        self.until(lambda: c.initialized)
        auth_results = []
        self.assertTrue(c.authenticate("browser", lambda k, v: auth_results.append((k, v))))
        self.assertTrue(c.cancel_auth())
        self.assertEqual(auth_results, [("error", "Sign-in cancelled.")])
        self.assertIsNone(c.process)

        c = self.client()
        c.submit("auth")
        self.until(lambda: c.process is None)
        self.assertEqual(c.status.auth, "unauthenticated")
        c.warm()
        self.until(lambda: c.initialized)
        self.assertEqual(c.status.auth, "unauthenticated")

        # Chosen working directory is used on first Send and preserved across new_session.
        with tempfile.TemporaryDirectory() as chosen:
            c.set_cwd(chosen)
            self.assertEqual(c.cwd, str(Path(chosen).resolve()))
            c.new_session()
            self.assertEqual(c.cwd, str(Path(chosen).resolve()))
            c.set_cwd(None)
            self.assertEqual(c.cwd, c._scratch)

        # Preferred model/thought_level/mode are applied after session/new before prompting.
        self.events.clear()
        c = self.client()
        c.preferred_config = {"model": "b", "thought_level": "low", "mode": "plan"}
        c.submit("ok")
        self.until(lambda: c.permissions)
        self.assertEqual(c.model, "b")
        self.assertEqual(c.status.thought_level, "low")
        self.assertEqual(c.status.mode, "plan")
        c.decide(next(iter(c.permissions)), True)
        self.until(lambda: c.turn_complete)
        c.close()

    def test_environment(self):
        with patch.dict("os.environ", {"HERMES_YOLO": "1", "VENDOR_API_KEY": "token",
                                      "DISPLAY": ":10", "SSH_AUTH_SOCK": "ssh"}, clear=True):
            self.assertEqual(environment(), {"DISPLAY": ":10", "SSH_AUTH_SOCK": "ssh"})


if __name__ == "__main__":
    if sys.argv[1:2] == ["scripted"]:
        scripted()
    else:
        unittest.main()
