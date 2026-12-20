import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gdk  # noqa: E402

from gnopilot import actions, api_agent, credentials, theme  # noqa: E402
from gnopilot.settings import Provider, Settings, secure_url, Voice  # noqa: E402
from gnopilot.shortcuts import DISPLAY, GROUPS, LOCAL, local_action, shortcuts_dialog  # noqa: E402

LEGACY = """[settings]
notify=false
dark=true
agent=agy
local-only=true
sidebar-topics=false
future-key=kept
[window]
width=900
height=tall
[agent:agy]
model=b
[voice]
beam-size=99
endpoint=http://example.com/listen
"""


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "gnopilot" / "settings.ini"
        self.path.parent.mkdir()

    def tearDown(self):
        self.folder.cleanup()

    def test_migrates_earlier_keys_and_survives_bad_values(self):
        self.path.write_text(LEGACY)
        settings = Settings.load(self.path)
        self.assertFalse(settings.general.notify)
        self.assertEqual(settings.general.agent, "agy")
        self.assertTrue(settings.general.local_only)
        self.assertEqual(settings.appearance.style, "dark")
        self.assertFalse(settings.layout.sidebar_topics)
        self.assertEqual((settings.layout.width, settings.layout.height), (900, 810))
        self.assertEqual(settings.agent["agy"].model, "b")
        # Out-of-range and insecure values fall back to their defaults one by one.
        self.assertEqual(settings.voice.beam_size, 1)
        self.assertTrue(settings.voice.endpoint.startswith("https://"))

    def test_save_is_private_and_keeps_unknown_keys(self):
        self.path.write_text(LEGACY)
        settings = Settings.load(self.path)
        settings.save(self.path)
        text = self.path.read_text()
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertIn("future-key=kept", text)
        self.assertNotIn("dark=", text)
        self.assertNotIn("[window]", text)
        self.assertIn("[general]", text)
        again = Settings.load(self.path)
        self.assertEqual(again.model_dump(), settings.model_dump())

    def test_legacy_folder_is_read_when_new_one_is_missing(self):
        legacy = Path(self.folder.name) / "hermes-launcher" / "settings.ini"
        legacy.parent.mkdir()
        legacy.write_text("[settings]\nagent=agy\n")
        self.assertEqual(Settings.load(self.path).general.agent, "agy")

    def test_validation_on_assignment(self):
        settings = Settings()
        with self.assertRaises(ValueError):
            settings.layout.reading_width = 10
        with self.assertRaises(ValueError):
            settings.appearance.theme = "unknown"
        self.assertEqual(settings.layout.reading_width, 780)

    def test_urls_never_carry_credentials_or_plain_http(self):
        self.assertEqual(secure_url(" https://api.example.com/v1/ "), "https://api.example.com/v1")
        self.assertEqual(secure_url("http://127.0.0.1:11434/v1"), "http://127.0.0.1:11434/v1")
        self.assertEqual(secure_url("http://localhost:8080"), "http://localhost:8080")
        for bad in ("http://api.example.com", "https://user:secret@api.example.com", "ftp://x", "file:///etc"):
            with self.assertRaises(ValueError):
                secure_url(bad)

    def test_providers_round_trip_without_keys(self):
        settings = Settings()
        settings.provider["work"] = Provider(name="Work", kind="openai", base_url="https://x.example/v1",
                                             models=["a", " b ", "a"])
        self.assertEqual(settings.provider["work"].models, ["a", "b"])
        settings.save(self.path)
        self.assertNotIn("key", self.path.read_text().casefold())
        self.assertEqual(Settings.load(self.path).provider["work"].name, "Work")
        with self.assertRaises(ValueError):
            Provider(name="Bad", kind="openai", base_url="https://x.example", models=["two words"])


class ThemeTests(unittest.TestCase):
    def test_adwaita_keeps_system_colours(self):
        self.assertEqual(theme.css("adwaita", True), "")

    def test_themes_override_named_colours_per_variant(self):
        light, dark = theme.css("moss", False), theme.css("moss", True)
        self.assertIn("--window-bg-color: #f5f8f4", light)
        self.assertIn("--window-bg-color: #191f1b", dark)
        self.assertIn("--accent-bg-color", dark)
        for name in ("window-fg", "view-fg", "headerbar-fg", "headerbar-border", "headerbar-backdrop",
                     "headerbar-shade", "headerbar-darker-shade", "sidebar-fg", "sidebar-backdrop",
                     "sidebar-border", "sidebar-shade", "secondary-sidebar-fg",
                     "secondary-sidebar-backdrop", "secondary-sidebar-border",
                     "secondary-sidebar-shade", "card-fg", "card-shade", "dialog-fg", "popover-fg",
                     "popover-shade", "thumbnail-bg", "thumbnail-fg", "shade"):
            self.assertIn(f"--{name}-color:", light, name)
            self.assertIn(f"--{name}-color:", dark, name)


class ShortcutsTests(unittest.TestCase):
    def test_window_lists_every_local_shortcut(self):
        listed = {entry[0] for _, items in GROUPS for entry in items} - {"quick"}
        self.assertEqual(listed, set(LOCAL) | set(DISPLAY))
        self.assertEqual(local_action(Gdk.KEY_question, Gdk.ModifierType.CONTROL_MASK), "shortcuts")
        self.assertEqual(local_action(Gdk.KEY_question,
                                      Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK), "shortcuts")

    @unittest.skipUnless(Gdk.Display.get_default(), "requires a display")
    def test_shortcuts_dialog_builds(self):
        self.assertIsNotNone(shortcuts_dialog())


def fake_stream(chunks, expect_key="K"):
    def stream(provider, key, model, system, history, cancelled):
        assert key == expect_key
        yield from chunks
    return stream


class ProviderAgentTests(unittest.TestCase):
    def setUp(self):
        self.output = io.StringIO()
        with patch.object(api_agent.Settings, "load") as load:
            load.return_value.provider = {"work": Provider(name="Work", kind="openai",
                                                           base_url="https://x.example/v1",
                                                           models=["m1", "m2"])}
            self.agent = api_agent.Agent("work", self.output)

    def messages(self):
        return [json.loads(line) for line in self.output.getvalue().splitlines()]

    def run_turn(self, stream, lookup):
        meta = {"antigravity": {"systemPrompt": {"append": "Be brief."}}}
        self.agent.run([json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/new",
                                    "params": {"cwd": "/", "mcpServers": [], "_meta": meta}})])
        session = self.messages()[1]["result"]["sessionId"]
        with patch.dict(api_agent.STREAMS, openai=stream), \
                patch.object(api_agent.credentials, "lookup", side_effect=lookup):
            self.agent.run([json.dumps({"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {
                "sessionId": session, "prompt": [{"type": "text", "text": "hi"}]}})])
            deadline = time.monotonic() + 5
            while not any(m.get("id") == 3 for m in self.messages()) and time.monotonic() < deadline:
                time.sleep(0.01)
        return session

    def test_streams_text_and_keeps_history(self):
        with patch.object(api_agent.Settings, "load") as load:
            load.return_value.provider = {"work": self.agent.provider}
            session = self.run_turn(fake_stream(["Hel", "lo"]), lambda ident: "K")
        replies = self.messages()
        self.assertTrue(replies[0]["result"]["agentCapabilities"]["_meta"]["antigravity"]["systemPrompt"]["append"])
        self.assertEqual(replies[1]["result"]["models"]["currentModelId"], "m1")
        chunks = [m["params"]["update"]["content"]["text"] for m in replies if m.get("method") == "session/update"]
        self.assertEqual(chunks, ["Hel", "lo"])
        self.assertEqual(replies[-1]["result"], {"stopReason": "end_turn"})
        state = self.agent.sessions[session]
        self.assertEqual(state.system, "Be brief.")
        self.assertEqual(state.history[-1], {"role": "assistant", "content": "Hello"})

    def test_missing_key_is_a_sign_in_error_and_never_echoed(self):
        def missing(ident):
            raise LookupError("No API key saved. Add one in Preferences.")
        with patch.object(api_agent.Settings, "load") as load:
            load.return_value.provider = {"work": self.agent.provider}
            self.run_turn(fake_stream([]), missing)
        error = self.messages()[-1]["error"]
        self.assertEqual(error["code"], -32000)
        self.assertIn("API key", error["message"])

    def test_loopback_openai_allows_missing_key_and_midstream_crash_recovers(self):
        local = Provider(name="Ollama", kind="openai", base_url="http://127.0.0.1:11434/v1", models=["llama3"])
        self.agent.provider = local

        def boom(*_):
            raise RuntimeError("unexpected disconnect")
            yield  # pragma: no cover

        def missing(ident):
            raise LookupError("No API key saved.")

        with patch.object(api_agent.Settings, "load") as load:
            load.return_value.provider = {"work": local}
            session = self.run_turn(fake_stream(["ok"], expect_key=""), missing)
        self.assertEqual(self.messages()[-1]["result"], {"stopReason": "end_turn"})
        with patch.object(api_agent.Settings, "load") as load:
            load.return_value.provider = {"work": local}
            self.run_turn(boom, missing)
        self.assertIn("error", self.messages()[-1])
        self.assertIsNone(self.agent.sessions[session].worker)

    def test_http_errors_hide_the_response(self):
        self.assertNotIn("sk-", api_agent.status_message(401, "Incorrect API key provided: sk-abc"))
        self.assertIn("Provider error 500", api_agent.status_message(500, "upstream"))

    def test_command_passes_only_the_provider_id(self):
        argv = api_agent.command("work")
        self.assertEqual(argv[-1], "work")
        self.assertFalse(any("key" in part.casefold() for part in argv[3:]))


class HostedVoiceTests(unittest.TestCase):
    def test_upload_uses_keyring_key_and_reports_safely(self):
        voice = Voice(engine="hosted", language="en")
        with tempfile.NamedTemporaryFile(suffix=".wav") as wav:
            wav.write(b"RIFF")
            wav.flush()
            sent = {}

            class Response(io.BytesIO):
                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    return False

            def opened(request, timeout):
                sent.update(request.headers, body=request.data)
                return Response(b'{"text": " hello "}')
            with patch.object(credentials, "lookup", return_value="SECRET"), \
                    patch.object(credentials, "open_with_key", opened):
                self.assertEqual(actions.transcribe(wav.name, voice), "hello")
            self.assertEqual(sent["Authorization"], "Bearer SECRET")
            self.assertIn(b'name="language"', sent["body"])

            def refused(request, timeout):
                raise urllib.error.HTTPError(voice.endpoint, 401, "no", {}, io.BytesIO(b"SECRET"))
            with patch.object(credentials, "lookup", return_value="SECRET"), \
                    patch.object(credentials, "open_with_key", refused):
                with self.assertRaises(RuntimeError) as caught:
                    actions.transcribe(wav.name, voice)
            self.assertNotIn("SECRET", str(caught.exception))


class RedirectTests(unittest.TestCase):
    def test_keyed_requests_never_follow_redirects(self):
        import http.server
        import threading

        class Redirect(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.send_response(307)
                self.send_header("Location", "http://127.0.0.1:9/steal")
                self.end_headers()

            def log_message(self, *_):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Redirect)
        try:
            threading.Thread(target=server.handle_request, daemon=True).start()
            request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/", data=b"x",
                                             headers={"Authorization": "Bearer SECRET"})
            with self.assertRaises(urllib.error.HTTPError) as caught:
                credentials.open_with_key(request, timeout=5)
            try:
                self.assertEqual(caught.exception.code, 307)
            finally:
                caught.exception.close()
        finally:
            server.server_close()


if __name__ == "__main__":
    unittest.main()
