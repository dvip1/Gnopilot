"""Codex App Server integration using the user's existing executable and login."""
import asyncio
import json
import time

from .activity import describe
from .agents import mapping, records
from .const import TOOL_OUTPUT_RANGE
from .native_agent import AgentError, NativeAgent, Wire, iso_date, mcp_config, option, prompt_blocks, system_append

MODES = {"default": "CLI default", "read-only": "Read only", "workspace-write": "Workspace write",
         "full-access": "Full access"}
POLICIES = {"read-only": {"type": "readOnly"}, "workspace-write": {"type": "workspaceWrite"},
            "full-access": {"type": "dangerFullAccess"}}
APPROVAL_METHODS = {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}


class CodexAgent(NativeAgent):
    name = "codex"

    def __init__(self, binary):
        super().__init__(binary)
        self.models = {}
        self.model = self.effort = ""
        self.mode = "default"
        self.default_policy = None
        self.default_approval = None
        self.mode_changed = False
        self.auth = "unknown"
        self.streamed = set()
        self.tools = set()
        self.tool_outputs = {}
        self.tool_output_times = {}
        self.interrupt_sent = False
        self.children = {}  # Thread ID of each subagent -> what is known about it.
        self.held = None    # Messages that arrive while a prompt's turn has no ID yet.
        self.early = {}     # Messages of threads not known to be subagents yet.

    async def initialize(self):
        self.wire = await Wire.open([self.binary, "app-server"], None, self.receive)
        init = await self.wire.request("initialize", {"clientInfo": {"name": "gnopilot", "version": "1"},
                                                       "capabilities": {"experimentalApi": True}})
        await self.wire.send({"method": "initialized"})
        await self.check_account()
        return self.capabilities(str(init.get("userAgent", "")).split("/")[-1].split(" ")[0], self.auth,
                                 subagents=True)

    async def check_account(self):
        account = await self.wire.request("account/read", {})
        self.auth = "unauthenticated" if account.get("requiresOpenaiAuth") and not account.get("account") else "authenticated"

    async def check_login(self):
        if self.auth == "unauthenticated":
            await self.check_account()
        if self.auth == "unauthenticated":
            raise AgentError("Sign in using codex login.", -32000)

    async def discover(self):
        if self.models:
            return
        cursor = None
        for _ in range(10):
            page = await self.wire.request("model/list", {"limit": 100, **({"cursor": cursor} if cursor else {})})
            for model in records(page.get("data")):
                key = model.get("model") or model.get("id")
                if isinstance(key, str) and not model.get("hidden"):
                    self.models[key] = model
            cursor = page.get("nextCursor")
            if not cursor:
                break

    def options(self):
        models = {k: str(v.get("displayName") or k) for k, v in self.models.items()}
        if self.model and self.model not in models:
            models[self.model] = self.model
        entry = self.models.get(self.model, {})
        efforts = {e["reasoningEffort"]: e["reasoningEffort"].replace("xhigh", "Extra high").capitalize()
                   for e in records(entry.get("supportedReasoningEfforts")) if isinstance(e.get("reasoningEffort"), str)}
        options = [option("mode", "Mode", self.mode, MODES)]
        if models:
            options.insert(0, option("model", "Model", self.model, models))
        if efforts:
            options.insert(1, option("thought_level", "Thinking", self.effort, efforts))
        return {"configOptions": options}

    async def catalog(self, params):
        await self.check_login()
        await self.discover()
        if not self.model:
            default = next((k for k, v in self.models.items() if v.get("isDefault")), "")
            self.model = default or next(iter(self.models), "")
            self.effort = str(self.models.get(self.model, {}).get("defaultReasoningEffort") or "")
        return self.options()

    async def usage(self, params):
        await self.check_login()
        result = await self.wire.request("account/rateLimits/read")
        limits = mapping(result.get("rateLimits"))
        lines = []
        for key in ("primary", "secondary"):
            window = mapping(limits.get(key))
            used = window.get("usedPercent")
            if isinstance(used, (int, float)) and 0 <= used <= 100:
                minutes = window.get("windowDurationMins")
                label = (f"{minutes // 60}h limit" if isinstance(minutes, int) and minutes % 60 == 0
                         else f"{minutes}m limit" if isinstance(minutes, int) else key.capitalize())
                lines.append(f"{label}: {round(100 - used)}% remaining")
        return lines

    async def list_sessions(self, params):
        request = {"limit": 100, "currentAccountOnly": True}
        if params.get("cursor"):
            request["cursor"] = params["cursor"]
        result = await self.wire.request("thread/list", request)
        return {"sessions": [{"sessionId": row["id"], "cwd": row.get("cwd", ""),
                              "title": row.get("name") or row.get("preview") or "Conversation",
                              "updatedAt": iso_date(row.get("updatedAt"))}
                             for row in records(result.get("data")) if row.get("id")],
                "nextCursor": result.get("nextCursor")}

    async def open_session(self, params, resume=False):
        await self.check_login()
        await self.discover()
        request = {"cwd": params["cwd"]}
        if append := system_append(params):
            request["developerInstructions"] = append
        if servers := mcp_config(params):
            request["config"] = {f"mcp_servers.{name}": cfg for name, cfg in servers.items()}
        if resume:
            request["threadId"] = params["sessionId"]
            request["excludeTurns"] = True
        result = await self.wire.request("thread/resume" if resume else "thread/start", request)
        thread = mapping(result.get("thread"))
        self.session = thread.get("id")
        self.children.clear()
        self.early.clear()
        if not self.session:
            raise AgentError("Codex did not return a conversation ID.")
        self.model = str(result.get("model") or "")
        self.effort = str(result.get("reasoningEffort") or "")
        self.mode = "default"
        self.default_policy = result.get("sandbox")
        self.default_approval = result.get("approvalPolicy")
        self.mode_changed = False
        if resume:
            await self.replay(thread)
        if thread.get("name") or thread.get("preview"):
            self.update("session_info_update", title=thread.get("name") or thread.get("preview"))
        return {"sessionId": self.session, **self.options()}

    def emit_subagent(self, item, *, replay=False, parent=""):
        """Translate verified Codex collabAgentToolCall / subAgentActivity items without polluting parent chat.

        `parent` is the subagent that sent the item, when it was not the conversation's own agent."""
        if not self.session:
            return
        kind = item.get("type")
        nested = {"parentSubagentId": parent} if parent else {}
        if kind == "collabAgentToolCall":
            sender = item.get("senderThreadId")
            if isinstance(sender, str) and sender and sender != (parent or self.session):
                return
            tool = str(item.get("tool") or "")
            call_id = str(item.get("id") or "")
            call_status = str(item.get("status") or "")
            receivers = [r for r in (item.get("receiverThreadIds") or []) if isinstance(r, str) and r]
            states = mapping(item.get("agentsStates"))
            prompt = item.get("prompt") if isinstance(item.get("prompt"), str) else ""
            model = item.get("model") if isinstance(item.get("model"), str) else ""
            targets = list(dict.fromkeys([*receivers, *(k for k in states if isinstance(k, str) and k)]))
            if not targets:
                if tool == "spawnAgent" and call_id:
                    self.update(
                        "subagent_update",
                        provider="codex",
                        parentSessionId=self.session,
                        subagentId=f"pending:{call_id}",
                        callId=call_id,
                        itemType="collabAgentToolCall",
                        tool=tool,
                        callStatus=call_status,
                        agentStatus="",
                        prompt=prompt[:4000],
                        model=model[:120],
                        message="",
                        replay=bool(replay),
                        **nested,
                    )
                return
            for child_id in targets:
                if child_id == self.session:
                    continue  # A subagent may write to the agent that started it.
                agent_state = mapping(states.get(child_id))
                agent_status = agent_state.get("status") if isinstance(agent_state.get("status"), str) else ""
                message = agent_state.get("message") if isinstance(agent_state.get("message"), str) else ""
                self.update(
                    "subagent_update",
                    provider="codex",
                    parentSessionId=self.session,
                    subagentId=child_id,
                    callId=call_id,
                    itemType="collabAgentToolCall",
                    tool=tool,
                    callStatus=call_status,
                    agentStatus=agent_status,
                    prompt=prompt[:4000],
                    model=model[:120],
                    message=message[:8000],
                    replay=bool(replay),
                    **nested,
                )
                self.follow_child(child_id, replay=replay)
        elif kind == "subAgentActivity":
            agent_id = item.get("agentThreadId")
            if not isinstance(agent_id, str) or not agent_id or agent_id == self.session:
                return
            self.update(
                "subagent_update",
                provider="codex",
                parentSessionId=self.session,
                subagentId=agent_id,
                callId=str(item.get("id") or ""),
                itemType="subAgentActivity",
                activityKind=str(item.get("kind") or ""),
                agentPath=str(item.get("agentPath") or "")[:160],
                model=str(item.get("model") or "")[:120],
                replay=bool(replay),
                **nested,
            )
            self.follow_child(agent_id, title=str(item.get("agentPath") or "").rsplit("/", 1)[-1], replay=replay)

    def follow_child(self, thread, title="", replay=False):
        """From now on, show what this subagent's own thread reports."""
        if thread not in self.children:
            self.children[thread] = {"turn": None, "active": False, "title": title}
            if replay:
                self.subagent(thread, hasMore=True, replay=True)
            for method, params in self.early.pop(thread, ()):
                self.child_message(thread, method, params)
        elif title:
            self.children[thread]["title"] = title

    def child_message(self, thread, method, params):
        """One notification of a subagent's own thread."""
        child, item = self.children[thread], mapping(params.get("item"))
        if method == "turn/started":
            child.update(turn=mapping(params.get("turn")).get("id"), active=True)
            self.subagent(thread, status="running", canStop=True)
        elif method == "turn/completed":
            turn = mapping(params.get("turn"))
            child["active"] = False
            status = {"completed": "completed", "interrupted": "interrupted", "failed": "failed"}.get(turn.get("status"))
            if status:
                error = mapping(turn.get("error")).get("message")
                self.subagent(thread, status=status, canStop=False,
                              message=str(error)[:8000] if status == "failed" and error else "")
        elif method == "thread/tokenUsage/updated":
            total = mapping(mapping(params.get("tokenUsage")).get("total")).get("totalTokens")
            if isinstance(total, int):
                self.subagent(thread, tokens=total)
        elif method in ("item/started", "item/completed"):
            if item.get("type") in ("collabAgentToolCall", "subAgentActivity"):
                self.emit_subagent(item, parent=thread)
            else:
                self.child_item(thread, item, method.endswith("completed"))

    def child_item(self, thread, item, complete, replay=False):
        kind, ident = item.get("type"), item.get("id")
        extra = {"replay": True} if replay else {}
        if kind == "agentMessage":
            text = item.get("text")
            if complete and isinstance(text, str) and text.strip() and ident:
                # The last message is the result; earlier ones only say what comes next.
                final = item.get("phase") in (None, "final_answer")
                self.subagent(thread, steps=[{"id": str(ident), "kind": "text", "text": text[:8000]}],
                              **({"message": text[:8000]} if final else {}), **extra)
        elif kind not in ("userMessage", "hookPrompt", "reasoning", "plan", "contextCompaction", "sleep", None) and ident:
            title, status, fields = self.describe_item(item, complete)
            output = item.get("aggregatedOutput") or item.get("result") or item.get("error")
            call = {"toolCallId": str(ident), "title": title[:2000], "status": status, "kind": fields["kind"],
                    "rawInput": fields["raw"] if len(str(fields["raw"])) <= 8000 else None,
                    "locations": fields["locations"] or None}
            if output:
                call["rawOutput"] = (output if isinstance(output, str) else json.dumps(output))[:8000]
            self.subagent(thread, steps=[{"id": str(ident), "kind": "tool", "call": call}],
                          **({} if complete else {"progress": describe(call)[1]}), **extra)

    async def stop_subagent(self, ident):
        child = self.children.get(ident)
        if child and child["active"] and child["turn"]:
            await self.wire.request("turn/interrupt", {"threadId": ident, "turnId": child["turn"]})

    async def read_subagent(self, ident):
        if ident not in self.children:
            return
        try:
            page = await self.wire.request("thread/items/list", {"threadId": ident, "limit": 100, "sortDirection": "desc"})
            items = [mapping(entry.get("item")) for entry in reversed(records(page.get("data")))]
        except AgentError:
            old = await self.wire.request("thread/read", {"threadId": ident, "includeTurns": True})
            items = [item for turn in records(mapping(old.get("thread")).get("turns"))
                     for item in records(turn.get("items"))]
        for item in items:
            self.child_item(ident, item, True, replay=True)
        self.subagent(ident, hasMore=False, replay=True)

    def replay_item(self, item):
        if item.get("type") == "userMessage":
            self.text("\n".join(str(x.get("text", "")) for x in records(item.get("content"))
                                if x.get("type") == "text"), "user_message_chunk")
        elif item.get("type") == "agentMessage":
            self.text(item.get("text", ""), new=True)
        elif item.get("type") in ("collabAgentToolCall", "subAgentActivity"):
            self.emit_subagent(item, replay=True)

    async def replay(self, thread):
        # Modern app servers paginate history; older releases may return all turns at resume.
        if thread.get("turns"):
            for turn in records(thread["turns"]):
                for item in records(turn.get("items")):
                    self.replay_item(item)
            return
        cursor = None
        seen = set()
        while True:
            request = {"threadId": self.session, "limit": 25, "sortDirection": "asc"}
            if cursor:
                request["cursor"] = cursor
            try:
                page = await self.wire.request("thread/items/list", request)
            except AgentError:
                if cursor:
                    raise
                old = await self.wire.request("thread/read", {"threadId": self.session, "includeTurns": True})
                for turn in records(mapping(old.get("thread")).get("turns")):
                    for item in records(turn.get("items")):
                        self.replay_item(item)
                return
            for entry in records(page.get("data")):
                self.replay_item(mapping(entry.get("item")))
            cursor = page.get("nextCursor")
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                return
            seen.add(cursor)
            await asyncio.sleep(0.01)

    async def close_session(self):
        if self.session and self.prompt_id is None:
            session = self.session
            self.rest()
            self.cancel_approvals(background=True)
            self.session = None
            try:
                await self.wire.request("thread/unsubscribe", {"threadId": session})
            except AgentError:
                pass

    async def configure(self, params):
        key = params.get("configId", "model")
        value = params.get("value", params.get("modelId"))
        choices = {o["id"]: {v["value"] for v in o["options"]} for o in self.options()["configOptions"]}
        if value not in choices.get(key, ()):
            raise AgentError("Unsupported Codex setting.")
        if key == "model":
            self.model = value
            self.effort = str(self.models.get(value, {}).get("defaultReasoningEffort") or "")
        elif key == "thought_level":
            self.effort = value
        elif key == "mode":
            self.mode = value
            self.mode_changed = True
        return self.options()

    async def prompt(self, params):
        await self.quiet.wait()
        if self.cancelled:
            self.finish()
            return
        self.turn = None
        self.interrupt_sent = False
        self.streamed.clear()
        self.tools.clear()
        self.tool_outputs.clear()
        self.tool_output_times.clear()
        inputs = []
        for block in prompt_blocks(params.get("prompt")):
            if block["type"] == "image":
                inputs.append({"type": "image", "url": f"data:{block['mimeType']};base64,{block['data']}"})
            else:
                inputs.append({"type": "text", "text": block["text"]})
        request = {"threadId": self.session, "input": inputs}
        if self.model:
            request["model"] = self.model
        if self.effort:
            request["effort"] = self.effort
        if self.mode in POLICIES:
            policy = POLICIES[self.mode]
            if mapping(self.default_policy).get("type") == policy["type"]:
                policy = self.default_policy
            request.update(sandboxPolicy=policy,
                           approvalPolicy="never" if self.mode == "full-access" else "on-request")
        elif self.mode_changed and self.default_policy and self.default_approval:
            request.update(sandboxPolicy=self.default_policy, approvalPolicy=self.default_approval)
        self.held = []
        try:
            result = await self.wire.request("turn/start", request)
            self.turn = mapping(result.get("turn")).get("id")
        finally:
            held, self.held = self.held, None
            for message in held:
                self.receive(message)
        if self.prompt_id is not None:
            if self.cancelled:
                await self.cancel()

    async def cancel(self):
        if self.turn and (self.prompt_id is not None or self.waking) and not self.interrupt_sent:
            self.interrupt_sent = True
            try:
                await self.wire.request("turn/interrupt", {"threadId": self.session, "turnId": self.turn})
            except AgentError:
                if self.prompt_id is not None:
                    raise Disconnected from None

    async def approval(self, message):
        params = mapping(message.get("params"))
        method = message.get("method")
        thread = params.get("threadId")
        for _ in range(50):
            if thread == self.session or thread in self.children or self.disconnected.is_set():
                break
            await asyncio.sleep(.1)  # Its parent may name a new subagent a moment later.
        child = self.children.get(thread)
        if child is None and (params.get("threadId") != self.session or (self.prompt_id is None and not self.waking)):
            allowed = False
        else:
            call = {"toolCallId": str(params.get("itemId", message["id"])),
                    "title": "Run command" if params.get("command") else "Approve file change",
                    "rawInput": {k: params[k] for k in ("command", "cwd", "reason") if k in params}}
            if child:
                call["subagent"] = child["title"].replace("_", " ").strip() or "A subagent"
                call["subagentId"] = thread
            allowed = await self.approve(call, background=bool(child and (child["active"] or child["turn"] is None)))
        await self.wire.send({"id": message["id"], "result": {"decision": "accept" if allowed else "decline"}})

    def item(self, item, complete):
        kind, ident = item.get("type"), item.get("id")
        if kind in ("agentMessage", "reasoning", "plan"):
            if complete and ident not in self.streamed:
                text = item.get("text") or "\n".join(item.get("summary") or [])
                self.text(text, "agent_thought_chunk" if kind == "reasoning" else "agent_message_chunk", new=True)
            return
        if kind in ("userMessage", "hookPrompt"):
            return
        title, status, fields = self.describe_item(item, complete)
        initial = ident not in self.tools
        self.tools.add(ident)
        self.tool(ident, title, status, initial=initial,
                  output=item.get("aggregatedOutput") or self.tool_outputs.get(ident) or item.get("result") or item.get("error"),
                  **fields)
        if complete:
            self.tool_outputs.pop(ident, None)
            self.tool_output_times.pop(ident, None)

    @staticmethod
    def describe_item(item, complete):
        """(title, status, input and kind) of one Codex action, in ACP's terms."""
        kind = item.get("type")
        title = str(item.get("command") or item.get("tool") or
                    {"fileChange": "File changes", "webSearch": "Web search"}.get(kind, kind or "Tool"))
        status = "failed" if item.get("status") in ("failed", "declined", "error") else "completed" if complete else "in_progress"
        raw = item.get("arguments") or item.get("changes")
        tool_kind = None
        locations = []
        if kind == "commandExecution":
            raw = {key: item[key] for key in ("cwd", "command", "exitCode") if key in item}
            tool_kind = "execute"
        elif kind == "fileChange":
            tool_kind = "edit"
            locations = [{"path": change["path"]} for change in records(item.get("changes"))[:2]
                         if isinstance(change.get("path"), str)]
        elif kind == "webSearch":
            raw = {"query": item["query"]} if isinstance(item.get("query"), str) else None
            tool_kind = "fetch"
        return title, status, {"raw": raw, "kind": tool_kind, "locations": locations}

    def receive(self, message):
        if message.get("_disconnected"):
            self.disconnected.set()
            return
        method, params = message.get("method"), mapping(message.get("params"))
        if "id" in message:
            if method in APPROVAL_METHODS:
                self.launch(self.approval(message))
            else:
                # Unsupported server requests must receive a response, never auto-approve.
                self.launch(self.wire.send({"id": message["id"], "error": {
                    "code": -32601, "message": "Operation not supported by this client."}}))
            return
        thread = params.get("threadId")
        if self.session and isinstance(thread, str) and thread != self.session:
            if thread in self.children:
                self.child_message(thread, method, params)
            elif method in ("turn/started", "item/started", "item/completed", "turn/completed") and (
                    thread in self.early or len(self.early) < 16):
                # A subagent can start working before its parent's item names it.
                waiting = self.early.setdefault(thread, [])
                if len(waiting) < 64:
                    waiting.append((method, params))
            return
        if not self.session or thread != self.session:
            return
        if self.held is not None:
            self.held.append(message)  # Only the answer to turn/start tells which turn is the prompt's.
            return
        item = mapping(params.get("item"))
        if method in ("item/started", "item/completed") and item.get("type") in (
                "collabAgentToolCall", "subAgentActivity"):
            # Child activity can outlive the prompt. Only accept parent-scoped activity here.
            self.emit_subagent(item)
            return
        if method == "turn/started" and self.prompt_id is None:
            self.wake()  # A subagent that finished later gave the parent agent more to do.
            self.turn, self.interrupt_sent = None, False
        if self.prompt_id is None and not self.waking:
            return
        turn = params.get("turnId")
        if self.turn and turn and turn != self.turn:
            return
        if method == "turn/started":
            self.turn = self.turn or mapping(params.get("turn")).get("id")
        elif method in ("item/agentMessage/delta", "item/reasoning/summaryTextDelta", "item/reasoning/textDelta", "item/plan/delta"):
            new = params.get("itemId") not in self.streamed
            self.streamed.add(params.get("itemId"))
            self.text(params.get("delta"), "agent_thought_chunk" if "reasoning" in method else "agent_message_chunk",
                      new=new)
        elif method == "item/commandExecution/outputDelta":
            ident, delta = params.get("itemId"), params.get("delta")
            if ident in self.tools and isinstance(delta, str):
                previous = self.tool_outputs.get(ident, "")
                output = (previous + delta)[:TOOL_OUTPUT_RANGE[1]]
                if output != previous:
                    self.tool_outputs[ident] = output
                    now = time.monotonic()
                    if now - self.tool_output_times.get(ident, 0) >= 0.2:
                        self.tool_output_times[ident] = now
                        self.tool(ident, output=output)
        elif method in ("item/started", "item/completed"):
            self.item(item, method.endswith("completed"))
        elif method == "turn/completed":
            finished = mapping(params.get("turn"))
            if self.turn and finished.get("id") != self.turn:
                return
            status = finished.get("status")
            if status == "interrupted":
                self.cancelled = True
            if self.waking:
                self.turn = None
                self.rest()
                return
            failed = AgentError("Codex could not complete the turn.") if status == "failed" and not self.cancelled else None
            self.finish(failed)
