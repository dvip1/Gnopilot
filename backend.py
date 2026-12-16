"""One Hermes ACP stdio process per conversation. State lives on the GTK thread."""
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading

from gi.repository import GLib


class Hermes:
    def __init__(self, event, command=None):
        self.event = event
        self.command = command
        self.hermes = shutil.which("hermes") or str(Path.home() / ".local/bin/hermes")
        self.unavailable = not (command or os.access(self.hermes, os.X_OK))
        self.process = self.session = self.pending = None
        self.serial = 0
        self.permissions = {}
        self.stopping = False

    def start(self):
        env = os.environ.copy()
        for key in ("HERMES_YOLO", "G_APPLICATION_ID", "DESKTOP_STARTUP_ID", "XDG_ACTIVATION_TOKEN"):
            env.pop(key, None)
        self.unavailable = True
        self.process = subprocess.Popen(
            self.command or [self.hermes, "acp"], cwd=Path.home(), env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True
        )
        self.unavailable = False
        outgoing = self.outgoing = queue.SimpleQueue()
        proc = self.process

        def write():
            try:
                with proc.stdin:
                    while (data := outgoing.get()) is not None:
                        proc.stdin.write(data)
                        proc.stdin.flush()
            except OSError:
                GLib.idle_add(self.disconnected, proc)

        def read():
            try:
                with proc.stdout:
                    for line in proc.stdout:
                        try:
                            msg = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(msg, dict):
                            GLib.idle_add(self.receive, proc, msg)
            finally:
                GLib.idle_add(self.disconnected, proc)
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

    def browse(self, session=None, cwd=None):
        self.close()
        self.loading = session
        self.cwd = cwd or str(Path.home())
        self.listing = session is None
        self.rows = []
        try:
            self.start()
        except OSError:
            self.fail("Could not start Hermes.")

    def submit(self, text, attachments=()):
        if self.pending:
            return
        self.listing = False
        self.loading = None
        self.attachments = list(attachments)
        self.text = text
        if self.session:
            self.prompt()
        else:
            try:
                self.start()
            except OSError:
                self.fail("Cannot start Hermes. Check hermes acp --check in Terminal.")

    def prompt(self):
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
                item = params["update"]
                if item["sessionUpdate"] in ("user_message_chunk", "agent_message_chunk"):
                    self.event("replay", (item["sessionUpdate"], item["content"].get("text", "")))
            elif method == "session/update" and active:
                update = params["update"]
                kind = update["sessionUpdate"]
                if kind == "agent_message_chunk":
                    self.event("text", update["content"].get("text", ""))
                elif kind in ("tool_call", "tool_call_update"):
                    self.event("tool", update)
            elif method == "session/request_permission" and ident is not None:
                options = {o["kind"]: o["optionId"] for o in params.get("options", [])}
                if active and "allow_once" in options:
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
            self.fail("Stopped." if self.stopping else msg["error"]["message"])
            return
        result = msg.get("result") or {}
        if self.pending == "initialize":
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
            self.event("ready", model)
            self.prompt()
        else:
            self.pending = None
            self.permissions.clear()
            stopped = self.stopping or result.get("stopReason") == "cancelled"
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
        if proc is self.process:
            self.unavailable = True
        if proc is self.process and not self.pending:
            self.close()
            self.event("offline", "Hermes disconnected. Your next message starts a new session.")
        elif proc is self.process:
            self.fail("Hermes disconnected. Check hermes acp --check and hermes model.")

    def fail(self, message):
        self.close()
        self.event("error", message)

    def close(self):
        proc, self.process = self.process, None
        self.pending = self.session = None
        self.permissions.clear()
        self.stopping = False
        if proc:
            self.outgoing.put(None)
            proc.terminate()

            def reap():
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

            threading.Thread(target=reap, daemon=True).start()
