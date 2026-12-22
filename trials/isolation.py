"""Exercise only trusted fixtures. Run with python3 trials/isolation.py on GTK4 Linux."""
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gi
gi.require_version("Adw", "1")
from gnopilot import card_web, math_web
from gnopilot.card_web import GLib, load, make_view, probe, theme
from gnopilot.const import THEMES, DEFAULT_THEME
from gi.repository import Adw, Gdk, Gtk
from gnopilot.answers import AnswerView, CodeBlock
from gnopilot.interactive import Card, CardHost, probe_command
from gnopilot.theme import palette
from unittest.mock import Mock, patch


def wait(ms):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


class Isolation(unittest.TestCase):
    def test_sandbox(self):
        self.assertTrue(probe())

    def test_probe_command(self):
        result = subprocess.run(probe_command(), capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_studio_accent_contrast(self):
        for name in THEMES:
            for dark in (False, True):
                _, _, card, accent = palette(name, dark)
                if name == DEFAULT_THEME:
                    accent = "#3584e4"  # GNOME's default system accent
                text, on_accent = card_web._accent_colours(accent, dark, card_web._rgb(card))
                self.assertGreaterEqual(card_web._contrast(card_web._rgb(text), card_web._rgb(card)),
                                        4.5, f"{name} {'dark' if dark else 'light'} accent text")
                self.assertGreaterEqual(card_web._contrast(card_web._rgb(on_accent), card_web._rgb(accent)),
                                        4.5, f"{name} {'dark' if dark else 'light'} on accent")

    def test_restrictions(self):
        with socket.socket() as listener, tempfile.TemporaryDirectory() as directory:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            listener.setblocking(False)
            url = f'http://127.0.0.1:{listener.getsockname()[1]}'
            local = Path(directory) / 'marker.txt'
            local.write_text('fixture')
            view = make_view()
            theme(view, True)
            failures = []
            fixture = """
            <link rel="preconnect" href="URL">
            <style>body {background-image:url(URL/style)}</style>
            <img src="URL/image"><iframe src="URL/child"></iframe>
            <form action="URL/form"></form>
            <script>
            const bad = () => parent.postMessage("failed","*");
            try { top.location = "URL/redirect" } catch {}
            try { document.forms[0].submit() } catch {}
            try { if (window.open("URL/popup")) bad() } catch {}
            try { new Worker("URL/worker").onmessage=bad } catch {}
            try { new WebSocket("SOCKET").onopen=bad } catch {}
            for (const u of ["LOCAL","URL/fetch"]) fetch(u).then(bad,()=>{});
            parent.postMessage(getComputedStyle(document.documentElement).getPropertyValue('--bg').trim(),"*");
            </script>"""
            load(view, fixture.replace('SOCKET', url.replace('http:', 'ws:')).replace(
                'URL', url).replace('LOCAL', local.as_uri()), failures.append,
                "onmessage=e=>document.title+=e.data;")
            wait(1000)
            self.assertEqual(failures, [])
            self.assertEqual(view.get_title(), '#38383c')
            self.assertEqual(view.get_uri(), 'about:blank')
            with self.assertRaises(BlockingIOError):
                listener.accept()
            view.terminate_web_process()

    def test_card_lifecycle(self):
        Adw.init()
        app = Mock()
        app.backend.instance_id = 'hermes'
        app.backend.session = app.backend.loading = 'sandbox-test'
        with tempfile.TemporaryDirectory() as folder, patch('gnopilot.interactive.skill_file', return_value=Path(__file__)), \
                patch.object(CardHost, 'probe'):
            host = CardHost(app)
            host.ready = True
            host.receipts = Path(folder)
            self.addCleanup(host.stop)
            reply = AnswerView('', self.fail, host)
            body = '~~~~hermes-ui\n<html><title>Demo</title><body>Test</body></html>\n~~~~'
            reply.render(body, streaming=True)
            self.assertNotIsInstance(reply.get_first_child(), Card)
            reply.render(body)
            self.assertIsInstance(reply.get_first_child(), CodeBlock)
            for invalid in (body[:-1], body + '\n' + body, body.replace('hermes-ui', 'html')):
                reply.render(invalid, completed=True)
                self.assertFalse(any(isinstance(w, Card) for w in reply))
            reply.render(body, completed=True)
            first = reply.get_first_child()
            self.assertIsInstance(first, Card)
            self.assertIsNone(first.view)
            first.start()
            wait(450)
            self.assertIsNotNone(first.view)
            replay = AnswerView(body, self.fail, host, replay=True)
            second = replay.get_first_child()
            self.assertIsNone(second.view)
            # Replay works independently of whether the Hermes skill file is installed.
            with patch('gnopilot.interactive.skill_file', return_value=Path(folder) / 'missing.md'):
                self.assertFalse(host.advertised())
                skillless = AnswerView(body, self.fail, host, replay=True)
                self.assertIsInstance(skillless.get_first_child(), Card)
            second.start()
            wait(450)
            self.assertIsNone(first.view)
            self.assertIsNotNone(second.view)
            # Enlarge and exit with Escape via capture-phase key controller.
            second.enlarge()
            self.assertIsNotNone(second.dialog)
            controllers = [second.dialog.observe_controllers().get_item(i)
                           for i in range(second.dialog.observe_controllers().get_n_items())]
            key_ctrl = next(c for c in controllers if isinstance(c, Gtk.EventControllerKey))
            self.assertEqual(key_ctrl.get_propagation_phase(), Gtk.PropagationPhase.CAPTURE)
            key_ctrl.emit('key-pressed', Gdk.KEY_Escape, 0, Gdk.ModifierType(0))
            wait(100)
            self.assertIsNone(second.dialog)
            self.assertIs(second.view.get_parent(), second.stage)
            host.stop()
            host.ready = False
            first.start()
            self.assertIsNone(first.view)
            self.assertTrue(first.source.get_expanded())
            host.ready = True
            reply.render(body.replace('Test', '<script>while(true){}</script>'), completed=True)
            stalled = reply.get_first_child()
            stalled.start()
            wait(9500)
            self.assertIsNone(stalled.view)
            self.assertIn('responding', stalled.status.get_label())
            first.start()
            wait(450)
            self.assertIsNotNone(first.view)

    def test_sorting_players(self):
        # This fixture reports assertions to its test shell. Production has no observer.
        view = make_view()
        theme(view, True)
        failures, sizes = [], []
        window = Gtk.Window(default_width=340, default_height=400, child=view)
        window.present()
        self.addCleanup(window.destroy)
        load(view, """<!doctype html><html data-studio><body>
        <hermes-sort algorithm="merge" values="5,3,8,4,2"></hermes-sort>
        <hermes-sort algorithm="bubble" values="5,3,8,4,2"></hermes-sort>
        <script>
        try {
          function check(ok, message) { if (!ok) throw Error(message); }
          check(!window.webkit?.messageHandlers?.geometry, 'page has access to geometry handler');
          for (const element of document.querySelectorAll('hermes-sort')) {
            const select = selector => element.querySelector(selector);
            const output = () => Array.from(element.querySelectorAll('.hs-stage text'),
                x => x.textContent).filter(x => /^-?[0-9]+$/.test(x)).join(',');
            const player = element.player;
            player.seek(1);
            if (element.getAttribute('algorithm') === 'merge') {
              check(select('.hs-caption').textContent.includes('Split [5, 3]'), 'split');
              player.seek(17);
              check(output()==='3,5,2,4,8,2,3,4', 'separate input and output');
            } else {
              player.seek(4);
              check(output()==='3,5,4,2,8', 'bubble pass');
            }
            player.seek(1000);
            check(output()==='2,3,4,5,8', 'final');
            select('[aria-label="Reset"]').click();
            check(select('input[type=range]').value==='0','reset');
            select('.hs-top button').click();
            select('.hs-edit input').value='oops';
            select('.hs-edit button').click();
            check(select('.hs-error').textContent, 'invalid input');
            select('.hs-edit input').value='0, -2, 9, -2';
            select('.hs-edit button').click();
            element.player.seek(1000);
            check(output()==='-2,-2,0,9','duplicates or negative');
          }
          parent.postMessage('passed','*');
        } catch(e) { parent.postMessage(e.message,'*'); }
        </script></body></html>""", failures.append, "onmessage=e=>document.title=e.data;", sizes.append)
        wait(900)
        self.assertFalse(failures)
        self.assertEqual(view.get_title(), 'passed')
        self.assertTrue(sizes)
        self.assertTrue(all(150 <= v <= 520 for v in sizes))
        view.terminate_web_process()

    def test_formulas_are_drawn(self):
        renderer = math_web.Renderer()
        host = Gtk.Overlay(child=Gtk.Label(label="Reply"))
        window = Gtk.Window(child=host)
        window.present()
        drawn = {}
        formulas = [r"\begin{align}a &= \frac{b}{c} \\ &= \hat{d}\end{align}", "x^2" + "+x^2" * 200, r"\frac{1}{2",
                    r"\href{https://example.com}{x}"]
        for tex in formulas:
            renderer.request(host, tex, 16, 1, lambda drawing, tex=tex: drawn.setdefault(tex, drawing))
        for _ in range(60):
            if len(drawn) == len(formulas):
                break
            wait(100)
        good, wide, broken, untrusted = (drawn[tex] for tex in formulas)
        self.assertTrue(good and good.height > 30)
        self.assertGreater(wide.width, 2000)
        self.assertGreaterEqual(wide.texture.get_width(), wide.width)
        self.assertIsNone(broken)
        self.assertIsNone(untrusted)
        # Leaving the window releases the web view.
        renderer.forget(host)
        self.assertIsNone(renderer.view)
        window.destroy()

    def test_termination(self):
        view = make_view()
        stopped = []
        view.connect("web-process-terminated", lambda _, reason: stopped.append(reason))
        load(view, '<script>while(true){}</script>', self.fail)
        wait(400)
        view.terminate_web_process()
        wait(400)
        self.assertTrue(stopped)
        self.assertTrue(probe())


if __name__ == '__main__':
    unittest.main()
