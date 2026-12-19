"""Hermes ACP stdio client. Reuses a warm process across sessions; state lives on the GTK thread."""
from collections import deque
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import threading

from gi.repository import GLib


class Hermes:
    def __init__(self, event, command=None):
        self.event = event
        self.command = command
        self.hermes = shutil.which("hermes") or str(Path.home() / ".local/bin/hermes")
        self.unavailable = not (command or os.access(self.hermes, os.X_OK))
        self.process = self.session = self.pending = self.loading = self.outgoing = None
        self.listing = self.warming = self.queued = self.initialized = self.used = False
        self.model = ""
        self._started_command = None
        self._after_warm = None
        self._list_callback = None
        self.serial = 0
        self.turn_complete = False
        self.permissions = {}
        self.stopping = False

    def start(self):
        env = os.environ.copy()
        for key in ("HERMES_YOLO", "G_APPLICATION_ID", "DESKTOP_STARTUP_ID", "XDG_ACTIVATION_TOKEN"):
            env.pop(key, None)
        self.unavailable = True
        self.initialized = False
        self._started_command = self.command
        self.process = subprocess.Popen(
            self.command or [self.hermes, "acp"], cwd=Path.home(), env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True
        )
        self.unavailable = False
        outgoing = self.outgoing = queue.SimpleQueue()
        proc = self.process
        incoming = deque()
        lock = threading.Lock()
        scheduled = [False]

        def enqueue(item):
            with lock:
                incoming.append(item)
                if not scheduled[0]:
                    scheduled[0] = True
                    GLib.idle_add(drain)

        def drain():
            count = 0
            while count < 256:
                with lock:
                    if not incoming:
                        scheduled[0] = False
                        return False
                    item = incoming.popleft()
                if proc is not self.process:
                    with lock:
                        incoming.clear()
                        scheduled[0] = False
                    return False
                if item is None:
                    self.disconnected(proc)
                    with lock:
                        scheduled[0] = False
                    return False
                self.receive(proc, item)
                count += 1
            return True

        def write():
            try:
                with proc.stdin:
                    while (data := outgoing.get()) is not None:
                        proc.stdin.write(data)
                        proc.stdin.flush()
            except OSError:
                enqueue(None)

        def read():
            try:
                with proc.stdout:
                    for line in proc.stdout:
                        try:
                            msg = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(msg, dict):
                            enqueue(msg)
            finally:
                enqueue(None)
                proc.wait()

        for target in (write, read):
            threading.Thread(target=target, daemon=True).start()
        self.request("initialize", protocolVersion=1, clientCapabilities={},
                     clientInfo={"name": "hermes-launcher", "version": "1"})

    def send(self, **message):
        self.outgoing.put((json.dumps(dict(jsonrpc="2.0", **message)) + "\n").encode())

    def request(self, method, **params):
        self.serial += 1
        self.pending = method
        self.send(id=self.serial, method=method, params=params)
        if method != "session/prompt":
            GLib.timeout_add_seconds(60, self.timeout, self.serial)

    def timeout(self, serial):
        if self.pending and serial == self.serial:
            self.fail("Stopped. Session closed." if self.stopping else "Hermes timed out. Try again.")

    def warm(self):
        """Start Hermes and pre-create an unused session in the background."""
        if self.unavailable and not self.command:
            return
        if self.process is not None and self.command != self._started_command:
            self.close()
        if self.session or self.pending or self.warming or self.stopping:
            return
        self.listing = False
        self.loading = None
        self.queued = False
        self.warming = True
        self.used = False
        self._after_warm = None
        if self.process is not None and self.initialized:
            self.request("session/new", cwd=str(Path.home()), mcpServers=[])
            return
        try:
            self.start()
        except OSError:
            self.warming = False
            self.unavailable = True

    def is_unused_warm(self):
        return (self.process is not None and not self.used and not self.queued
                and (self.warming or (self.session is not None and not self.pending)))

    def new_session(self):
        """Prepare a fresh conversation, reusing the warm Hermes process when idle."""
        if (self.process is None or not self.initialized or self.stopping
                or self.command != self._started_command
                or (self.pending and not self.warming)):
            self.close()
            return
        if self.warming:
            self._after_warm = None
            return
        if self.session and not self.used:
            return
        self.session = None
        self.permissions.clear()
        self.turn_complete = False
        self.queued = False
        self.used = False
        self.warm()

    def list_sessions(self, callback):
        """List recent sessions on an already-warm, idle process."""
        if (self.process is None or not self.initialized or self.pending
                or self.stopping or self.command != self._started_command):
            return False
        self._list_callback = callback
        self.listing = True
        self.rows = []
        self.request("session/list")
        return True

    def browse(self, session=None, cwd=None):
        target_cwd = cwd or str(Path.home())
        if (session is not None and self.process is not None and not self.stopping
                and self.command == self._started_command):
            if self.initialized and not self.pending:
                self.session = None
                self.loading = session
                self.cwd = target_cwd
                self.listing = False
                self.warming = False
                self.queued = False
                self.used = True
                self.request("session/load", sessionId=self.loading, cwd=self.cwd, mcpServers=[])
                return
            if self.warming and self.pending == "initialize":
                self.warming = False
                self.loading = session
                self.cwd = target_cwd
                self.listing = False
                self.used = True
                return
            if self.warming and self.pending == "session/new":
                self._after_warm = ("load", session, target_cwd)
                self.used = True
                return
        self.close()
        self.loading = session
        self.cwd = target_cwd
        self.listing = session is None
        self.used = session is not None
        self.rows = []
        try:
            self.start()
        except OSError:
            self.fail("Could not start Hermes.")

    def submit(self, text, attachments=()):
        if self.process is not None and self.command != self._started_command:
            self.close()
        if self.pending and not self.warming and not (self.listing and self._list_callback):
            return
        self.attachments = list(attachments)
        self.text = text
        self.used = True
        self._after_warm = None
        if self.warming:
            self.warming = False
            self.queued = True
            return
        if self.listing and self._list_callback:
            self.queued = True
            return
        self.listing = False
        self.loading = None
        if self.session:
            self.prompt()
        elif self.process is not None and self.initialized:
            self.queued = True
            self.request("session/new", cwd=str(Path.home()), mcpServers=[])
        else:
            self.queued = True
            try:
                self.start()
            except OSError:
                self.queued = False
                self.fail("Cannot start Hermes. Check hermes acp --check in Terminal.")

    def prompt(self):
        self.turn_complete = False
        self.request("session/prompt", sessionId=self.session,
                     prompt=[{"type": "text", "text": self.text}, *self.attachments])

    def receive(self, proc, msg):
        if proc is not self.process:
            return
        method, ident = msg.get("method"), msg.get("id")
        if method:
            params = msg.get("params") or {}
            active = (self.pending == "session/prompt" and not self.stopping
                      and params.get("sessionId") == self.session)
            if (method == "session/update" and self.pending == "session/load"
                    and params.get("sessionId") == self.loading):
                item = params.get("update") or {}
                if item.get("sessionUpdate") in ("user_message_chunk", "agent_message_chunk"):
                    content = item.get("content")
                    text = content.get("text", "") if isinstance(content, dict) else ""
                    self.event("replay", (item["sessionUpdate"], text))
            elif method == "session/update" and active:
                update = params.get("update") or {}
                kind = update.get("sessionUpdate")
                if kind == "agent_message_chunk":
                    content = update.get("content")
                    text = content.get("text", "") if isinstance(content, dict) else ""
                    self.event("text", text)
                elif kind in ("tool_call", "tool_call_update"):
                    self.event("tool", update)
            elif method == "session/request_permission" and ident is not None:
                options = {o["kind"]: o["optionId"] for o in params.get("options", [])
                           if isinstance(o, dict) and "kind" in o and "optionId" in o}
                if active and "allow_once" in options and isinstance(params.get("toolCall"), dict):
                    self.permissions[ident] = options
                    self.event("approval", (ident, params["toolCall"]))
                else:
                    self.send(id=ident, result={"outcome": {"outcome": "cancelled"}})
            elif ident is not None:
                self.send(id=ident, error={"code": -32601, "message": "Unsupported method"})
            return
        if ident != self.serial or not self.pending:
            return
        if "error" in msg:
            err = msg["error"]
            detail = err.get("message", "Hermes error.") if isinstance(err, dict) else str(err)
            self.fail("Stopped." if self.stopping else detail)
            return
        result = msg.get("result") or {}
        if self.pending == "initialize":
            self.initialized = True
            if self.listing:
                self.request("session/list")
            elif self.loading:
                self.request("session/load", sessionId=self.loading, cwd=self.cwd, mcpServers=[])
            else:
                self.request("session/new", cwd=str(Path.home()), mcpServers=[])
        elif self.pending == "session/list":
            self.rows.extend(result.get("sessions", []))
            if result.get("nextCursor") and len(self.rows) < 500:
                self.request("session/list", cursor=result["nextCursor"])
            elif self._list_callback:
                cb, self._list_callback = self._list_callback, None
                self.listing = False
                self.pending = None
                cb("sessions", self.rows)
                if self.queued:
                    if self.session:
                        self.queued = False
                        self.prompt()
                    else:
                        self.request("session/new", cwd=str(Path.home()), mcpServers=[])
            else:
                self.close()
                self.event("sessions", self.rows)
        elif self.pending == "session/load":
            self.session = self.loading
            self.pending = self.loading = None
            self.event("done", "")
        elif self.pending == "session/new":
            model = (result.get("models") or {}).get("currentModelId", "")
            self.session = result["sessionId"]
            self.model = model
            self.pending = None
            was_warming = self.warming
            self.warming = False
            if self._after_warm:
                action, self._after_warm = self._after_warm, None
                if action[0] == "load":
                    self.session = None
                    self.loading, self.cwd = action[1], action[2]
                    self.request("session/load", sessionId=self.loading, cwd=self.cwd, mcpServers=[])
                    return
            if self.queued:
                self.queued = False
                self.event("ready", model)
                self.prompt()
            elif was_warming:
                self.event("ready", model)
            else:
                self.event("ready", model)
                self.prompt()
        else:
            self.pending = None
            self.permissions.clear()
            stopped = self.stopping or result.get("stopReason") == "cancelled"
            self.turn_complete = not stopped and result.get("stopReason") == "end_turn"
            self.stopping = False
            self.event("done", "Stopped." if stopped else "")

    def decide(self, ident, allow):
        options = self.permissions.pop(ident, None)
        if options is None:
            return
        option = options.get("allow_once" if allow else "reject_once")
        outcome = ({"outcome": "selected", "optionId": option} if option is not None
                   else {"outcome": "cancelled"})
        self.send(id=ident, result={"outcome": outcome})

    def cancel(self):
        if not self.pending or self.stopping:
            return
        if not self.session:
            self.fail("Stopped.")
            return
        self.stopping = True
        for ident in list(self.permissions):
            self.decide(ident, False)
        self.send(method="session/cancel", params={"sessionId": self.session})
        GLib.timeout_add_seconds(5, self.timeout, self.serial)

    def disconnected(self, proc):
        if proc is not self.process:
            return
        self.unavailable = True
        if self.is_unused_warm():
            self.close()
            return
        if not self.pending:
            self.close()
            self.event("offline", "Hermes disconnected. Your next message starts a new session.")
        else:
            self.fail("Hermes disconnected. Check hermes acp --check and hermes model.")

    def fail(self, message):
        silent = self.warming and not self.queued and self._after_warm is None
        cb, queued = self._list_callback, self.queued
        self.close()
        if cb:
            cb("error", message)
        if not silent and (not cb or queued):
            self.event("error", message)

    def close(self):
        proc, self.process = self.process, None
        self.pending = self.session = self.loading = None
        self.listing = self.warming = self.queued = self.initialized = self.used = False
        self._after_warm = self._list_callback = None
        self.permissions.clear()
        self.stopping = False
        if proc:
            if self.outgoing is not None:
                self.outgoing.put(None)
            def signal_group(sig):
                try:
                    if proc.pid > 0:
                        os.killpg(proc.pid, sig)
                    else:
                        proc.send_signal(sig)
                except (ProcessLookupError, PermissionError, OSError):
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
