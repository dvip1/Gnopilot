"""ACP stdio transport. Mutable session and RPC state lives on the GTK thread."""
from collections import deque
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import threading

from gi.repository import GLib

from .agents import DRIVERS, PROVIDER_PREFIX, Status, auth_method_kind, mapping, records
from .antigravity_subagents import AntigravitySubagents, look
from .const import AGENT_STOP_GRACE, CHATS_LISTED, MAX_BUFFER, MAX_LINE, MAX_MESSAGES, MAX_OUTGOING
from .doctor import VERSION
from .settings import secure_url

# MAX_LINE and MAX_BUFFER bound byte counts, MAX_MESSAGES and MAX_OUTGOING message counts.
# An outgoing prompt can contain eight 4 MiB images encoded as base64.
TIMED_OUT = "Agent timed out. Try again."
# Requests that run beside a turn and never hold one up.
SIDE_REQUESTS = ("session/list", "session/close", "session/subagent_stop", "session/subagent_read")
# Short requests during which an agent may still start a turn by itself.
CONTROLS = ("session/usage", "session/set_config_option", "session/set_model")
AUTH_URL_PREFIX = b"Open the following link to authenticate the ACP server: "


class Hermes:
    def __init__(self, event, command=None, *, driver="hermes", instance_id=None, terminal=False,
                 timeout=None, stop_grace=AGENT_STOP_GRACE):
        self.event = event
        self.command = command
        self.driver = DRIVERS[driver] if isinstance(driver, str) else driver
        self.instance_id = instance_id or self.driver.id
        self.timeout = timeout or self.driver.timeout
        self.stop_grace = stop_grace
        self.terminal = terminal
        self.status = Status(installed=bool(command or self.driver.resolve()))
        self.unavailable = not self.status.installed
        self.process = self.session = self.loading = self.outgoing = None
        self.pending = self._list_callback = self._control = None
        self.warming = self.queued = self.initialized = self.used = False
        self.turn_complete = self.outcome_unknown = self.stopping = False
        self._started_command = self._cancel_timer = None
        self.serial = self.turn_id = 0
        self._held = []  # A turn the agent started while a setting was being changed.
        self._helped = False  # This agent has started subagents.
        self.waking = False  # The running turn was started by the agent, not by a message.
        self._requests = {}
        self.permissions = {}
        self._agy_tools = {}
        self.children = AntigravitySubagents(self._agy_subagent)
        self._agy_reader = None
        self._scratch = str(Path(GLib.get_user_data_dir()) / "gnopilot" / "scratch")
        self.selected_cwd = None
        self.cwd = self._scratch
        self.list_truncated = False
        self.mcp_servers = []
        self.system_prompt_append = ""
        self.preferred_config = {}
        self._pending_prefs = []
        self.title = ""
        self._early_updates = []
        self._probe = None
        self._last_catalog = None

    def set_cwd(self, path=None):
        """Choose a working directory for new chats, or None to use scratch space."""
        self.selected_cwd = str(Path(path).resolve()) if path else None
        if not self.session and not self.loading:
            self.cwd = self.selected_cwd or self._scratch

    @property
    def model(self):
        return self.status.model

    def _command(self):
        return tuple(self.command or self.driver.resolve())

    def start(self):
        command = self._command()
        prev_auth = self.status.auth
        self.unavailable = True
        self.status = Status()
        if prev_auth == "unauthenticated":
            self.status.auth = "unauthenticated"
        if not command:
            raise FileNotFoundError(self.driver.name)
        Path(self._scratch).mkdir(parents=True, exist_ok=True, mode=0o700)
        self._started_command = command
        proc_cwd = "/" if self.instance_id.startswith(PROVIDER_PREFIX) else self._scratch
        self.process = subprocess.Popen(
            command, cwd=proc_cwd, env=self.driver.environment(), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True
        )
        self.unavailable = False
        self.status.installed = True
        outgoing = self.outgoing = queue.Queue(MAX_OUTGOING)
        proc = self.process
        incoming = deque()
        lock = threading.Lock()
        scheduled = False
        buffered = 0

        def enqueue(line):
            nonlocal scheduled, buffered
            with lock:
                if proc is not self.process:
                    return False
                if len(incoming) >= MAX_MESSAGES or buffered + len(line) > MAX_BUFFER:
                    line = b""  # terminal marker, never silently discard an update
                incoming.append(line)
                buffered += len(line)
                if not scheduled:
                    scheduled = True
                    GLib.idle_add(drain)
                return bool(line)

        def drain():
            nonlocal scheduled, buffered
            for _ in range(256):
                with lock:
                    if not incoming or proc is not self.process:
                        scheduled = False
                        return False
                    line = incoming.popleft()
                    buffered -= len(line)
                if not line:
                    self.disconnected(proc)
                    return False
                if line.startswith(AUTH_URL_PREFIX):
                    if self.pending == "authenticate" or self.status.auth == "unauthenticated":
                        url = line[len(AUTH_URL_PREFIX):].decode("utf-8", "replace").strip()
                        try:
                            url = secure_url(url)
                        except ValueError:
                            url = ""
                        if url:
                            self.event("auth_url", url)
                    continue
                try:
                    msg = json.loads(line)
                    if (not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0"
                            or type(msg.get("id")) not in (str, int, type(None))
                            or sum(k in msg for k in ("method", "result", "error")) != 1
                            or ("method" in msg and not isinstance(msg["method"], str))
                            or ("method" not in msg and not isinstance(msg.get("id"), int))):
                        raise ValueError
                except (ValueError, RecursionError):
                    self.disconnected(proc, "Invalid agent response.")
                    return False
                self.receive(proc, msg)
            return True

        def write():
            try:
                with proc.stdin:
                    while (data := outgoing.get()) is not None:
                        proc.stdin.write(data)
                        proc.stdin.flush()
            except OSError:
                enqueue(b"")

        def read():
            try:
                with proc.stdout:
                    while line := proc.stdout.readline(MAX_LINE + 1):
                        if len(line) > MAX_LINE or not line.endswith(b"\n") or not enqueue(line):
                            break
            except OSError:
                pass
            finally:
                enqueue(b"")

        for target in (write, read):
            threading.Thread(target=target, daemon=True).start()
        caps = {"auth": {"terminal": True}} if self.terminal else {}
        self.request("initialize", protocolVersion=1, clientCapabilities=caps,
                     clientInfo={"name": "gnopilot", "version": VERSION})

    def send(self, **message):
        data = (json.dumps(dict(jsonrpc="2.0", **message)) + "\n").encode()
        try:
            self.outgoing.put_nowait(data)
        except queue.Full:
            self.disconnected(self.process, "Agent output queue full.")

    def request(self, method, **params):
        self.serial += 1
        if method not in SIDE_REQUESTS:
            self.pending = method
        timer = None
        if method not in ("session/prompt", "authenticate"):
            timer = GLib.timeout_add_seconds(self.timeout, self.timed_out, self.serial)
        self._requests[self.serial] = (method, timer)
        self.send(id=self.serial, method=method, params=params)

    def timed_out(self, serial):
        # IDs increase across restarts and close() drops the old generation.
        entry = self._requests.pop(serial, None)
        if entry:
            if entry[0] == "session/list":
                self._listed("error", "Listing conversations timed out.")
            elif entry[0] in SIDE_REQUESTS:
                return
            else:
                self.fail(TIMED_OUT)

    def _connect(self):
        if self.process is None:
            try:
                self.start()
            except OSError:
                self.fail(f"Cannot start {self.driver.name}. Check agent setup.")
        elif self.initialized:
            self._dispatch()

    def warm(self):
        """Initialize only. Neither probes nor New Chat create agent sessions."""
        if self.process is not None and self._command() != self._started_command:
            self.close()
        if not self.process:
            self.warming = True
            self._connect()

    def is_unused_warm(self):
        return bool(self.process and not self.used and not self.queued and not self._list_callback
                    and not self._probe
                    and (self.warming or (self.initialized and not self.pending)))

    def catalog(self):
        """The advertised choices for this agent, without any chat content or credentials."""
        status = self.status
        snapshot = {}
        if status.models:
            snapshot.update(models=dict(status.models), model=status.model,
                            model_config=status.model_config)
        for category, plural in (("thought_level", "thought_levels"), ("mode", "modes")):
            option = status.config_options.get(category)
            if option and option["options"]:
                snapshot[plural] = dict(option["options"])
                snapshot[category] = option["current"]
        return snapshot

    def _catalog_changed(self):
        snapshot = self.catalog()
        if snapshot and snapshot != self._last_catalog:
            self._last_catalog = snapshot
            self.event("catalog", snapshot)

    def probe(self, callback):
        """Open and close one empty session to read model choices. Only on an explicit request."""
        if (self.session or self.loading or self.queued or self._probe or self._control
                or (self.pending and not self.warming)):
            return False
        self._probe = callback
        self.warming = False
        self._connect()
        return True

    def _probed(self, kind, detail=""):
        callback, self._probe = self._probe, None
        if callback:
            callback(kind, detail)

    def new_session(self):
        if self.process and (self._command() != self._started_command
                             or self.pending and not self.warming):
            self.close()
        elif self.process and self.session and self.status.can_close and not self.pending:
            self.request("session/close", sessionId=self.session)
        if self._agy_reader:
            GLib.source_remove(self._agy_reader)
            self._agy_reader = None
        self.children.calls.clear()
        self._held.clear()
        self.session = None
        self.cwd = self.selected_cwd or self._scratch
        self.title = ""
        self._pending_prefs.clear()
        self._early_updates.clear()
        self.status.clear_session()
        self.permissions.clear()
        self.turn_complete = self.queued = self.used = self.outcome_unknown = False

    def list_sessions(self, callback):
        """Metadata requests never replace an in-flight turn or its watchdog."""
        if self._list_callback:
            return False
        self._list_callback = callback
        self.rows = []
        self._cursors = set()
        if self.initialized:
            self._list()
        elif self.process is None:
            self.warm()
        return True

    def _list(self):
        if self.status.can_list:
            self.request("session/list")
        else:
            self._listed("error", "This agent does not list conversations.")

    def _listed(self, kind, data):
        cb, self._list_callback = self._list_callback, None
        if cb:
            cb(kind, data)

    def browse(self, session=None, cwd=None):
        if session is None:
            return self.list_sessions(self.event)
        self.new_session()
        self.loading = session
        self.warming = False
        self.cwd = str(cwd or self._scratch)
        self.used = True
        self._connect()

    def submit(self, text, attachments=()):
        if self.process and self._command() != self._started_command:
            self.close()
        if self._control:
            self.event("error", "Wait for agent setup to finish before sending.")
            return
        if self.pending and not self.warming:
            return
        self.warming = False
        self.turn_id += 1
        self._agy_tools.clear()
        self.turn_complete = self.outcome_unknown = False
        self.attachments = list(attachments)
        self.text = text
        self.used = self.queued = True
        self._connect()

    def _session_meta(self):
        agy = {}
        if self.system_prompt_append and self.status.system_prompt_append:
            agy["systemPrompt"] = {"append": self.system_prompt_append}
        if self.mcp_servers and self.status.eager_mcp:
            names = [s["name"] for s in self.mcp_servers if isinstance(s.get("name"), str)]
            if names:
                agy["eagerMcpServers"] = names
        return {"antigravity": agy} if agy else None

    def _dispatch(self):
        self.warming = False
        meta = self._session_meta()
        extra = {"_meta": meta} if meta else {}
        if self.loading:
            if self.status.can_load:
                method = "session/load"
            elif self.status.can_resume:
                method = "session/resume"
            else:
                self.loading = None
                self.event("error", "Earlier messages unavailable. Start a new chat.")
                return
            self.request(method, sessionId=self.loading, cwd=self.cwd, mcpServers=self.mcp_servers, **extra)
        elif self.queued:
            if not self.status.image and any(b.get("type") == "image" for b in self.attachments):
                self.queued = False
                self.event("error", "This agent does not support images.")
            elif self.session:
                self.prompt()
            else:
                self.request("session/new", cwd=self.cwd, mcpServers=self.mcp_servers, **extra)
        elif self._probe:
            self.request("session/catalog" if self.status.can_catalog else "session/new",
                         cwd=self._scratch, mcpServers=[])
        else:
            self.event("ready", "")

    def prompt(self):
        self.queued = False
        self.request("session/prompt", sessionId=self.session,
                     prompt=[{"type": "text", "text": self.text}, *self.attachments])

    def authenticate(self, method_id, callback):
        available = any(m["id"] == method_id and auth_method_kind(m) == "agent"
                        for m in self.status.auth_methods)
        if not available or self.pending or not self.initialized:
            return False
        self._control = callback
        self.request("authenticate", methodId=method_id)
        return True

    def cancel_auth(self):
        if self.pending != "authenticate":
            return False
        self.close("Sign-in cancelled.")
        return True

    def logout(self, callback):
        if not self.status.can_logout or self.pending or not self.initialized:
            return False
        self._control = callback
        self.request("auth/logout")
        return True

    def refresh_usage(self, callback):
        """Read account quota on demand, keeping unrelated session state intact."""
        if self.pending or self._control or not self.initialized:
            return False
        if self.driver.native:
            self._control = callback
            self.request("session/usage", cwd=self._scratch)
            return True
        if self.driver.id != "agy":
            return False
        command = self.driver.resolve_cli()
        if not command:
            return False
        from .antigravity import quota_lines
        def load():
            try:
                result = subprocess.run([command[0], "usage", "--json"], env=self.driver.environment(),
                                        cwd=self._scratch, capture_output=True, timeout=self.timeout, check=True)
                lines = quota_lines(json.loads(result.stdout))
                GLib.idle_add(callback, "usage", lines)
            except (OSError, subprocess.SubprocessError, ValueError):
                GLib.idle_add(callback, "error", "Usage information is unavailable.")
        threading.Thread(target=load, daemon=True).start()
        return True

    def set_config_option(self, category, value, callback):
        opt = self.status.config_options.get(category)
        if self.pending or not self.session or not opt or value not in opt["options"]:
            return False
        self._control = callback
        self._selected = (category, value)
        self.request("session/set_config_option", sessionId=self.session,
                     configId=opt["id"], value=value)
        return True

    def set_model(self, model_id, callback):
        if (self.pending or not self.session or model_id not in self.status.models
                or model_id == "Default"):
            return False
        if self.status.model_config and "model" in self.status.config_options:
            return self.set_config_option("model", model_id, callback)
        self._control = callback
        self._selected = ("model", model_id)
        if self.status.model_config:
            self.request("session/set_config_option", sessionId=self.session,
                         configId=self.status.model_config, value=model_id)
        else:
            self.request("session/set_model", sessionId=self.session, modelId=model_id)
        return True

    def _apply_next_preference(self):
        while self._pending_prefs:
            category, value = self._pending_prefs.pop(0)
            opt = self.status.config_options.get(category)
            if opt and value in opt["options"] and value != opt["current"]:
                self._selected = (category, value)
                self.request("session/set_config_option", sessionId=self.session,
                             configId=opt["id"], value=value)
                return True
            if category == "model" and not opt and value in self.status.models and value != self.status.model:
                self._selected = ("model", value)
                self.request("session/set_model", sessionId=self.session, modelId=value)
                return True
        return False

    def _metadata(self, update):
        if update.get("sessionUpdate") == "session_info_update":
            if isinstance(update.get("title"), str):
                self.title = update["title"]
        else:
            self.status.configure(update)
            self._catalog_changed()

    def _incoming(self, method, ident, params):
        session = params.get("sessionId")
        starts = mapping(params.get("update")).get("sessionUpdate") == "turn_started" and self.pending in CONTROLS
        if session and session == self.session and (self._held or starts):
            self._held.append((method, ident, params))
            return
        active = self.pending == "session/prompt" and not self.stopping and session == self.session
        replay = self.pending == "session/load" and session == self.loading
        if method == "session/update":
            update = mapping(params.get("update"))
            kind = update.get("sessionUpdate")
            if session and kind in ("config_option_update", "available_commands_update",
                                     "session_info_update", "current_mode_update"):
                if session in (self.session, self.loading):
                    self._metadata(update)
                elif self.pending == "session/new" and len(self._early_updates) < 8:
                    # Some agents advertise commands before returning the native ID.
                    self._early_updates.append((session, update))
            if kind in ("user_message_chunk", "agent_message_chunk"):
                text = mapping(update.get("content")).get("text")
                text = text if isinstance(text, str) else ""
                if replay:
                    self.event("replay", (kind, text))
                elif active and kind == "agent_message_chunk":
                    self.event("text", text)
            elif active and kind == "agent_thought_chunk":
                text = mapping(update.get("content")).get("text")
                self.event("thinking", text if isinstance(text, str) else "")
            elif kind == "turn_started" and self.driver.native:
                # The agent goes on by itself, for example because a subagent finished.
                if self.pending is None and session and session == self.session:
                    self.pending, self.waking = "session/prompt", True
                    self.turn_id += 1
                    self.turn_complete = self.outcome_unknown = False
                    self.event("wake", session)
            elif kind == "turn_finished" and self.waking:
                self._turn_done(update)
            elif kind == "permission_withdrawn" and session == self.session:
                for key in [key for key in self.permissions if key[1] == update.get("requestId")]:
                    del self.permissions[key]
                    self.event("withdrawn", key)
            elif kind == "subagent_update" and self.driver.native:
                if (replay or (session and session == self.session and not self.loading)) and isinstance(
                        update.get("subagentId"), str):
                    self._helped = True
                    self.event("subagent", (self.instance_id, session, update))
            elif active and kind in ("tool_call", "tool_call_update") and update.get("toolCallId"):
                if self.driver.id == "agy":
                    from .antigravity import normalize_tool, native_fields
                    if self.children.tool(session, update):
                        self._read_agy()
                        return
                    update = normalize_tool(update)
                    if len(self._agy_tools) < MAX_MESSAGES:
                        command = native_fields(update.get("rawInput")).get("command")
                        if isinstance(command, str) and 0 < len(command) <= 64000:
                            self._agy_tools[update["toolCallId"]] = {"rawInput": {"command": command}}
                self.event("tool", update)
        elif method == "session/request_permission" and ident is not None:
            options = {o["kind"]: o["optionId"] for o in records(params.get("options"))
                       if isinstance(o.get("kind"), str) and isinstance(o.get("optionId"), str) and o["optionId"]}
            key = (self.turn_id, ident)
            # A subagent that works in the background may ask while no reply is being written.
            background = (self.driver.native and str(ident).startswith("background-") and session == self.session)
            if (active or background) and ("allow_once" in options or "allow_always" in options) and isinstance(params.get("toolCall"), dict):
                self.permissions[key] = options
                call = params["toolCall"]
                if self.driver.id == "agy":
                    from .antigravity import normalize_tool
                    call = normalize_tool(call, self._agy_tools.get(call.get("toolCallId")), approval=True)
                self.event("approval", (key, call))
            else:
                self.send(id=ident, result={"outcome": {"outcome": "cancelled"}})
        elif ident is not None:
            self.send(id=ident, error={"code": -32601, "message": "Unsupported method"})

    def receive(self, proc, msg):
        self._receive(proc, msg)
        if self._held and self.pending not in CONTROLS:
            held, self._held = self._held, []
            for message in held:
                self._incoming(*message)

    def _receive(self, proc, msg):
        if proc is not self.process:
            return
        ident = msg.get("id")
        if "method" in msg:
            self._incoming(msg["method"], ident, mapping(msg.get("params")))
            return
        entry = self._requests.pop(ident, None)
        if not entry:
            return
        method, timer = entry
        if timer:
            GLib.source_remove(timer)
        if "error" in msg:
            err = mapping(msg["error"])
            detail = str(err.get("message") or "Agent error.")
            if err.get("code") == -32000:
                self.status.auth = "unauthenticated"
                if not self.instance_id.startswith(PROVIDER_PREFIX):
                    detail = "Sign in to continue."
            if method == "session/list":
                self._listed("error", detail)
            elif method in SIDE_REQUESTS:
                return
            elif method == "session/usage":
                self.pending = None
                cb, self._control = self._control, None
                if cb:
                    cb("error", detail)
            elif method in ("session/new", "session/catalog") and self._probe and not self.queued:
                self.pending = None
                self._early_updates.clear()
                self._probed("error", detail)
            elif method in ("session/set_config_option", "session/set_model") and self.queued and not self._control:
                # Saved preference no longer valid on this agent; continue with agent default.
                self.pending = None
                if not self._apply_next_preference():
                    self.event("ready", self.model)
                    if self.queued and self.process is proc:
                        self.prompt()
            else:
                self.fail("Stopped." if self.stopping else detail)
            return
        if method in SIDE_REQUESTS and method != "session/list":
            return
        if not isinstance(msg.get("result"), dict):
            self.disconnected(proc, "Invalid agent response.")
            return
        result = msg["result"]
        if method == "session/list":
            self.rows.extend(row for row in records(result.get("sessions"))
                             if isinstance(row.get("sessionId"), str))
            cursor = result.get("nextCursor")
            if (isinstance(cursor, str) and cursor and cursor not in self._cursors
                    and len(self.rows) < CHATS_LISTED and len(self._cursors) < 100):
                self._cursors.add(cursor)
                self.request("session/list", cursor=cursor)
            else:
                self.list_truncated = bool(
                    (isinstance(cursor, str) and cursor) or len(self.rows) > CHATS_LISTED
                )
                self._listed("sessions", self.rows[:CHATS_LISTED])
            return
        if method == "session/prompt" and not isinstance(result.get("stopReason"), str):
            self.disconnected(proc, "Missing stop reason.")
            return
        self.pending = None
        if method == "initialize":
            if result.get("protocolVersion") != 1:
                self.fail("Unsupported ACP protocol.")
                return
            self.initialized = True
            self.status.initialize(result)
            if self._list_callback:
                self._list()
            if proc is self.process and not self.pending:
                self._dispatch()
        elif method == "session/catalog":
            self.status.auth = "authenticated"
            self.status.configure(result)
            self._catalog_changed()
            self.status.clear_session()
            self._probed("done")
        elif method == "session/usage":
            cb, self._control = self._control, None
            if cb:
                cb("usage", [line for line in result.get("lines", []) if isinstance(line, str)])
        elif method in ("session/load", "session/resume", "session/new"):
            session = self.loading or result.get("sessionId")
            if not isinstance(session, str) or not session:
                self.fail("Invalid agent session.")
                return
            self.session, self.loading = session, None
            self.status.auth = "authenticated"
            self.status.configure(result)
            if method == "session/new":
                for target, update in self._early_updates:
                    if target == session:
                        self._metadata(update)
                self._early_updates.clear()
            self._catalog_changed()
            if method == "session/new" and self._probe and not self.queued:
                # The probe only reads choices; close its empty session at once.
                if self.status.can_close:
                    self.request("session/close", sessionId=session)
                self.session = None
                self.status.clear_session()
                self._probed("done")
                return
            if method == "session/new":
                self._pending_prefs = [
                    (cat, self.preferred_config[cat])
                    for cat in ("model", "thought_level", "mode")
                    if cat in self.preferred_config
                ]
                if self._apply_next_preference():
                    return
                self.event("ready", self.model)
                if self.queued and self.process is proc:
                    self.prompt()
            else:
                if method == "session/resume":
                    self.event("resumed", session)
                self.event("done", "")
        elif method == "session/prompt":
            self._turn_done(result)
        elif method in ("session/set_config_option", "session/set_model") and not self._control:
            cat, val = self._selected
            if cat == "model":
                self.status.model = val
            if cat in self.status.config_options:
                self.status.config_options[cat]["current"] = val
            self.status.configure(result)
            self._catalog_changed()
            if not self._apply_next_preference():
                self.event("ready", self.model)
                if self.queued and self.process is proc:
                    self.prompt()
        elif self._control:
            cb, self._control = self._control, None
            if method == "authenticate":
                self.status.auth = "authenticated"
            elif method == "auth/logout":
                self.status.auth = "unauthenticated"
                self.session = None
            else:
                cat, val = self._selected
                if cat == "model":
                    self.status.model = val
                if cat in self.status.config_options:
                    self.status.config_options[cat]["current"] = val
                self.status.configure(result)
                self._catalog_changed()
            cb("done", "")

    def _turn_done(self, result):
        self.waking = False
        self.pending = None
        self._drop_permissions()
        stopped = self.stopping or result.get("stopReason") == "cancelled"
        self.turn_complete = not stopped and result.get("stopReason") == "end_turn"
        self._stop_watchdog()
        if self.driver.id == "agy":
            self.children.turn_over()
        self.event("done", "Stopped." if stopped else "")

    def _drop_permissions(self):
        """Forget the questions of this turn; those of subagents in the background stay open."""
        self.permissions = {key: options for key, options in self.permissions.items()
                            if str(key[1]).startswith("background-")}

    # --- Subagents ---

    def stop_subagent(self, ident):
        if self.process and self.session and self.driver.native:
            self.request("session/subagent_stop", sessionId=self.session, subagentId=ident)

    def read_subagent(self, ident):
        """Ask for the steps of a subagent from an earlier session; they arrive as updates."""
        if self.process and self.session and self.driver.native:
            self.request("session/subagent_read", sessionId=self.session, subagentId=ident)

    def _agy_subagent(self, update):
        self._helped = True
        self.event("subagent", (self.instance_id, update["parentSessionId"], update))

    def _read_agy(self):
        """Look at the records of running Antigravity subagents, once a second, off the main loop."""
        if self._agy_reader is not None or not self.children.waiting():
            return
        proc = self.process

        def done(news):
            if proc is self.process and proc is not None:
                self._agy_reader = None
                self.children.apply(news)
                if self.children.waiting():
                    self._agy_reader = GLib.timeout_add(1000, again)
            return False

        def again():
            self._agy_reader = None
            self._read_agy()
            return False

        def read(waiting):
            news = []
            try:
                news = look(waiting)
            finally:  # Whatever the files hold, the next look must still happen.
                GLib.idle_add(done, news)
        self._agy_reader = 0
        threading.Thread(target=read, args=(self.children.waiting(),), daemon=True).start()

    def permission_scope(self, key):
        options = self.permissions.get(key) or {}
        if "allow_once" in options:
            return "once"
        if "allow_always" in options:
            return "always"
        return "once"

    def decide(self, key, allow):
        options = self.permissions.pop(key, None)
        if options is None or (key[0] != self.turn_id and not str(key[1]).startswith("background-")):
            return
        if allow:
            option = options["allow_once"] if "allow_once" in options else options.get("allow_always")
        else:
            option = options["reject_once"] if "reject_once" in options else options.get("reject_always")
        outcome = ({"outcome": "selected", "optionId": option} if option
                   else {"outcome": "cancelled"})
        self.send(id=key[1], result={"outcome": outcome})

    def _stop_watchdog(self):
        self.stopping = False
        if self._cancel_timer:
            GLib.source_remove(self._cancel_timer)
            self._cancel_timer = None

    def _cancel_timeout(self, proc, turn):
        if self.process is proc and self.turn_id == turn and self.stopping:
            self._cancel_timer = None
            self.disconnected(proc)

    def cancel(self):
        if not self.pending or self.stopping:
            return
        if self.pending != "session/prompt":
            self.fail("Stopped.")
            return
        self.stopping = True
        self._cancel_timer = GLib.timeout_add_seconds(self.stop_grace, self._cancel_timeout, self.process, self.turn_id)
        for _, ident in [key for key in self.permissions if not str(key[1]).startswith("background-")]:
            self.send(id=ident, result={"outcome": {"outcome": "cancelled"}})
            if not self.process:
                return
        self._drop_permissions()
        self._agy_tools.clear()
        self.send(method="session/cancel", params={"sessionId": self.session})

    def disconnected(self, proc, message="Agent disconnected."):
        if proc is not self.process:
            return
        # An agent that worked and then crashed is still installed: the next message starts it again.
        self.unavailable = not (self.initialized and self._command())
        if self.pending == "session/prompt":
            self.outcome_unknown = True
            self.fail("Outcome unknown. Check for completed actions before trying again.")
        elif self.pending or self._list_callback:
            self.fail(message)
        else:
            used = self.used
            self.close()
            if used:
                self.event("offline", "Agent disconnected. Your next message starts a new session.")

    def fail(self, message):
        silent = self._control or self._probe or (not self.used and (self.warming or self._list_callback))
        self.close(message)
        if not silent:
            self.event("error", message)

    def close(self, message="Agent closed."):
        proc, self.process = self.process, None
        self.waking = False
        if self._agy_reader:
            GLib.source_remove(self._agy_reader)
        self._agy_reader = None
        self.children.calls.clear()
        self.permissions.clear()
        if self._helped and self.session:
            self._helped = False
            self.event("subagents_over", (self.instance_id, self.session))
        self._held.clear()
        self.pending = self.session = self.loading = None
        self.warming = self.queued = self.initialized = self.used = False
        for _, timer in self._requests.values():
            if timer:
                GLib.source_remove(timer)
        self._requests.clear()
        self.outgoing, outgoing = None, self.outgoing
        self.attachments = []
        self.text = ""
        self._stop_watchdog()
        self.title = ""
        self._pending_prefs.clear()
        self._early_updates.clear()
        self.status.clear_session()
        callbacks = self._list_callback, self._control, self._probe
        self._list_callback = self._control = self._probe = None
        if proc:
            if outgoing is not None:
                while True:
                    try:
                        outgoing.get_nowait()
                    except queue.Empty:
                        break
                try:
                    outgoing.put_nowait(None)
                except queue.Full:
                    pass
            def signal_group(sig):
                if proc.poll() is not None:
                    return
                try:
                    if proc.pid > 0:
                        os.killpg(proc.pid, sig)
                    else:
                        proc.send_signal(sig)
                except (ProcessLookupError, PermissionError, OSError):
                    if proc.poll() is None:
                        try:
                            proc.send_signal(sig)
                        except OSError:
                            pass

            signal_group(signal.SIGTERM)

            def reap():
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    signal_group(signal.SIGKILL)
                    proc.wait()

            threading.Thread(target=reap, daemon=True).start()
        for cb in callbacks:
            if cb:
                cb("error", message)
