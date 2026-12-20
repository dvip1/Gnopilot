"""Regression tests for security, correctness, and lifecycle fixes."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gnopilot import agents, answers, api_agent, desktop, doctor, history, installer, spaces
from gnopilot.backend import Hermes
from gnopilot.settings import Provider, Settings, secure_url


class SpacesSecurityAndCorrectnessTests(unittest.TestCase):
    def test_symlink_readme_blocked_for_read_write_and_ensure(self):
        with tempfile.TemporaryDirectory() as d:
            scratch = Path(d) / "scratch"
            secret = Path(d) / "secret.txt"
            secret.write_text("TOP_SECRET_KEY")
            topic = scratch / "maths"
            topic.mkdir(parents=True)
            (topic / "README.md").symlink_to(secret)

            self.assertEqual(spaces.read_readme(topic / "README.md", root=scratch), "")
            layers = spaces.context_layers(scratch, "maths")
            self.assertEqual(layers[0][2], "")
            self.assertNotIn("TOP_SECRET_KEY", spaces.space_prompt_context(scratch, "maths"))
            with self.assertRaises(ValueError):
                spaces.write_readme(scratch, "maths", "overwrite attempt")
            self.assertEqual(secret.read_text(), "TOP_SECRET_KEY")

            # Dangling symlink must also be rejected by ensure_space.
            dangling_target = Path(d) / "outside.md"
            dangling_topic = scratch / "dangling"
            dangling_topic.mkdir(parents=True)
            (dangling_topic / "README.md").symlink_to(dangling_target)
            with self.assertRaises(ValueError):
                spaces.ensure_space(scratch, "dangling")
            self.assertFalse(dangling_target.exists())

    def test_parse_linked_repo_requires_frontmatter_or_legacy_and_blocks_sensitive_dirs(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / "myrepo"
            repo.mkdir()
            frontmatter = f"---\npath: {repo}\n---\n\n# My Repo\n"
            self.assertEqual(spaces.parse_linked_repo(frontmatter), repo)
            legacy = f"# My Repo\n\npath: {repo}\n\nNotes.\n"
            self.assertEqual(spaces.parse_linked_repo(legacy), repo)
            # Plain prose later in the file must not hijack cwd.
            prose = "# Notes\n\nSome paragraph.\n\npath: /etc/nginx\n"
            self.assertIsNone(spaces.parse_linked_repo(prose))
            # Sensitive roots must be rejected even in frontmatter.
            for bad in ("/", str(Path.home()), str(Path.home() / ".ssh")):
                self.assertIsNone(spaces.parse_linked_repo(f"---\npath: {bad}\n---\n"))

    def test_case_sensitivity_and_most_specific_linked_repo(self):
        with tempfile.TemporaryDirectory() as d:
            scratch = Path(d) / "scratch"
            (scratch / "Linux").mkdir(parents=True)
            (scratch / "Linux" / "README.md").write_text("# Uppercase")
            # Non-canonical uppercase directory is ignored rather than colliding with 'linux'.
            self.assertEqual(spaces.list_spaces(scratch), [])

            outer = Path(d) / "projects"
            inner = outer / "linux_agent"
            inner.mkdir(parents=True)
            spaces.ensure_space(scratch, "alpha", linked_repo=outer)
            spaces.ensure_space(scratch, "beta", linked_repo=inner)
            self.assertEqual(spaces.infer_space_from_cwd(scratch, str(inner)), "beta")
            self.assertEqual((scratch / "alpha" / "README.md").stat().st_mode & 0o777, 0o600)


class BackendSettingsAndApiAgentTests(unittest.TestCase):
    def test_api_agent_uses_safe_path_and_handles_removed_provider(self):
        argv = api_agent.command("work")
        self.assertIn("-P", argv)
        self.assertIn("if p", argv[argv.index("-c") + 1])

        # CancelSignal invokes registered closers immediately on set().
        sig = api_agent.CancelSignal()
        closed = []
        sig.add_closer(lambda: closed.append(True))
        sig.set()
        self.assertEqual(closed, [True])

        # Removed provider does not crash session/set_model or hang session/prompt.
        output = io.StringIO()
        with patch.object(api_agent.Settings, "load") as load:
            load.return_value.provider = {"work": Provider(name="Work", kind="openai",
                                                           base_url="https://x.example/v1", models=["m1"])}
            agent = api_agent.Agent("work", output)
            agent.run([json.dumps({"jsonrpc": "2.0", "id": 1, "method": "session/new", "params": {}})])
        sid = json.loads(output.getvalue().splitlines()[-1])["result"]["sessionId"]
        agent.provider = None
        agent.sessions[sid].provider = None
        agent.run([
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/set_model",
                        "params": {"sessionId": sid, "modelId": "m1"}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "session/prompt",
                        "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "hi"}]}}),
        ])
        deadline = time.monotonic() + 3
        while len(output.getvalue().splitlines()) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        msgs = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertIn("error", msgs[1])
        self.assertIn("error", msgs[2])
        self.assertIsNone(agent.sessions[sid].worker)

    def test_stream_openai_bounds_sse_line_length(self):
        provider = Provider(name="Local", kind="openai", base_url="http://127.0.0.1:8080/v1", models=["m1"])
        huge = io.BytesIO(b"data: " + b"a" * (api_agent.MAX_SSE_LINE + 100))
        with patch.object(api_agent.credentials, "open_with_key", return_value=huge):
            with self.assertRaises(api_agent.ProviderError):
                list(api_agent.stream_openai(provider, "", "m1", "", [], api_agent.CancelSignal()))

    def test_backend_close_clears_pending_prefs_and_permission_scope(self):
        client = Hermes(lambda *_: None, ["true"], driver="fake")
        client._pending_prefs = [("model", "a")]
        client.close()
        self.assertEqual(client._pending_prefs, [])

        client.permissions[(1, "p1")] = {"allow_once": "once-id", "allow_always": "always-id"}
        client.permissions[(1, "p2")] = {"allow_always": "always-id"}
        self.assertEqual(client.permission_scope((1, "p1")), "once")
        self.assertEqual(client.permission_scope((1, "p2")), "always")

    def test_agents_status_configure_resets_stale_model_config_and_keeps_legacy_mode(self):
        st = agents.Status()
        st.configure({"modes": {"availableModes": [{"id": "plan", "name": "Plan"}], "currentModeId": "plan"}})
        st.configure({"configOptions": [
            {"id": "m", "category": "model", "currentValue": "a", "options": [{"value": "a", "name": "A"}]}
        ]})
        self.assertEqual(st.model_config, "m")
        self.assertIn("mode", st.config_options)
        st.configure({"configOptions": [
            {"id": "t", "category": "thought_level", "currentValue": "low", "options": [{"value": "low", "name": "Low"}]}
        ]})
        self.assertEqual(st.model_config, "")
        self.assertIn("mode", st.config_options)

    def test_secure_url_and_settings_preservation(self):
        for bad in (
            "https://api.example.com:99999",
            "https://api.example.com:abc",
            "https://api.example.com/v1#frag",
            "https://@api.example.com/v1",
            "https://api.example.com/v1\r\nX-Inject: 1",
        ):
            with self.assertRaises(ValueError, msg=bad):
                secure_url(bad)
        with self.assertRaises(ValueError):
            Provider(name="Bad", kind="openai", base_url="https://api.example.com/v1?x=1", models=["m1"])

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.ini"
            # Unknown future provider kind is preserved instead of deleted on save.
            path.write_text("[provider:future]\nname=Future\nkind=future_v2\nbase-url=https://x.example\nmodels=m1;\n")
            s = Settings.load(path)
            self.assertNotIn("future", s.provider)
            s.save(path)
            self.assertIn("[provider:future]", path.read_text())

            # Corrupt INI file is backed up before overwriting.
            corrupt_path = Path(d) / "corrupt.ini"
            corrupt_path.write_text("[broken\nnot valid ini")
            loaded = Settings.load(corrupt_path)
            loaded.save(corrupt_path)
            backup = corrupt_path.with_name("corrupt.ini.bak")
            self.assertTrue(backup.is_file())
            self.assertIn("[broken", backup.read_text())

    def test_history_merge_accepts_generator_and_normalizes_space(self):
        with tempfile.TemporaryDirectory() as d:
            h = history.History(d)
            rows = (r for r in [
                {"sessionId": "s1", "title": "T1", "space": "Maths/Probability"},
                {"sessionId": "s2", "title": "T2", "space": "../escape"},
            ])
            h.merge("hermes", rows)
            by_id = {r["sessionId"]: r["space"] for r in h.recent()}
            self.assertEqual(by_id["s1"], "maths/probability")
            self.assertIsNone(by_id["s2"])


class MarkdownAndRenderingTests(unittest.TestCase):
    def test_inline_markup_depth_limit_and_linear_unmatched_delims(self):
        deep = "[a" * 1200 + "](https://a.b)" * 1200
        out = answers.inline_markup(deep, links=True)
        self.assertIsInstance(out, str)

        t0 = time.monotonic()
        answers.inline_markup("[" * 5000 + "](https://a.b)", links=True)
        answers.inline_markup("*a " * 5000, links=True)
        answers.prose_markup("# a" + " " * 15000 + "x")
        answers.highlight_code("/* " * 5000, "js")
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_markdown_correctness_fixes(self):
        self.assertEqual(answers.inline_markup("*bar **foo** baz*"), "<i>bar <b>foo</b> baz</i>")
        self.assertEqual(answers.inline_markup("_bar __foo__ baz_"), "<i>bar <b>foo</b> baz</i>")
        self.assertEqual(answers.prose_markup("# C#"), '<span size="x-large" weight="bold">C#</span>')
        self.assertEqual(answers.prose_markup("## Title ###"), '<span size="large" weight="bold">Title</span>')

        parts = list(answers.blocks("```foo```\nNormal paragraph."))
        self.assertEqual(parts, [(None, "```foo```\nNormal paragraph.")])

        tables = list(answers.markdown_tables("| A | B |\n|--|--|\n| 1 | 2 |"))
        self.assertEqual(tables[0][0], answers.TABLE)
        self.assertEqual(answers.table_cells(r"| a \\| b |"), ["a \\", "b"])

    def test_active_web_formats_excluded_from_export_types(self):
        with tempfile.TemporaryDirectory() as d:
            for ext in (".html", ".htm", ".svg"):
                p = Path(d) / f"page{ext}"
                p.write_text("<html></html>")
                self.assertIsNone(answers.export_file(str(p)))


class DesktopDoctorInstallerAndJsTests(unittest.TestCase):
    def test_desktop_protected_apps_and_safe_guards(self):
        app = desktop.Desktop()
        app.settings = Settings()
        app.generation = 1
        app._modals = set()
        app.window = Mock()
        app.window.is_active.return_value = True
        app.notice = Mock()
        app.offer_action = Mock()
        app.items = []
        app.chips = []

        # Single-field wm_class/title (no ' — ') and title-only matches are still protected.
        for title in ("org.gnome.Ptyxis", "Browser — 1Password Vault", "KeePassXC"):
            app.offer_action.reset_mock()
            app.bridge = lambda method, params, callback, t=title: callback("tok", t)
            app.replace("secret")
            app.offer_action.assert_called_once()

        # screenshot() without D-Bus does not leave screenshot_pending stuck True.
        app.screenshot_pending = False
        app.get_dbus_connection = lambda: None
        app.screenshot()
        self.assertFalse(app.screenshot_pending)

        # remove_item() ignores missing item without raising ValueError.
        app.remove_item(None, ("missing", {}))

    def test_doctor_local_only_stops_at_first_existing_config_and_handles_bad_utf8(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d)
            (cfg / "hermes-launcher").mkdir()
            (cfg / "hermes-launcher/settings.ini").write_text("[settings]\nlocal-only=true\n")
            (cfg / "gnopilot").mkdir()
            (cfg / "gnopilot/settings.ini").write_text("[general]\nnotify=true\n")
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(cfg)}):
                self.assertFalse(doctor.local_only_enabled())
                (cfg / "gnopilot/settings.ini").write_bytes(b"\xff\xfeinvalid")
                self.assertFalse(doctor.local_only_enabled())

    def test_installer_stage_dangling_symlink_and_damaged_file(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "gnopilot"
            releases = root / "releases"
            releases.mkdir(parents=True)
            assets = {"launcher.py": b"x = 1\n"}
            from hashlib import sha256
            hashes = {"launcher.py": sha256(b"x = 1\n").hexdigest()}
            fp = sha256(json.dumps(hashes).encode()).hexdigest()[:16]
            rel_path = releases / f"1-{fp}"

            # Dangling symlink at release path should be unlinked and replaced.
            rel_path.symlink_to(Path(d) / "nonexistent")
            staged = installer.stage(root, assets, "1")
            self.assertTrue((root / staged / "launcher.py").is_file())

            # Stray regular file at release path should be replaced cleanly without leaving .damaged-* file.
            shutil.rmtree(rel_path)
            rel_path.write_text("stray file")
            (root / ".setup-rollback").write_text("[]")
            installer.stage(root, assets, "1")
            self.assertFalse(list(releases.glob(".damaged-*")))
            installer.cleanup_temp(root)
            self.assertTrue((root / ".setup-rollback").is_file())

    @unittest.skipUnless(shutil.which("node"), "Node is needed for JS checks")
    def test_extension_center_zero_frame_and_disable_in_flight_paste(self):
        source = (ROOT / "extension/extension.js").read_text()
        extension = source[source.index("export default class"):].replace("export default ", "", 1)
        script = """
const assert = require('node:assert/strict');
class Extension {}
const Main = {
    sessionMode: {isLocked: false}, overview: {visible: false}, modalCount: 0,
    layoutManager: {getWorkAreaForMonitor: () => ({x: 0, y: 0, width: 1920, height: 1080})},
    xdndHandler: {disconnect() {}},
};
const DND = {removeDragMonitor() {}};
let timer, readCb, pasteResult = null;
const GLib = {
    timeout_add: (_p, _ms, tick) => { timer = tick; return 1; },
    Source: {remove() {}},
    get_monotonic_time: () => 100,
    ChecksumType: {},
    compute_checksum_for_string: (_, t) => t,
    Variant: class { constructor(_t, v) { this.value = v; } },
};
const Gio = {bus_unwatch_name() {}};
const St = {ClipboardType: {}, Clipboard: {get_default: () => ({get_text: (_t, cb) => { readCb = cb; }})}};
const Clutter = {ModifierType: {}, KeyState: {}};
global.get_current_time = () => 0;
global.get_pointer = () => [0, 0, 0];
global.get_window_actors = () => [];
let focused;
global.display = {get_focus_window: () => focused, disconnect() {}};
global.window_manager = {disconnect() {}};
""" + extension + """
const b = new GnopilotBridge();
b._appFrame = {x: 100, y: 100, width: 800, height: 600};
let moved = null;
let rect = {width: 0, height: 0};
const appWin = {
    is_fullscreen: () => false, allows_resize: () => true, is_above: () => false,
    is_maximized: () => false, get_monitor: () => 0, get_frame_rect: () => rect,
    move_frame: (_u, x, y) => { moved = [x, y]; },
};
// 0x0 frame must not mark _appCentered or discard _appFrame.
b._appCentered = false;
b._center(appWin, true);
assert.equal(b._appCentered, false);
assert.notEqual(b._appFrame, null);
rect = {width: 800, height: 600};
b._center(appWin, false);
assert.deepEqual(moved, [100, 100]);

// disable() resolves an in-flight async clipboard PasteAsync cleanly.
const targetWin = {get_wm_class: () => 'editor', get_gtk_application_id: () => 'editor', activate() {}};
focused = targetWin;
b._valid = w => Boolean(w);
b._launcher = () => ({});
b._service = {unexport() {}};
b._button = {destroy() {}, remove_style_pseudo_class() {}};
b._grant = {win: targetWin, token: 't', expiry: 500};
b.PasteAsync(['t', 'ans'], {return_value: v => { pasteResult = v.value[0]; }});
timer();
assert.equal(pasteResult, null);
b.disable();
assert.equal(pasteResult, false);
"""
        res = subprocess.run(["node"], input=script, text=True, capture_output=True, timeout=5)
        self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
