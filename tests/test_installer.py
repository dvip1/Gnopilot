"""Installer tests never connect to a real desktop or run voice setup."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
if str(SOURCE) not in sys.path:
    sys.path.insert(0, str(SOURCE))

from gnopilot import installer


class Releases(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / 'data/gnopilot'
        self.env = dict(HOME=temp.name, XDG_DATA_HOME=str(self.home / 'data'),
                        XDG_CONFIG_HOME=str(self.home / 'config'), XDG_STATE_HOME=str(self.home / 'state'),
                        GSETTINGS_BACKEND='memory', DBUS_SESSION_BUS_ADDRESS='unix:path=' + temp.name + '/absent',
                        LANG='C.UTF-8', PATH='/usr/bin:/bin', ANTHROPIC_API_KEY='SECRET_SENTINEL')

    def run_tool(self, *args, fail=False):
        result = subprocess.run([sys.executable, *args], env=self.env, cwd=self.home,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode != 0, fail, result.stderr)
        if fail:
            self.assertNotIn('Traceback (most recent call last):', result.stderr)
        return result.stdout

    def setup(self, *args, **kwargs):
        return self.run_tool(SOURCE / 'setup', *args, **kwargs)

    def test_preflight(self):
        self.setup('--interactive', '--key', '<Invalid>nothing', fail=True)
        self.assertFalse((self.home / '.hermes').exists())
        self.assertFalse(self.root.exists())
        self.env['PATH'] = str(self.home / 'empty')
        self.setup('--voice', fail=True)
        self.assertFalse(self.root.exists())
        with patch('gnopilot.installer.shutil.disk_usage') as disk:
            disk.return_value.free = 0
            with self.assertRaises(OSError):
                installer.preflight([(self.root / 'current', 3)])
        with patch('gnopilot.installer.os.access', return_value=False):
            with self.assertRaises(PermissionError):
                installer.preflight([(self.root / 'current', 3)])

    def test_upgrade_from_flat_and_rollback(self):
        receipts = self.home / 'state/gnopilot/completed-cards/receipt'
        voice = self.root / 'voice/bin/python'
        script = self.root / 'launcher.py'
        skill = self.home / '.hermes/skills/generative-ui/SKILL.md'
        for p in (receipts, voice, script, skill):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('original')
        self.setup('--interactive', fail=True)
        self.assertEqual(skill.read_text(), 'original')
        self.setup('--no-key', '--extension', '--autostart')
        active = (self.root / 'current').resolve()
        self.assertEqual(script.resolve(), active / 'launcher.py')
        self.assertFalse(list(active.rglob('test*.py')))
        self.run_tool(script, '--help')
        self.run_tool('-I', '-c',
                      'import importlib, pathlib, sys; d = sys.argv[1]; sys.path.insert(0, d); '
                      'mods = [p.stem for p in sorted((pathlib.Path(d) / "gnopilot").glob("*.py")) '
                      'if p.stem not in ("card_web", "__main__")]; '
                      '[importlib.import_module("gnopilot." + m) for m in mods]', active)
        self.setup('--no-key', '--extension', '--autostart')
        desktop = self.home / 'data/applications/io.github.Gnopilot.desktop'
        desktop.write_text('edited after update')
        self.setup('--rollback')
        self.assertEqual(desktop.read_text(), 'edited after update')
        self.assertFalse(script.is_symlink())
        # A second rollback must not re-apply the rolled-back install.
        self.setup('--rollback', fail=True)
        for p in (receipts, voice, script, skill):
            self.assertEqual(p.read_text(), 'original')

    def test_migrate_from_hermes_launcher_and_rollback(self):
        legacy_root = self.home / 'data/hermes-launcher'
        legacy_script = legacy_root / 'launcher.py'
        legacy_voice = legacy_root / 'voice/bin/python'
        legacy_receipt = self.home / 'state/hermes-launcher/completed-cards/receipt'
        legacy_history = self.home / 'state/hermes-launcher/history-v1.sqlite3'
        legacy_cfg = self.home / 'config/hermes-launcher/settings.ini'
        legacy_desktop = self.home / 'data/applications/io.github.HermesLauncher.desktop'
        for p, text in (
            (legacy_script, 'legacy-script'),
            (legacy_voice, 'legacy-voice'),
            (legacy_receipt, 'legacy-receipt'),
            (legacy_history, 'legacy-history'),
            (legacy_cfg, '[settings]\nagent=agy\n'),
            (legacy_desktop, '[Desktop Entry]\nName=Hermes Launcher\n'),
        ):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        self.setup('--no-key')
        # Legacy Shell entry point stays working via symlink to the new staged release.
        self.assertTrue(legacy_script.is_symlink())
        self.assertEqual(legacy_script.resolve(), (self.root / 'current/launcher.py').resolve())
        self.assertEqual((self.root / 'voice/bin/python').read_text(), 'legacy-voice')
        self.assertEqual((self.home / 'state/gnopilot/completed-cards/receipt').read_text(), 'legacy-receipt')
        self.assertEqual((self.home / 'state/gnopilot/history-v1.sqlite3').read_text(), 'legacy-history')
        self.assertEqual((self.home / 'config/gnopilot/settings.ini').read_text(), '[settings]\nagent=agy\n')
        self.assertFalse(legacy_desktop.exists())
        self.assertTrue((self.home / 'data/applications/io.github.Gnopilot.desktop').is_file())
        # Rollback restores the pre-migration hermes-launcher installation cleanly.
        self.setup('--rollback')
        self.assertFalse(legacy_script.is_symlink())
        self.assertEqual(legacy_script.read_text(), 'legacy-script')
        self.assertTrue(legacy_desktop.is_file())
        self.assertFalse((self.home / 'data/applications/io.github.Gnopilot.desktop').exists())
        self.assertEqual(legacy_voice.read_text(), 'legacy-voice')
        self.assertEqual(legacy_receipt.read_text(), 'legacy-receipt')

    def test_isolated_staged_upgrade(self):
        self.setup('--no-key')
        current = self.root / 'current'
        old = current.resolve()
        other = self.home / 'source'
        other.mkdir()
        for name in ['setup', *installer.modules(SOURCE)]:
            path = other / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SOURCE / name, path)
        (other / 'gnopilot/new_module.py').write_text('version=2')
        self.run_tool(other / 'setup', '--no-key')
        self.assertNotEqual(current.resolve(), old)
        self.assertEqual((current / 'gnopilot/new_module.py').read_text(), 'version=2')
        self.assertTrue((old / 'launcher.py').is_file())
        # A same-release preference change must not replace the recovery point.
        self.run_tool(other / 'setup', '--no-key', '--autostart')
        self.setup('--rollback')
        self.assertEqual(current.resolve(), old)
        self.assertFalse((self.root / 'gnopilot/new_module.py').exists())

    def test_corrupt_rollback_target(self):
        self.setup('--no-key')
        current = self.root / 'current'
        old = current.resolve()
        assets = {name: (SOURCE / name).read_bytes() for name in installer.modules(SOURCE)}
        release = installer.stage(self.root, assets, '2')
        update = installer.Transaction(self.root, None, None, '', None)
        update.add('file', current, {'link': str(release)})
        update.commit()
        (old / 'gnopilot/actions.py').unlink()
        self.setup('--rollback', fail=True)
        self.assertEqual(current.resolve(), self.root / release)
        self.assertFalse(update.pending.exists())
        self.assertTrue((current / 'launcher.py').is_file())
        (current / 'gnopilot/actions.py').write_text('changed')
        output = self.setup('--doctor', fail=True)
        self.assertIn('broken_release', json.loads(output)['checks'])
        self.assertNotIn(str(self.home), output)
        # Reinstalling the same build repairs a damaged release instead of raising.
        self.setup('--no-key')
        repaired = self.setup('--doctor')
        self.assertNotIn('broken_release', json.loads(repaired)['checks'])
        # A damaged previous release referenced by .setup-pending must not deadlock --recover.
        pending = self.root / '.setup-pending'
        pending.write_text(json.dumps([['file', str(current), {'link': str(old.relative_to(self.root))},
                                        {'link': str(current.readlink())}]]))
        self.setup('--recover')
        self.assertFalse(pending.exists())

    def test_export(self):
        # Seed synthetic secrets in config, skill, rollback journal, PATH and env.
        cfg = self.home / 'config/gnopilot/settings.ini'
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text('[settings]\nlocal-only=true\napi=SECRET_SENTINEL\n')
        skill = self.home / '.hermes/skills/generative-ui/SKILL.md'
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text('SECRET_SENTINEL\n')
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / '.setup-rollback').write_text('SECRET_SENTINEL')
        self.env['PATH'] = f'/usr/bin:/bin:{self.home}/SECRET_SENTINEL'
        export = self.home / 'preview.json'
        preview = self.setup('--doctor', '--export', export)
        self.assertEqual(export.read_text(), preview)
        self.assertNotIn('SECRET_SENTINEL', preview)
        self.assertNotIn(str(self.home), preview)
        parsed = json.loads(preview)
        self.assertIn('hermes', parsed['agents'])
        from gnopilot.doctor import VERSION
        self.assertEqual(parsed['launcher'], VERSION)
        self.run_tool('-S', SOURCE / 'setup', '--doctor', fail=True)
        self.setup('--doctor', '--export', export, fail=True)
        self.assertEqual(export.read_text(), preview)

    def test_copy_failure_and_concurrent_install(self):
        with installer.locked(self.root):
            self.setup('--no-key', fail=True)
            self.assertFalse((self.root / 'current').exists())
            with patch('gnopilot.installer.replace', side_effect=OSError('no space')):
                with self.assertRaises(OSError):
                    installer.stage(self.root, {'launcher.py': b'pass'}, '1')
            self.assertFalse(list((self.root / 'releases').iterdir()))

    def test_shortcut_transaction_crash_boundaries(self):
        class Settings:
            def __init__(self):
                self.values = {'paths': ['custom'], 'binding': 'original'}

            def get_string(self, field):
                return self.values.get(field, '')

            def set_string(self, field, value):
                self.values[field] = value
                return True

            set_strv = set_string
            get_strv = get_string

        class Crash(BaseException):
            pass

        def transaction(settings):
            return installer.Transaction(self.home, settings, lambda _: settings, 'paths', lambda: None)

        for stop in range(1, 5):
            settings = Settings()
            tx = transaction(settings)
            tx.add('binding', 'toggle', 'changed')
            tx.add('command', 'toggle', 'launcher')
            tx.add('paths', '', ['custom', 'toggle'])
            tx.add('file', self.home / 'desktop', installer.encoded(b'launcher'))
            write = tx.write
            count = 0

            def interrupt(*args):
                nonlocal count
                write(*args)
                count += 1
                if count == stop:
                    raise Crash

            with patch.object(tx, 'write', side_effect=interrupt):
                with self.assertRaises(Crash):
                    tx.commit()
            if stop == 4:
                settings.values['binding'] = 'later edit'
                settings.values['paths'].append('another app')
            transaction(settings).recover()
            self.assertEqual(settings.values['binding'], 'later edit' if stop == 4 else 'original')
            self.assertEqual(settings.get_string('command'), '')
            self.assertEqual(settings.values['paths'], ['custom', 'another app'] if stop == 4 else ['custom'])
            self.assertFalse((self.home / 'desktop').exists())

    def test_migration_crash_boundaries(self):
        # Model an old Shell still resolving its flat path during an ID migration.
        old = self.home / 'old/launcher.py'
        new = self.home / 'next/launcher.py'
        old.parent.mkdir()
        old.write_text('legacy')
        state = self.home / 'state/old/completed-cards'
        state.mkdir(parents=True)
        (state / 'receipt').touch()
        desktop = self.home / 'applications/next.desktop'
        voice = old.parent / 'voice/bin/python'
        voice.parent.mkdir(parents=True)
        voice.write_text('venv')
        legacy_shell = self.home / 'extensions/old@local/extension.js'
        legacy_shell.parent.mkdir(parents=True)
        legacy_shell.write_text(str(old))
        new_shell = self.home / 'extensions/next@local/extension.js'
        startup = self.home / 'config/autostart/next.desktop'

        class Shortcuts:
            def __init__(self):
                self.paths = ['other', 'old', 'old-selection', 'old-screen']

            def get_strv(self, key):
                return self.paths

            def set_strv(self, key, value):
                self.paths = value
                return True

        shortcuts = Shortcuts()
        original = shortcuts.paths.copy()
        migrated = [p.replace('old', 'next') for p in original]
        for stop in range(1, 10):
            tx = installer.Transaction(self.home, shortcuts, None, 'paths', lambda: None)
            tx.add('file', new, installer.encoded(b'next'))
            tx.add('file', self.home / 'state/next/completed-cards', {'link': str(state)})
            tx.add('file', old, {'link': str(new)})
            tx.add('file', desktop, installer.encoded(b'new entry'))
            tx.add('file', new.parent / 'voice', {'link': str(old.parent / 'voice')})
            tx.add('file', new_shell, installer.encoded(str(new).encode()))
            tx.add('file', startup, installer.encoded(str(new).encode()))
            tx.add('paths', '', migrated)
            write = tx.write
            count = 0

            def interrupt(*args):
                nonlocal count
                write(*args)
                count += 1
                if count == stop:
                    raise KeyboardInterrupt

            if stop <= len(tx.changes):
                with patch.object(tx, 'write', side_effect=interrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        tx.commit()
                self.assertIn(Path(legacy_shell.read_text()).read_text(), ('legacy', 'next'))
                tx.recover()
            else:
                tx.commit()
                self.assertEqual(shortcuts.paths, migrated)
                self.assertEqual(Path(legacy_shell.read_text()).read_text(), 'next')
                self.assertEqual(Path(new_shell.read_text()).read_text(), 'next')
                self.assertEqual((new.parent / 'voice/bin/python').read_text(), 'venv')
                self.assertTrue((self.home / 'state/next/completed-cards/receipt').is_file())
                installer.Transaction(self.home, shortcuts, None, 'paths', lambda: None).rollback()
            self.assertEqual(shortcuts.paths, original)
            self.assertFalse(startup.exists())
            self.assertFalse(new_shell.exists())
            self.assertEqual(voice.read_text(), 'venv')
            self.assertEqual(old.read_text(), 'legacy')
            self.assertFalse(new.exists())
            self.assertFalse(desktop.exists())
            self.assertTrue((state / 'receipt').exists())


if __name__ == '__main__':
    unittest.main()


class ToggleKey(unittest.TestCase):
    """The toggle key can take a GNOME built-in key and always gives it back."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.env = dict(HOME=temp.name, XDG_DATA_HOME=str(self.home / 'data'),
                        XDG_CONFIG_HOME=str(self.home / 'config'), XDG_STATE_HOME=str(self.home / 'state'),
                        GSETTINGS_BACKEND='memory', LANG='C.UTF-8', PATH='/usr/bin:/bin')

    def run_py(self, code):
        script = ("import sys; sys.path.insert(0, %r)\n" % str(SOURCE)) + code
        result = subprocess.run([sys.executable, '-c', script], env=self.env, capture_output=True, text=True,
                                timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip().splitlines()

    def test_apply_releases_and_restores(self):
        out = self.run_py('''
from gi.repository import Gio
from gnopilot import shortcuts as s
wm = Gio.Settings.new("org.gnome.desktop.wm.keybindings")
if "<Alt>space" not in wm.get_strv("activate-window-menu"):
    print("skip"); raise SystemExit
print(s.apply_toggle("<Alt>space", "/usr/bin/gnopilot"))
print(list(wm.get_strv("activate-window-menu")), s.released_path().exists())
s.apply_toggle("<Alt>space", "/usr/bin/gnopilot")  # Again: the record must survive.
print(s.released_path().exists())
s.apply_toggle("<Ctrl><Alt>g", "/usr/bin/gnopilot")
print(list(wm.get_strv("activate-window-menu")), s.released_path().exists())
toggle = Gio.Settings.new_with_path(s.SCHEMA + ".custom-keybinding", s.TOGGLE)
print(toggle.get_string("binding"), toggle.get_string("command"))
''')
        if out == ['skip']:
            self.skipTest('GNOME keybinding schema unavailable')
        self.assertEqual(out, ["['Window Menu']", '[] True', 'True', "['<Alt>space'] False",
                               '<Ctrl><Alt>g /usr/bin/gnopilot'])

    def test_rejects_key_of_another_custom_shortcut(self):
        out = self.run_py('''
from gi.repository import Gio
from gnopilot import shortcuts as s
other = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom0/"
Gio.Settings.new(s.SCHEMA).set_strv(s.KEY, [other])
Gio.Settings.new_with_path(s.SCHEMA + ".custom-keybinding", other).set_string("binding", "<Super>g")
Gio.Settings.new_with_path(s.SCHEMA + ".custom-keybinding", other).set_string("name", "Notes")
try:
    s.apply_toggle("<Super>g", "/usr/bin/gnopilot")
except ValueError as error:
    print(error)
''')
        self.assertEqual(out, ['Already used by “Notes”'])

    def test_normalize_accel(self):
        out = self.run_py('''
from gnopilot.shortcuts import normalize_accel as n
print(n("Alt+Space"), n("ctrl+alt+g"), n("<Super>space"), n("copilot"))
''')
        self.assertEqual(out, ['<Alt>space <Ctrl><Alt>g <Super>space copilot'])
