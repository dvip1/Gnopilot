"""Draws LaTeX with Temml in one sandboxed WebKit view, only when a reply has a formula to draw.

WebKit runs in its own confined process without network access. It returns a picture of each formula,
which GTK tints with the text colour, so themes apply at once and no web view stays in the reply."""
from base64 import b64encode
from collections import OrderedDict, deque
import json
from pathlib import Path
import re
import subprocess
import threading

from gi.repository import Gdk, GLib, Gtk

from .interactive import probe_command

TIMEOUT = 5000  # ms for one formula, including the first start.
IDLE = 30  # Seconds before the web process is released.
KEPT = 200
FONTS = "'STIX Two Math','Latin Modern Math','Libertinus Math','XITS Math','Noto Sans Math',math"


def prepare(tex):
    """Leave out equation numbers, which mean nothing in a reply and stretch the formula to a page."""
    tex = re.sub(r"\\(begin|end)\{(equation|align|gather|alignat|multline)\}", r"\\\1{\2*}", tex)
    tex = re.sub(r"\\(?:begin|end)\{(?:displaymath|math)\}", "", tex)
    tex = re.sub(r"\\begin\{eqnarray\*?\}", r"\\begin{array}{rcl}", tex)
    tex = re.sub(r"\\tag\*?\{([^{}]*)\}", r"\\qquad\\text{(\1)}", tex)
    return re.sub(r"\\end\{eqnarray\*?\}", r"\\end{array}", tex)


def style():
    """Temml's own stylesheet with its rules for WebKit, which it fails to recognise in the GTK port."""
    assets = Path(__file__).resolve().parent / "assets"
    css = (assets / "temml.css").read_text()
    never = "(display: none-such)"
    css = css.replace("@supports (not (-webkit-backdrop-filter: blur(1px))) and (not (-moz-appearance: none))",
                      "@supports " + never)
    css = css.replace("@supports (-webkit-backdrop-filter: blur(1px))", "@supports (display: block)")
    font = b64encode((assets / "temml.woff2").read_bytes()).decode()
    return css.replace("url('Temml.woff2')", f"url(data:font/woff2;base64,{font})")


class Drawing:
    """A drawn formula: its texture, and the texture's and the formula's size in application pixels."""

    def __init__(self, texture, width, height, page):
        self.texture, self.width, self.height, self.page = texture, width, height, page


class Renderer:
    def __init__(self):
        self.ready = None  # Unknown until a separate process has tried WebKit's sandbox.
        self.checking = False
        self.done = OrderedDict()  # (LaTeX, size, scale): Drawing, or None when Temml rejects it.
        self.jobs = deque()  # (key, host overlay, callback)
        self.view = self.holder = self.current = None
        self.loaded = False
        self.timer = self.idle = 0

    def request(self, host, tex, size, scale, callback):
        """Draw LaTeX and pass callback a Drawing or None. The host overlay must be on screen."""
        key = tex, round(size, 2), round(max(1.0, min(4.0, scale)), 2)
        if key in self.done:
            self.done.move_to_end(key)
            callback(self.done[key])
            return
        if self.ready is False:
            callback(None)
            return
        self.jobs.append((key, host, callback))
        if self.ready is None:
            self.check()
        else:
            self.next()

    def forget(self, host):
        """The host is leaving the window."""
        self.jobs = deque(job for job in self.jobs if job[1] is not host)
        if self.holder is not None and self.holder.get_parent() is host:
            self.stop()
            self.next()

    def check(self):
        """WebKit ends the whole process if its sandbox cannot start, so try it in another one first."""
        if self.checking:
            return
        self.checking = True

        def checked(ready):
            self.checking = False
            self.ready = ready
            if ready:
                self.next()
            else:
                self.fail_all()

        def run():
            try:
                ready = subprocess.run(probe_command(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       timeout=10).returncode == 0
            except (OSError, subprocess.SubprocessError):
                ready = False
            GLib.idle_add(checked, ready)
        threading.Thread(target=run, daemon=True).start()

    def fail_all(self):
        jobs, self.jobs = self.jobs, deque()
        for _, _, callback in jobs:
            callback(None)

    def next(self):
        if self.current is not None:
            return
        while self.jobs and self.jobs[0][0] in self.done:
            key, _, callback = self.jobs.popleft()
            callback(self.done[key])
        if not self.jobs:
            if self.view is not None and not self.idle:
                self.idle = GLib.timeout_add_seconds(IDLE, self.release)
            return
        if self.idle:
            GLib.source_remove(self.idle)
            self.idle = 0
        self.current = self.jobs.popleft()
        self.timer = GLib.timeout_add(TIMEOUT, self.expired)
        try:
            self.place(self.current[1])
        except (ImportError, ValueError, OSError, RuntimeError, GLib.Error):
            self.ready = False
            self.finish(None, keep=False)
            self.fail_all()

    def place(self, host):
        """WebKit only paints a view that is on screen, so an unseen one visits the reply that asked."""
        if self.view is None:
            from . import card_web
            self.web = card_web
            self.view = card_web.make_view(card_web.POLICY + "; font-src data:")
            self.view.set_background_color(Gdk.RGBA())
            self.view.set_size_request(16, 16)
            self.view.set_can_focus(False)
            self.view.connect("load-changed", self.on_load)
            self.view.connect("web-process-terminated", lambda *_: GLib.idle_add(self.crashed))
            self.holder = Gtk.ScrolledWindow(
                child=self.view, halign=Gtk.Align.START, valign=Gtk.Align.START, opacity=0, can_target=False,
                can_focus=False, hscrollbar_policy=Gtk.PolicyType.EXTERNAL, vscrollbar_policy=Gtk.PolicyType.EXTERNAL,
                accessible_role=Gtk.AccessibleRole.PRESENTATION)
            self.loaded = False
            host.add_overlay(self.holder)
            script = Path(__file__).resolve().parent / "assets" / "temml.min.js"
            self.view.load_html(
                "<!doctype html><meta charset=utf-8><style>" + style()
                + "html,body{margin:0;background:transparent;color:#000}"
                "#m{display:inline-block;padding:1px 3px}"
                f"math,math.tml-display{{font-family:{FONTS};width:auto}}</style><div id=m></div>"
                "<script>" + script.read_text() + "</script>", None)
            return
        if self.holder.get_parent() is not host:
            self.holder.get_parent().remove_overlay(self.holder)
            host.add_overlay(self.holder)
        if self.loaded:
            self.draw()

    def on_load(self, view, event):
        if view is not self.view or event != self.web.WebKit.LoadEvent.FINISHED:
            return
        if not self.web.confined():
            self.ready = False
            self.finish(None, keep=False)
            self.fail_all()
            return
        def fonts_loaded(_, result):
            try:
                view.call_async_javascript_function_finish(result)
            except GLib.Error:
                pass  # Only primes and script letters use this font.
            if view is self.view:
                self.loaded = True
                if self.current is not None:
                    self.draw()
        view.call_async_javascript_function("await document.fonts.load('16px Temml', '\u2032'); return 1", -1,
                                            None, None, None, None, fonts_loaded)

    def draw(self):
        job, view = self.current, self.view
        (tex, size, scale), _, _ = job
        view.set_zoom_level(scale)
        script = """{ const m = document.getElementById('m'); m.textContent = ''; m.style.fontSize = %s + 'px';
            let ok = true;
            try { temml.render(%s, m, {displayMode: true, throwOnError: true, trust: false, maxExpand: 500,
                                       maxSize: [20, 200]}) } catch { ok = false }
            // WebKit draws these lines far from their letters.
            for (const e of m.querySelectorAll('.tml-overline, .tml-underline')) {
              const side = e.classList.contains('tml-overline') ? 'top' : 'bottom';
              const row = document.createElementNS('http://www.w3.org/1998/Math/MathML', 'mrow');
              row.style['border-' + side] = '.06em solid';
              row.style['padding-' + side] = '.12em';
              row.append(e.firstElementChild);
              e.replaceWith(row);
            }
            const r = m.getBoundingClientRect();
            JSON.stringify([ok, r.width, r.height, document.documentElement.scrollWidth]) }""" % (size, json.dumps(prepare(tex)))

        def measured(_, result):
            try:
                ok, width, height, page = json.loads(view.evaluate_javascript_finish(result).to_string())
            except (GLib.Error, ValueError, TypeError):
                ok = False
            if self.current is not job:
                return
            if not ok or not (0 < width <= 20000 and 0 < height <= 8000):
                self.finish(None)
                return
            view.get_snapshot(self.web.WebKit.SnapshotRegion.FULL_DOCUMENT,
                              self.web.WebKit.SnapshotOptions.TRANSPARENT_BACKGROUND, None, painted,
                              (width, height, page))

        def painted(_, result, sizes):
            width, height, page = sizes
            try:
                texture = view.get_snapshot_finish(result)
            except GLib.Error:
                texture = None
            if self.current is job:
                self.finish(texture and Drawing(texture, width, height, page), keep=texture is not None)
        view.evaluate_javascript(script, -1, None, None, None, measured)

    def finish(self, drawing, keep=True):
        (key, _, callback), self.current = self.current, None
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        if keep:
            self.done[key] = drawing
            while len(self.done) > KEPT:
                self.done.popitem(last=False)
        callback(drawing)
        GLib.idle_add(lambda: self.next() or False)

    def expired(self):
        self.timer = 0
        self.crashed()
        return False

    def crashed(self):
        """Give up on this formula only; the next one gets a fresh view."""
        job = self.current
        self.stop(requeue=False)
        if job is not None:
            self.done[job[0]] = None
            job[2](None)
        self.next()
        return False

    def stop(self, requeue=True):
        """Drop the view. A formula being drawn for another reply is drawn again."""
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        job, self.current = self.current, None
        holder, self.holder, self.view = self.holder, None, None
        self.loaded = False
        if holder is not None:
            if parent := holder.get_parent():
                parent.remove_overlay(holder)
            holder.set_child(None)
        if requeue and job is not None and job[1].get_mapped():
            self.jobs.appendleft(job)

    def release(self):
        self.idle = 0
        if self.current is None and not self.jobs:
            self.stop()
        return False


renderer = Renderer()
