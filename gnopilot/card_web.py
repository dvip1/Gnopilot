"""WebKit is optional. Import only in the probe or when a reader clicks Run."""
from functools import lru_cache
import json
import os
import re
from pathlib import Path
import sys

import gi
gi.require_version("WebKit", "6.0")
gi.require_version("Gtk", "4.0")
from gi.repository import WebKit, GLib

POLICY = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
          "img-src data:; base-uri 'none'; form-action 'none'; frame-src 'none'; "
          "object-src 'none'; connect-src 'none'; worker-src 'none'")
SHELL = """<!doctype html><meta charset="utf-8">
<style>body{margin:0;overflow:hidden}iframe{width:100%;height:100vh;border:0}</style>
<iframe title="Interactive illustration" sandbox="allow-scripts" allow="clipboard-read 'none'; clipboard-write 'none'"></iframe>"""


@lru_cache(maxsize=None)
def _asset(name):
    return (Path(__file__).resolve().parent / "assets" / name).read_text()


def confined():
    """Require WebKit's actual Linux process sandbox, including a separate network namespace."""
    def children(pid):
        base = Path('/proc') / str(pid) / 'task'
        try:
            tasks = list(base.iterdir())
        except OSError:
            return
        for task in tasks:
            try:
                yield from (task / 'children').read_text().split()
            except OSError:
                continue

    try:
        self_ns = {ns: os.readlink('/proc/self/ns/' + ns) for ns in ('net', 'pid', 'mnt')}
    except OSError:
        return False

    for outer in children(os.getpid()):
        try:
            if (Path('/proc') / outer / 'comm').read_text().strip() != 'bwrap':
                continue
        except OSError:
            continue
        for inner in children(outer):
            for child in children(inner):
                proc = Path('/proc') / child
                try:
                    if (proc / 'comm').read_text().strip() != 'WebKitWebProces':
                        continue
                    status = (proc / 'status').read_text().splitlines()
                    if ('Seccomp:\t2' in status and 'NoNewPrivs:\t1' in status and
                            all(os.readlink(proc / 'ns' / ns) != self_ns[ns]
                                for ns in ('net', 'pid', 'mnt'))):
                        return True
                except OSError:
                    continue
    return False


def theme(view, dark, *, scrollable=False):
    fg, bg, accent = ('#f5f5f5', '#29292d', '#87baff') if dark else ('#202124', '#fafafa', '#185abc')
    overflow = 'auto' if scrollable else 'hidden'
    css = (f":root{{--fg:{fg}!important;--bg:{bg}!important;--accent:{accent}!important;"
           f"color-scheme:{'dark' if dark else 'light'}!important}}"
           f"html,body{{overflow:{overflow};background:var(--bg);color:var(--fg)}}")
    muted, left, right, good, warm = (
        ('#b6bac6', '#78bcff', '#c2a3ff', '#6cddbc', '#ffc476') if dark else
        ('#555f70', '#1564b5', '#7944bd', '#04765e', '#a04d00'))
    css += (f":root{{--muted:{muted}!important;--left:{left}!important;--right:{right}!important;"
            f"--good:{good}!important;--warm:{warm}!important;"
            "--line:color-mix(in srgb,var(--fg) 19%,transparent)!important;"
            "--surface:color-mix(in srgb,var(--fg) 7%,transparent)!important}")
    css += _asset('studio.css')
    manager = view.get_user_content_manager()
    manager.remove_all_style_sheets()
    manager.add_style_sheet(WebKit.UserStyleSheet.new(
        css, WebKit.UserContentInjectedFrames.ALL_FRAMES, WebKit.UserStyleLevel.USER, None, None))


def make_view():
    if os.environ.get('WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS'):
        raise RuntimeError('WebKit sandbox disabled')
    settings = WebKit.Settings()
    for name in ('enable_webrtc', 'enable_media_stream', 'enable_media', 'enable_webaudio',
                 'enable_webgl', 'enable_html5_local_storage', 'enable_page_cache',
                 'javascript_can_access_clipboard',
                 'javascript_can_open_windows_automatically', 'allow_file_access_from_file_urls',
                 'allow_universal_access_from_file_urls', 'allow_modal_dialogs', 'enable_fullscreen'):
        getattr(settings, 'set_' + name)(False)
    network = WebKit.NetworkSession.new_ephemeral()
    network.set_proxy_settings(WebKit.NetworkProxyMode.CUSTOM,
                               WebKit.NetworkProxySettings.new("http://127.0.0.1:0", []))
    network.connect('download-started', lambda _, download: download.cancel())
    pressure = WebKit.MemoryPressureSettings.new()
    pressure.set_memory_limit(512)
    pressure.set_kill_threshold(1.0)
    pressure.set_poll_interval(1.0)
    context = WebKit.WebContext(memory_pressure_settings=pressure)
    view = WebKit.WebView(web_context=context, settings=settings, network_session=network,
                          default_content_security_policy=POLICY, is_muted=True)
    view.connect('permission-request', lambda _, request: request.deny() or True)
    view.connect('run-file-chooser', lambda _, request: request.cancel() or True)
    view.connect('context-menu', lambda *_: True)
    view.connect('script-dialog', lambda *_: True)
    view.connect('show-notification', lambda *_: True)

    def policy(_, decision, kind):
        if kind == WebKit.PolicyDecisionType.NAVIGATION_ACTION:
            uri = decision.get_navigation_action().get_request().get_uri()
            if uri in ('about:blank', 'about:srcdoc'):
                return False
        elif kind == WebKit.PolicyDecisionType.RESPONSE:
            if decision.get_response().get_uri() in ('about:blank', 'about:srcdoc'):
                return False
        decision.ignore()
        return True

    view.connect('decide-policy', policy)
    return view


# Only this isolated script world can report geometry. No page-world handlers.
MEASURE = """
if (window !== top && document.documentElement.hasAttribute('data-studio')) {
  let timer;
  new ResizeObserver(() => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      window.webkit.messageHandlers.geometry.postMessage(Math.ceil(document.body.getBoundingClientRect().height));
    }, 80);
  }).observe(document.body);
}
"""


def studio(view, resize):
    manager = view.get_user_content_manager()
    frames = WebKit.UserContentInjectedFrames.ALL_FRAMES
    times = WebKit.UserScriptInjectionTime
    manager.add_script(WebKit.UserScript.new(_asset('studio.js'),
                                             frames, times.START, None, None))
    if resize:
        def measure(_, value):
            if value.is_number() and 0 < value.to_double() <= 10000:
                resize(max(150, min(520, int(value.to_double()) + 2)))
        handler_id = manager.connect('script-message-received::geometry', measure)
        manager.register_script_message_handler('geometry', 'hermes-layout')
        manager.add_script(WebKit.UserScript.new_for_world(MEASURE, frames, times.END,
                                                          'hermes-layout', None, None))

        def cleanup():
            nonlocal handler_id
            if handler_id:
                manager.disconnect(handler_id)
                handler_id = 0
            try:
                manager.unregister_script_message_handler('geometry', 'hermes-layout')
            except Exception:
                pass
        return cleanup
    return None


def load(view, document, failed, observer='', resize=None):
    """Only the trusted outer document receives host calls. The frame has an opaque origin.

    Returns a teardown callback that disconnects signal handlers and unregisters script handlers.
    """
    handler = 0
    studio_cleanup = None

    def ready(widget, stage):
        nonlocal handler
        if stage != WebKit.LoadEvent.FINISHED:
            return
        if handler:
            widget.disconnect(handler)
            handler = 0
        if not confined():
            failed('WebKit isolation unavailable')
            return
        script = observer + '\ndocument.querySelector("iframe").srcdoc=' + json.dumps(document) + ';true'
        widget.evaluate_javascript(script, -1, None, None, None, injected)

    def injected(widget, result):
        try:
            widget.evaluate_javascript_finish(result)
        except GLib.Error:
            failed('Could not load illustration')

    if re.search(r'<html\b[^>]*\bdata-studio\b|<hermes-sort\b|Hermes\.player\(', document, re.I):
        studio_cleanup = studio(view, resize)
    handler = view.connect('load-changed', ready)
    view.load_html(SHELL, None)

    def teardown():
        nonlocal handler, studio_cleanup
        if handler:
            view.disconnect(handler)
            handler = 0
        if studio_cleanup:
            cb, studio_cleanup = studio_cleanup, None
            cb()

    return teardown


def probe():
    """Run a trusted fixture in a disposable process before advertising support."""
    loop = GLib.MainLoop()
    view = make_view()
    ok = False

    def changed(widget, _):
        nonlocal ok
        ok = widget.get_title() == 'isolated'
        loop.quit()

    view.connect('notify::title', changed)
    load(view, """<script>
let isolated = self.origin === 'null' && typeof RTCPeerConnection === 'undefined';
try { parent.document; isolated = false } catch {}
try { localStorage.setItem('test','x'); isolated = false } catch {}
try { eval('1'); isolated = false } catch {}
fetch('data:text/plain,probe').then(
  () => parent.postMessage('failed', '*'),
  () => parent.postMessage(isolated ? 'isolated' : 'failed', '*'));
</script>""", lambda _: loop.quit(), "onmessage=e=>document.title=e.data;")
    GLib.timeout_add_seconds(5, loop.quit)
    loop.run()
    return ok


if __name__ == '__main__':
    sys.exit(0 if probe() else 1)
