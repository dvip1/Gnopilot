"""Antigravity's subagents: the launch from its tool call, the rest from its own session records.

`agy acp` reports only that a subagent was started. What a child does is in the files that agy
keeps for every conversation, so those are read, never written: the parent's database names the
children of a call, and each child has a transcript. All of it is bounded and may be missing."""
import json
import os
from pathlib import Path
import re
import sqlite3

from .agents import mapping, records

TITLES = re.compile(r"(?:Running|Run) (start_subagent|invoke_subagent|swarm)\??")
IDENT = re.compile(r"[A-Za-z0-9-]{1,64}")
MAX_CHILDREN = 16
MAX_STEP = 1024 * 1024
MAX_ROWS = 200
TAIL = 256 * 1024
TEXT = 4000
INVOKE = 127        # The step type of a call that starts subagents.
KINDS = {"view_file": "read", "view_file_outline": "read", "list_dir": "search", "grep_search": "search",
         "find_by_name": "search", "run_command": "execute", "write_to_file": "edit", "replace_file_content": "edit",
         "multi_replace_file_content": "edit", "search_web": "fetch", "read_url_content": "fetch"}
# Steps that are not the result of a tool call.
OTHER_STEPS = {"PLANNER_RESPONSE", "USER_INPUT", "SYSTEM_MESSAGE", "ERROR_MESSAGE", "CHECKPOINT"}


def home():
    return Path(os.environ.get("GEMINI_HOME") or Path.home() / ".gemini") / "antigravity-acp"


def launches(call):
    """[(role, prompt)] when this tool call starts subagents, otherwise None."""
    if call.get("kind") not in (None, "other"):
        return None
    match = TITLES.fullmatch(str(call.get("title") or "").strip())
    if not match or mapping(call.get("_meta")).get("is_mcp_tool_call") is True:
        return None
    raw = call.get("rawInput")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            raw = {}
    raw = mapping(raw)
    if match[1] == "swarm":
        if str(raw.get("action") or "").strip().lower() != "add":
            return None
        name = str(raw.get("name") or "").strip().lstrip("@")
        tasks = [task for task in raw.get("tasks") or () if isinstance(task, str)] if isinstance(
            raw.get("tasks"), list) else []
        asked = raw.get("n") if isinstance(raw.get("n"), int) and not isinstance(raw.get("n"), bool) else 0
        count = min(max(len(tasks), asked, 1), MAX_CHILDREN)
        brief = str(raw.get("brief") or "").strip()
        return [((f"@{name}" if name else "Swarm worker") + (f" {index + 1}" if count > 1 else ""),
                 "\n\n".join(part for part in (brief, tasks[index] if index < len(tasks) else "") if part))
                for index in range(count)]
    entries = records(raw.get("Subagents")) or [raw]
    return [(str(entry.get("Role") or "Subagent"), str(entry.get("Prompt") or "")) for entry in entries[:MAX_CHILDREN]]


def proto_fields(data):
    """The length-delimited fields of one protobuf message."""
    found, at = [], 0

    def varint():
        nonlocal at
        value = shift = 0
        while shift < 64:
            byte = data[at]
            at += 1
            value |= (byte & 0x7F) << shift
            if byte < 0x80:
                return value
            shift += 7
        raise ValueError("varint")
    while at < len(data):
        key = varint()
        wire = key & 7
        if wire == 0:
            varint()
        elif wire in (1, 5):
            at += 8 if wire == 1 else 4
        elif wire == 2:
            size = varint()
            if at + size > len(data):
                raise ValueError("field")
            found.append((key >> 3, data[at:at + size]))
            at += size
        else:
            raise ValueError("wire type")
    if at > len(data):
        raise ValueError("message")
    return found


def _all(data, number):
    return [value for field, value in proto_fields(data) if field == number] if data is not None else []


def _one(data, number):
    return next(iter(_all(data, number)), None)


def _text(data, number):
    value = _one(data, number)
    return value.decode("utf-8", "replace") if value is not None else ""


def children(root, session, call_id, wanted):
    """The conversation IDs of the subagents one call started, in order, or [] when not proven."""
    path = root / "conversations" / f"{session}.db"
    if not IDENT.fullmatch(session) or path.is_symlink() or not path.is_file():
        return []
    # Calls that ran without a permission question are named after the step that made them.
    at = call_id.removeprefix(session + ":") if call_id.startswith(session + ":") else ""
    after = int(at) if re.fullmatch(r"[0-9]{1,9}", at) else -1
    try:
        db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=.2)
        try:
            rows = db.execute("SELECT step_payload FROM steps WHERE step_type = ? AND step_format = 0 AND idx > ?"
                              " AND length(step_payload) <= ? ORDER BY idx LIMIT ?",
                              (INVOKE, after, MAX_STEP, MAX_ROWS)).fetchall()
            planned = db.execute("SELECT step_payload FROM steps WHERE idx = ? AND length(step_payload) <= ?",
                                 (after, MAX_STEP)).fetchone() if after >= 0 else None
        finally:
            db.close()
        ids = [_text(call, 1) for call in _all(_one(planned[0], 20), 7)
               if _text(call, 2) in ("invoke_subagent", "start_subagent")] if planned else []
        if after >= 0 and len(ids) != 1:
            return []
        matches = []
        for (payload,) in rows:
            invoke = _one(payload, 143)
            if invoke is None:
                continue
            found = [_text(result, 1) for result in _all(invoke, 10)]
            asked = [(_text(spec, 2), _text(spec, 3)) for spec in _all(invoke, 9)]
            if not found or not all(map(IDENT.fullmatch, found)):
                continue
            if ids:
                if _text(_one(_one(payload, 5), 4), 1) == ids[0]:
                    return found if len(found) == len(asked) else []
            elif asked == wanted and len(found) == len(asked):
                matches.append(found)
        return matches[0] if len(matches) == 1 else []  # Two equal launches cannot be told apart.
    except (sqlite3.Error, ValueError, IndexError, TypeError, OSError):
        return []


def transcript(root, child):
    """The last steps a subagent recorded, or None while it has no readable transcript."""
    path = root / "brain" / child / ".system_generated" / "logs" / "transcript.jsonl"
    try:
        if not IDENT.fullmatch(child) or path.resolve(strict=True) != root.resolve() / path.relative_to(root):
            return None  # A link could lead to another conversation.
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            if size > TAIL:
                stream.seek(size - TAIL)
                stream.readline()
            lines = stream.read(TAIL).splitlines()
    except (OSError, RuntimeError, ValueError):
        return None
    steps = []
    for line in lines:
        try:
            step = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(step, dict) and isinstance(step.get("step_index"), int) and isinstance(step.get("type"), str):
            steps.append(step)
    return steps


def _argument(value):
    if isinstance(value, str):
        try:
            return json.loads(value)  # agy stores each argument as JSON text.
        except (ValueError, RecursionError):
            pass
    return value


def _call(ident, call, result):
    name = str(call.get("name") or "Tool")
    given = {key: _argument(value) for key, value in mapping(call.get("args")).items()}
    raw = {{"AbsolutePath": "path", "TargetFile": "path", "CommandLine": "command", "Query": "query",
            "Url": "url"}.get(key, key): value[:2000] if isinstance(value, str) else value
           for key, value in given.items() if isinstance(value, (str, int, float, bool))}
    state = str(mapping(result).get("status") or "").upper()
    status = ("in_progress" if result is None or state in ("RUNNING", "PENDING", "IN_PROGRESS")
              else "failed" if state in ("ERROR", "FAILED") else "completed")
    fields = {"toolCallId": ident, "title": name.replace("_", " ").capitalize(), "status": status, "rawInput": raw,
              "kind": KINDS.get(name)}
    output = mapping(result).get("content") or mapping(result).get("error")
    if isinstance(output, str) and status != "in_progress":
        fields["rawOutput"] = output[:TEXT]
    return fields


def read_steps(steps):
    """(status, result, steps, model) of one subagent's transcript."""
    found, result, model, status = [], "", "", "running"
    index = 0
    while index < len(steps):
        step = steps[index]
        index += 1
        kind, state = step["type"], str(step.get("status") or "").upper()
        content = step.get("content") if isinstance(step.get("content"), str) else ""
        if kind == "ERROR_MESSAGE":
            text = (step.get("error") if isinstance(step.get("error"), str) else "") or content
            if text.strip():
                found.append({"id": f"step-{step['step_index']}", "kind": "error", "text": text[:TEXT]})
        elif kind == "PLANNER_RESPONSE":
            calls = records(step.get("tool_calls"))
            if isinstance(step.get("model"), str):
                model = step["model"]
            if content.strip():
                found.append({"id": f"step-{step['step_index']}", "kind": "text", "text": content[:TEXT]})
            for number, call in enumerate(calls):
                while index < len(steps) and steps[index]["type"] == "CHECKPOINT":
                    index += 1
                answered = index < len(steps) and steps[index]["type"] not in OTHER_STEPS
                ident = f"step-{step['step_index']}-{number}"
                found.append({"id": ident, "kind": "tool",
                              "call": _call(ident, call, steps[index] if answered else None)})
                index += answered
            # Its last word: a finished reply that asks for no further action.
            done = not calls and state in ("DONE", "COMPLETED") and content.strip()
            status, result = ("completed", content[:8000]) if done else ("running", "")
        elif kind in ("USER_INPUT", "SYSTEM_MESSAGE") and step["step_index"] > 0:
            status, result = "running", ""  # It was given more to do.
    return status, result, found, model


class AntigravitySubagents:
    """Follows the subagents of one conversation. `emit(update)` receives subagent updates."""

    def __init__(self, emit):
        self.emit = emit
        self.calls = {}   # Tool call ID -> what is known about the subagents it started.

    def tool(self, session, call, *, replay=False):
        """Whether this tool call starts subagents, which are then shown as such instead."""
        ident = call.get("toolCallId")
        if not isinstance(ident, str):
            return False
        entry = self.calls.get(ident)
        found = launches({**entry["call"], **call} if entry else call)
        if found is None and entry is None:
            return False
        if entry is None:
            entry = self.calls[ident] = {"call": {}, "launches": [], "children": [], "states": {}, "open": True,
                                         "session": session, "replay": replay}
        entry["call"].update({key: value for key, value in call.items() if value is not None})
        if found and found != entry["launches"]:
            entry["launches"] = found
            for index, (role, prompt) in enumerate(found):
                self.report(ident, index, title=role, prompt=prompt[:8000])
        failed = call.get("status") == "failed"
        for index in range(len(entry["launches"])):
            if failed:
                output = call.get("rawOutput")
                self.report(ident, index, status="failed", message=output[:8000] if isinstance(output, str) else "")
            elif entry["states"].get(index) is None:
                self.report(ident, index, status="running")
        if failed:
            entry["open"] = False
        return True

    def report(self, ident, index, **fields):
        entry = self.calls[ident]
        if fields.get("status"):
            entry["states"][index] = fields["status"]
        self.emit({"sessionUpdate": "subagent_update", "itemType": "report", "provider": "agy",
                   "parentSessionId": entry["session"], "subagentId": f"{ident}#{index}", "callId": ident,
                   **({"replay": True} if entry["replay"] else {}), **fields})

    def waiting(self):
        """What a background reader needs to look for news, as plain data."""
        return [(ident, entry["session"], list(entry["launches"]), list(entry["children"]))
                for ident, entry in self.calls.items() if entry["open"]]

    def apply(self, news):
        """Take over what `look` found. Called where `emit` may be."""
        for ident, found, readings in news:
            entry = self.calls.get(ident)
            if entry is None:
                continue
            entry["children"] = found
            for index, reading in enumerate(readings):
                if reading is None or index >= len(entry["launches"]):
                    continue
                status, result, steps, model = reading
                last = next((step["call"] for step in reversed(steps) if step["kind"] == "tool"), None)
                running = status == "running" and last and last["status"] == "in_progress"
                self.report(ident, index, status=status, message=result, steps=steps, model=model,
                            **({"progress": describe_call(last)} if running else {}))
            states = [entry["states"].get(index) for index in range(len(entry["launches"]))]
            entry["open"] = any(state not in ("completed", "failed", "interrupted", "unknown") for state in states)

    def turn_over(self):
        """The reply is finished. A subagent without readable records has no known outcome."""
        for ident, entry in self.calls.items():
            if entry["open"] and not entry["children"]:
                entry["open"] = False
                for index in range(len(entry["launches"])):
                    if entry["states"].get(index) in ("pending", "running"):
                        self.report(ident, index, status="unknown")


def describe_call(call):
    from .activity import describe
    return describe(call)[1]


def look(waiting, root=None):
    """Read the records of open calls. Touches only files, so it can run beside the interface."""
    root, news = root or home(), []
    for ident, session, wanted, known in waiting:
        found = known or children(root, session, ident, wanted)
        readings = []
        for child in found[:MAX_CHILDREN]:
            steps = transcript(root, child)
            readings.append(read_steps(steps) if steps else None)
        if found:
            news.append((ident, found, readings))
    return news
