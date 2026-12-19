"""Isolated ACP contract tests. All drivers use a local scripted agent."""
import json
from pathlib import Path
import queue
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from gi.repository import GLib
from agents import DRIVERS, environment
from backend import Hermes, MAX_LINE


def scripted():
    mode = sys.argv[2]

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
            caps = dict(sessionCapabilities={"resume": {}, "list": {}})
            methods = [{"id": "field", "type": "env_var"}, {"id": "cli", "type": "terminal", "args": ["--login"]},
                       {"id": "browser", "type": "agent"}]
            emit(id=i, result=dict(protocolVersion=1, agentCapabilities=caps, authMethods=methods))
        elif method == "session/list":
            emit(id=i, result={"sessions": [{"sessionId": "s"}]})
        elif method == "session/resume":
            emit(id=i, result={})
        elif method == "authenticate":
            assert msg["params"] == {"methodId": "browser"}
            if mode == "auth_hang":
                continue
            emit(id=i, result={})
        elif method == "session/new":
            emit(method="session/update", params=dict(sessionId="s", update=dict(
                 sessionUpdate="available_commands_update", availableCommands=[{"name": "review"}])))
            model = dict(category="model", id="m", currentValue="a",
                         options=[dict(value="b", name="Second")])
            emit(id=i, result=dict(sessionId="s", configOptions=[model], cwd=msg["params"]["cwd"]))
        elif method == "session/set_config_option":
            assert msg["params"] == dict(configId="m", value="b", sessionId="s")
            emit(id=i, result={})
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
                self.assertEqual(c.status.models, {"b": "Second"})
                self.assertFalse(c.set_model("Default", c.event))
                self.assertTrue(c.set_model("b", c.event))
                self.until(lambda: c.model == "b")
                c.new_session()
                self.assertEqual(c.title, "")
                self.assertFalse(c.status.commands)
                c.close()

    def test_auth_resume_image_and_unknown(self):
        c = self.client()
        c.warm()
        self.until(lambda: c.initialized)
        for method in ("cli", "field", "unknown"):
            self.assertFalse(c.authenticate(method, c.event))
        self.assertTrue(c.authenticate("browser", c.event))
        self.until(lambda: c.status.auth == "authenticated")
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

    def test_transport_failures_and_late_reply(self):
        for mode in ("malformed", "oversize", "hang"):
            self.events.clear()
            c = self.client(mode=mode)
            c.submit("ok")
            old = c.process
            if mode == "hang":
                # Trigger the same deadline handler without waiting on real time.
                GLib.source_remove(c._requests[c.serial][1])
                c.timeout(c.serial)
            self.until(lambda: c.process is None)
            self.assertEqual(self.events[-1][0], "error")
            c.receive(old, {"id": c.serial, "result": {"sessionId": "late"}})
            self.assertIsNone(c.session)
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
        with patch("backend.MAX_BUFFER", 1):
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

    def test_environment(self):
        with patch.dict("os.environ", {"HERMES_YOLO": "1", "VENDOR_API_KEY": "token",
                                      "DISPLAY": ":10", "SSH_AUTH_SOCK": "ssh"}, clear=True):
            self.assertEqual(environment(), {"DISPLAY": ":10", "SSH_AUTH_SOCK": "ssh"})


if __name__ == "__main__":
    if sys.argv[1:2] == ["scripted"]:
        scripted()
    else:
        unittest.main()
