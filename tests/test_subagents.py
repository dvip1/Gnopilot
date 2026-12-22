"""Each agent's own way of reporting subagents, translated into the same records."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
import unittest

from gnopilot import antigravity_subagents as agy
from gnopilot.claude_agent import TOOL_KINDS
from gnopilot.claude_subagents import ClaudeSubagents, report_text
from gnopilot.workspace_subagents import MAX_STEPS, SubagentStore
from tests.test_native_agents import Bridge as NativeBridge

SESSION = "00000000-0000-4000-8000-000000000001"

# Message shapes recorded from Claude Code 2.1.355.
FAKE_CLAUDE = r'''#!/usr/bin/python3
import json, os, pathlib, sys
if "--version" in sys.argv:
    print("2.1.355"); sys.exit()
import time
if sys.argv[1:3] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "projectsDirectory": os.environ["CLAUDE_CONFIG_DIR"] + "/projects"})); sys.exit()
def emit(**message):
    print(json.dumps(message), flush=True)
def ctrl(ident, result=None):
    emit(type="control_response", response={"request_id": ident, "subtype": "success", "response": result or {}})
def say(text, parent=None, **extra):
    emit(type="assistant", parent_tool_use_id=parent, message={"model": "model-x", "content": [{"type": "text", "text": text}]}, **extra)
def use(ident, name, given, parent=None):
    emit(type="assistant", parent_tool_use_id=parent, message={"model": "model-x", "content": [{"type": "tool_use", "id": ident, "name": name, "input": given}]})
def result(ident, text, parent=None, error=False, **extra):
    emit(type="user", parent_tool_use_id=parent, message={"content": [{"type": "tool_result", "tool_use_id": ident, "content": text, "is_error": error}]}, **extra)
def system(subtype, **extra):
    emit(type="system", subtype=subtype, **extra)
def background():
    use("toolu_b", "Agent", {"description": "Slow check", "prompt": "Check it", "subagent_type": "Explore", "run_in_background": True})
    system("task_started", task_id="tb", tool_use_id="toolu_b", task_type="local_agent", description="Slow check", subagent_type="Explore", is_backgrounded=True)
    result("toolu_b", "Async agent launched successfully.", tool_use_result={"isAsync": True, "status": "async_launched", "agentId": "tb"})
def report():
    say("Slow report", "toolu_b")
    system("task_updated", task_id="tb", patch={"status": "completed"})
    system("task_notification", task_id="tb", tool_use_id="toolu_b", status="completed", summary="Slow report", summary_is_report=True)
def answer_to_report():
    system("init")
    say("The slow check is done")
    emit(type="result", subtype="success", origin={"kind": "task-notification"})
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("type") == "control_request":
        req, ident = msg["request"], msg["request_id"]
        if req["subtype"] == "initialize":
            ctrl(ident, {"models": [{"value": "test", "displayName": "Test"}]})
        elif req["subtype"] == "interrupt":
            ctrl(ident)
            emit(type="result", subtype="error_during_execution")
        elif req["subtype"] == "stop_task":
            ctrl(ident)
            system("task_notification", task_id=req["task_id"], tool_use_id="toolu_b", status="stopped", summary="Slow check")
        else:
            ctrl(ident)
    elif msg.get("type") == "control_response":
        report() if msg["response"]["response"]["behavior"] == "allow" else None
        answer_to_report()
    elif msg.get("type") == "user":
        text = msg["message"]["content"][0]["text"]
        if text == "one":
            use("toolu_a", "Agent", {"description": "Read package file", "prompt": "Read package.json", "subagent_type": "general-purpose"})
            emit(type="user", parent_tool_use_id="toolu_a", message={"content": [{"type": "text", "text": "Read package.json"}]})
            system("task_started", task_id="ta", tool_use_id="toolu_a", task_type="local_agent", description="Read package file", subagent_type="general-purpose", prompt="Read package.json")
            system("task_progress", task_id="ta", tool_use_id="toolu_a", description="Reading package.json", usage={"total_tokens": 1200})
            use("toolu_r", "Read", {"file_path": "/x/package.json"}, "toolu_a")
            result("toolu_r", "{}", "toolu_a")
            use("toolu_n", "Agent", {"description": "Look deeper", "prompt": "Deeper"}, "toolu_a")
            say("deep", "toolu_n")
            result("toolu_n", "deep", "toolu_a")
            say("The name is **sample**", "toolu_a")
            system("task_started", task_id="bash1", tool_use_id="toolu_z", task_type="local_bash", description="A command", owned_by_subagent=True)
            system("task_notification", task_id="ta", tool_use_id="toolu_a", status="completed", summary="Read package file")
            result("toolu_a", [{"type": "text", "text": "[Subagent hand-back] Note. The report follows:\nThe name is **sample**\n\nagentId: ta (use SendMessage with to: 'ta')"}], tool_use_result={"status": "completed"})
            say("Parent reply")
            emit(type="result", subtype="success")
        elif text == "behind":  # The turn of a subagent's report ran before this prompt's own, slow one.
            system("init")
            say("About the subagent")
            emit(type="result", subtype="success", origin={"kind": "task-notification"})
            system("init")
            time.sleep(3.6)
            say("The real answer")
            emit(type="result", subtype="success")
        elif text == "front":
            use("toolu_f", "Agent", {"description": "Fore", "prompt": "p"})
            system("task_started", task_id="tf", tool_use_id="toolu_f", task_type="local_agent", description="Fore")
            emit(type="control_request", request_id="fq", request={"subtype": "can_use_tool", "agent_id": "tf", "tool_name": "Bash", "tool_use_id": "t", "input": {"command": "ls"}})
        elif text == "hang":
            pass
        else:
            background()
            say("Started it")
            emit(type="result", subtype="success")
            if text == "report":
                report(); answer_to_report()
            elif text in ("ask", "back"):
                emit(type="control_request", request_id="q", request={"subtype": "can_use_tool", "agent_id": "tb", "tool_name": "Bash", "tool_use_id": "t", "input": {"command": "ls"}})
                if text == "back":
                    emit(type="control_cancel_request", request_id="q")
'''


# Notifications recorded from codex-cli 0.179.0, shortened.
FAKE_CODEX = r'''#!/usr/bin/python3
import json, sys
root, kid = "root", "kid"
def emit(**message):
    print(json.dumps(message), flush=True)
def notify(method, thread=root, **params):
    emit(method=method, params={"threadId": thread, "turnId": thread + "-turn", **params})
def item(state, thread=root, **data):
    notify("item/" + state, thread, item=data)
def finish():
    item("completed", kid, type="commandExecution", id="c", command="ls", status="completed", aggregatedOutput="a.py", exitCode=0)
    item("completed", kid, type="agentMessage", id="m2", text="Found **a.py**", phase="final_answer")
    notify("turn/completed", kid, turn={"id": "kid-turn", "status": "completed"})
    item("completed", type="subAgentActivity", id="done", kind="completed", agentThreadId=kid, agentPath="/root/find_files")
for line in sys.stdin:
    msg = json.loads(line)
    method, ident, params = msg.get("method"), msg.get("id"), msg.get("params", {})
    if method == "initialize":
        emit(id=ident, result={"userAgent": "codex/0.179.0"})
    elif method == "account/read":
        emit(id=ident, result={"account": {}, "requiresOpenaiAuth": False})
    elif method == "model/list":
        emit(id=ident, result={"data": []})
    elif method == "thread/start":
        emit(id=ident, result={"thread": {"id": root}, "model": "m"})
    elif method == "turn/start":
        emit(id=ident, result={"turn": {"id": "root-turn"}})
        notify("turn/started", turn={"id": "root-turn"})
        # A child may start before its parent's item names it.
        notify("turn/started", kid, turn={"id": "kid-turn"})
        item("started", type="subAgentActivity", id="s", kind="started", agentThreadId=kid, agentPath="/root/find_files", model="gpt-x")
        item("completed", kid, type="agentMessage", id="m1", text="I will look", phase="commentary")
        item("started", kid, type="commandExecution", id="c", command="ls", status="inProgress")
        notify("turn/completed", turn={"id": "root-turn", "status": "completed"})
        if params["input"][0]["text"] == "ask":
            emit(id="q", method="item/commandExecution/requestApproval", params={"threadId": kid, "turnId": "kid-turn", "itemId": "c", "command": "ls"})
    elif ident == "q":
        assert msg["result"]["decision"] == "accept"
        finish()
        notify("turn/started", turn={"id": "again"})
        notify("item/completed", turnId="again", item={"type": "agentMessage", "id": "m9", "text": "It found a.py"})
        notify("turn/completed", turnId="again", turn={"id": "again", "status": "completed"})
    elif method == "turn/interrupt":
        assert params == {"threadId": kid, "turnId": "kid-turn"}
        emit(id=ident, result={})
        notify("turn/completed", kid, turn={"id": "kid-turn", "status": "interrupted"})
'''


class Bridge(NativeBridge):
    """Keeps every update in order, with the replies and questions between them."""

    def __init__(self, agent, directory, script):
        path = Path(directory) / "fake"
        path.write_text(script)
        import tests.test_native_agents as native
        old, native.FAKE = native.FAKE, script
        try:
            super().__init__(agent, directory)
        finally:
            native.FAKE = old
        self.store, self.log = SubagentStore(), []

    def until(self, test, answer="allow", seconds=6):
        end = time.monotonic() + seconds
        while not test():
            assert time.monotonic() < end, self.log[-6:]
            msg = self.messages.get(timeout=max(.01, end - time.monotonic()))
            if msg.get("method") == "session/request_permission":
                self.log.append(("ask", msg["params"]["toolCall"].get("subagent"), msg["id"]))
                if answer:
                    self.send(id=msg["id"], result={"outcome": {"outcome": "selected", "optionId": answer}})
            elif msg.get("method") == "session/update":
                update = msg["params"]["update"]
                kind = update["sessionUpdate"]
                if kind == "subagent_update":
                    self.store.apply(self.agent, msg["params"]["sessionId"], update)
                self.log.append((kind, update.get("content", {}).get("text") if kind.endswith("chunk") else update))
            else:
                self.log.append(("reply", msg.get("id"), msg.get("result")))

    def begin(self, agent, directory, method="session/new", **params):
        self.agent = agent
        self.call("initialize")
        opened, updates = self.call(method, cwd=directory, mcpServers=[], **params)
        for update in updates:
            if update["sessionUpdate"] == "subagent_update":
                self.store.apply(agent, params["sessionId"], update)
            self.log.append((update["sessionUpdate"], update.get("content", {}).get("text")))
        return opened.get("sessionId") or params["sessionId"]

    def prompt(self, sid, text):
        self.serial += 1
        self.send(id=self.serial, method="session/prompt",
                  params={"sessionId": sid, "prompt": [{"type": "text", "text": text}]})

    def kinds(self):
        return [entry[0] for entry in self.log]


class ClaudeTests(unittest.TestCase):
    def run_agent(self, exercise):
        with tempfile.TemporaryDirectory() as folder:
            bridge = Bridge("claude", folder, FAKE_CLAUDE)
            try:
                exercise(bridge, folder)
            finally:
                bridge.close()

    def test_foreground_nested_and_not_in_the_parent_chat(self):
        def exercise(bridge, folder):
            sid = bridge.begin("claude", folder)
            bridge.prompt(sid, "one")
            bridge.until(lambda: "reply" in bridge.kinds())
            record = bridge.store.get("claude", sid, "toolu_a")
            self.assertEqual((record.name, record.kind, record.status, record.task, record.model, record.tokens),
                             ("Read package file", "general-purpose", "completed", "Read package.json", "model-x", 1200))
            self.assertEqual(record.result, "The name is **sample**")
            self.assertEqual([step["kind"] for step in record.steps], ["tool", "tool", "text"])
            self.assertEqual(record.steps[0]["call"]["status"], "completed")
            self.assertEqual(record.steps[0]["call"]["kind"], "read")
            nested = bridge.store.get("claude", sid, "toolu_n")
            self.assertEqual((nested.parent_id, nested.status, nested.result), ("toolu_a", "completed", "deep"))
            running, finished = bridge.store.list_for("claude", sid)
            self.assertEqual((len(running), len(finished)), (0, 2), "a background command is not a subagent")
            self.assertNotIn("tool_call", bridge.kinds())
            self.assertEqual([text for kind, text, *_ in bridge.log if kind == "agent_message_chunk"], ["Parent reply"])
        self.run_agent(exercise)

    def test_background_report_starts_a_turn_of_its_own(self):
        def exercise(bridge, folder):
            sid = bridge.begin("claude", folder)
            bridge.prompt(sid, "report")
            bridge.until(lambda: "turn_finished" in bridge.kinds())
            kinds = bridge.kinds()
            self.assertLess(kinds.index("reply"), kinds.index("turn_started"))
            self.assertEqual([text for kind, text, *_ in bridge.log if kind == "agent_message_chunk"],
                             ["Started it", "The slow check is done"])
            self.assertEqual(bridge.store.get("claude", sid, "toolu_b").result, "Slow report")
        self.run_agent(exercise)

    def test_background_subagent_can_ask_after_the_reply(self):
        def exercise(bridge, folder):
            sid = bridge.begin("claude", folder)
            bridge.prompt(sid, "ask")
            bridge.until(lambda: "turn_finished" in bridge.kinds())
            asked = next(entry for entry in bridge.log if entry[0] == "ask")
            self.assertEqual(asked[1], "Slow check")
            self.assertTrue(asked[2].startswith("background-"))
            self.assertEqual(bridge.store.get("claude", sid, "toolu_b").status, "completed", "it was allowed")
        self.run_agent(exercise)

    def test_a_slow_answer_after_another_turn(self):
        def exercise(bridge, folder):
            sid = bridge.begin("claude", folder)
            bridge.prompt(sid, "behind")
            bridge.until(lambda: "reply" in bridge.kinds())
            texts = [text for kind, text, *_ in bridge.log if kind == "agent_message_chunk"]
            self.assertEqual("".join(texts).split("\n\n"), ["About the subagent", "The real answer"])
            self.assertNotIn("turn_started", bridge.kinds())
        self.run_agent(exercise)

    def test_stop_while_a_foreground_subagent_asks(self):
        def exercise(bridge, folder):
            sid = bridge.begin("claude", folder)
            bridge.prompt(sid, "front")
            bridge.until(lambda: "ask" in bridge.kinds(), answer=None)
            asked = next(entry for entry in bridge.log if entry[0] == "ask")
            self.assertTrue(asked[2].startswith("permission-"), "it ends with the reply")
            bridge.send(method="session/cancel", params={"sessionId": sid})
            bridge.until(lambda: "reply" in bridge.kinds())
            self.assertEqual(bridge.store.get("claude", sid, "toolu_f").status, "interrupted")
        self.run_agent(exercise)

    def test_a_question_the_agent_takes_back(self):
        def exercise(bridge, folder):
            sid = bridge.begin("claude", folder)
            bridge.prompt(sid, "back")
            bridge.until(lambda: "permission_withdrawn" in bridge.kinds(), answer=None)
            asked = next(entry for entry in bridge.log if entry[0] == "ask")
            taken = next(entry for entry in bridge.log if entry[0] == "permission_withdrawn")
            self.assertEqual(taken[1]["requestId"], asked[2])
            bridge.call("session/list")
            self.assertNotIn("turn_started", bridge.kinds(), "it is not answered any more")
        self.run_agent(exercise)

    def test_an_open_question_survives_neither_close_nor_restart(self):
        def exercise(bridge, folder):
            sid = bridge.begin("claude", folder)
            bridge.prompt(sid, "ask")
            bridge.until(lambda: "ask" in bridge.kinds(), answer=None)
            bridge.call("session/close", sessionId=sid)
            bridge.call("session/new", cwd=folder, mcpServers=[])  # The adapter is still there.
        self.run_agent(exercise)

    def test_stopping_one(self):
        def exercise(bridge, folder):
            sid = bridge.begin("claude", folder)
            bridge.prompt(sid, "leave")
            bridge.until(lambda: "reply" in bridge.kinds())
            self.assertTrue(bridge.store.get("claude", sid, "toolu_b").can_stop)
            bridge.serial += 1
            bridge.send(id=bridge.serial, method="session/subagent_stop", params={"sessionId": sid, "subagentId": "toolu_b"})
            bridge.until(lambda: bridge.kinds().count("reply") == 2)
            record = bridge.store.get("claude", sid, "toolu_b")
            self.assertEqual((record.status, record.can_stop), ("interrupted", False))
        self.run_agent(exercise)

    def test_loaded_conversation(self):
        def exercise(bridge, folder):
            root = Path(folder) / "projects" / "x"
            (root / SESSION / "subagents").mkdir(parents=True)
            at = "2026-01-02T03:04:{:02}Z".format

            def write(path, *entries):
                path.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
            launch = {"type": "tool_use", "id": "toolu_1", "name": "Agent",
                      "input": {"description": "Old task", "prompt": "Do it"}}
            note = ("<task-notification>\n<task-id>abc</task-id>\n<status>completed</status>\n"
                    "<result>All good\n</result>\n</task-notification>")
            write(root / f"{SESSION}.jsonl",
                  {"type": "user", "cwd": folder, "timestamp": at(0), "message": {"content": "Go"}},
                  {"type": "assistant", "timestamp": at(1), "message": {"content": [launch]}},
                  {"type": "user", "timestamp": at(2), "toolUseResult": {"isAsync": True, "agentId": "abc"}, "message": {
                      "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "launched"}]}},
                  {"type": "user", "timestamp": at(31), "origin": {"kind": "task-notification"}, "message": {"content": note}},
                  {"type": "assistant", "timestamp": at(32), "message": {"content": [{"type": "text", "text": "Done"}]}})
            write(root / SESSION / "subagents" / "agent-abc.meta.json", {"toolUseId": "toolu_1"})
            write(root / SESSION / "subagents" / "agent-abc.jsonl",
                  {"type": "assistant", "isSidechain": True, "message": {"model": "m", "content": [
                      {"type": "tool_use", "id": "r", "name": "Read", "input": {"file_path": "/a"}}]}},
                  {"type": "user", "isSidechain": True, "message": {"content": [
                      {"type": "tool_result", "tool_use_id": "r", "content": "text"}]}})
            sid = bridge.begin("claude", folder, "session/load", sessionId=SESSION)
            self.assertEqual([text for kind, text in bridge.log if kind == "user_message_chunk"], ["Go"],
                             "nobody typed the notification")
            record = bridge.store.get("claude", sid, "toolu_1")
            self.assertEqual((record.name, record.status, record.result, record.seconds(), record.steps),
                             ("Old task", "completed", "All good", 30, ()))
            self.assertTrue(record.has_more)
            bridge.serial += 1
            bridge.send(id=bridge.serial, method="session/subagent_read", params={"sessionId": sid, "subagentId": "toolu_1"})
            bridge.until(lambda: "reply" in bridge.kinds())
            record = bridge.store.get("claude", sid, "toolu_1")
            self.assertEqual([step["call"]["status"] for step in record.steps], ["completed"])
            self.assertEqual((record.status, record.has_more, record.model), ("completed", False, "m"))
        self.run_agent(exercise)

    def test_report_text_drops_the_notes_for_the_parent(self):
        self.assertEqual(report_text("Plain"), "Plain")
        self.assertEqual(report_text("x [Subagent hand-back] y The report follows:\nBody\n"), "Body")

    def test_unknown_messages_are_ignored(self):
        seen = []
        agents = ClaudeSubagents(lambda ident, **fields: seen.append(ident), TOOL_KINDS)
        for message in ({"subtype": "task_progress", "task_id": "nobody"}, {"subtype": "task_started"},
                        {"subtype": "status", "task_id": 3}, {"subtype": "task_started", "task_id": "b", "task_type": "local_bash"}):
            self.assertFalse(agents.system(message))
        agents.child({"type": "assistant", "parent_tool_use_id": 4, "message": None})
        agents.launch(None, {})
        self.assertEqual(seen, [])


class CodexTests(unittest.TestCase):
    def test_a_child_thread_is_followed_after_the_reply(self):
        with tempfile.TemporaryDirectory() as folder:
            bridge = Bridge("codex", folder, FAKE_CODEX)
            try:
                sid = bridge.begin("codex", folder)
                bridge.prompt(sid, "ask")
                bridge.until(lambda: "turn_finished" in bridge.kinds())
                record = bridge.store.get("codex", sid, "kid")
                self.assertEqual((record.name, record.status, record.result, record.model),
                                 ("Find files", "completed", "Found **a.py**", "gpt-x"))
                self.assertEqual([step["id"] for step in record.steps], ["m1", "c", "m2"])
                self.assertEqual(record.steps[1]["call"]["rawOutput"], "a.py")
                self.assertEqual(next(e for e in bridge.log if e[0] == "ask")[1], "find files")
                self.assertEqual([text for kind, text, *_ in bridge.log if kind == "agent_message_chunk"], ["It found a.py"])
            finally:
                bridge.close()

    def test_stopping_one(self):
        with tempfile.TemporaryDirectory() as folder:
            bridge = Bridge("codex", folder, FAKE_CODEX)
            try:
                sid = bridge.begin("codex", folder)
                bridge.prompt(sid, "leave")
                bridge.until(lambda: "reply" in bridge.kinds())
                record = bridge.store.get("codex", sid, "kid")
                self.assertEqual((record.status, record.can_stop, record.progress), ("running", True, "Running ls"))
                bridge.serial += 1
                bridge.send(id=bridge.serial, method="session/subagent_stop", params={"sessionId": sid, "subagentId": "kid"})
                bridge.until(lambda: not bridge.store.get("codex", sid, "kid").is_active)
                self.assertEqual(bridge.store.get("codex", sid, "kid").status, "interrupted")
            finally:
                bridge.close()


def varint(value):
    out = bytearray()
    while value >= 0x80:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes([*out, value])


def field(number, value):
    data = value.encode() if isinstance(value, str) else value
    return varint(number << 3 | 2) + varint(len(data)) + data


class AntigravityTests(unittest.TestCase):
    """File formats as recorded in T3 Code's fixtures from agy 1.4.5 and 1.5; agy itself was not run."""
    ROOT, CHILD = "7d40e54d-5977-4239-940b-246cdd81a12b", "a357bf2720914589dd1ec49f7a816115"
    LINES = [
        {"step_index": 0, "type": "SYSTEM_MESSAGE", "status": "DONE", "content": "<USER_REQUEST>Read it</USER_REQUEST>"},
        {"step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE", "model": "gemini-x",
         "tool_calls": [{"name": "view_file", "args": {"AbsolutePath": '"/project/README.md"'}}]},
        {"step_index": 2, "type": "VIEW_FILE", "status": "DONE", "content": "marker 4242"},
        {"step_index": 3, "type": "PLANNER_RESPONSE", "status": "DONE", "content": "marker 4242 found"}]
    CALL = {"toolCallId": ROOT + ":1", "title": "Run invoke_subagent", "kind": "other", "status": "in_progress",
            "rawInput": {"Role": "Readme Reader", "Prompt": "Read it"}}

    def profile(self, folder, lines, planned=("call-a",), launched="call-a"):
        root = Path(folder)
        logs = root / "brain" / self.CHILD / ".system_generated" / "logs"
        logs.mkdir(parents=True)
        (logs / "transcript.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
        (root / "conversations").mkdir()
        call = lambda ident: field(1, ident) + field(2, "invoke_subagent")  # noqa: E731
        invoke = (varint(8) + varint(127) + field(5, field(4, call(launched))) + field(143, field(
            9, field(1, "research") + field(2, "Readme Reader") + field(3, "Read it")) + field(10, field(1, self.CHILD))))
        db = sqlite3.connect(root / "conversations" / f"{self.ROOT}.db")
        db.execute("CREATE TABLE steps (idx integer PRIMARY KEY, step_type integer, step_format integer DEFAULT 0, step_payload blob)")
        db.execute("INSERT INTO steps VALUES (1, 15, 0, ?)", (field(20, b"".join(field(7, call(i)) for i in planned)),))
        db.execute("INSERT INTO steps VALUES (2, 127, 0, ?)", (invoke,))
        db.commit()
        db.close()
        return root

    def follow(self, call):
        store = SubagentStore()
        agents = agy.AntigravitySubagents(lambda update: store.apply("agy", self.ROOT, update))
        self.assertTrue(agents.tool(self.ROOT, call))
        return agents, store, f"{call['toolCallId']}#0"

    def test_launch_forms(self):
        self.assertEqual(agy.launches(self.CALL), [("Readme Reader", "Read it")])
        batch = {**self.CALL, "title": "Running invoke_subagent",
                 "rawInput": json.dumps({"Subagents": [{"Role": "A", "Prompt": "a"}, {"Role": "B", "Prompt": "b"}]})}
        self.assertEqual(agy.launches(batch), [("A", "a"), ("B", "b")])
        swarm = {"title": "Run swarm", "rawInput": {"action": "add", "name": "@w", "n": 10 ** 9, "brief": "Go"}}
        self.assertEqual(len(agy.launches(swarm)), agy.MAX_CHILDREN)
        self.assertIsNone(agy.launches({"title": "Run swarm", "rawInput": {"action": "status"}}))
        self.assertIsNone(agy.launches({"title": "Run invoke_subagent", "_meta": {"is_mcp_tool_call": True}}))
        self.assertIsNone(agy.launches({"title": "ls", "kind": "execute"}))

    def test_follows_a_child_through_its_records(self):
        with tempfile.TemporaryDirectory() as folder:
            root = self.profile(folder, self.LINES[:2])
            agents, store, ident = self.follow(self.CALL)
            agents.apply(agy.look(agents.waiting(), root))
            record = store.get("agy", self.ROOT, ident)
            self.assertEqual((record.name, record.status, record.progress, record.model),
                             ("Readme Reader", "running", "Reading README.md", "gemini-x"))
            path = root / "brain" / self.CHILD / ".system_generated" / "logs" / "transcript.jsonl"
            path.write_text("".join(json.dumps(line) + "\n" for line in self.LINES))
            agents.turn_over()  # A child may outlive the reply that started it.
            self.assertTrue(agents.waiting())
            agents.apply(agy.look(agents.waiting(), root))
            record = store.get("agy", self.ROOT, ident)
            self.assertEqual((record.status, record.result, len(record.steps)), ("completed", "marker 4242 found", 2))
            self.assertEqual(record.steps[0]["call"]["rawOutput"], "marker 4242")
            self.assertFalse(agents.waiting())

    def test_asked_calls_are_matched_by_their_text(self):
        with tempfile.TemporaryDirectory() as folder:
            root = self.profile(folder, self.LINES)
            self.assertEqual(agy.children(root, self.ROOT, "random", [("Readme Reader", "Read it")]), [self.CHILD])
            self.assertEqual(agy.children(root, self.ROOT, "random", [("Someone", "Else")]), [])
            self.assertEqual(agy.children(root, "../x", "random", []), [])
            for odd in ("²", "9" * 30):
                self.assertEqual(agy.children(root, self.ROOT, f"{self.ROOT}:{odd}", []), [])

    def test_no_proof_means_no_claim(self):
        for options in ({"planned": ("call-a", "call-b")}, {"launched": "other"}):
            with tempfile.TemporaryDirectory() as folder:
                root = self.profile(folder, self.LINES, **options)
                self.assertEqual(agy.children(root, self.ROOT, self.CALL["toolCallId"], []), [])
        agents, store, ident = self.follow(self.CALL)
        with tempfile.TemporaryDirectory() as folder:
            agents.apply(agy.look(agents.waiting(), Path(folder)))
        self.assertEqual(store.get("agy", self.ROOT, ident).status, "running")
        agents.turn_over()
        self.assertEqual(store.get("agy", self.ROOT, ident).status, "unknown")
        agents, store, ident = self.follow({**self.CALL, "status": "failed", "rawOutput": "No capacity"})
        self.assertEqual((store.get("agy", self.ROOT, ident).status, store.get("agy", self.ROOT, ident).result),
                         ("failed", "No capacity"))

    def test_damaged_and_linked_records(self):
        with tempfile.TemporaryDirectory() as folder:
            root = self.profile(folder, self.LINES)
            db = sqlite3.connect(root / "conversations" / f"{self.ROOT}.db")
            db.execute("UPDATE steps SET step_payload = ? WHERE idx = 2", (b"\xff\xff\xff",))
            db.commit()
            db.close()
            self.assertEqual(agy.children(root, self.ROOT, "random", []), [])
            path = root / "brain" / self.CHILD / ".system_generated" / "logs" / "transcript.jsonl"
            path.write_text('not json\n[]\n{"step_index": "x"}\n')
            self.assertEqual(agy.transcript(root, self.CHILD), [])
            path.unlink()
            path.symlink_to("/etc/hostname")
            self.assertIsNone(agy.transcript(root, self.CHILD))


class StoreTests(unittest.TestCase):
    def report(self, store, **fields):
        return store.apply("claude", "s", {"itemType": "report", "subagentId": "a", **fields})

    def test_times_steps_and_process_end(self):
        store = SubagentStore()
        record = self.report(store, status="running", title="layout_checker", progress="Reading", canStop=True)
        self.assertEqual((record.name, record.progress), ("Layout checker", "Reading"))
        self.assertIsNotNone(record.seconds())
        record = self.report(store, steps=[{"id": str(n), "kind": "text", "text": "x"} for n in range(MAX_STEPS)])
        record = self.report(store, steps=[{"id": "new", "kind": "text", "text": "y"}, {"id": "bad", "kind": "text"}, 5])
        self.assertEqual((len(record.steps), record.dropped, record.steps[-1]["id"]), (MAX_STEPS, 1, "new"))
        store.end_running("claude", "s")
        record = store.get("claude", "s", "a")
        self.assertEqual((record.status, record.can_stop, record.progress), ("interrupted", False, ""))
        self.assertEqual(self.report(store, status="nonsense").status, "interrupted")
        record = self.report(store, status="running")
        self.assertLess(record.seconds(), 1)

    def test_replayed_work_is_never_shown_as_running(self):
        record = self.report(SubagentStore(), status="running", replay=True)
        self.assertEqual((record.status, record.seconds()), ("unknown", None))


if __name__ == "__main__":
    unittest.main()
