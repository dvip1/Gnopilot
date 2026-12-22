"""Use reported tool workdirs, and the files tools touch, to follow the project the agent works in."""
from dataclasses import dataclass
import json
import re
from pathlib import Path
import shlex

from .antigravity import first_string, native_fields
from .spaces import SPACE_HINT_END, SPACE_HINT_START
from .workspace_files import resolve_workspace_root
from .workspace_git import git_worktree_root


@dataclass(frozen=True)
class WorkspaceEvidence:
    path: Path
    explicit: bool = False


def workspace_prompt(folder=None, project_folders=()):
    current = (f"Current project folder: {json.dumps(str(folder), ensure_ascii=False)}. "
               "Use this folder for project tools unless the task moves to a different project.\n"
               if folder else "")
    places = (f"The user keeps projects in: {json.dumps([str(p) for p in project_folders], ensure_ascii=False)}.\n"
              if project_folders and not folder else "")
    return (
        SPACE_HINT_START + current + places
        + "For local project work, locate the project requested by the user and work in its folder. "
        "When choosing or switching project folders, run `pwd -P` in that folder so Gnopilot "
        "can follow it in Files and Diff. For ordinary conversation, skip this."
        + SPACE_HINT_END
    )


def _path(value, base=None):
    if not isinstance(value, str) or not value or len(value) > 4096 or not value.isprintable():
        return None
    try:
        path = Path(value).expanduser()
    except (ValueError, RuntimeError):
        return None
    if path.is_absolute():
        return path
    if base is not None and not value.startswith("-"):
        return base / path
    return None


def _shell_words(command, *, unwrap=True):
    """Inspect a simple command prefix as data. Never run or expand it."""
    if not command or len(command) > 4096:
        return []
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return []
    if (unwrap and len(words) == 3 and words[1] in ("-c", "-lc", "-cl")
            and Path(words[0]).name in ("sh", "bash", "zsh", "dash")):
        return _shell_words(words[2], unwrap=False)
    return words


def tool_workspace(call, session_cwd, output=""):
    """Prefer a deliberate pwd report, then completed shell or edit evidence."""
    if call.get("status") != "completed":
        return None
    raw = native_fields(call.get("rawInput"))
    outcome = native_fields(call.get("rawOutput"))
    if any(type(data.get(key)) is int and data[key] != 0
           for data in (raw, outcome) for key in ("exitCode", "exit_code")):
        return None
    cwd_keys = ("cwd", "Cwd", "workdir", "WorkDir", "Workdir", "working_dir",
                "workingDirectory", "WorkingDirectory", "working_directory")
    cwd = _path(first_string(raw, cwd_keys) or first_string(call, cwd_keys))
    command = first_string(raw, ("command", "CommandLine", "commandLine", "command_line", "cmd"))
    if not command and call.get("title") in ("pwd", "pwd -P"):
        command = call["title"]
    words = _shell_words(command)
    base = cwd or _path(session_cwd)
    destination = None
    if len(words) >= 2 and words[0] == "cd" and (len(words) == 2 or words[2] == "&&"):
        if not any(char in words[1] for char in "$`*?{}"):
            destination = _path(words[1], base)
        words = words[3:]
    if words in (["pwd"], ["pwd", "-P"]):
        cwd_output = first_string(outcome, ("stdout", "output", "combinedOutput", "combined_output"))
        reported = _path((cwd_output or output).strip())
        if reported is not None:
            return WorkspaceEvidence(reported, explicit=words[-1] == "-P")
    if destination is None and len(words) >= 3 and words[:2] == ["git", "-C"]:
        if not any(char in words[2] for char in "$`*?{}"):
            destination = _path(words[2], base)
    if destination is not None or cwd is not None:
        return WorkspaceEvidence(destination or cwd)
    if call.get("kind") == "edit":
        locations = call.get("locations")
        target = first_string(raw, ("file_path", "TargetFile", "AbsolutePath", "path"))
        if isinstance(locations, list) and locations:
            target = locations[0].get("path") if len(locations) == 1 and isinstance(locations[0], dict) else None
        if path := _path(target, base):
            return WorkspaceEvidence(path.parent)
    return None


STAY = 6  # Points for the project a chat is already in, so one look elsewhere never moves it.
MOVE = 3  # Points a chat without a project needs: one edit or working folder, or three files read.


def tool_mentions(call, session_cwd, output=""):
    """Folders a completed tool call worked with, as (path, points)."""
    evidence = tool_workspace(call, session_cwd, output)
    found = [(evidence.path, MOVE)] if evidence is not None else []
    if call.get("status") != "completed":
        return found
    raw = native_fields(call.get("rawInput"))
    base = _path(session_cwd)
    points = MOVE if call.get("kind") == "edit" else 1
    targets = [first_string(raw, ("file_path", "TargetFile", "AbsolutePath", "path", "notebook_path"))]
    targets += [entry.get("path") for entry in call.get("locations") or () if isinstance(entry, dict)]
    command = first_string(raw, ("command", "CommandLine", "commandLine", "command_line", "cmd")) or ""
    targets += [word for word in re.findall(r"(?<![\w.:/~-])(?:~|/)[^\s'\"`<>|;&()$*?{}\[\]=,]+", command[:4096])
                if word.count("/") > 1]
    files = [path for target in dict.fromkeys(targets) if (path := _path(target, base)) is not None]
    return found + [(path, points) for path in files[:8]]


class ProjectVotes:
    """Adds up where a chat's tools worked and names a project once it clearly leads."""

    def __init__(self, current=None):
        self.current = current
        self.points = {current: STAY} if current is not None else {}

    def add(self, votes):
        """Count one tool call. Returns the project to move to, or None."""
        best = {}
        for project, points in votes:
            if project is not None:
                best[project] = max(best.get(project, 0), points)
        for project, points in best.items():
            self.points[project] = self.points.get(project, 0) + points
        if not best:
            return None
        ranked = sorted(self.points.items(), key=lambda item: -item[1])
        leader, points = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else 0
        if leader == self.current or points < MOVE or points == second:
            return None
        self.current = leader
        return leader


def locate_file(path, scratch, owner=None):
    """The checkout around a file or folder a tool used, or its project without Git."""
    path = Path(path)
    folder = path if path.is_dir() else path.parent
    return locate_project(WorkspaceEvidence(folder), scratch) or (owner(folder) if owner else None)


def locate_project(evidence, scratch):
    """Resolve a project directory or linked worktree using a read-only Git query."""
    directory = resolve_workspace_root(str(evidence.path))
    if not directory.available:
        return None
    path = directory.resolved
    scratch = Path(scratch).resolve()
    if path == scratch:
        return None
    root = git_worktree_root(path)
    if root is not None and root not in scratch.parents:
        return root if resolve_workspace_root(str(root)).available else None
    if evidence.explicit and path not in scratch.parents and path != Path("/tmp"):
        return path
    return None
