"""Native Claude Code stream-JSON transport (the protocol used by its Agent SDK)."""
import asyncio
from datetime import datetime
import json
import os
import re
from pathlib import Path
import tempfile
import uuid

from .agents import mapping, records
from .claude_subagents import STATUS, TOOLS, ClaudeSubagents, report_text, saved_agents, saved_messages
from .const import AGENT_TIMEOUT, MAX_LINE, CHATS_LISTED
from .native_agent import AgentError, Disconnected, NativeAgent, Wire, iso_date, mcp_config, option, prompt_blocks, system_append

# What each built-in tool does, in ACP's terms.
TOOL_KINDS = {"Read": "read", "NotebookRead": "read", "Grep": "search", "Glob": "search", "LS": "search",
              "Edit": "edit", "Write": "edit", "MultiEdit": "edit", "NotebookEdit": "edit",
              "Bash": "execute", "WebFetch": "fetch", "WebSearch": "fetch"}
STALE_RESULT = 3  # Seconds a queued prompt has to start its own turn, less than the app waits after Stop.
MODES = {"default": "Ask before changes", "acceptEdits": "Auto-accept edits", "plan": "Plan only"}


def unix_time(text):
    try:
        return datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError):
        return 0


def transcript_entries(path):
    try:
        with path.open("rb") as stream:
            while line := stream.readline(MAX_LINE + 1):
                if len(line) > MAX_LINE:
                    break
                try:
                    entry = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(entry, dict) and not entry.get("isSidechain") and not entry.get("isMeta"):
                    yield entry
    except OSError:
        return


def session_metadata(path):
    for i, entry in enumerate(transcript_entries(path)):
        if i >= 200:
            break
        if entry.get("type") != "user" or not entry.get("cwd"):
            continue
        content = mapping(entry.get("message")).get("content")
        title = content if isinstance(content, str) else next(
            (block.get("text", "") for block in records(content) if block.get("type") == "text"), "")
        if title:
            try:
                return {"sessionId": path.stem, "cwd": entry["cwd"], "title": title.strip()[:200],
                        "updatedAt": iso_date(path.stat().st_mtime)}
            except OSError:
                return None
    return None


class ClaudeAgent(NativeAgent):
    name = "claude"

    def __init__(self, binary):
        super().__init__(binary)
        self.auth = "unknown"
        self.version = ""
        self.models = {}
        self.model = self.effort = ""
        self.mode = "default"
        self.projects = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
        self.session_params = {}
        self.persisted = False
        self.restart = False
        self.mcp_file = None
        self.partial = {}
        self.tools = set()
        self.commands = []
        self.prompt_sent = False
        self.interrupt_sent = False
        self.children = ClaudeSubagents(self.subagent, TOOL_KINDS)
        self.stale = False  # Another turn ended while the prompt was waiting.
        self.heard = 0  # Counts the parent agent's own messages.

    async def check_account(self):
        proc = await asyncio.create_subprocess_exec(self.binary, "auth", "status", "--json",
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            raw, _ = await asyncio.wait_for(proc.communicate(), AGENT_TIMEOUT)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise Disconnected from None
        try:
            state = json.loads(raw)
        except ValueError:
            raise AgentError("Could not check Claude Code sign-in.") from None
        self.auth = "authenticated" if state.get("loggedIn") else "unauthenticated"
        if isinstance(state.get("projectsDirectory"), str):
            self.projects = Path(state["projectsDirectory"])

    async def initialize(self):
        await self.check_account()
        proc = await asyncio.create_subprocess_exec(self.binary, "--version", stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL)
        try:
            raw, _ = await asyncio.wait_for(proc.communicate(), 10)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise Disconnected from None
        self.version = raw.decode(errors="replace").split(" ")[0].strip()
        return self.capabilities(self.version, self.auth, subagents=True)

    async def check_login(self):
        if self.auth != "authenticated":
            await self.check_account()
        if self.auth != "authenticated":
            raise AgentError("Sign in using claude auth login.", -32000)

    def files(self):
        # Only read the provider's native conversation transcripts; never read credentials.
        return [path for path in self.projects.glob("*/*.jsonl") if path.is_file() and not path.is_symlink()]

    def transcript(self, session_id):
        try:
            if str(uuid.UUID(session_id)) != session_id:
                return None
        except (ValueError, TypeError, AttributeError):
            return None
        return next((path for path in self.files() if path.stem == session_id), None)

    async def list_sessions(self, params):
        def collect():
            def mtime(path):
                try:
                    return path.stat().st_mtime
                except OSError:
                    return 0
            rows = []
            for path in sorted(self.files(), key=mtime, reverse=True)[:CHATS_LISTED * 2]:
                if row := session_metadata(path):
                    rows.append(row)
                    if len(rows) == CHATS_LISTED:
                        break
            return rows
        return {"sessions": await asyncio.to_thread(collect)}

    def options(self):
        models = {k: str(v.get("displayName") or k) for k, v in self.models.items()}
        if self.model and self.model not in models:
            models[self.model] = self.model
        data = self.models.get(self.model, {})
        efforts = {x: x.replace("xhigh", "Extra high").capitalize()
                   for x in data.get("supportedEffortLevels", []) if isinstance(x, str)}
        choices = [option("mode", "Mode", self.mode, MODES)]
        if models:
            choices.insert(0, option("model", "Model", self.model, models))
        if efforts:
            choices.insert(1, option("thought_level", "Thinking", self.effort or "default",
                                     {"default": "CLI default", **efforts}))
        return {"configOptions": choices}

    async def open_wire(self, params, *, probe=False, resume=False):
        if self.wire:
            await self.wire.close()
            self.wire = None
            for ident in self.children.running():  # They ran inside the process that just ended.
                self.children.report(ident, status="interrupted")
            self.rest()
        if self.mcp_file:
            self.mcp_file.cleanup()
            self.mcp_file = None
        argv = [self.binary, "--print", "--input-format", "stream-json", "--output-format", "stream-json",
                "--verbose", "--include-partial-messages", "--permission-prompt-tool", "stdio",
                "--setting-sources", "user,project,local"]
        if probe:
            argv += ["--no-session-persistence", "--settings", '{"disableAllHooks":true}',
                     "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
        else:
            argv += ["--resume" if resume else "--session-id", self.session]
            if self.model:
                argv += ["--model", self.model]
            if self.effort:
                argv += ["--effort", self.effort]
            argv += ["--permission-mode", self.mode]
            if append := system_append(params):
                argv += ["--append-system-prompt", append]
            if servers := mcp_config(params):
                # The local display bridge has a session secret; keep it out of command arguments.
                self.mcp_file = tempfile.TemporaryDirectory(prefix="gnopilot-claude-")
                config = Path(self.mcp_file.name) / "mcp.json"
                config.write_text(json.dumps({"mcpServers": servers}))
                config.chmod(0o600)
                argv += ["--mcp-config", str(config)]
        self.wire = await Wire.open(argv, params["cwd"], self.receive)
        init = await self.wire.request("initialize", {"hooks": None}, control=True)
        self.models = {m["value"]: m for m in records(init.get("models")) if isinstance(m.get("value"), str)}
        if not self.model:
            self.model = next(iter(self.models), "")
        self.commands = [{"name": x["name"], "description": x.get("description", "")}
                         for x in records(init.get("commands")) if isinstance(x.get("name"), str)]
        self.restart = False

    async def catalog(self, params):
        await self.check_login()
        await self.open_wire(params, probe=True)
        await self.wire.close()
        self.wire = None
        return self.options()

    async def usage(self, params):
        await self.check_login()
        temporary = self.wire is None
        if temporary:
            await self.open_wire(params, probe=True)
        try:
            result = await self.wire.request("get_usage", {"skipBehaviors": True}, control=True)
            limits = mapping(result.get("rate_limits"))
            lines = []
            windows = [(key.replace("_", " ").capitalize(), mapping(limits.get(key)))
                       for key in ("five_hour", "seven_day")]
            windows += [(str(window["display_name"]), window) for window in records(limits.get("model_scoped"))
                        if isinstance(window.get("display_name"), str)]
            for name, window in windows:
                utilization = window.get("utilization")
                if isinstance(utilization, (int, float)) and 0 <= utilization <= 100:
                    lines.append(f"{name}: {round(100 - utilization)}% remaining")
            return lines
        finally:
            if temporary:
                await self.wire.close()
                self.wire = None

    async def open_session(self, params, resume=False):
        await self.check_login()
        self.session_params = params
        self.model = self.effort = ""
        self.mode = "default"
        self.session = params.get("sessionId") if resume else str(uuid.uuid4())
        path = self.transcript(self.session) if resume else None
        if resume and not path:
            raise AgentError("Claude Code conversation is unavailable.")
        self.persisted = bool(path)
        self.children.reset()
        if path:
            # Render real user/assistant text from the native history on resume.
            seen = set()
            saved = await asyncio.to_thread(saved_agents, path)
            for entry in transcript_entries(path):
                role = entry.get("type")
                if role not in ("user", "assistant"):
                    continue
                message = mapping(entry.get("message"))
                content = message.get("content")
                if self.replay_subagents(entry, content, saved):
                    continue
                texts = [content] if isinstance(content, str) else [
                    block.get("text") for block in records(content) if block.get("type") == "text"]
                for text in texts:
                    key = (message.get("id") or entry.get("uuid"), text)
                    if isinstance(text, str) and text and key not in seen:
                        seen.add(key)
                        self.text(text, "user_message_chunk" if role == "user" else "agent_message_chunk",
                                  new=True)
                        if len(seen) % 64 == 0:
                            await asyncio.sleep(0.01)
            for ident in self.children.running():
                self.children.report(ident, status="unknown")
            self.children.when = None
        await self.open_wire(params, resume=resume)
        self.update("available_commands_update", availableCommands=self.commands)
        return {"sessionId": self.session, **self.options()}

    def replay_subagents(self, entry, content, saved):
        """Name the subagents of a loaded conversation. Their steps are read when one is opened.

        True for a message that only told the parent agent about one, which nobody typed."""
        self.children.when = unix_time(entry.get("timestamp"))
        for block in records(content):
            ident = block.get("id") if block.get("type") == "tool_use" else block.get("tool_use_id")
            if block.get("type") == "tool_use" and block.get("name") in TOOLS and isinstance(ident, str):
                self.children.launch(ident, mapping(block.get("input")))
                if task := saved.get(ident):
                    self.children.tasks[task] = ident
                    self.children.report(ident, hasMore=True)
            elif block.get("type") == "tool_result" and ident in self.children.states:
                details = mapping(entry.get("toolUseResult"))
                self.children.settle(ident, block, details)
        # What a background subagent reported later is stored as a message to the parent.
        if entry.get("type") == "user" and mapping(entry.get("origin")).get("kind") == "task-notification":
            text = content if isinstance(content, str) else report_text(content)
            task = re.search(r"<task-id>([\w-]+)</task-id>", text)
            ident = self.children.tasks.get(task[1]) if task else None
            if ident:
                status = re.search(r"<status>(\w+)</status>", text)
                result = re.search(r"<result>(.*)</result>", text, re.S)
                self.children.report(ident, status=STATUS.get(status[1] if status else "", "completed"),
                                     message=result[1].strip()[:8000] if result else "")
            return True
        return False

    async def read_subagent(self, ident):
        path, task = self.transcript(self.session), self.children.task_of(ident)
        if not path or not task:
            return
        entries = await asyncio.to_thread(lambda: list(saved_messages(path, task)))
        reader = ClaudeSubagents(lambda known, **fields: self.subagent(known, **fields, replay=True), TOOL_KINDS)
        for index, entry in enumerate(entries):
            reader.child(entry, ident, replay=True)
            if index % 64 == 63:
                await asyncio.sleep(0.01)
        self.subagent(ident, hasMore=False, replay=True)

    async def stop_subagent(self, ident):
        if (task := self.children.task_of(ident)) and self.wire and ident in self.children.running():
            await self.wire.request("stop_task", {"task_id": task}, control=True)
            if ident in self.children.running():
                self.children.report(ident, status="interrupted")

    async def close_session(self):
        if self.wire:
            await self.wire.close()
            self.wire = None
        if self.mcp_file:
            self.mcp_file.cleanup()
            self.mcp_file = None
        self.rest()
        self.cancel_approvals(background=True)
        self.children.reset()
        self.session = None

    async def shutdown(self):
        await super().shutdown()
        if self.mcp_file:
            self.mcp_file.cleanup()

    async def configure(self, params):
        key = params.get("configId", "model")
        value = params.get("value", params.get("modelId"))
        choices = {o["id"]: {v["value"] for v in o["options"]} for o in self.options()["configOptions"]}
        if value not in choices.get(key, ()):
            raise AgentError("Unsupported Claude Code setting.")
        if key == "model":
            await self.wire.request("set_model", {"model": value}, control=True)
            self.model = value
            self.restart = self.restart or bool(self.effort)
            self.effort = ""
        elif key == "mode":
            await self.wire.request("set_permission_mode", {"mode": value}, control=True)
            self.mode = value
        elif key == "thought_level":
            # The CLI accepts effort at launch; resume the same native session on the next prompt.
            self.effort = "" if value == "default" else value
            self.restart = True
        return self.options()

    async def prompt(self, params):
        self.prompt_sent = self.interrupt_sent = self.stale = False
        await self.quiet.wait()  # Claude Code would answer both turns with results that look alike.
        if self.restart:
            await self.open_wire(self.session_params, resume=self.persisted)
        if self.cancelled:
            self.finish()
            return
        self.partial.clear()
        self.tools.clear()
        content = []
        for block in prompt_blocks(params.get("prompt")):
            if block["type"] == "image":
                content.append({"type": "image", "source": {"type": "base64",
                                "media_type": block["mimeType"], "data": block["data"]}})
            else:
                content.append({"type": "text", "text": block["text"]})
        await self.wire.send({"type": "user", "session_id": self.session,
                              "message": {"role": "user", "content": content}, "parent_tool_use_id": None})
        self.prompt_sent = True
        if self.cancelled:
            await self.cancel()

    async def cancel(self):
        started = self.waking or (self.prompt_id is not None and self.prompt_sent)
        if self.wire and started and not self.interrupt_sent:
            self.interrupt_sent = self.prompt_id is not None and self.prompt_sent
            await self.wire.request("interrupt", {}, control=True)

    async def approval(self, message):
        request = mapping(message.get("request"))
        ident, wire = message["request_id"], self.wire
        if request.get("subtype") != "can_use_tool":
            reply = {"subtype": "error", "request_id": ident, "error": "Unsupported control request"}
        else:
            name = str(request.get("tool_name") or "Tool")
            raw = mapping(request.get("input"))
            call = {"toolCallId": str(request.get("tool_use_id") or ident),
                    "title": name, "rawInput": raw}
            asker = self.children.tasks.get(request.get("agent_id"))
            if asker:
                call["subagent"] = self.children.titles.get(asker) or "A subagent"
                call["subagentId"] = asker
            allowed = await self.approve(call, background=self.children.in_background(asker), request=ident)
            if allowed is None:
                return
            result = {"behavior": "allow", "updatedInput": raw} if allowed else {
                "behavior": "deny", "message": "The user declined this action."}
            reply = {"subtype": "success", "request_id": ident, "response": result}
        if wire is not None and wire is self.wire:  # A restarted agent knows nothing of this question.
            await wire.send({"type": "control_response", "response": reply})

    def receive(self, message):
        if message.get("_disconnected"):
            self.disconnected.set()
            return
        kind = message.get("type")
        if kind == "control_request":
            self.launch(self.approval(message))
            return
        if kind == "control_cancel_request":
            # Its task may only be about to start, so let it get as far as asking first.
            asyncio.get_running_loop().call_soon(lambda: self.withdraw(request=message.get("request_id")))
            return
        if kind == "system":
            if message.get("subtype") == "init":  # Every turn starts with it, before the model is asked.
                self.heard += 1
                if self.stale:
                    self.stale = False
                    if self.cancelled:  # Stop only reached the turn before this one.
                        self.interrupt_sent = False
                        self.launch(self.cancel())
            self.children.system(message)
            return
        if message.get("parent_tool_use_id") is not None:
            self.children.child(message)
            return
        if kind in ("stream_event", "assistant"):
            self.wake()
        if self.prompt_id is None and not self.waking:
            return
        self.heard += 1
        if kind == "stream_event":
            event = mapping(message.get("event"))
            if event.get("type") == "message_start":
                self.partial.clear()
            elif event.get("type") == "content_block_delta":
                delta = mapping(event.get("delta"))
                if delta.get("type") in ("text_delta", "thinking_delta"):
                    key = "thinking" if delta.get("type") == "thinking_delta" else "text"
                    text = delta.get(key)
                    if isinstance(text, str):
                        index = (key, event.get("index", 0))
                        new = not any(self.partial.get(index, ()))
                        self.partial.setdefault(index, []).append(text)
                        self.text(text, "agent_thought_chunk" if key == "thinking" else "agent_message_chunk",
                                  new=new)
        elif kind == "assistant":
            for index, block in enumerate(records(mapping(message.get("message")).get("content"))):
                block_kind = block.get("type")
                if block_kind in ("text", "thinking"):
                    text = block.get(block_kind)
                    if isinstance(text, str):
                        match = (block_kind, index)
                        partial = "".join(self.partial.get(match, []))
                        # Some CLI releases deliver one completed block per assistant event,
                        # so its local index differs from the stream's message-wide index.
                        if not partial or not text.startswith(partial):
                            match = next((key for key, chunks in self.partial.items()
                                          if key[0] == block_kind and text.startswith("".join(chunks))), None)
                            partial = "".join(self.partial.get(match, []))
                        self.partial.pop(match, None)
                        self.text(text[len(partial):] if partial and text.startswith(partial) else text,
                                  "agent_thought_chunk" if block_kind == "thinking" else "agent_message_chunk",
                                  new=not partial or not text.startswith(partial))
                elif block_kind == "tool_use" and block.get("name") in TOOLS:
                    self.children.launch(block.get("id"), mapping(block.get("input")))
                elif block_kind == "tool_use" and block.get("id") not in self.tools:
                    ident = block.get("id")
                    self.tools.add(ident)
                    raw = mapping(block.get("input"))
                    name = block.get("name")
                    locations = []
                    kind = TOOL_KINDS.get(name)
                    if kind == "edit" and isinstance(raw.get("file_path"), str):
                        locations = [{"path": raw["file_path"]}]
                    self.tool(ident, str(raw.get("command") or name or "Tool"), initial=True,
                              raw=raw, kind=kind, locations=locations)
        elif kind == "user":
            for block in records(mapping(message.get("message")).get("content")):
                if block.get("type") == "tool_result" and block.get("tool_use_id") in self.children.states:
                    self.children.settle(block["tool_use_id"], block, message.get("tool_use_result"))
                elif block.get("type") == "tool_result":
                    self.tool(block.get("tool_use_id"), status="failed" if block.get("is_error") else "completed",
                              output=block.get("content"))
        elif kind == "result":
            self.persisted = bool(self.transcript(self.session))
            if self.waking:
                self.children.turn_over("interrupted" if self.cancelled else "unknown")
                self.rest()
                return
            if mapping(message.get("origin")).get("kind") == "task-notification":
                # A subagent finished just as the prompt was sent, and that turn ran first.
                self.stale, self.interrupt_sent = True, False
                self.launch(self.stale_result(self.prompt_id, self.heard))
                return
            self.children.turn_over("interrupted" if self.cancelled else "unknown")
            error = None
            if (message.get("is_error") or message.get("subtype") != "success") and not self.cancelled:
                error = AgentError("Claude Code could not complete the turn.")
            self.finish(error)

    async def stale_result(self, prompt, heard):
        """The prompt's own result follows, unless Claude Code answered both in one turn."""
        await asyncio.sleep(STALE_RESULT)
        if self.prompt_id == prompt and self.heard == heard:
            self.finish()
