"""Read-only, bounded, cancellable Git status and unified patch inspection.

Pure Python (no GTK imports). Never executes Git write operations, shell commands,
external diff drivers, textconv helpers, or fsmonitor daemons.
"""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import time

from .workspace_files import MAX_UNTRACKED_BYTES, read_workspace_file

GIT_TIMEOUT_SECONDS = 8.0
MAX_STATUS_BYTES = 2 * 1024 * 1024
MAX_DIFF_BYTES = 1 * 1024 * 1024
MAX_STATUS_ITEMS = 1000
MAX_PATCH_LINES = 4000

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")

_SAFE_GIT_CONFIG = (
    "-c", "core.fsmonitor=false",
    "-c", "core.untrackedCache=false",
    "-c", "diff.external=",
    "-c", "diff.mnemonicPrefix=false",
    "-c", "color.ui=false",
    "-c", "core.quotepath=false",
)

_ENV_KEYS = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "TZ")


@dataclass(frozen=True)
class GitChange:
    section: str  # "staged" | "unstaged" | "untracked"
    path: str  # POSIX path relative to worktree root
    code: str  # M, A, D, R, C, T, U, ?
    orig_path: str | None = None
    unmerged: bool = False

    @property
    def can_open_working_file(self):
        # Never map staged index line numbers onto working files, and cannot open deleted files.
        if self.section == "staged":
            return False
        return self.code != "D"


@dataclass(frozen=True)
class GitStatusResult:
    state: str  # "ok" | "not_repo" | "missing_git" | "filters_paused" | "error" | "cancelled"
    worktree_root: Path | None = None
    branch: str = ""
    staged: tuple[GitChange, ...] = ()
    unstaged: tuple[GitChange, ...] = ()
    untracked: tuple[GitChange, ...] = ()
    truncated: bool = False
    message: str = ""

    @property
    def total_changes(self):
        return len(self.staged) + len(self.unstaged) + len(self.untracked)


@dataclass(frozen=True)
class PatchLine:
    tag: str | None  # "added" | "removed" | "hunk" | "meta" | None
    old_num: int | None
    new_num: int | None
    text: str


@dataclass(frozen=True)
class GitPatchResult:
    state: str  # "ok" | "empty" | "binary" | "too_large" | "not_regular" | "error" | "cancelled"
    lines: tuple[PatchLine, ...] = ()
    first_working_line: int | None = None  # Populated ONLY for unstaged/untracked working files
    truncated: bool = False
    message: str = ""


def _git_env():
    env = {k: os.environ[k] for k in _ENV_KEYS if k in os.environ}
    env["LANG"] = "C.UTF-8"
    env["LC_ALL"] = "C.UTF-8"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_PAGER"] = "cat"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_EXTERNAL_DIFF"] = ""
    return env


def _run_git(git_bin, cwd, args, *, max_bytes=MAX_DIFF_BYTES, timeout_s=GIT_TIMEOUT_SECONDS, cancel_event=None):
    """Run a read-only git command with bounded stdout, timeout, and cancellation."""
    if cancel_event is not None and cancel_event.is_set():
        return None, b"", "Cancelled.", False, True
    argv = [git_bin, "--no-optional-locks", "--literal-pathspecs", *_SAFE_GIT_CONFIG, *args]
    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=_git_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as exc:
        return None, b"", str(exc), False, False

    stdout_chunks = []
    stderr_chunks = []
    stdout_bytes = 0
    stderr_bytes = 0
    truncated = False
    cancelled = False
    timed_out = False
    deadline = time.monotonic() + timeout_s

    sel = selectors.DefaultSelector()
    assert proc.stdout is not None and proc.stderr is not None
    os.set_blocking(proc.stdout.fileno(), False)
    os.set_blocking(proc.stderr.fileno(), False)
    sel.register(proc.stdout, selectors.EVENT_READ, "out")
    sel.register(proc.stderr, selectors.EVENT_READ, "err")

    def terminate():
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.wait(timeout=1.0)
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        while sel.get_map():
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                terminate()
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                terminate()
                break
            events = sel.select(timeout=min(0.05, remaining))
            for key, _ in events:
                stream = key.fileobj
                try:
                    data = os.read(stream.fileno(), 65536)
                except BlockingIOError:
                    continue
                except OSError:
                    data = b""
                if not data:
                    sel.unregister(stream)
                    continue
                if key.data == "out":
                    if stdout_bytes + len(data) > max_bytes:
                        keep = max(0, max_bytes - stdout_bytes)
                        if keep:
                            stdout_chunks.append(data[:keep])
                            stdout_bytes += keep
                        truncated = True
                        terminate()
                        sel.close()
                        return None, b"".join(stdout_chunks), "", truncated, False
                    stdout_chunks.append(data)
                    stdout_bytes += len(data)
                else:
                    if stderr_bytes < 16384:
                        stderr_chunks.append(data[:16384 - stderr_bytes])
                        stderr_bytes += len(data)
        if not cancelled and not timed_out:
            try:
                proc.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                timed_out = True
                terminate()
    finally:
        try:
            sel.close()
        except Exception:
            pass
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except OSError:
                pass

    if cancelled:
        return None, b"", "Cancelled.", False, True
    if timed_out:
        return None, b"", "Git command timed out.", False, False
    stderr_text = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()
    return proc.returncode, b"".join(stdout_chunks), stderr_text, truncated, False


_FILTER_MESSAGE = "This repository configures Git filters. Inspect working-tree changes in your Git client."


def _has_repository_filters(git_bin, worktree_root, cancel_event=None):
    """Check local and worktree config, including inherited repository config files."""
    rc, out, err, truncated, cancelled = _run_git(
        git_bin,
        worktree_root,
        ["config", "--includes", "--show-scope", "--name-only",
         "--get-regexp", r"^filter\..*\.(clean|smudge|process)$"],
        max_bytes=65536,
        timeout_s=3.0,
        cancel_event=cancel_event,
    )
    if cancelled:
        return None
    if truncated or rc not in (0, 1) or err:
        return True
    return any(line.startswith((b"local\t", b"worktree\t")) for line in out.splitlines())


def parse_porcelain_v2_z(raw_bytes, *, max_items=MAX_STATUS_ITEMS):
    """Parse `git status --porcelain=v2 --branch -z` bytes, including rename/copy dual-NUL records."""
    text = raw_bytes.decode("utf-8", errors="surrogateescape")
    tokens = text.split("\0")
    branch = ""
    staged = []
    unstaged = []
    untracked = []
    truncated = False

    def safe_str(value):
        return value.encode("utf-8", errors="surrogateescape").decode("utf-8", errors="replace")

    i = 0
    total = len(tokens)
    while i < total:
        token = tokens[i]
        i += 1
        if not token:
            continue
        if token.startswith("# "):
            if token.startswith("# branch.head "):
                head = token[len("# branch.head "):].strip()
                branch = "HEAD (detached)" if head == "(detached)" else safe_str(head)
            continue

        if len(staged) + len(unstaged) + len(untracked) >= max_items:
            truncated = True
            break

        kind = token[0]
        if kind == "1":
            # 1 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <path>
            parts = token.split(" ", 8)
            if len(parts) < 9:
                continue
            xy, path = parts[1], safe_str(parts[8])
            if len(xy) != 2 or not path:
                continue
            x, y = xy[0], xy[1]
            if x != ".":
                staged.append(GitChange(section="staged", path=path, code=x))
            if y != ".":
                unstaged.append(GitChange(section="unstaged", path=path, code=y))
        elif kind == "2":
            # 2 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <X><score> <path>\0<origPath>\0
            parts = token.split(" ", 9)
            orig = safe_str(tokens[i]) if i < total else ""
            if i < total:
                i += 1
            if len(parts) < 10:
                continue
            xy, path = parts[1], safe_str(parts[9])
            if len(xy) != 2 or not path:
                continue
            x, y = xy[0], xy[1]
            if x != ".":
                staged.append(GitChange(section="staged", path=path, code=x, orig_path=orig or None))
            if y != ".":
                unstaged.append(GitChange(section="unstaged", path=path, code=y, orig_path=orig or None))
        elif kind == "u":
            # u <XY> <sub> <m1> <m2> <m3> <mW> <h1> <h2> <h3> <path>
            parts = token.split(" ", 10)
            if len(parts) < 11:
                continue
            path = safe_str(parts[10])
            if path:
                unstaged.append(GitChange(section="unstaged", path=path, code="U", unmerged=True))
        elif kind == "?":
            path = safe_str(token[2:])
            if path:
                untracked.append(GitChange(section="untracked", path=path, code="?"))
        elif kind == "!":
            continue

    return branch, tuple(staged), tuple(unstaged), tuple(untracked), truncated


def _locate_worktree(git_bin, workspace_root, cancel_event=None):
    rc, out, err, _trunc, cancelled = _run_git(
        git_bin,
        workspace_root,
        ["rev-parse", "--show-toplevel", "--is-inside-work-tree"],
        max_bytes=65536,
        timeout_s=4.0,
        cancel_event=cancel_event,
    )
    if cancelled:
        return GitStatusResult(state="cancelled")
    if rc != 0:
        lowered = err.lower()
        if "not a git repository" in lowered:
            return GitStatusResult(state="not_repo", message="This folder is not a Git repository.")
        return GitStatusResult(state="error", message=err or "Could not inspect Git repository.")

    lines = out.decode("utf-8", errors="replace").splitlines()
    if len(lines) < 2 or lines[1].strip() != "true":
        return GitStatusResult(state="not_repo", message="Not inside a Git working tree.")
    try:
        worktree_root = Path(lines[0]).resolve(strict=True)
    except (OSError, RuntimeError):
        return GitStatusResult(state="error", message="Git worktree path is unavailable.")
    return GitStatusResult(state="ok", worktree_root=worktree_root)


def git_worktree_root(workspace_root):
    """Find the checkout containing a directory without reading Git status."""
    git_bin = shutil.which("git")
    return _locate_worktree(git_bin, workspace_root).worktree_root if git_bin else None


def read_git_status(workspace_root, *, cancel_event=None):
    """Inspect read-only Git worktree status for `workspace_root`."""
    git_bin = shutil.which("git")
    if not git_bin:
        return GitStatusResult(state="missing_git", message="Git is not installed or not on PATH.")
    location = _locate_worktree(git_bin, workspace_root, cancel_event)
    if location.state != "ok":
        return location
    worktree_root = location.worktree_root

    has_filters = _has_repository_filters(git_bin, worktree_root, cancel_event=cancel_event)
    if has_filters is None:
        return GitStatusResult(state="cancelled")
    if has_filters:
        return GitStatusResult(state="filters_paused", worktree_root=worktree_root, message=_FILTER_MESSAGE)

    rc, out, err, truncated, cancelled = _run_git(
        git_bin,
        worktree_root,
        ["status", "--porcelain=v2", "--branch", "-z", "--untracked-files=normal",
         "--ignored=no", "--ignore-submodules=dirty"],
        max_bytes=MAX_STATUS_BYTES,
        timeout_s=GIT_TIMEOUT_SECONDS,
        cancel_event=cancel_event,
    )
    if cancelled:
        return GitStatusResult(state="cancelled")
    if rc != 0 and not truncated:
        return GitStatusResult(state="error", worktree_root=worktree_root,
                               message=err or "Could not read Git status.")

    if truncated:
        out = out[:out.rfind(b"\x00") + 1]
    branch, staged, unstaged, untracked, items_truncated = parse_porcelain_v2_z(out)
    return GitStatusResult(
        state="ok",
        worktree_root=worktree_root,
        branch=branch,
        staged=staged,
        unstaged=unstaged,
        untracked=untracked,
        truncated=truncated or items_truncated,
    )


def parse_unified_diff(raw_text, *, record_working_line=False, max_lines=MAX_PATCH_LINES):
    """Parse unified diff text into PatchLine records and optional first working-tree line."""
    lines = []
    old_num = new_num = 0
    in_hunk = False
    first_working_line = None
    truncated = False

    for raw in raw_text.splitlines():
        if len(lines) >= max_lines:
            truncated = True
            break
        if not in_hunk:
            if raw.startswith("Binary files ") or raw == "GIT binary patch":
                return GitPatchResult(state="binary", message="Binary file changes cannot be shown as text.")
            if raw.startswith(("diff --git ", "index ", "--- ", "+++ ")):
                continue
            if raw.startswith(("rename from ", "rename to ", "copy from ", "copy to ",
                               "new file mode ", "deleted file mode ", "old mode ", "new mode ")):
                lines.append(PatchLine("meta", None, None, raw))
                continue
        if raw.startswith("@@"):
            m = _HUNK_RE.match(raw)
            if m:
                old_num, new_num = int(m.group(1)), int(m.group(2))
                in_hunk = True
                lines.append(PatchLine("hunk", None, None, raw))
                continue
        if not in_hunk:
            continue
        if raw.startswith("+"):
            if record_working_line and first_working_line is None:
                first_working_line = max(1, new_num)
            lines.append(PatchLine("added", None, new_num, raw))
            new_num += 1
        elif raw.startswith("-"):
            if record_working_line and first_working_line is None:
                first_working_line = max(1, new_num)
            lines.append(PatchLine("removed", old_num, None, raw))
            old_num += 1
        elif raw.startswith(" "):
            lines.append(PatchLine(None, old_num, new_num, raw))
            old_num += 1
            new_num += 1
        elif raw.startswith("\\"):
            lines.append(PatchLine("meta", None, None, raw))
        elif raw.startswith("diff --git "):
            in_hunk = False

    if not lines:
        return GitPatchResult(state="empty", message="No textual diff to display.")
    return GitPatchResult(
        state="ok",
        lines=tuple(lines),
        first_working_line=first_working_line if record_working_line else None,
        truncated=truncated,
    )


def _preview_untracked_file(worktree_root, rel_path):
    """Build a synthetic added-lines patch for a bounded regular local untracked file."""
    if rel_path.endswith("/"):
        return GitPatchResult(state="not_regular",
                              message="Untracked directory — browse it in Files to inspect individual files.")
    result = read_workspace_file(worktree_root, rel_path, max_bytes=MAX_UNTRACKED_BYTES, no_symlinks=True)
    if not result.ok:
        state_map = {
            "binary": "binary",
            "too_large": "too_large",
            "not_regular": "not_regular",
        }
        return GitPatchResult(
            state=state_map.get(result.error_kind, "error"),
            message=result.error_message or "Untracked file cannot be previewed.",
        )
    text_lines = result.text.splitlines()
    if not text_lines:
        return GitPatchResult(state="empty", message="Empty untracked file.", first_working_line=1)
    truncated = len(text_lines) > MAX_PATCH_LINES
    shown = text_lines[:MAX_PATCH_LINES]
    patch_lines = [PatchLine("hunk", None, None, f"@@ -0,0 +1,{len(text_lines)} @@")]
    for idx, line in enumerate(shown, start=1):
        patch_lines.append(PatchLine("added", None, idx, "+" + line))
    return GitPatchResult(
        state="ok",
        lines=tuple(patch_lines),
        first_working_line=1,
        truncated=truncated,
    )


def read_git_patch(worktree_root, change, *, cancel_event=None):
    """Load the read-only unified patch for a single GitChange."""
    if change.section == "untracked":
        return _preview_untracked_file(worktree_root, change.path)

    git_bin = shutil.which("git")
    if not git_bin:
        return GitPatchResult(state="error", message="Git is not installed or not on PATH.")

    args = ["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--unified=3",
            "--ignore-submodules=dirty", "--submodule=short"]
    if change.section == "staged":
        args.extend(["--cached", "-M"])
    else:
        has_filters = _has_repository_filters(git_bin, worktree_root, cancel_event=cancel_event)
        if has_filters is None:
            return GitPatchResult(state="cancelled")
        if has_filters:
            return GitPatchResult(state="error", message=_FILTER_MESSAGE)
    args.append("--")
    if change.orig_path and change.orig_path != change.path:
        args.append(change.orig_path)
    args.append(change.path)

    rc, out, err, truncated, cancelled = _run_git(
        git_bin,
        worktree_root,
        args,
        max_bytes=MAX_DIFF_BYTES,
        timeout_s=GIT_TIMEOUT_SECONDS,
        cancel_event=cancel_event,
    )
    if cancelled:
        return GitPatchResult(state="cancelled")
    if rc != 0 and not truncated:
        return GitPatchResult(state="error", message=err or "Could not load diff.")

    raw_text = out.decode("utf-8", errors="replace")
    parsed = parse_unified_diff(raw_text, record_working_line=(change.section == "unstaged"))
    if truncated and parsed.state == "ok":
        return GitPatchResult(
            state="ok",
            lines=parsed.lines,
            first_working_line=parsed.first_working_line,
            truncated=True,
            message="Diff output truncated to keep preview responsive.",
        )
    return parsed


def change_status_label(change):
    """Human-readable short status word for a GitChange."""
    if change.unmerged:
        return "Unmerged"
    labels = {
        "M": "Modified",
        "A": "Added",
        "D": "Deleted",
        "R": "Renamed",
        "C": "Copied",
        "T": "Type changed",
        "U": "Unmerged",
        "?": "Untracked",
    }
    return labels.get(change.code, "Changed")
