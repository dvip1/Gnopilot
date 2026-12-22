"""Plain words for what an agent did: one phrase per tool call and one summary per run of calls."""
import shlex
from pathlib import PurePath
from urllib.parse import urlsplit

COMMAND_KEYS = ("command", "commandLine", "command_line", "CommandLine", "cmd")
PATH_KEYS = ("path", "file_path", "filePath", "notebook_path")
SEARCH_KEYS = ("pattern", "query", "regex")
# ACP tool kinds, folded into the few that read differently to a person.
KINDS = {"read": "read", "search": "search", "edit": "edit", "delete": "delete", "move": "move",
         "execute": "command", "fetch": "web"}
# Agents that report a bare tool name instead of a kind.
NAMES = {"read": "read", "notebookread": "read", "grep": "search", "glob": "search", "ls": "search",
         "edit": "edit", "write": "edit", "multiedit": "edit", "notebookedit": "edit", "bash": "command",
         "webfetch": "web", "websearch": "web", "web search": "web", "task": "subagent", "agent": "subagent"}
ICONS = {"read": "document-open-symbolic", "search": "system-search-symbolic",
         "edit": "document-edit-symbolic", "delete": "user-trash-symbolic", "move": "document-send-symbolic",
         "command": "utilities-terminal-symbolic", "web": "web-browser-symbolic",
         "subagent": "system-users-symbolic", "other": "applications-utilities-symbolic"}
# Summary order, then (once, many) with the verb already in the past tense.
SUMMARY = {"read": ("read 1 file", "read {} files"), "search": ("searched once", "searched {} times"),
           "edit": ("edited 1 file", "edited {} files"), "delete": ("deleted 1 file", "deleted {} files"),
           "move": ("moved 1 file", "moved {} files"), "command": ("ran 1 command", "ran {} commands"),
           "web": ("used the web once", "used the web {} times"),
           "subagent": ("started 1 subagent", "started {} subagents"), "other": ("used 1 tool", "used {} tools")}
SUMMARY_PARTS = 3
RUN_SECONDS = 10  # A run shows its time only when it was long enough to notice.
COMMAND_SECONDS = 3


def first_text(raw, keys):
    for key in keys:
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, list) and value and all(isinstance(part, str) for part in value):
            text = " ".join(value).strip()
            if text:
                return text
    return ""


def fields(call):
    raw = call.get("rawInput")
    return raw if isinstance(raw, dict) else {}


def tool_command(call):
    raw = call.get("rawInput")
    return raw.strip() if isinstance(raw, str) else first_text(fields(call), COMMAND_KEYS)


def tool_path(call):
    raw = fields(call)
    return next((raw[key].strip() for key in PATH_KEYS
                 if isinstance(raw.get(key), str) and raw[key].strip()), "")


def tool_paths(call):
    """Every file a call names: its input, its diffs, then the locations the agent reported."""
    if path := tool_path(call):
        return [path]
    for field, kind in (("content", "diff"), ("locations", None)):
        items = call.get(field)
        paths = [item["path"] for item in items if isinstance(item, dict) and isinstance(item.get("path"), str)
                 and item["path"] and (kind is None or item.get("type") == kind)] if isinstance(items, list) else []
        if paths:
            return list(dict.fromkeys(paths))
    return []


def tool_kind(call):
    kind = KINDS.get(call.get("kind"))
    if kind:
        return kind
    name = str(call.get("title") or "").strip().lower()
    if name in NAMES:
        return NAMES[name]
    return "command" if first_text(fields(call), COMMAND_KEYS) else "other"


def one_line(command):
    """A command as a person would type it: one line, without the agent's own shell wrapper."""
    text = " ".join(command.split())
    try:
        parts = shlex.split(command)
    except ValueError:
        return text
    if len(parts) == 3 and PurePath(parts[0]).name in ("bash", "sh", "zsh") and parts[1] in ("-c", "-lc"):
        return " ".join(parts[2].split())
    return text


def describe(call):
    """(kind, while it runs, once it is done) for one tool call."""
    kind, raw = tool_kind(call), fields(call)
    title = " ".join(str(call.get("title") or "").split()) or "Tool"
    paths = tool_paths(call)
    name = PurePath(paths[0]).name or paths[0] if paths else ""
    if len(paths) > 1:
        name = f"{len(paths)} files"
    if kind == "command":
        command = one_line(tool_command(call)) or title
        return kind, f"Running {command}", command
    if kind == "search":
        if query := first_text(raw, SEARCH_KEYS):
            query = " ".join(query.split())
            return kind, f"Searching for “{query}”", f"Searched for “{query}”"
    elif kind == "web":
        url = first_text(raw, ("url", "uri"))
        host = urlsplit(url).netloc if "://" in url else url
        if host:
            return kind, f"Opening {host}", f"Opened {host}"
        if query := first_text(raw, SEARCH_KEYS):
            return kind, f"Searching the web for “{query}”", f"Searched the web for “{query}”"
    elif kind == "subagent":
        task = first_text(raw, ("description", "name"))
        if task:
            return kind, f"Starting {task}", f"Started {task}"
    elif name and kind in ("read", "edit", "delete", "move"):
        doing, done = {"read": ("Reading", "Read"), "edit": ("Editing", "Edited"),
                       "delete": ("Deleting", "Deleted"), "move": ("Moving", "Moved")}[kind]
        return kind, f"{doing} {name}", f"{done} {name}"
    return kind, title, title


def done_alone(call):
    """The summary of a run with one action, which names the action itself."""
    kind, _, done = describe(call)
    return f"Ran {done}" if kind == "command" else done


def summarize(calls):
    """“Read 2 files, edited 1 file, ran 3 commands”: distinct files, at most three phrases."""
    counts = {}
    for index, call in enumerate(calls):
        kind = tool_kind(call)
        found = tool_paths(call) if kind in ("read", "edit", "delete", "move") else []
        counts.setdefault(kind, set()).update(found or [index])
    parts = [(once if len(counts[kind]) == 1 else many.format(len(counts[kind])))
             for kind, (once, many) in SUMMARY.items() if kind in counts]
    if len(parts) > SUMMARY_PARTS:
        parts[SUMMARY_PARTS:] = [f"{len(parts) - SUMMARY_PARTS} more"]
    text = ", ".join(parts)
    return text[:1].upper() + text[1:]


def duration(seconds):
    seconds = int(seconds)
    return f"{seconds} s" if seconds < 60 else f"{seconds // 60} min {seconds % 60} s"
