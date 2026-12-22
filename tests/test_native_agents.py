"""Exercise the native protocol translation with deterministic local CLI fixtures."""
import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from gnopilot.agents import DRIVERS, Status
from gnopilot.antigravity import normalize_tool, quota_lines

FAKE = r'''#!/usr/bin/python3
import json, os, pathlib, sys
kind = pathlib.Path(sys.argv[0]).name
session = "00000000-0000-4000-8000-000000000001"
if "--version" in sys.argv:
    print("2.1.353")
    sys.exit()
if sys.argv[1:3] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "projectsDirectory": os.environ["CLAUDE_CONFIG_DIR"] + "/projects"}))
    sys.exit()

def emit(**message):
    print(json.dumps(message), flush=True)

def ctrl(ident, result=None):
    emit(type="control_response", response={"request_id": ident, "subtype": "success", "response": result or {}})

def notify(method, **params):
    emit(method=method, params={"threadId": session, **params})

def codex_tool(ident, **item):
    for state, method in (("inProgress", "item/started"), ("completed", "item/completed")):
        notify(method, turnId="turn", item={"id":ident, "status":state, **item})

def complete():
    codex_tool("run", type="commandExecution", command="echo hello", cwd="/", aggregatedOutput="hello", exitCode=0)
    codex_tool("change", type="fileChange", changes=[{"path":"/x/a.py","kind":{"type":"update"},"diff":""}])
    codex_tool("web", type="webSearch", query="gnome")
    notify("item/agentMessage/delta", turnId="turn", itemId="text", delta="native answer")
    notify("item/completed", turnId="turn", item={"type":"agentMessage","id":"text","text":"native answer"})
    notify("turn/completed", turn={"id":"turn","status":"completed"})

waiting = False
for line in sys.stdin:
    msg = json.loads(line)
    method, ident = msg.get("method"), msg.get("id")
    params = msg.get("params", {})
    if kind == "codex":
        if method is None and ident == "approval":
            assert msg["result"]["decision"] in ("accept", "decline")
            complete()
        elif method == "initialize":
            emit(id=ident, result={"userAgent":"codex/1.0"})
        elif method == "account/read":
            emit(id=ident, result={"account":{"type":"chatgpt"}, "requiresOpenaiAuth":True})
        elif method == "model/list":
            emit(id=ident, result={"data":[{"model":"test","displayName":"Test model","isDefault":True,
                 "defaultReasoningEffort":"medium","supportedReasoningEfforts":[{"reasoningEffort":"medium"},{"reasoningEffort":"high"}]}]})
        elif method in ("thread/start", "thread/resume"):
            thread = {"id":session, "turns":[]}
            if method == "thread/resume":
                assert params["excludeTurns"]
            emit(id=ident, result={"thread":thread,"model":"test","reasoningEffort":"medium",
                                  "sandbox":{"type":"workspaceWrite"},"approvalPolicy":"on-request"})
        elif method == "thread/items/list":
            if params.get("cursor"):
                emit(id=ident,result={"data":[{"item":{"type":"agentMessage","text":"native answer"}}]})
            else:
                emit(id=ident,result={"data":[{"item":{"type":"userMessage","content":[{"type":"text","text":"hello"}]}}],"nextCursor":"second"})
        elif method == "thread/list":
            emit(id=ident, result={"data":[{"id":session,"cwd":os.getcwd(),"name":"Native chat","updatedAt":1}]})
        elif method == "turn/start":
            assert params["effort"] == "high"
            emit(id=ident, result={"turn":{"id":"turn"}})
            notify("turn/started", turn={"id":"turn"})
            if params["input"][0]["text"] == "cancel":
                waiting = True
            else:
                emit(id="approval",method="item/commandExecution/requestApproval",
                     params={"threadId":session,"turnId":"turn","itemId":"tool","command":"echo hello"})
        elif method == "turn/interrupt":
            assert waiting
            emit(id=ident, result={})
            notify("turn/completed",turn={"id":"turn","status":"interrupted"})
        elif method == "account/rateLimits/read":
            emit(id=ident,result={"rateLimits":{"primary":{"usedPercent":20,"windowDurationMins":300}}})
        elif method == "thread/unsubscribe":
            emit(id=ident,result={})
    else:
        if msg.get("type") == "control_request":
            req, ident = msg["request"], msg["request_id"]
            subtype = req["subtype"]
            if subtype == "initialize":
                ctrl(ident,{"models":[{"value":"test","displayName":"Test model","supportedEffortLevels":["low","high"]}]})
            elif subtype in ("set_model","set_permission_mode"):
                ctrl(ident)
            elif subtype == "interrupt":
                ctrl(ident)
                emit(type="result",subtype="success")
            elif subtype == "get_usage":
                ctrl(ident,{"rate_limits":{"seven_day":{"utilization":25}}})
        elif msg.get("type") == "user":
            assert "--effort" in sys.argv and sys.argv[sys.argv.index("--effort")+1]=="high"
            session = msg["session_id"]
            if msg["message"]["content"][0]["text"] == "cancel":
                continue
            emit(type="control_request",request_id="approval",request={"subtype":"can_use_tool",
                 "tool_name":"Bash","tool_use_id":"tool","input":{"command":"echo hello"}})
        elif msg.get("type") == "control_response":
            assert msg["response"]["response"]["behavior"] in ("allow","deny")
            for ident, name, given in (("run","Bash",{"command":"echo hello"}), ("read","Read",{"file_path":"/x/a.py"}),
                                       ("change","Edit",{"file_path":"/x/a.py"}), ("web","WebSearch",{"query":"gnome"}),
                                       ("other","TodoWrite",{"kind":"x"})):
                emit(type="assistant",message={"content":[{"type":"tool_use","id":ident,"name":name,"input":given}]})
                emit(type="user",message={"content":[{"type":"tool_result","tool_use_id":ident,"content":"hello"}]})
            emit(type="stream_event", event={"type":"message_start"})
            emit(type="stream_event", event={"type":"content_block_delta","delta":{"type":"text_delta","text":"native answer"}})
            emit(type="assistant",message={"content":[{"type":"text","text":"native answer"}]})
            root = pathlib.Path(os.environ["CLAUDE_CONFIG_DIR"])/"projects"/"fixture"
            root.mkdir(parents=True,exist_ok=True)
            with (root/(session+".jsonl")).open("w") as file:
                for role,text in (("user","hello"),("assistant","native answer")):
                    file.write(json.dumps({"type":role,"uuid":role,"cwd":os.getcwd(),"sessionId":session,
                                           "message":{"role":role,"content":text}})+"\n")
            emit(type="result",subtype="success")
'''


class Bridge:
    def __init__(self, agent, directory):
        binary = Path(directory) / agent
        binary.write_text(FAKE)
        binary.chmod(0o700)
        driver = DRIVERS[agent]
        with patch.dict(os.environ, {f"GNOPILOT_{agent.upper()}_PATH": str(binary),
                                     "CLAUDE_CONFIG_DIR": directory}):
            self.proc = subprocess.Popen(driver.resolve(), cwd=directory, env=driver.environment(),
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.messages = queue.Queue()
        self.serial = 0

        def read():
            for line in self.proc.stdout:
                self.messages.put(json.loads(line))
            self.messages.put(None)
        threading.Thread(target=read, daemon=True).start()

    def send(self, **message):
        self.proc.stdin.write((json.dumps({"jsonrpc": "2.0", **message}) + "\n").encode())
        self.proc.stdin.flush()

    def call(self, method, **params):
        self.serial += 1
        ident = self.serial
        self.send(id=ident, method=method, params=params)
        return self.wait(ident)

    def wait(self, ident):
        updates = []
        while True:
            msg = self.messages.get(timeout=6)
            if msg is None:
                raise AssertionError("Native adapter disconnected")
            if msg.get("id") == ident:
                if "error" in msg:
                    raise AssertionError(msg["error"])
                return msg["result"], updates
            if msg.get("method") == "session/request_permission":
                self.send(id=msg["id"], result={"outcome":{"outcome":"selected","optionId":"deny"}})
            elif msg.get("method") == "session/update":
                updates.append(msg["params"]["update"])

    def close(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdout.close()
        self.proc.stderr.close()


class NativeAgents(unittest.TestCase):
    def test_native_contract(self):
        for agent in ("codex", "claude"):
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as directory:
                bridge = Bridge(agent, directory)
                try:
                    init, _ = bridge.call("initialize")
                    status = Status()
                    status.initialize(init)
                    self.assertTrue(status.can_catalog)
                    self.assertEqual(status.auth, "authenticated")
                    catalog, _ = bridge.call("session/catalog", cwd=directory)
                    self.assertTrue(catalog["configOptions"])
                    opened, _ = bridge.call("session/new", cwd=directory, mcpServers=[])
                    sid = opened["sessionId"]
                    bridge.call("session/set_config_option", sessionId=sid, configId="thought_level", value="high")
                    result, updates = bridge.call("session/prompt", sessionId=sid, prompt=[{"type":"text","text":"hello"}])
                    self.assertEqual(result["stopReason"], "end_turn")
                    self.assertEqual([u["content"]["text"] for u in updates if u["sessionUpdate"] == "agent_message_chunk"],
                                     ["native answer"])
                    # Each tool call names its kind, and reporting one never ends the connection.
                    started = {u["toolCallId"]: u for u in updates if u["sessionUpdate"] == "tool_call"}
                    done = {u["toolCallId"] for u in updates if u["sessionUpdate"] == "tool_call_update"
                            and u["status"] == "completed"}
                    kinds = {"run": "execute", "change": "edit", "web": "fetch"}
                    if agent == "claude":
                        kinds.update(read="read", other=None)
                    self.assertEqual({ident: u.get("kind") for ident, u in started.items()}, kinds)
                    self.assertEqual(done, set(kinds))
                    self.assertEqual(started["change"]["locations"], [{"path": "/x/a.py"}])
                    self.assertEqual(started["web"]["rawInput"], {"query": "gnome"})
                    usage, _ = bridge.call("session/usage", cwd=directory)
                    self.assertIn("80% remaining" if agent == "codex" else "75% remaining", usage["lines"][0])
                    result, _ = bridge.call("session/list")
                    self.assertIn(sid, [r["sessionId"] for r in result["sessions"]])
                    bridge.call("session/close", sessionId=sid)
                    _, replay = bridge.call("session/load", sessionId=sid, cwd=directory, mcpServers=[])
                    self.assertIn("native answer", [u["content"]["text"] for u in replay
                                                   if u["sessionUpdate"] == "agent_message_chunk"])
                    bridge.call("session/set_config_option", sessionId=sid, configId="thought_level", value="high")
                    bridge.serial += 1
                    bridge.send(id=bridge.serial, method="session/prompt", params={"sessionId":sid,
                                "prompt":[{"type":"text","text":"cancel"}]})
                    bridge.send(method="session/cancel", params={"sessionId":sid})
                    result, _ = bridge.wait(bridge.serial)
                    self.assertEqual(result["stopReason"], "cancelled")
                finally:
                    bridge.close()

    def test_messages_do_not_run_into_each_other(self):
        from gnopilot.claude_agent import ClaudeAgent
        from gnopilot.codex_agent import CodexAgent

        def said(agent):
            out = []
            agent.session, agent.prompt_id, agent.turn = "s", 1, "turn"
            agent.update = lambda kind, /, **fields: out.append(fields["content"]["text"])
            return out
        claude = ClaudeAgent("claude")
        out = said(claude)
        for text in ("One.", "Two."):
            claude.receive({"type": "stream_event", "event": {"type": "message_start"}})
            for part in (text[:2], text[2:]):
                claude.receive({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                "delta": {"type": "text_delta", "text": part}}})
            claude.receive({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
        self.assertEqual("".join(out), "One.\n\nTwo.")
        codex = CodexAgent("codex")
        out = said(codex)
        for item in ("a", "b"):
            for part in ("Hel", "lo."):
                codex.receive({"method": "item/agentMessage/delta",
                               "params": {"threadId": "s", "turnId": "turn", "itemId": item, "delta": part}})
        self.assertEqual("".join(out), "Hello.\n\nHello.")
        out.clear()
        # A reopened chat: a question starts afresh, and the replies after it stay apart.
        codex.replay_item({"type": "userMessage", "content": [{"type": "text", "text": "Hi"}]})
        codex.replay_item({"type": "agentMessage", "text": "One."})
        codex.replay_item({"type": "agentMessage", "text": "Two."})
        self.assertEqual(out, ["Hi", "One.", "\n\nTwo."])

    def test_gy_unsupported_thinking_and_tool_details(self):
        status = Status(antigravity=True)
        status.configure({"configOptions":[{"id":"model","currentValue":"gemini","options":[{"value":"gemini"}]},
                                           {"id":"thought_level","currentValue":"","options":[{"value":"high"}]}]})
        self.assertEqual(status.thought_levels, {})
        command = normalize_tool({"title":"Run run_command","rawInput":{"CommandLine":"git status"}})
        self.assertEqual(command["title"], "git status")
        approval = normalize_tool({"title":"Run command"}, command, approval=True)
        self.assertEqual(approval["rawInput"]["command"], "git status")
        self.assertEqual(quota_lines({"command":{"data":{"groups":[{"buckets":[{"name":"Gemini",
                         "remaining_fraction":0.25}]}]}}}), ["Gemini: 25% remaining"])


if __name__ == "__main__":
    unittest.main()
