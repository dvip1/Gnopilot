"""Claude Code's subagents: its task events and child messages, as subagent updates.

Claude Code reports a subagent three ways, and which ones arrive depends on its version and on
whether the subagent runs in the background:
- the Agent tool call in its parent, and that call's result;
- "system" messages about a task: started, progress, updated, notification;
- the child's own messages, marked with the tool call that started it.
The tool call's ID names the subagent throughout. A task ID is only known once it has started."""
import re

from .agents import mapping, records
from .const import MAX_LINE, TOOL_OUTPUT_RANGE

TOOLS = ("Agent", "Task")
TASK_TYPES = ("local_agent", "remote_agent")
STATUS = {"pending": "pending", "running": "running", "completed": "completed", "failed": "failed",
          "error": "failed", "killed": "interrupted", "stopped": "interrupted", "cancelled": "interrupted"}
# The note Claude Code puts before a report that it hands to the parent agent.
HAND_BACK = re.compile(r"\[Subagent hand-back\][^\n]*The report follows:\n")
TRAILER = re.compile(r"\n+agentId: [\w-]+ \(use SendMessage[^\n]*\)[\s\S]*$")
OUTPUT = 8000


def block_text(content):
    if isinstance(content, str):
        return content
    return "\n".join(block["text"] for block in records(content)
                     if block.get("type") == "text" and isinstance(block.get("text"), str))


def report_text(content):
    """A finished subagent's own words, without the notes meant for its parent."""
    text = block_text(content)
    if found := HAND_BACK.search(text):
        text = text[found.end():]
    return TRAILER.sub("", text).strip()


def call_fields(ident, name, raw, kinds):
    """One tool call of a subagent, in the same terms as the parent's own calls."""
    call = {"toolCallId": ident, "title": str(raw.get("command") or name or "Tool")[:2000],
            "status": "in_progress", "kind": kinds.get(name)}
    if len(str(raw)) <= OUTPUT:
        call["rawInput"] = raw
    else:
        call["rawInput"] = {key: value[:2000] if isinstance(value, str) else value for key, value in raw.items()
                            if isinstance(value, (str, int, float, bool))}
    if kinds.get(name) == "edit" and isinstance(raw.get("file_path"), str):
        call["locations"] = [{"path": raw["file_path"]}]
    return call


class ClaudeSubagents:
    """Follows the subagents of one session. `emit(subagent_id, **fields)` sends an update."""

    def __init__(self, emit, kinds):
        self.emit = emit
        self.kinds = kinds
        self.reset()

    def reset(self):
        self.tasks = {}    # Task ID -> subagent ID.
        self.states = {}   # Subagent ID -> its last known state.
        self.titles = {}
        self.parents = {}
        self.detached = set()  # Those that do not hold up the agent that started them.
        self.said = {}     # Subagent ID -> the last thing it wrote, which becomes its result.
        self.serial = 0
        self.when = None   # While a stored conversation is read: when the current message was written.

    def running(self):
        return [ident for ident, status in self.states.items() if status in ("pending", "running")]

    def in_background(self, ident):
        """Whether it, or one above it, goes on after the reply that started it."""
        for _ in range(16):
            if not ident or ident in self.detached:
                return bool(ident)
            ident = self.parents.get(ident)
        return False

    def turn_over(self, status):
        """The turn ended, and with it everything it was still waiting for."""
        for ident in self.running():
            if not self.in_background(ident):
                self.report(ident, status=status)

    def task_of(self, ident):
        return next((task for task, known in self.tasks.items() if known == ident), None)

    def report(self, ident, *, status=None, **fields):
        if status:
            self.states[ident] = status
            fields["status"] = status
            if status in ("completed", "failed", "interrupted"):
                fields["canStop"] = False
            if self.when is not None and status not in ("running", "unknown"):
                fields["startedAt" if status == "pending" else "finishedAt"] = self.when
        if self.when is not None:
            fields["replay"] = True
        self.emit(ident, **fields)

    def launch(self, ident, raw, parent=""):
        if not isinstance(ident, str) or not ident or ident in self.states:
            return
        title = str(raw.get("description") or raw.get("name") or "")
        self.titles[ident], self.parents[ident] = title, parent
        self.report(ident, status="pending", title=title, prompt=str(raw.get("prompt") or "")[:OUTPUT],
                    agentType=str(raw.get("subagent_type") or ""), model=str(raw.get("model") or ""),
                    parentSubagentId=parent)

    def settle(self, ident, block, details=None):
        """The parent received the call's result. A background one only says that it was started."""
        details = mapping(details)
        if details.get("status") == "async_launched" or details.get("isAsync"):
            if isinstance(details.get("agentId"), str):
                self.tasks[details["agentId"]] = ident
            self.detached.add(ident)
            if self.states.get(ident) == "pending":
                self.report(ident, status="running", canStop=bool(self.task_of(ident)))
            return
        text = report_text(block.get("content"))
        if block.get("is_error"):
            self.report(ident, status="failed", message=text[:OUTPUT])
        elif self.states.get(ident) in ("pending", "running", "completed"):
            self.report(ident, status="completed", message=(self.said.get(ident) or text)[:OUTPUT])

    def system(self, message):
        """Whether this system message was about a subagent."""
        subtype, task = message.get("subtype"), message.get("task_id")
        if not isinstance(task, str) or subtype not in ("task_started", "task_progress", "task_updated",
                                                        "task_notification"):
            return False
        ident = self.tasks.get(task)
        if subtype == "task_started":
            if message.get("task_type") not in TASK_TYPES and not message.get("subagent_type"):
                return False  # A background command, not an agent.
            if ident is None:
                call = message.get("tool_use_id")
                ident = call if isinstance(call, str) and call else task
                self.tasks[task] = ident
            title = str(message.get("description") or "")
            self.titles.setdefault(ident, title)
            fields = {} if ident in self.states else {"title": title}
            if message.get("prompt") and ident not in self.states:
                fields["prompt"] = str(message["prompt"])[:OUTPUT]
            self.said.pop(ident, None)
            if message.get("is_backgrounded"):
                self.detached.add(ident)
            self.report(ident, status="running", agentType=str(message.get("subagent_type") or ""),
                        canStop=True, **fields)
            return True
        if ident is None:
            return False
        usage = mapping(message.get("usage"))
        fields = {"tokens": usage["total_tokens"]} if isinstance(usage.get("total_tokens"), int) else {}
        if subtype == "task_progress":
            self.report(ident, progress=str(message.get("description") or "")[:200], **fields)
        elif subtype == "task_updated":
            if mapping(message.get("patch")).get("is_backgrounded"):
                self.detached.add(ident)
            status = STATUS.get(mapping(message.get("patch")).get("status"))
            # The notification that follows a finished task carries its result as well.
            if status in ("pending", "running"):
                self.report(ident, status=status, canStop=True)
        else:
            status = STATUS.get(message.get("status"), "completed")
            text = self.said.get(ident) or ""
            if not text and (message.get("summary_is_report") or status == "failed"):
                text = str(message.get("summary") or "")
            self.report(ident, status=status, message=text[:OUTPUT], **fields)
        return True

    def child(self, message, ident=None, replay=False):
        """One message written by, or for, a subagent."""
        ident = ident or message.get("parent_tool_use_id")
        if message.get("type") not in ("assistant", "user") or not isinstance(ident, str):
            return
        body = mapping(message.get("message"))
        steps, fields = [], {}
        if message["type"] == "assistant":
            if isinstance(body.get("model"), str) and not body["model"].startswith("<"):
                fields["model"] = body["model"]
            for block in records(body.get("content")):
                if block.get("type") == "text" and isinstance(block.get("text"), str) and block["text"].strip():
                    self.serial += 1
                    self.said[ident] = block["text"]
                    steps.append({"id": f"text-{self.serial}", "kind": "text", "text": block["text"]})
                elif block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                    raw = mapping(block.get("input"))
                    if block.get("name") in TOOLS and not replay:
                        self.launch(block["id"], raw, parent=ident)
                    steps.append({"id": block["id"], "kind": "tool",
                                  "call": call_fields(block["id"], block.get("name"), raw, self.kinds)})
        else:
            for block in records(body.get("content")):
                if block.get("type") != "tool_result" or not isinstance(block.get("tool_use_id"), str):
                    continue
                if block["tool_use_id"] in self.states:
                    self.settle(block["tool_use_id"], block, message.get("tool_use_result"))
                steps.append({"id": block["tool_use_id"], "kind": "tool", "call": {
                    "toolCallId": block["tool_use_id"], "status": "failed" if block.get("is_error") else "completed",
                    "rawOutput": block_text(block.get("content"))[:min(OUTPUT, TOOL_OUTPUT_RANGE[1])]}})
        if not steps and not fields:
            return
        if ident not in self.states and not replay:
            self.report(ident, status="running", title=str(message.get("task_description") or ""))
        self.report(ident, steps=steps, **fields)


def saved_agents(transcript):
    """(tool call, agent ID) of each subagent stored beside a conversation."""
    import json
    folder = transcript.with_suffix("") / "subagents"
    try:
        found = sorted(folder.glob("agent-*.meta.json"), key=lambda path: path.stat().st_mtime)[-200:]
    except OSError:
        return {}
    agents = {}
    for path in found:
        try:
            if path.is_symlink() or path.stat().st_size > 65536:
                continue
            data = mapping(json.loads(path.read_text()))
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(data.get("toolUseId"), str):
            agents[data["toolUseId"]] = path.name.removeprefix("agent-").removesuffix(".meta.json")
    return agents


def saved_messages(transcript, agent, limit=4 * 1024 * 1024):
    """The end of one stored subagent's own conversation, at most `limit` bytes of it."""
    import json
    if not re.fullmatch(r"[\w-]{1,80}", agent):
        return
    path = transcript.with_suffix("") / "subagents" / f"agent-{agent}.jsonl"
    try:
        if path.is_symlink():
            return
        with path.open("rb") as stream:
            if (size := path.stat().st_size) > limit:
                stream.seek(size - limit)
                stream.readline()  # Probably half a line.
            while line := stream.readline(MAX_LINE + 1):
                if len(line) > MAX_LINE:
                    return
                try:
                    entry = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(entry, dict) and entry.get("type") in ("user", "assistant"):
                    yield entry
    except OSError:
        return
