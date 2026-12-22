"""Recoverable per-user releases. No GTK imports or live session dependencies."""
import base64
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import tempfile


def modules(source):
    """Ship the launcher entrypoint, gnopilot package, web assets and icons — never tests or trials."""
    files = ['launcher.py']
    pkg = source / 'gnopilot'
    if pkg.is_dir():
        files.extend(str(p.relative_to(source)) for p in pkg.rglob('*.py')
                     if '__pycache__' not in p.parts and not p.name.startswith('test'))
    files.extend(f'gnopilot/assets/{name}' for name in
                 ('studio.css', 'studio.js', 'temml.css', 'temml.min.js', 'temml.woff2', 'temml-LICENSE.txt'))
    files.extend(str(p.relative_to(source)) for p in (source / 'icons').rglob('*.svg'))
    return sorted(set(files))


def preflight(requirements):
    """Group by filesystem, even when a target's parent is not created yet."""
    budgets = {}
    for path, size in requirements:
        parent = path.parent
        while not parent.exists():
            parent = parent.parent
        if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
            raise PermissionError(parent)
        device = parent.stat().st_dev
        budgets[device] = budgets.get(device, 0) + size + 4096
        if shutil.disk_usage(parent).free < budgets[device]:
            raise OSError(f"Not enough disk space under {parent}")


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def snapshot(path):
    if path.is_symlink():
        return {'link': os.readlink(path)}
    if not path.exists():
        return None
    return {'bytes': base64.b64encode(path.read_bytes()).decode(),
            'mode': path.stat().st_mode & 0o777}


def encoded(data, mode=0o644):
    return {'bytes': base64.b64encode(data).decode(), 'mode': mode}


def replace(path, value):
    """Replace a single leaf without following a destination symlink."""
    if isinstance(value, dict) and value.get('mode') == 0o600:
        created = not path.parent.exists()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if created:
            try:
                os.chmod(path.parent, 0o700)
            except OSError:
                pass
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    if value is None:
        path.unlink(missing_ok=True)
    else:
        with tempfile.TemporaryDirectory(dir=path.parent, prefix='.setup-') as tmp:
            leaf = Path(tmp) / 'new'
            if 'link' in value:
                leaf.symlink_to(value['link'])
            else:
                with leaf.open('wb') as stream:
                    stream.write(base64.b64decode(value['bytes']))
                    stream.flush()
                    os.fchmod(stream.fileno(), value['mode'])
                    os.fsync(stream.fileno())
            leaf.replace(path)
    sync_dir(path.parent)


@contextmanager
def locked(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / '.setup.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another installer is running") from None
        yield


def verify_release(root, target):
    """Do not switch to an incomplete or edited release during repair."""
    relative = Path(target)
    if relative.parent != Path("releases") or relative.name == "..":
        raise ValueError("Invalid release pointer")
    release = root / relative
    manifest = release / ".manifest"
    if release.parent.is_symlink() or release.is_symlink() or manifest.is_symlink():
        raise ValueError("Expected a local release directory")
    hashes = json.loads(manifest.read_bytes())
    if not isinstance(hashes, dict) or "launcher.py" not in hashes:
        raise ValueError("Missing launcher in release manifest")
    fingerprint = sha256(json.dumps(hashes).encode()).hexdigest()[:16]
    if not release.name.endswith("-" + fingerprint):
        raise ValueError("Release manifest changed")
    for name, digest in hashes.items():
        path = release / name
        if (not path.resolve().is_relative_to(release.resolve()) or path.is_symlink()
                or sha256(path.read_bytes()).hexdigest() != digest):
            raise ValueError("Installed release differs from its manifest")


def _remove_entry(path):
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path, ignore_errors=True)


def cleanup_temp(root):
    """Remove abandoned staging/temp entries left by interrupted installs."""
    dir_bases = [(root, ('.setup-',))]
    for sub in ('gnopilot', 'icons'):
        sub_dir = root / sub
        if sub_dir.is_dir() and not sub_dir.is_symlink():
            dir_bases.append((sub_dir, ('.setup-',)))
    for base, prefixes in dir_bases:
        if base.is_dir() and not base.is_symlink():
            for child in base.iterdir():
                if (any(child.name.startswith(p) for p in prefixes)
                        and child.is_dir() and not child.is_symlink()):
                    shutil.rmtree(child, ignore_errors=True)
    releases = root / 'releases'
    if releases.is_dir() and not releases.is_symlink():
        for child in releases.iterdir():
            if any(child.name.startswith(p) for p in ('.stage-', '.damaged-')) and not child.is_symlink():
                _remove_entry(child)


def prune_releases(root, keep):
    """Keep active and rollback releases; remove older unreferenced release directories."""
    releases = root / 'releases'
    if not releases.is_dir() or releases.is_symlink():
        return
    keep_names = {Path(target).name for target in keep if target}
    for release in releases.iterdir():
        if (release.is_dir() and not release.is_symlink()
                and release.name not in keep_names and (release / '.manifest').is_file()):
            shutil.rmtree(release, ignore_errors=True)


def stage(root, assets, version):
    """A completed release is immutable. Damaged releases are set aside and rebuilt."""
    hashes = {k: sha256(v).hexdigest() for k, v in sorted(assets.items())}
    fingerprint = sha256(json.dumps(hashes).encode()).hexdigest()[:16]
    releases = root / 'releases'
    if releases.is_symlink():
        raise ValueError('Refusing to stage through a symlink')
    releases.mkdir(exist_ok=True)
    release = releases / f'{version}-{fingerprint}'
    if release.exists() or release.is_symlink():
        try:
            verify_release(root, release.relative_to(root))
            return release.relative_to(root)
        except (OSError, ValueError, RuntimeError):
            if release.is_symlink():
                release.unlink()
            else:
                damaged = releases / f'.damaged-{release.name}-{os.getpid()}'
                release.rename(damaged)
                sync_dir(releases)
                _remove_entry(damaged)
    with tempfile.TemporaryDirectory(dir=releases, prefix='.stage-') as tmp:
        build = Path(tmp) / 'build'
        for name, data in assets.items():
            if name.endswith('.py'):
                compile(data, name, 'exec')
            replace(build / name, encoded(data))
        replace(build / '.manifest', encoded(json.dumps(hashes).encode()))
        build.rename(release)
        sync_dir(releases)
    return release.relative_to(root)


class Transaction:
    """One durable before/after record. Recovery itself can be interrupted safely."""
    def __init__(self, root, settings, shortcut, key, sync):
        self.pending = root / '.setup-pending'
        self.backup = root / '.setup-rollback'
        self.settings = settings
        self.shortcut = shortcut
        self.key = key
        self.sync = sync
        self.changes = []

    def read(self, kind, target):
        if kind == 'file':
            return snapshot(Path(target))
        if kind == 'gsetting':
            from gi.repository import Gio
            schema, _, name = target.partition(' ')
            return list(Gio.Settings.new(schema).get_strv(name))
        if self.settings is None:
            return [] if kind == 'paths' else ''
        if kind == 'paths':
            return list(self.settings.get_strv(self.key))
        return self.shortcut(target).get_string(kind)

    def add(self, kind, target, after):
        before = self.read(kind, target)
        if before != after:
            self.changes.append((kind, str(target), before, after))

    def write(self, kind, target, value):
        if kind == 'file':
            replace(Path(target), value)
            return
        if kind == 'gsetting':
            from gi.repository import Gio
            schema, _, name = target.partition(' ')
            ok = Gio.Settings.new(schema).set_strv(name, value)
            self.sync()
            if not ok or self.read(kind, target) != value:
                raise OSError(f"Cannot update {schema} {name}")
            return
        if self.settings is None:
            raise OSError(f"Cannot update shortcut {kind}: GNOME shortcut schema unavailable")
        if kind == 'paths':
            ok = self.settings.set_strv(self.key, value)
        else:
            ok = self.shortcut(target).set_string(kind, value)
        self.sync()
        if not ok or self.read(kind, target) != value:
            raise OSError(f"Cannot update shortcut {kind}")

    def _reverse(self, journal, *, strict=True):
        for kind, target, before, after in reversed(json.loads(journal.read_bytes())):
            current = self.read(kind, target)
            if kind == "paths" and current != after:
                # GNOME stores every application's shortcuts in one array. Undo
                # only this installer's membership changes, retaining later edits.
                added = set(after) - set(before)
                restored = [p for p in current if p not in added]
                restored.extend(p for p in before if p not in after and p not in current)
                if current != restored:
                    yield kind, target, restored
            elif current == after:
                if (kind == "file" and Path(target) == self.pending.parent / "current"
                        and before and "link" in before):
                    try:
                        verify_release(self.pending.parent, before["link"])
                    except (OSError, ValueError, RuntimeError):
                        if strict:
                            raise
                        continue
                yield kind, target, before

    def recover(self):
        if not self.pending.exists():
            return
        for change in list(self._reverse(self.pending, strict=False)):
            self.write(*change)
        self.pending.unlink()
        sync_dir(self.pending.parent)

    def rollback(self):
        if not self.backup.exists():
            raise ValueError("No previous installation to restore")
        for change in self._reverse(self.backup, strict=True):
            self.add(*change)
        self.commit(save_backup=False)
        self.backup.unlink(missing_ok=True)
        sync_dir(self.backup.parent)

    def backup_targets(self):
        targets = []
        if self.backup.is_file():
            try:
                for kind, target, before, _ in json.loads(self.backup.read_bytes()):
                    if kind == "file" and Path(target) == self.pending.parent / "current" and before and "link" in before:
                        targets.append(before["link"])
            except (OSError, ValueError):
                pass
        return targets

    def commit(self, *, save_backup=True):
        if not self.changes:
            return
        if self.pending.exists():
            raise RuntimeError("Recovery required before updating")
        replace(self.pending, encoded(json.dumps(self.changes).encode(), 0o600))
        try:
            for kind, target, before, after in self.changes:
                if self.read(kind, target) != before:
                    raise ValueError(f"{target} changed during setup")
                self.write(kind, target, after)
            if save_backup:
                self.pending.replace(self.backup)
            else:
                # Same-build preference changes must not displace the last
                # known-good release's recovery journal.
                self.pending.unlink()
            sync_dir(self.backup.parent)
        except Exception:
            try:
                self.recover()
            except Exception:
                pass
            raise
