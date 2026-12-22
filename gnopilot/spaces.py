"""Hierarchical topic workspaces ("Spaces") stored under the launcher scratch directory.

Pure Python module (no GTK/Adwaita side effects). Spaces live up to two levels deep
inside scratch/:
  - Broad topic:        scratch/<topic>/README.md
  - Focused subtopic:   scratch/<topic>/<subtopic>/README.md
  - Linked project:     scratch/<project>/README.md with a `path:` / `repo:` pointer

Every ACP agent (Hermes, Antigravity, etc.) reads and updates the same plain Markdown
files, giving cross-agent memory that stays transparent and human-editable.
"""
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import tempfile

MAX_DEPTH = 2
MAX_LAYER_CHARS = 4000
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
REPO_LINE_RE = re.compile(r"^(?:path|repo)\s*:\s*(.+?)\s*$", re.IGNORECASE)
SPACE_HINT_START = "\n\n[Gnopilot workspace context]\n"
SPACE_HINT_END = "\n[/Gnopilot workspace context]"
SPACE_HINT_RE = re.compile(
    re.escape(SPACE_HINT_START) + r".*?" + re.escape(SPACE_HINT_END),
    re.DOTALL,
)
RESERVED_SLUGS = frozenset({"general", "auto", "scratch", "all", "recent"})


def slugify(text):
    """Turn freeform user input into a safe directory slug, or '' if invalid."""
    raw = str(text or "").strip().lower()
    raw = re.sub(r"[\s/]+", "-", raw)
    raw = re.sub(r"[^a-z0-9_-]+", "", raw)
    raw = raw.strip("-_")[:40]
    if not raw or raw in RESERVED_SLUGS or not SLUG_RE.match(raw):
        return ""
    return raw


def normalize_space(space):
    """Validate and normalize a space key to 'topic', 'topic/subtopic', or None (General)."""
    if not space or not isinstance(space, str):
        return None
    cleaned = space.strip().strip("/")
    if not cleaned or cleaned.lower() in RESERVED_SLUGS:
        return None
    parts = [p.strip().lower() for p in cleaned.split("/") if p.strip()]
    if not 1 <= len(parts) <= MAX_DEPTH:
        return None
    if any(not SLUG_RE.match(p) or p in RESERVED_SLUGS for p in parts):
        return None
    return "/".join(parts)


def split_space(space):
    """Return (topic, subtopic) tuple, or (None, None) for General."""
    key = normalize_space(space)
    if not key:
        return None, None
    parts = key.split("/")
    return parts[0], (parts[1] if len(parts) == 2 else None)


def humanize(slug):
    """Fallback display title derived from a folder slug."""
    return " ".join(part.capitalize() for part in re.split(r"[-_]+", str(slug or "")) if part)


def parse_title(text, fallback_slug):
    """Extract the first Markdown H1 heading from README.md, or humanize the slug."""
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("# ") and len(stripped) > 2:
            return stripped[2:].strip()[:80]
    return humanize(fallback_slug)


def parse_linked_repo(text):
    """Extract an external repository/project path from YAML frontmatter or legacy header."""
    if not text:
        return None
    lines = text.splitlines()
    candidates = []
    if lines and lines[0].strip() == "---":
        for line in lines[1:24]:
            if line.strip() == "---":
                break
            candidates.append(line)
    elif len(lines) >= 3 and lines[0].startswith("# ") and not lines[1].strip():
        # Legacy starter layout: "# Title\n\npath: /abs/path"
        candidates.append(lines[2])
    home = None
    blocked = None
    for line in candidates:
        m = REPO_LINE_RE.match(line)
        if not m:
            continue
        raw = m.group(1).strip().strip("`\"'")
        if not raw:
            continue
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            continue
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if blocked is None:
            home = Path.home().resolve()
            blocked = {Path("/"), home, home / ".ssh", home / ".gnupg", home / ".aws", home / ".config"}
        if resolved in blocked:
            continue
        return candidate
    return None


def _is_safe_file(path, root=None, *, _resolved_root=None):
    """Reject symlinks and (when root is given) any path escaping scratch/."""
    path_str = os.fspath(path)
    if os.path.islink(path_str):
        return False
    if root is not None:
        base = _resolved_root if _resolved_root is not None else Path(root).resolve()
        base_str = str(base)
        root_str = os.fspath(root)
        # Walk lexical ancestors up to root/base checking for symlinks without calling realpath per step.
        cur = os.path.normpath(path_str)
        root_norm = os.path.normpath(root_str)
        while True:
            if cur == root_norm or cur == base_str:
                break
            if os.path.islink(cur):
                return False
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
        try:
            Path(path_str).resolve().relative_to(base)
        except (OSError, ValueError):
            return False
    return True


def _write_private_file(path, content, *, root=None):
    """Write a README file atomically with 0o600 permissions, refusing symlinks."""
    path = Path(path)
    if path.is_symlink() or (root is not None and not _is_safe_file(path.parent, root)):
        raise ValueError("Refusing to write through a symlink or outside scratch directory")
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp = Path(temp_name)
    try:
        try:
            os.fchmod(fd, 0o600)
        except BaseException:
            os.close(fd)
            raise
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(str(content))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def read_readme(path, max_chars=None, *, root=None, _resolved_root=None):
    """Read a README.md file safely without following symlinks, returning '' if absent."""
    path = Path(path)
    if not _is_safe_file(path, root, _resolved_root=_resolved_root):
        return ""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as handle:
            text = handle.read() if max_chars is None else handle.read(max_chars + 1)
    except OSError:
        return ""
    if max_chars is not None and len(text) > max_chars:
        return text[:max_chars].rstrip() + "\n… (truncated)"
    return text


def shorten_home(path):
    text = str(path)
    root = str(Path.home())
    return "~" + text[len(root):] if text == root or text.startswith(root + "/") else text


@dataclass(frozen=True)
class SpaceInfo:
    key: str
    topic: str
    subtopic: str | None
    title: str
    directory: Path
    readme: Path
    linked_repo: Path | None = None
    subtopics: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_project(self):
        return self.linked_repo is not None

    @property
    def breadcrumb(self):
        return f"{self.topic} / {self.subtopic}" if self.subtopic else self.topic


def _safe_child(scratch, *parts):
    root = Path(scratch).resolve()
    cur = root
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError("Symlink not permitted inside scratch directory")
    target = cur.resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError("Path escapes scratch directory") from exc
    return target


def space_fingerprint(scratch):
    """Lightweight stat-only fingerprint of scratch/ top-level dirs and READMEs for cache validation."""
    root_str = os.fspath(scratch)
    try:
        root_st = os.stat(root_str)
    except OSError:
        return (root_str, None)
    items = []
    try:
        with os.scandir(root_str) as it:
            for entry in it:
                name = entry.name
                if name.startswith("."):
                    continue
                try:
                    if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                        continue
                    dir_st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                readme_path = os.path.join(entry.path, "README.md")
                try:
                    rm_st = os.lstat(readme_path)
                    rm_sig = (rm_st.st_mtime_ns, rm_st.st_size, rm_st.st_mode)
                except OSError:
                    rm_sig = None
                items.append((name, dir_st.st_mtime_ns, rm_sig))
    except OSError:
        return (root_str, None)
    items.sort()
    return (root_str, root_st.st_mtime_ns, tuple(items))


def list_spaces(scratch):
    """Discover all top-level spaces (and their subtopics) inside scratch/."""
    root = Path(scratch)
    root_str = os.fspath(root)
    if not os.path.isdir(root_str):
        return []
    try:
        resolved_root = root.resolve()
    except OSError:
        return []
    result = []
    try:
        with os.scandir(root_str) as it:
            entries = sorted(it, key=lambda e: e.name.lower())
    except OSError:
        return []
    for entry in entries:
        name = entry.name
        if name.startswith("."):
            continue
        try:
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                continue
        except OSError:
            continue
        topic = normalize_space(name)
        if not topic or "/" in topic or name != topic:
            continue
        entry_path = Path(entry.path)
        readme = entry_path / "README.md"
        text = read_readme(readme, root=root, _resolved_root=resolved_root)
        linked = parse_linked_repo(text)
        subs = []
        if linked is None:
            try:
                with os.scandir(entry.path) as sub_it:
                    sub_entries = sorted(sub_it, key=lambda e: e.name.lower())
            except OSError:
                sub_entries = []
            for sub in sub_entries:
                sname = sub.name
                if sname.startswith("."):
                    continue
                try:
                    if sub.is_symlink() or not sub.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                sub_key = normalize_space(f"{topic}/{sname}")
                if sub_key and "/" in sub_key and sname == sub_key.split("/")[1]:
                    subs.append(sname)
        result.append(SpaceInfo(
            key=topic,
            topic=topic,
            subtopic=None,
            title=parse_title(text, topic),
            directory=entry_path,
            readme=readme,
            linked_repo=linked,
            subtopics=tuple(subs),
        ))
    return result


def get_space(scratch, space):
    """Return a SpaceInfo for a valid topic or topic/subtopic, or None for General."""
    key = normalize_space(space)
    if not key:
        return None
    topic, subtopic = split_space(key)
    root = Path(scratch)
    topic_dir = root / topic
    if topic_dir.is_symlink():
        return None
    topic_readme = topic_dir / "README.md"
    topic_text = read_readme(topic_readme, root=root)
    linked = parse_linked_repo(topic_text)
    if subtopic:
        sub_dir = topic_dir / subtopic
        if sub_dir.is_symlink():
            return None
        sub_readme = sub_dir / "README.md"
        sub_text = read_readme(sub_readme, root=root)
        sub_linked = parse_linked_repo(sub_text) or linked
        return SpaceInfo(
            key=key,
            topic=topic,
            subtopic=subtopic,
            title=parse_title(sub_text, subtopic),
            directory=sub_dir,
            readme=sub_readme,
            linked_repo=sub_linked,
        )
    subs = []
    if linked is None and topic_dir.is_dir():
        try:
            for sub in sorted(topic_dir.iterdir(), key=lambda p: p.name.lower()):
                if not sub.name.startswith(".") and sub.is_dir() and not sub.is_symlink():
                    sub_key = normalize_space(f"{topic}/{sub.name}")
                    if sub_key and "/" in sub_key and sub.name == sub_key.split("/")[1]:
                        subs.append(sub.name)
        except OSError:
            pass
    return SpaceInfo(
        key=topic,
        topic=topic,
        subtopic=None,
        title=parse_title(topic_text, topic),
        directory=topic_dir,
        readme=topic_readme,
        linked_repo=linked,
        subtopics=tuple(subs),
    )


def ensure_space(scratch, space, *, title=None, linked_repo=None, initial_note=None):
    """Create a space directory (and parent topic if 2-level) with starter README.md."""
    key = normalize_space(space)
    if not key:
        raise ValueError(f"Invalid space name: {space!r}")
    topic, subtopic = split_space(key)
    root = Path(scratch)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)

    topic_dir = _safe_child(root, topic)
    topic_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    topic_readme = topic_dir / "README.md"
    if topic_readme.is_symlink():
        raise ValueError("Refusing to write through a symlink README.md")
    if not os.path.lexists(topic_readme):
        heading = (title if (title and not subtopic) else humanize(topic))
        lines = []
        if linked_repo and not subtopic:
            repo_str = shorten_home(Path(linked_repo).expanduser().resolve())
            lines.extend(["---", f"path: {repo_str}", "---", ""])
        lines.extend([f"# {heading}", ""])
        if initial_note and not subtopic:
            lines.append(initial_note.strip())
            lines.append("")
        elif linked_repo and not subtopic:
            lines.append("Personal notes and preferences for this project (kept outside git).")
            lines.append("")
        else:
            lines.append(f"Notes, preferences, and ongoing context for {heading.lower()}.")
            lines.append("")
        _write_private_file(topic_readme, "\n".join(lines), root=root)

    if subtopic:
        sub_dir = _safe_child(root, topic, subtopic)
        sub_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        sub_readme = sub_dir / "README.md"
        if sub_readme.is_symlink():
            raise ValueError("Refusing to write through a symlink README.md")
        if not os.path.lexists(sub_readme):
            heading = title or humanize(subtopic)
            lines = [f"# {heading}", "", f"(inherits ../{topic}/README.md)", ""]
            if initial_note:
                lines.append(initial_note.strip())
                lines.append("")
            else:
                lines.append(f"Focused notes and context for {heading.lower()}.")
                lines.append("")
            _write_private_file(sub_readme, "\n".join(lines), root=root)

    return get_space(root, key)


def write_readme(scratch, space, content):
    """Safely write README.md for an existing or newly created space."""
    info = ensure_space(scratch, space)
    _write_private_file(info.readme, str(content), root=scratch)
    return get_space(scratch, info.key)


def context_layers(scratch, space):
    """Return ordered top-down context layers [(rel_label, Path, text), ...] for a space."""
    key = normalize_space(space)
    if not key:
        return []
    topic, subtopic = split_space(key)
    root = Path(scratch)
    layers = []
    topic_readme = root / topic / "README.md"
    layers.append((f"{topic}/README.md", topic_readme, read_readme(topic_readme, MAX_LAYER_CHARS, root=root)))
    if subtopic:
        sub_readme = root / topic / subtopic / "README.md"
        layers.append((f"{topic}/{subtopic}/README.md", sub_readme, read_readme(sub_readme, MAX_LAYER_CHARS, root=root)))
    return layers


def effective_cwd(scratch, space):
    """Resolve the working directory to pass to ACP session/new for a space.

    Linked coding projects open directly in the linked repo (when it exists on disk)
    so git, linters, and workspace permissions work natively; topic spaces open in
    scratch/<space>; General opens in scratch/.
    """
    root = Path(scratch)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = normalize_space(space)
    if not key:
        return str(root)
    info = ensure_space(root, key)
    if info.linked_repo and info.linked_repo.is_dir():
        return str(info.linked_repo)
    return str(info.directory)


def infer_space_from_cwd(scratch, cwd, *, spaces=None, resolved_root=None, linked_repos=None):
    """Map a session cwd back to its space key, or None if General/external."""
    if not cwd or not isinstance(cwd, str):
        return None
    try:
        resolved = Path(cwd).expanduser().resolve()
        root = resolved_root if resolved_root is not None else Path(scratch).resolve()
    except OSError:
        return None
    # Direct child (1 or 2 levels) inside scratch/
    try:
        rel = resolved.relative_to(root)
        parts = rel.parts
        if 1 <= len(parts) <= MAX_DEPTH:
            return normalize_space("/".join(parts))
        if len(parts) > MAX_DEPTH:
            return normalize_space("/".join(parts[:MAX_DEPTH]))
        return None
    except ValueError:
        pass
    # Match against any linked project space in scratch/, preferring the most specific path.
    if linked_repos is None:
        all_spaces = list_spaces(root) if spaces is None else spaces
        linked_repos = []
        for info in all_spaces:
            if info.linked_repo:
                try:
                    linked_repos.append((info.linked_repo.resolve(), info.key))
                except OSError:
                    continue
    best = None
    for repo, key in linked_repos:
        matched = resolved == repo
        if not matched:
            try:
                resolved.relative_to(repo)
                matched = True
            except ValueError:
                pass
        if matched and (best is None or len(repo.parts) > best[0]):
            best = (len(repo.parts), key)
    return best[1] if best else None


def space_prompt_context(scratch, space):
    """Build a concise context block describing the active space or available topics.

    Returns '' when in General/Auto and no topics exist yet (keeping untouched setups
    zero-overhead and preserving clean prompts).
    """
    root = Path(scratch)
    key = normalize_space(space)
    if key:
        info = get_space(root, key)
        layers = context_layers(root, key)
        parts = [f"Active space: {info.key} (notes dir: {info.directory})"]
        if info.linked_repo:
            parts.append(f"Linked project folder: {info.linked_repo}")
        for rel, _, text in layers:
            body = text.strip()
            if body:
                parts.append(f"--- {rel} ---\n{body}")
        parts.append(
            f"If the user shares lasting preferences, progress, or notes for this topic, "
            f"you may concisely update {info.readme} (keep it brief, structured Markdown)."
        )
        return SPACE_HINT_START + "\n".join(parts) + SPACE_HINT_END

    existing = list_spaces(root)
    if not existing:
        return ""
    summary_lines = []
    for info in existing[:24]:
        line = f"- {info.key}"
        if info.linked_repo:
            line += f" (project: {shorten_home(info.linked_repo)})"
        elif info.subtopics:
            line += f" (subtopics: {', '.join(info.subtopics[:8])})"
        summary_lines.append(line)
    body = (
        f"Scratch workspace: {root}\n"
        f"Existing topic spaces:\n" + "\n".join(summary_lines) + "\n"
        "For quick one-off questions, answer directly without creating folders. "
        "When this chat belongs to an ongoing topic or project above (or a new durable interest), "
        "you may read or concisely update README.md inside scratch/<topic>/ or "
        "scratch/<topic>/<subtopic>/ (max 2 levels deep; reuse existing topic names)."
    )
    return SPACE_HINT_START + body + SPACE_HINT_END


def strip_space_hint(text):
    """Remove any injected Gnopilot workspace context block from replayed user messages."""
    if not text or SPACE_HINT_START not in text:
        return text
    return SPACE_HINT_RE.sub("", text)


def chat_title(text):
    """A provider's chat title on one line, without the notes Gnopilot adds to a prompt, which may be cut short."""
    if not isinstance(text, str):
        return None
    return " ".join(re.split(r"\s*\[/?Gnopilot [a-z ]+\]", text, maxsplit=1)[0].split())[:512] or None


def snapshot_scratch(scratch):
    """Capture a lightweight snapshot of README.md files and mtimes inside scratch/ (max 2 levels)."""
    root = Path(scratch)
    snap = {}
    if not root.is_dir():
        return snap
    for info in list_spaces(root):
        _record_readme(snap, info.key, info.readme, root)
        for sub in info.subtopics:
            sub_key = f"{info.key}/{sub}"
            _record_readme(snap, sub_key, info.directory / sub / "README.md", root)
    return snap


def _record_readme(snap, key, readme, root=None):
    if not _is_safe_file(readme, root):
        snap[key] = None
        return
    try:
        stat = readme.lstat()
        snap[key] = (stat.st_mtime_ns, stat.st_size, read_readme(readme, MAX_LAYER_CHARS * 2, root=root))
    except OSError:
        snap[key] = None


@dataclass(frozen=True)
class SpaceChange:
    space: str
    readme_path: Path
    created: bool
    previous_text: str | None


def detect_space_change(scratch, before_snapshot, current_space=None):
    """Compare scratch/ against a pre-turn snapshot to detect agent-created/edited spaces.

    Returns the most specific SpaceChange (preferring subtopics over parent topics, and
    README updates over empty directory creation), or None if nothing changed.
    """
    after = snapshot_scratch(scratch)
    root = Path(scratch)
    changes = []
    for key, after_val in after.items():
        before_val = before_snapshot.get(key)
        if after_val == before_val:
            continue
        if after_val is not None:
            # README.md was created or modified
            prev_text = before_val[2] if before_val is not None else None
            readme_path = root / key / "README.md"
            changes.append((
                2 if "/" in key else 1,  # prefer subtopic specificity
                1 if key != current_space else 0,
                after_val[0],  # latest mtime_ns
                SpaceChange(space=key, readme_path=readme_path, created=(before_val is None),
                            previous_text=prev_text),
            ))
        elif key not in before_snapshot:
            # New topic/subtopic directory created without README.md yet
            readme_path = root / key / "README.md"
            changes.append((
                0,
                1 if key != current_space else 0,
                0,
                SpaceChange(space=key, readme_path=readme_path, created=True, previous_text=None),
            ))
    if not changes:
        return None
    changes.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return changes[0][3]
