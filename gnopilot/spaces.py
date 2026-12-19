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
from pathlib import Path
import re

MAX_DEPTH = 2
MAX_LAYER_CHARS = 4000
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
REPO_LINE_RE = re.compile(r"^\s*(?:path|repo)\s*:\s*(.+?)\s*$", re.IGNORECASE)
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
    """Extract an external repository/project path from `path:` or `repo:` in README.md."""
    if not text:
        return None
    lines = text.splitlines()
    # Inspect YAML frontmatter (if present) or the first 20 lines of the file.
    limit = min(len(lines), 24)
    for line in lines[:limit]:
        m = REPO_LINE_RE.match(line)
        if not m:
            continue
        raw = m.group(1).strip().strip("`\"'")
        if not raw:
            continue
        candidate = Path(raw).expanduser()
        if candidate.is_absolute():
            return candidate
    return None


def read_readme(path, max_chars=None):
    """Read a README.md file safely, returning '' if absent or unreadable."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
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
    target = (root.joinpath(*parts)).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError("Path escapes scratch directory") from exc
    return target


def list_spaces(scratch):
    """Discover all top-level spaces (and their subtopics) inside scratch/."""
    root = Path(scratch)
    if not root.is_dir():
        return []
    result = []
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for entry in entries:
        if entry.name.startswith(".") or not entry.is_dir() or entry.is_symlink():
            continue
        topic = normalize_space(entry.name)
        if not topic or "/" in topic:
            continue
        readme = entry / "README.md"
        text = read_readme(readme)
        linked = parse_linked_repo(text)
        subs = []
        if linked is None:
            try:
                sub_entries = sorted(entry.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                sub_entries = []
            for sub in sub_entries:
                if sub.name.startswith(".") or not sub.is_dir() or sub.is_symlink():
                    continue
                sub_key = normalize_space(f"{topic}/{sub.name}")
                if sub_key and "/" in sub_key:
                    subs.append(sub_key.split("/")[1])
        result.append(SpaceInfo(
            key=topic,
            topic=topic,
            subtopic=None,
            title=parse_title(text, topic),
            directory=entry,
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
    topic_readme = topic_dir / "README.md"
    topic_text = read_readme(topic_readme)
    linked = parse_linked_repo(topic_text)
    if subtopic:
        sub_dir = topic_dir / subtopic
        sub_readme = sub_dir / "README.md"
        sub_text = read_readme(sub_readme)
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
                    if normalize_space(f"{topic}/{sub.name}"):
                        subs.append(sub.name.lower())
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
    if not topic_readme.exists():
        heading = (title if (title and not subtopic) else humanize(topic))
        lines = [f"# {heading}", ""]
        if linked_repo and not subtopic:
            repo_str = shorten_home(Path(linked_repo).expanduser().resolve())
            lines.append(f"path: {repo_str}")
            lines.append("")
        if initial_note and not subtopic:
            lines.append(initial_note.strip())
            lines.append("")
        elif linked_repo and not subtopic:
            lines.append("Personal notes and preferences for this project (kept outside git).")
            lines.append("")
        else:
            lines.append(f"Notes, preferences, and ongoing context for {heading.lower()}.")
            lines.append("")
        topic_readme.write_text("\n".join(lines), encoding="utf-8")

    if subtopic:
        sub_dir = _safe_child(root, topic, subtopic)
        sub_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        sub_readme = sub_dir / "README.md"
        if not sub_readme.exists():
            heading = title or humanize(subtopic)
            lines = [f"# {heading}", "", f"(inherits ../{topic}/README.md)", ""]
            if initial_note:
                lines.append(initial_note.strip())
                lines.append("")
            else:
                lines.append(f"Focused notes and context for {heading.lower()}.")
                lines.append("")
            sub_readme.write_text("\n".join(lines), encoding="utf-8")

    return get_space(root, key)


def write_readme(scratch, space, content):
    """Safely write README.md for an existing or newly created space."""
    info = ensure_space(scratch, space)
    info.readme.write_text(str(content), encoding="utf-8")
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
    layers.append((f"{topic}/README.md", topic_readme, read_readme(topic_readme, MAX_LAYER_CHARS)))
    if subtopic:
        sub_readme = root / topic / subtopic / "README.md"
        layers.append((f"{topic}/{subtopic}/README.md", sub_readme, read_readme(sub_readme, MAX_LAYER_CHARS)))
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


def infer_space_from_cwd(scratch, cwd):
    """Map a session cwd back to its space key, or None if General/external."""
    if not cwd or not isinstance(cwd, str):
        return None
    try:
        resolved = Path(cwd).expanduser().resolve()
        root = Path(scratch).resolve()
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
    # Match against any linked project space in scratch/
    for info in list_spaces(root):
        if info.linked_repo:
            try:
                repo = info.linked_repo.resolve()
            except OSError:
                continue
            if resolved == repo:
                return info.key
            try:
                resolved.relative_to(repo)
                return info.key
            except ValueError:
                pass
    return None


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


def snapshot_scratch(scratch):
    """Capture a lightweight snapshot of README.md files and mtimes inside scratch/ (max 2 levels)."""
    root = Path(scratch)
    snap = {}
    if not root.is_dir():
        return snap
    for info in list_spaces(root):
        _record_readme(snap, info.key, info.readme)
        for sub in info.subtopics:
            sub_key = f"{info.key}/{sub}"
            _record_readme(snap, sub_key, info.directory / sub / "README.md")
    return snap


def _record_readme(snap, key, readme):
    try:
        stat = readme.stat()
        snap[key] = (stat.st_mtime_ns, stat.st_size, read_readme(readme, MAX_LAYER_CHARS * 2))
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
