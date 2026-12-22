"""Finds which project a folder, a tool call or a message belongs to.

Pure Python without GTK. Everything here reads directory entries only and never runs Git or project code.

A folder's project is, in order: the Git checkout around it (a linked worktree counts as its main
repository), or, inside a folder where the user keeps projects, the outermost directory with a build
file in its first two levels, or that folder's direct child. Everything else has no project."""
from collections import Counter
import os
from pathlib import Path
import re
import tempfile
import time

KEY = "project:"  # Sidebar and picker keys, beside the topic keys of spaces.py.
MARKERS = ("package.json", "pyproject.toml", "setup.py", "requirements.txt", "Cargo.toml", "go.mod", "CMakeLists.txt",
           "meson.build", "Makefile", "pom.xml", "build.gradle", "build.gradle.kts", "composer.json", "Gemfile",
           "pubspec.yaml", "platformio.ini", "deno.json", "mix.exs", "flake.nix")
SKIPPED = frozenset(("node_modules", "__pycache__", "venv", "env", "target", "build", "dist", "vendor", "site-packages",
                     "snap"))
# Folders in a home directory that hold other things, even when a repository was once cloned there.
NOT_PROJECTS = frozenset(("downloads", "music", "pictures", "videos", "public", "templates", "games", "go"))
USUAL = frozenset(("projects", "project", "code", "coding", "dev", "develop", "development", "src", "source", "sources",
                   "repos", "repositories", "git", "github", "gitlab", "work", "workspace", "workspaces", "programming"))
MAX_DEPTH = 2  # A project folder, its projects, and projects in a plain folder between them.
MAX_FOLDERS = 4000
MAX_SECONDS = 3.0

# Names that are also everyday words, so a message must say "the … project" to mean the project.
GENERIC = frozenset("""android api app application assets backend blog bot build client code config data database demo design desktop
    docs documents example examples experiment extension files frontend game games general home images inventory ios
    labelling labeling learning lib library linux logger logs main models music notes ocr old orca photos playground plugin
    project projects prototype python react sample sandbox scratch script scripts server shared shop site src stuff
    temp template templates test testing tests theme tmp todo tool tools tutorial ui utils video videos web
    website widget work""".split())
_THING = r"(?:project|repo|repository|codebase|code\s?base|folder|directory|app|workspace)"
_PLACE = r"(?:in|into|inside|on|for|from|within|under|open|of|to|at)"


def _exists(path):
    try:
        return os.path.lexists(path)
    except (OSError, ValueError):
        return False


def _subfolders(folder):
    try:
        with os.scandir(folder) as entries:
            return sorted((Path(e.path) for e in entries if not e.name.startswith(".") and e.name not in SKIPPED
                           and e.is_dir(follow_symlinks=False)), key=lambda p: p.name.casefold())
    except OSError:
        return []


def _marked(folder):
    return _exists(folder / ".git") or any(_exists(folder / name) for name in MARKERS)


def main_checkout(root):
    """The main repository of a linked worktree or submodule, or the checkout itself."""
    pointer = root / ".git"
    try:
        if not pointer.is_file() or pointer.stat().st_size > 4096:
            return root
        text = pointer.read_text(errors="replace").strip()
        if not text.startswith("gitdir:"):
            return root
        gitdir = Path(os.path.normpath(root / text[7:].strip()))
    except OSError:
        return root
    # /main/.git/worktrees/name and /main/.git/modules/name
    for parent in gitdir.parents:
        if parent.name == ".git" and gitdir.relative_to(parent).parts[0] in ("worktrees", "modules"):
            return parent.parent if parent.parent.is_dir() else root
    return root


def scan(folders, *, depth=MAX_DEPTH):
    """The projects inside these folders. A plain directory around other projects only groups them."""
    found = []
    deadline = time.monotonic() + MAX_SECONDS
    budget = [MAX_FOLDERS]

    def visit(folder, left):
        """Add the projects below folder and tell whether there were any."""
        any_found = False
        for child in _subfolders(folder):
            budget[0] -= 1
            if budget[0] < 0 or time.monotonic() > deadline:
                break
            if _marked(child):
                found.append(child)
                any_found = True
            elif left > 1 and visit(child, left - 1):
                any_found = True
            elif left == depth:
                found.append(child)  # Directly in a project folder, even without Git.
        return any_found

    for folder in folders:
        visit(Path(folder), depth)
    home = Path.home()
    if any(Path(folder) == home for folder in folders):  # A home directory also holds other things.
        found = [p for p in found if p.parent != home or _marked(p)]
    return tuple(dict.fromkeys(found))


def count_projects(path):
    return len(scan([path]))


def _known_folders():
    """Folders of earlier chats, which may be on another drive."""
    import sqlite3
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "gnopilot/history-v1.sqlite3"
    if not state.is_file():
        return []
    try:
        db = sqlite3.connect(f"{state.as_uri()}?mode=ro", uri=True, timeout=1)
        try:
            return [row[0] for row in db.execute("SELECT DISTINCT cwd FROM chats WHERE cwd IS NOT NULL")]
        finally:
            db.close()
    except sqlite3.Error:
        return []


def suggest_folders(home=None, known=None):
    """Folders that look like a place for projects, with the number of projects in each, best first."""
    home = Path(home or Path.home()).resolve()
    used = Counter()
    plain = ProjectMap()
    for cwd in _known_folders() if known is None else known:
        owner = plain.owner(cwd)
        if owner is not None and not any(part.startswith(".") for part in owner.parts):
            used[owner.parent] += 1
    candidates = [p for p in _subfolders(home) if p.name.casefold() not in NOT_PROJECTS and not _marked(p)]
    candidates += [p for base in ("Documents", "Desktop") for p in _subfolders(home / base)
                   if p.name.casefold() in USUAL]
    candidates += [p for p in used if p != home and p not in home.parents
                   and not any(p == c or c in p.parents for c in candidates)
                   and not p.is_relative_to(tempfile.gettempdir())]
    ranked = []
    for folder in dict.fromkeys(candidates):
        # Only build files and repositories count here: most folders in a home directory hold other things.
        count = sum(_marked(p) for p in scan([folder]))
        chats = sum(n for parent, n in used.items() if parent == folder or folder in parent.parents)
        usual = folder.name.casefold() in USUAL
        if count and (usual or chats or count > 1 and "project" in folder.name.casefold() or count > 2):
            ranked.append((not (usual or chats), -chats, -count, str(folder), folder, count))
    return [(folder, count) for *_, folder, count in sorted(ranked)]


class ProjectMap:
    """The user's project folders and the projects in them. Answers are cached, so make a new map after a change."""

    def __init__(self, folders=(), projects=(), scratch=None):
        self.folders = tuple(dict.fromkeys(self._real(f) for f in folders))
        self.scratch = self._real(scratch) if scratch else None
        self.home = self._real(Path.home())
        self._owners = {}
        self._matches = {}
        self.names = {}  # Words of a name: the projects with that name.
        self.projects = ()
        self.add(projects)

    @staticmethod
    def _real(path):
        return Path(os.path.realpath(os.path.expanduser(path)))

    def add(self, projects):
        added = tuple(dict.fromkeys((*self.projects, *(self._real(p) for p in projects))))
        if added == self.projects:
            return
        self.projects = added
        self._matches.clear()
        self.names = {}
        for project in self.projects:
            words = tuple(self._words(project.name))
            if words:
                self.names.setdefault(words, []).append(project)

    # A folder's project

    def owner(self, path):
        """The project a folder belongs to, or None. A folder that no longer exists still counts."""
        path = str(path or "")
        if not path or "\0" in path or not os.path.isabs(os.path.expanduser(path)):
            return None
        if path not in self._owners:
            self._owners[path] = self._owner(self._real(path))
        return self._owners[path]

    def _owner(self, path):
        top = {self.home, *self.home.parents, Path(tempfile.gettempdir())}
        if path in top or self.scratch and path.is_relative_to(self.scratch):
            return None
        folder = max((f for f in self.folders if f in path.parents), key=lambda f: len(f.parts), default=None)
        chain = []  # From the path up to its project folder, or up to the home directory.
        for step in (path, *path.parents):
            if step in top or step in self.folders:
                break
            chain.append(step)
        for step in chain:
            if _exists(step / ".git"):
                return main_checkout(step)
        if folder is None or not chain:
            return None
        marked = next((step for step in chain[:-3:-1] if _marked(step)), None)
        return marked or (None if folder == self.home else chain[-1])

    def label(self, project):
        """A project's name, with its parent folder when two projects share the name."""
        project = Path(project)
        same = self.names.get(tuple(self._words(project.name)), ())
        twins = any(p != project and p.name.casefold() == project.name.casefold() for p in same)
        return f"{project.parent.name}/{project.name}" if twins else project.name

    # The project a message names

    @staticmethod
    def _words(text):
        return re.findall(r"[^\W_]+", text.casefold())

    def match(self, text):
        """The one project a message clearly names, or None. A wrong guess is worse than none."""
        text = str(text or "")[:4000]
        if text not in self._matches:
            if len(self._matches) > 2000:
                self._matches.clear()
            self._matches[text] = self._match(text)
        return self._matches[text]

    def _match(self, text):
        text = re.sub(r"```.*?(?:```|\Z)", " ", text, flags=re.S)
        text = re.sub(r"\b[a-z][a-z+.-]*://\S+", " ", text, flags=re.I)
        # A path is the clearest sign.
        paths = re.findall(r"(?<![\w./~-])(~?/[^\s'\"`<>|,;:()\[\]]+)", text)
        owners = {o for p in paths if (o := self.owner(p.rstrip(".?!"))) in self.projects}
        if owners:
            return owners.pop() if len(owners) == 1 else None
        text = re.sub(r"(?<![\w.])~?/\S+", " ", text)
        found = []  # (start, end, project)
        for words, projects in self.names.items():
            name = projects[0].name
            pattern = r"(?<![\w.@/-])" + r"[\s_.-]?".join(map(re.escape, words)) + r"(?![\w@/-]|\.\w)"
            for hit in re.finditer(pattern, text, re.I):
                if self._means_project(text, hit, name, words):
                    found.append((hit.start(), hit.end(), projects))
                    break
        # "people-counter-platform" also contains "people counter".
        found = [f for f in found if not any(o is not f and o[0] <= f[0] and f[1] <= o[1] and o[1] - o[0] > f[1] - f[0]
                                             for o in found)]
        named = {p for _, _, projects in found for p in projects}
        return named.pop() if len(named) == 1 else None

    @staticmethod
    def _means_project(text, hit, name, words):
        written, before, after = hit[0], text[:hit.start()], text[hit.end():]
        called = (re.match(rf"[\"'`*]*\s+{_THING}\b", after, re.I)
                  or re.search(rf"\b{_THING}\s+(?:called\s+|named\s+)?[\"'`*]*$", before, re.I))
        if called:
            return True
        everyday = all(w in GENERIC for w in words) or len("".join(words)) < 4
        if everyday:
            return False
        # Spelled like the folder, in a way ordinary words are not: cts-logger, qualityReads, 3D_Design.
        special = re.search(r"[\w][_.-][\w]|\d|[a-z][A-Z]|[A-Z]{2}[a-z]", name)
        if special and (written == name or written.casefold() == name.casefold() and re.search(r"[_.-]|\d", name)):
            return True
        return bool(re.search(rf"\b{_PLACE}\s+(?:the\s+|my\s+|our\s+)?[\"'`*]*$", before, re.I))


def project_key(path):
    return KEY + str(path)


def key_project(key):
    """The folder in a project key, or None for topic keys."""
    return Path(key[len(KEY):]) if isinstance(key, str) and key.startswith(KEY) else None
