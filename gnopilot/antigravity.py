"""Antigravity ACP extensions that affect the desktop's presentation and choices."""
import json

from .agents import mapping
from .const import TOOL_OUTPUT_LIMIT, TOOL_OUTPUT_RANGE


def native_fields(value):
    if isinstance(value, str) and len(value) <= TOOL_OUTPUT_LIMIT:
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return mapping(value)


def first_string(data, keys):
    return next((data[key] for key in keys if isinstance(data.get(key), str) and data[key].strip()), "")


def normalize_tool(call, previous=None, *, approval=False):
    """Show the actual command/path and compact output, including Gemini's camel-case fields."""
    result = dict(call)
    raw = native_fields(call.get("rawInput"))
    out = native_fields(call.get("rawOutput"))
    command = (first_string(raw, ("CommandLine", "commandLine", "command_line", "command"))
               or first_string(out, ("commandLine", "command_line")))
    if approval and previous and not command:
        command = first_string(native_fields(previous.get("rawInput")), ("command", "CommandLine"))
    path = first_string(raw, ("TargetFile", "target_file", "AbsolutePath", "absolute_path",
                              "Path", "File", "DirectoryPath"))
    if command:
        result["rawInput"] = {**raw, "command": command}
        if approval:
            result["title"] = "Run command"
        elif not result.get("title") or result["title"] in ("Run command", "Run run_command"):
            result["title"] = command
    elif path and approval:
        result["rawInput"] = {**raw, "path": path}
    if output := first_string(out, ("combinedOutput", "combined_output", "stdout", "output")):
        result["rawOutput"] = output[:TOOL_OUTPUT_RANGE[1]] + ("…" if len(output) > TOOL_OUTPUT_RANGE[1] else "")
    if isinstance(raw.get("steps"), list) and result.get("title") == "Run update_steps":
        steps = [("✓ " if s.get("status") in ("done", "completed") else
                  "• " if s.get("status") == "in_progress" else "○ ") + s["title"]
                 for s in raw["steps"] if isinstance(s, dict) and isinstance(s.get("title"), str)]
        if steps:
            result["title"] = "Task plan"
            result["rawOutput"] = "\n".join(steps)
    return result


def quota_lines(result):
    """Summarize agy usage --json. Only quota names, remaining fractions and resets leave the CLI."""
    groups = mapping(mapping(result.get("command")).get("data")).get("groups")
    lines = []
    for group in groups if isinstance(groups, list) else []:
        for bucket in mapping(group).get("buckets", []):
            bucket = mapping(bucket)
            remaining = bucket.get("remaining_fraction")
            if isinstance(remaining, (int, float)) and 0 <= remaining <= 1:
                name = str(bucket.get("name") or bucket.get("window") or group.get("name") or "Usage")
                lines.append(f"{name}: {round(remaining * 100)}% remaining")
    return lines
