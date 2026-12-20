"""Local workspace root validation, bounded file scanning, safe text reading, and editor discovery.

Pure Python (no GTK imports) so it can be tested headlessly and used from worker threads.
"""
from collections import deque
from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import time
from urllib.parse import unquote, urlsplit

from .spaces import shorten_home

MAX_SCAN_ENTRIES = 2000
MAX_SCAN_DEPTH = 12
MAX_SCAN_SECONDS = 1.5
MAX_FILE_BYTES = 512 * 1024
MAX_UNTRACKED_BYTES = 256 * 1024

IGNORED_DIRS = frozenset({
    ".git", ".hg", ".svn", "__pycache__", "node_modules", ".venv", "venv",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", ".eggs",
    "dist", "build", "target", ".cache",
})

# Exact paths that are unsafe or meaningless as a browsable workspace root.
UNSAFE_EXACT_ROOTS = frozenset({
    "/", "/proc", "/sys", "/dev", "/run", "/boot",
})
# Virtual kernel filesystem prefixes whose descendants are also unsafe.
UNSAFE_PREFIX_ROOTS = ("/proc", "/sys", "/dev")

# Inert binary documents and media that must continue opening in their external desktop apps.
EXTERNAL_DOCUMENT_EXTENSIONS = frozenset({
    ".xlsx", ".xls", ".ods", ".docx", ".doc", ".odt", ".rtf",
    ".pdf", ".pptx", ".ppt", ".odp",
    ".png", ".jpg", ".jpeg", ".gif", ".webp",
    ".mp3", ".wav", ".mp4", ".webm", ".mov",
    ".zip", ".epub",
})

_LINE_FRAGMENT_RE = re.compile(r"^L(\d+)(?:-L?(\d+))?$", re.IGNORECASE)


@dataclass(frozen=True)
class WorkspaceRoot:
    raw_path: str | None
    path: Path | None
    resolved: Path | None
    available: bool
    reason: str
    title: str
    subtitle: str
    is_replay: bool = False


@dataclass(frozen=True)
class FileScanResult:
    files: tuple[str, ...] = ()
    truncated: bool = False
    cancelled: bool = False
    error: str = ""


@dataclass(frozen=True)
class FileReadResult:
    ok: bool
    rel_path: str = ""
    abs_path: Path | None = None
    text: str = ""
    line_count: int = 0
    size: int = 0
    error_kind: str = ""
    error_message: str = ""


@dataclass(frozen=True)
class ExternalEditor:
    ident: str
    label: str
    executable: str
    line_flag: str | None = None  # e.g. "--goto" for "file:line" or "+" for "+line"


_KNOWN_EDITORS = (
    ("vscode", "Open in VS Code", "code", "--goto"),
    ("vscodium", "Open in VSCodium", "codium", "--goto"),
    ("builder", "Open in Builder", "gnome-builder", None),
    ("text-editor", "Open in Text Editor", "gnome-text-editor", None),
    ("zed", "Open in Zed", "zed", "colon"),
    ("zeditor", "Open in Zed", "zeditor", "colon"),
    ("sublime", "Open in Sublime Text", "subl", "colon"),
)


def _has_control_chars(value):
    return not value or "\x00" in value or any(ord(c) < 32 or ord(c) == 127 for c in value)


def resolve_workspace_root(cwd, *, is_replay=False, explicit_cwd=True):
    """Validate and resolve a chat's workspace root directory."""
    if not explicit_cwd or not isinstance(cwd, str) or not cwd.strip():
        reason = ("No workspace folder was recorded for this conversation."
                  if is_replay else "No local workspace folder is active for this chat.")
        return WorkspaceRoot(None, None, None, False, reason, "Workspace", "", is_replay=is_replay)

    if _has_control_chars(cwd):
        return WorkspaceRoot(cwd, None, None, False,
                             "Workspace path contains unsupported characters.",
                             "Workspace", "", is_replay=is_replay)

    raw = Path(cwd)
    if not raw.is_absolute():
        return WorkspaceRoot(cwd, None, None, False,
                             "Workspace path must be an absolute local directory.",
                             "Workspace", "", is_replay=is_replay)

    try:
        resolved = raw.resolve(strict=True)
    except (OSError, RuntimeError):
        reason = (f"Recorded folder is unavailable: {shorten_home(raw)}"
                  if is_replay else f"Folder is unavailable: {shorten_home(raw)}")
        return WorkspaceRoot(cwd, raw, None, False, reason, raw.name or "Workspace",
                             shorten_home(raw), is_replay=is_replay)

    if not resolved.is_dir():
        return WorkspaceRoot(cwd, raw, None, False,
                             "Workspace path is not a directory.",
                             raw.name or "Workspace", shorten_home(raw), is_replay=is_replay)

    resolved_str = str(resolved)
    if resolved == Path.home().resolve() or resolved_str in UNSAFE_EXACT_ROOTS or any(
        resolved_str == prefix or resolved_str.startswith(prefix + "/")
        for prefix in UNSAFE_PREFIX_ROOTS
    ):
        return WorkspaceRoot(cwd, raw, None, False,
                             f"Browsing {resolved_str} is disabled for safety.",
                             resolved_str, resolved_str, is_replay=is_replay)

    if not os.access(resolved, os.R_OK | os.X_OK):
        return WorkspaceRoot(cwd, raw, None, False,
                             f"Permission denied for {shorten_home(resolved)}.",
                             resolved.name or resolved_str, shorten_home(resolved), is_replay=is_replay)

    return WorkspaceRoot(
        raw_path=cwd,
        path=raw,
        resolved=resolved,
        available=True,
        reason="",
        title=resolved.name or resolved_str,
        subtitle=shorten_home(resolved),
        is_replay=is_replay,
    )


def resolve_within_root(root_resolved, target, *, allow_dir=False, no_symlinks=False):
    """Resolve `target` (relative or absolute) and verify it stays strictly within `root_resolved`."""
    if root_resolved is None:
        return None
    text = str(target)
    if _has_control_chars(text):
        return None
    try:
        root = Path(root_resolved).resolve(strict=True)
        if not root.is_dir():
            return None
        candidate = Path(text)
        if not candidate.is_absolute():
            candidate = root / candidate
        if no_symlinks:
            # Verify no path component inside the root is a symlink.
            norm = Path(os.path.normpath(str(candidate)))
            if not norm.is_relative_to(root):
                return None
            rel = norm.relative_to(root)
            probe = root
            for part in rel.parts:
                probe = probe / part
                st = probe.lstat()
                if stat.S_ISLNK(st.st_mode):
                    return None
            st = probe.lstat()
            if allow_dir:
                if not stat.S_ISDIR(st.st_mode):
                    return None
            elif not stat.S_ISREG(st.st_mode):
                return None
            return probe
        resolved = candidate.resolve(strict=True)
        if not resolved.is_relative_to(root):
            return None
        st = resolved.stat()
        if allow_dir:
            if not stat.S_ISDIR(st.st_mode):
                return None
        elif not stat.S_ISREG(st.st_mode):
            return None
        return resolved
    except (OSError, RuntimeError, ValueError):
        return None


def is_external_document(path):
    """Return True for binary documents/media that should open in external desktop apps."""
    return Path(path).suffix.lower() in EXTERNAL_DOCUMENT_EXTENSIONS


def parse_file_uri(uri):
    """Parse a file:// URI (with optional #L42 or #L42-L50 fragment) into (path_str, line) or None."""
    if not isinstance(uri, str) or not uri.startswith("file://"):
        return None
    try:
        parsed = urlsplit(uri)
    except ValueError:
        return None
    if parsed.netloc not in ("", "localhost") or not parsed.path:
        return None
    raw_path = unquote(parsed.path)
    if _has_control_chars(raw_path):
        return None
    line = 1
    if parsed.fragment:
        m = _LINE_FRAGMENT_RE.match(parsed.fragment)
        if m:
            line = max(1, int(m.group(1)))
    return raw_path, line


def scan_workspace_files(root_resolved, *, max_entries=MAX_SCAN_ENTRIES, max_depth=MAX_SCAN_DEPTH,
                         timeout_s=MAX_SCAN_SECONDS, cancel_event=None):
    """Bounded, symlink-safe traversal of regular files under `root_resolved`."""
    if root_resolved is None:
        return FileScanResult(error="Workspace is unavailable.")
    try:
        root = Path(root_resolved).resolve(strict=True)
    except (OSError, RuntimeError):
        return FileScanResult(error="Workspace folder is unavailable.")
    if not root.is_dir():
        return FileScanResult(error="Workspace path is not a directory.")

    deadline = time.monotonic() + timeout_s
    files = []
    truncated = False
    queue = deque([(root, "", 0)])
    remaining = max_entries * 4

    while queue:
        if cancel_event is not None and cancel_event.is_set():
            return FileScanResult(cancelled=True)
        if time.monotonic() > deadline:
            truncated = True
            break
        current_dir, prefix, depth = queue.popleft()
        try:
            with os.scandir(current_dir) as it:
                entries = []
                for entry in it:
                    if cancel_event is not None and cancel_event.is_set():
                        return FileScanResult(cancelled=True)
                    if remaining == 0 or time.monotonic() > deadline:
                        truncated = True
                        break
                    remaining -= 1
                    entries.append(entry)
                entries.sort(key=lambda entry: entry.name.casefold())
        except OSError:
            continue
        subdirs = []
        for entry in entries:
            if cancel_event is not None and cancel_event.is_set():
                return FileScanResult(cancelled=True)
            if time.monotonic() > deadline:
                truncated = True
                break
            name = entry.name
            if _has_control_chars(name) or name in IGNORED_DIRS:
                continue
            rel = f"{prefix}/{name}" if prefix else name
            try:
                is_link = entry.is_symlink()
                if is_link:
                    # Never recurse into symlinked directories; allow symlinked regular files
                    # only when their resolved target stays strictly inside the workspace root.
                    resolved_file = resolve_within_root(root, entry.path, allow_dir=False)
                    if resolved_file is not None:
                        files.append(rel)
                        if len(files) >= max_entries:
                            truncated = True
                            break
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if depth >= max_depth:
                        continue
                    subdirs.append((Path(entry.path), rel, depth + 1))
                elif entry.is_file(follow_symlinks=False):
                    files.append(rel)
                    if len(files) >= max_entries:
                        truncated = True
                        break
            except OSError:
                continue
        if truncated:
            break
        queue.extend(subdirs)

    files.sort(key=lambda p: (p.count("/"), p.casefold()))
    return FileScanResult(files=tuple(files), truncated=truncated)


def _open_under_root(root, relative):
    """Walk the resolved path through directory descriptors so replacements cannot redirect the read."""
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, directory_flags)
    try:
        for part in relative.parts[:-1]:
            next_fd = os.open(part, directory_flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return os.open(relative.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
    finally:
        os.close(fd)


def read_workspace_file(root_resolved, target, *, max_bytes=MAX_FILE_BYTES, no_symlinks=False):
    """Safely read a bounded UTF-8 text file within `root_resolved` without hanging on special files."""
    resolved = resolve_within_root(root_resolved, target, allow_dir=False, no_symlinks=no_symlinks)
    if resolved is None:
        return FileReadResult(ok=False, error_kind="unavailable",
                              error_message="File is outside the workspace or unavailable.")
    root = Path(root_resolved).resolve()
    try:
        relative = resolved.relative_to(root)
        rel_path = relative.as_posix()
    except ValueError:
        return FileReadResult(ok=False, error_kind="unavailable",
                              error_message="File is outside the workspace.")

    fd = -1
    try:
        fd = _open_under_root(root, relative)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return FileReadResult(ok=False, rel_path=rel_path, abs_path=resolved,
                                  error_kind="not_regular",
                                  error_message="Only regular local files can be previewed.")
        if st.st_size > max_bytes:
            kb = max(1, st.st_size // 1024)
            limit_kb = max_bytes // 1024
            return FileReadResult(ok=False, rel_path=rel_path, abs_path=resolved,
                                  size=st.st_size, error_kind="too_large",
                                  error_message=f"File is too large to preview ({kb} KiB; limit {limit_kb} KiB).")
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                limit_kb = max_bytes // 1024
                return FileReadResult(ok=False, rel_path=rel_path, abs_path=resolved,
                                      size=total, error_kind="too_large",
                                      error_message=f"File exceeds preview limit ({limit_kb} KiB).")
        raw = b"".join(chunks)
    except OSError as exc:
        return FileReadResult(ok=False, rel_path=rel_path, abs_path=resolved,
                              error_kind="os_error",
                              error_message=f"Could not read file: {exc.strerror or 'I/O error'}.")
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass

    if b"\x00" in raw:
        return FileReadResult(ok=False, rel_path=rel_path, abs_path=resolved,
                              size=len(raw), error_kind="binary",
                              error_message="Binary file cannot be displayed as text.")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return FileReadResult(ok=False, rel_path=rel_path, abs_path=resolved,
                              size=len(raw), error_kind="binary",
                              error_message="Non-UTF-8 or binary file cannot be displayed as text.")

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    line_count = normalized.count("\n") + (1 if normalized and not normalized.endswith("\n") else 0)
    return FileReadResult(
        ok=True,
        rel_path=rel_path,
        abs_path=resolved,
        text=normalized,
        line_count=max(1, line_count),
        size=len(raw),
    )


def discover_external_editors():
    """Return installed desktop code editors available on PATH (deduplicated by label)."""
    found = []
    seen_labels = set()
    for ident, label, binary, line_flag in _KNOWN_EDITORS:
        if label in seen_labels:
            continue
        exe = shutil.which(binary)
        if exe:
            seen_labels.add(label)
            found.append(ExternalEditor(ident=ident, label=label, executable=exe, line_flag=line_flag))
    return found


def editor_argv(editor, path, line=1):
    """Build a safe argv list (no shell) to open `path` in `editor`."""
    target = str(path)
    line_num = max(1, int(line or 1))
    if editor.line_flag == "--goto":
        return [editor.executable, "--goto", f"{target}:{line_num}"]
    if editor.line_flag == "colon":
        return [editor.executable, f"{target}:{line_num}"]
    return [editor.executable, target]


def launch_external_editor(editor, path, line=1):
    """Spawn an external editor without a shell, detached from Gnopilot's stdio."""
    argv = editor_argv(editor, path, line)
    subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def display_parent(rel_path, root_title):
    """Format a relative POSIX path's parent directory for list subtitles."""
    parent = PurePosixPath(rel_path).parent
    return str(parent) if parent.name else root_title
