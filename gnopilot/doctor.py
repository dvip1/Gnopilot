"""Offline diagnostics. Never import GTK, run agent commands or include raw errors."""
import argparse
import json
import os
from pathlib import Path
import re
import sys

VERSION = '1'
FIXES = {
    'missing_gi': 'Install PyGObject for the system Python.',
    'missing_schema': 'Install GNOME media key schemas.',
    'shortcut_service': 'The desktop\'s keyboard shortcut service is not running. Sign in again, or add the shortcut in its keyboard settings.',
    'missing_typelib': 'Install GTK 4 and libadwaita introspection data.',
    'broken_release': 'Re-run the installer with --rollback or reinstall from a complete archive.',
    'interrupted': 'Re-run the installer with --recover before upgrading.',
    'missing_cli': 'Install the selected agent with its vendor instructions or use local actions.',
    'missing_pydantic': 'Install Pydantic 2 for the system Python (python3-pydantic).',
    'missing_libsecret': 'Install libsecret introspection data to save API keys in your keyring.',
    'missing_gtksource': 'Install GtkSourceView 5 introspection data (gtksourceview5) for syntax-highlighted workspace file and diff views.',
}


def report():
    result = {'launcher': VERSION, 'python': f'{sys.version_info.major}.{sys.version_info.minor}',
              'checks': [], 'agents': {}}
    try:
        import gi
        from . import desktops
        host = desktops.current()
        result.update(desktop=host.id, session=host.session or 'unknown', shortcut_mode=host.shortcut_mode,
                      extension=host.extension)
        problem = desktops.backend(host.id, host.session).problem()
        if problem:
            result['checks'].append('missing_schema' if host.id == 'gnome' else 'shortcut_service')
        try:
            gi.require_version('Gtk', '4.0')
            gi.require_version('Adw', '1')
            gi.require_version('cairo', '1.0')  # GTK needs it, and packages can leave it out.
        except ValueError:
            result['checks'].append('missing_typelib')
        try:
            gi.require_version('Secret', '1')
        except ValueError:
            result['checks'].append('missing_libsecret')
        try:
            gi.require_version('GtkSource', '5')
        except ValueError:
            result['checks'].append('missing_gtksource')
    except (ImportError, ValueError):
        result['checks'].append('missing_gi')
    try:
        import pydantic
        if not pydantic.VERSION.startswith('2.'):
            raise ImportError
    except ImportError:
        result['checks'].append('missing_pydantic')

    data = Path(os.getenv('XDG_DATA_HOME') or Path.home() / '.local/share')
    root = data / 'gnopilot'
    legacy_root = data / 'hermes-launcher'
    if (root / '.setup-pending').exists():
        result['checks'].append('interrupted')
    release = root / 'current'
    if (root / 'launcher.py').is_file():
        result['installed'] = 'legacy'
    elif (legacy_root / 'launcher.py').is_file():
        result['installed'] = 'legacy'
    else:
        result['installed'] = 'system' if Path(__file__).resolve().is_relative_to('/usr') else 'absent'
    if release.is_symlink():
        from .installer import verify_release
        try:
            pointer = release.readlink()
            label = pointer.name
            verify_release(root, pointer)
            if (root / 'launcher.py').resolve() != (release / 'launcher.py').resolve():
                raise ValueError("Mismatched entry point")
        except (OSError, ValueError, RuntimeError):
            result['checks'].append('broken_release')
            label = ''
        result['installed'] = label if re.fullmatch(r'[0-9.]{1,20}-[a-f0-9]{16}', label) else 'unknown'
    result['running'] = 'unknown'
    result['shell_loaded'] = 'unknown'
    result['shell_installed'] = 'absent'
    for uuid in ('gnopilot@local', 'hermes-launcher@local'):
        system = [Path(p) for p in (os.getenv('XDG_DATA_DIRS') or '/usr/local/share:/usr/share').split(':')]
        meta = next((path for root in (data, *system)
                     if (path := root / 'gnome-shell/extensions' / uuid / 'metadata.json').exists()), None)
        if meta:
            try:
                version = json.loads(meta.read_bytes())['version']
                result['shell_installed'] = version if type(version) is int else 'unknown'
            except (OSError, KeyError, TypeError, ValueError):
                result['shell_installed'] = 'unknown'
            break
    from .agents import DRIVERS, Status
    for agent in ('hermes', 'agy', 'codex', 'claude'):
        status = Status(installed=bool(DRIVERS[agent].resolve()))
        result['agents'][agent] = 'installed' if status.installed else 'missing_cli'
    return result


def local_only_enabled():
    base = Path(os.getenv('XDG_CONFIG_HOME') or Path.home() / '.config')
    for slug in ('gnopilot', 'hermes-launcher'):
        config = base / slug / 'settings.ini'
        if not config.exists():
            continue
        section = ''
        try:
            for raw in config.read_text(encoding='utf-8').splitlines():
                line = raw.strip()
                if not line or line.startswith(('#', ';')):
                    continue
                if line.startswith('[') and line.endswith(']'):
                    section = line[1:-1].strip()
                    continue
                if section not in ('general', 'settings'):
                    continue
                key, sep, value = line.partition('=')
                if sep and key.strip() == 'local-only':
                    return value.strip().lower() == 'true'
        except (OSError, UnicodeDecodeError):
            return False
        # Stop after the first existing settings.ini, matching Settings.load().
        return False
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--export', type=Path, help='Save this allowlisted preview to a new file')
    args = parser.parse_args(argv)
    data = report()
    preview = json.dumps(data, indent=2, sort_keys=True) + '\n'
    print(preview, end='', flush=True)
    codes = set(data['checks'])
    if not local_only_enabled():
        codes.update(data['agents'].values())
    for code in sorted(codes & FIXES.keys()):
        print(code, FIXES[code], file=sys.stderr)
    if args.export:
        try:
            with args.export.open('x') as stream:
                stream.write(preview)
        except OSError:
            parser.error('Choose a new writable export file.')
    return int(bool(data['checks']))


if __name__ == '__main__':
    sys.exit(main())
