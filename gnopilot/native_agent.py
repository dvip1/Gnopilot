"""Local provider protocol adapters. The desktop continues to use its ACP contract."""
import asyncio
from datetime import datetime, timezone
import json
import signal
import sys

from .const import MAX_LINE, AGENT_TIMEOUT, TOOL_OUTPUT_RANGE
from .agents import mapping, records

# Eight independently valid 4 MiB image attachments expand to ~43 MiB in JSON.
MAX_PROMPT_LINE = 48 << 20

class AgentError(Exception):
    def __init__(self, message, code=-32603):
        super().__init__(message)
        self.code = code


class Disconnected(Exception):
    pass


def iso_date(value):
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc).isoformat()
    return value if isinstance(value, str) else ""


def option(ident, name, current, choices):
    return {"id": ident, "category": ident, "name": name, "type": "select",
            "currentValue": current or "",
            "options": [{"value": k, "name": v} for k, v in choices.items()]}


def system_append(params):
    return str(mapping(mapping(mapping(params.get("_meta")).get("antigravity")).get(
        "systemPrompt")).get("append") or "")


def mcp_config(params):
    return {server["name"]: {"command": server["command"], "args": server.get("args", []),
                             "env": {item["name"]: item["value"] for item in records(server.get("env"))}}
            for server in records(params.get("mcpServers"))
            if isinstance(server.get("name"), str) and isinstance(server.get("command"), str)}


def text_content(text):
    return {"type": "text", "text": text}


def prompt_blocks(prompt):
    """Translate resource links to paths which the native agent can read with its tools."""
    from urllib.parse import unquote, urlsplit
    for block in records(prompt):
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            yield block
        elif block.get("type") == "image":
            yield block
        elif block.get("type") == "resource_link":
            uri = urlsplit(str(block.get("uri", "")))
            if uri.scheme == "file" and not uri.netloc:
                yield text_content("Attached file: " + unquote(uri.path))
        elif block.get("type") == "resource":
            resource = mapping(block.get("resource"))
            if isinstance(resource.get("text"), str):
                yield text_content(resource["text"])


class Wire:
    """One native child with bounded line framing and independent request futures."""

    def __init__(self, process, receive):
        self.process = process
        self.receive = receive
        self.pending = {}
        self.serial = 0
        self.closed = False
        self.reader = asyncio.create_task(self.read())

    @classmethod
    async def open(cls, argv, cwd, receive):
        child = await asyncio.create_subprocess_exec(
            *argv, cwd=cwd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=MAX_LINE)
        return cls(child, receive)

    async def send(self, message):
        line = json.dumps(message, ensure_ascii=False).encode() + b"\n"
        if len(line) > MAX_PROMPT_LINE:
            raise AgentError("Agent message is too large.")
        try:
            self.process.stdin.write(line)
            await self.process.stdin.drain()
        except (OSError, ConnectionError):
            raise Disconnected from None

    async def request(self, method, params=None, *, control=False, timeout=AGENT_TIMEOUT):
        self.serial += 1
        ident = str(self.serial) if control else self.serial
        future = asyncio.get_running_loop().create_future()
        self.pending[ident] = future
        message = ({"type": "control_request", "request_id": ident,
                    "request": {"subtype": method, **(params or {})}} if control
                   else {"id": ident, "method": method, **({"params": params} if params is not None else {})})
        try:
            await self.send(message)
            return await asyncio.wait_for(future, timeout)
        except TimeoutError:
            raise Disconnected from None
        finally:
            self.pending.pop(ident, None)

    async def read(self):
        try:
            while line := await self.process.stdout.readline():
                if self.closed:
                    break
                if len(line) > MAX_LINE:
                    break
                try:
                    message = json.loads(line)
                except (ValueError, RecursionError):
                    break
                if not isinstance(message, dict):
                    break
                if message.get("type") == "control_response":
                    response = mapping(message.get("response"))
                    future = self.pending.get(response.get("request_id"))
                    error = response.get("subtype") == "error"
                    result = response.get("response")
                elif "id" in message and "method" not in message:
                    future = self.pending.get(message["id"])
                    error = "error" in message
                    result = message.get("result")
                else:
                    self.receive(message)
                    continue
                if future and not future.done():
                    if error:
                        future.set_exception(AgentError("The provider rejected the request."))
                    else:
                        future.set_result(mapping(result))
        except (ValueError, OSError, ConnectionError):
            pass
        finally:
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(Disconnected())
            if not self.closed:
                self.receive({"_disconnected": True})

    async def close(self):
        self.closed = True
        if self.process.returncode is None:
            self.process.stdin.close()
            try:
                await asyncio.wait_for(self.process.wait(), 1)
            except TimeoutError:
                self.process.terminate()
                try:
                    await asyncio.wait_for(self.process.wait(), 2)
                except TimeoutError:
                    self.process.kill()
                    await self.process.wait()
        self.reader.cancel()
        await asyncio.gather(self.reader, return_exceptions=True)


class NativeAgent:
    """Expose the existing ACP UI operations from a provider-specific transport."""

    def __init__(self, binary):
        self.binary = binary
        self.session = None
        self.prompt_id = None
        self.turn = None
        self.tasks = set()
        self.approvals = {}
        self.serial = 0
        self.disconnected = asyncio.Event()
        self.wire = None
        self.said = False  # The current turn already has reply text.
        self.cancelled = False
        self.lifecycle = asyncio.Lock()

    def send(self, **message):
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    def reply(self, ident, result=None, error=None):
        if ident is None:
            return
        if error:
            self.send(id=ident, error={"code": error.code, "message": str(error)})
        else:
            self.send(id=ident, result=result or {})

    def update(self, kind, /, **fields):  # Positional only: tool calls carry a "kind" field too.
        if self.session:
            self.send(method="session/update", params={"sessionId": self.session,
                      "update": {"sessionUpdate": kind, **fields}})

    def text(self, text, kind="agent_message_chunk", *, new=False):
        """Send reply text. A new message starts its own paragraph instead of running into the last one."""
        if isinstance(text, str) and text:
            if kind == "agent_message_chunk":
                if new and self.said:
                    text = "\n\n" + text
                self.said = True
            elif kind == "user_message_chunk":
                self.said = False
            self.update(kind, content=text_content(text))

    def tool(self, ident, title="", status="in_progress", *, initial=False, output=None, raw=None,
             kind=None, locations=()):
        if not ident:
            return
        fields = {"toolCallId": str(ident), "status": status}
        if title:
            fields["title"] = title
        if kind:
            fields["kind"] = kind
        if locations:
            fields["locations"] = locations
        if output is not None:
            if isinstance(output, list):
                text = "\n".join(str(block["text"]) for block in records(output)
                                  if block.get("type") == "text" and isinstance(block.get("text"), str))
                output = text or output
            fields["rawOutput"] = (output if isinstance(output, str) else json.dumps(output))[:TOOL_OUTPUT_RANGE[1]]
        if raw is not None:
            encoded = json.dumps(raw)
            fields["rawInput"] = raw if len(encoded) <= TOOL_OUTPUT_RANGE[1] else encoded[:TOOL_OUTPUT_RANGE[1]]
        self.update("tool_call" if initial else "tool_call_update", **fields)

    async def approve(self, tool):
        if self.cancelled or self.prompt_id is None:
            return False
        self.serial += 1
        ident = f"permission-{self.serial}"
        future = asyncio.get_running_loop().create_future()
        self.approvals[ident] = future
        self.send(id=ident, method="session/request_permission", params={
            "sessionId": self.session, "toolCall": tool,
            "options": [{"optionId": "allow", "name": "Allow once", "kind": "allow_once"},
                        {"optionId": "deny", "name": "Deny", "kind": "reject_once"}]})
        try:
            return await future
        finally:
            self.approvals.pop(ident, None)

    def cancel_approvals(self):
        for future in self.approvals.values():
            if not future.done():
                future.set_result(False)

    def launch(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)

        def done(completed):
            self.tasks.discard(completed)
            if completed.cancelled():
                return
            if completed.exception() is not None:
                self.disconnected.set()

        task.add_done_callback(done)
        return task

    def finish(self, error=None):
        # A completion is acknowledged at most once, including cancel/complete races.
        ident, self.prompt_id = self.prompt_id, None
        self.turn = None
        self.cancel_approvals()
        if ident is not None:
            self.reply(ident, {"stopReason": "cancelled" if self.cancelled else "end_turn"}, error)

    def capabilities(self, version, auth, *, image=True, subagents=False):
        gnopilot_meta = {"auth": auth, "catalog": True}
        if subagents:
            gnopilot_meta["subagents"] = True
        return {"protocolVersion": 1, "agentInfo": {"name": self.name, "version": version},
                "agentCapabilities": {"loadSession": True, "promptCapabilities": {"image": image},
                                      "sessionCapabilities": {"list": {}, "close": {}},
                                      "_meta": {"gnopilot": gnopilot_meta,
                                                "antigravity": {"systemPrompt": {"append": True}}}},
                "authMethods": []}

    async def handle(self, message):
        if message.get("method") in ("initialize", "session/catalog", "session/usage", "session/new", "session/load",
                                    "session/close", "session/set_config_option", "session/set_model"):
            async with self.lifecycle:
                await self.dispatch(message)
        else:
            await self.dispatch(message)

    async def dispatch(self, message):
        method, ident = message.get("method"), message.get("id")
        params = mapping(message.get("params"))
        if method is None:
            future = self.approvals.get(ident)
            if future and not future.done():
                outcome = mapping(mapping(message.get("result")).get("outcome"))
                future.set_result(outcome.get("optionId") == "allow" and not self.cancelled)
            return
        try:
            if method == "initialize":
                result = await self.initialize()
            elif method == "session/list":
                result = await self.list_sessions(params)
            elif method == "session/catalog":
                result = await self.catalog(params)
            elif method == "session/usage":
                result = {"lines": await self.usage(params)}
            elif method in ("session/new", "session/load"):
                self.said = False
                result = await self.open_session(params, resume=method == "session/load")
            elif method == "session/close":
                if params.get("sessionId") == self.session:
                    await self.close_session()
                result = {}
            elif method == "session/prompt" and params.get("sessionId") == self.session and self.session:
                if self.prompt_id is not None:
                    raise AgentError("A turn is already active.")
                self.prompt_id, self.cancelled, self.said = ident, False, False
                await self.prompt(params)
                return
            elif method == "session/cancel" and params.get("sessionId") == self.session:
                self.cancelled = True
                self.cancel_approvals()
                await self.cancel()
                return
            elif method in ("session/set_config_option", "session/set_model") and params.get("sessionId") == self.session:
                result = await self.configure(params)
            else:
                raise AgentError("Unsupported agent operation.", -32601)
            self.reply(ident, result)
        except AgentError as error:
            if method == "session/prompt" and ident == self.prompt_id:
                self.finish(error)
            else:
                self.reply(ident, error=error)
        except Disconnected:
            self.disconnected.set()

    async def run(self):
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, self.disconnected.set)
        reader = asyncio.StreamReader(limit=MAX_PROMPT_LINE)
        protocol = asyncio.StreamReaderProtocol(reader)
        transport, _ = await loop.connect_read_pipe(lambda: protocol, sys.stdin)
        try:
            while not self.disconnected.is_set():
                read = asyncio.create_task(reader.readline())
                lost = asyncio.create_task(self.disconnected.wait())
                done, waiting = await asyncio.wait((read, lost), return_when=asyncio.FIRST_COMPLETED)
                for task in waiting:
                    task.cancel()
                await asyncio.gather(*waiting, return_exceptions=True)
                if lost in done or not (line := read.result()):
                    break
                try:
                    message = json.loads(line)
                except (ValueError, RecursionError):
                    break
                if isinstance(message, dict):
                    self.launch(self.handle(message))
        finally:
            transport.close()
            self.cancel_approvals()
            for task in self.tasks:
                task.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)
            await self.shutdown()
            loop.remove_signal_handler(signal.SIGTERM)

    async def shutdown(self):
        if self.wire:
            await self.wire.close()

    async def close_session(self):
        self.session = None

    def receive(self, message):
        raise NotImplementedError


def main(provider, binary):
    if provider == "codex":
        from .codex_agent import CodexAgent as Provider
    elif provider == "claude":
        from .claude_agent import ClaudeAgent as Provider
    else:
        raise ValueError("Unknown native provider")
    asyncio.run(Provider(binary).run())


if __name__ == "__main__":
    main(*sys.argv[1:])
