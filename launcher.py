#!/usr/bin/python3
import difflib
import re
import sys

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk, Gdk, Gio, GLib, Pango

from backend import Hermes
from shortcuts import CAPTURES
from desktop import Desktop
from palette import Palette, ACTIONS, SEARCH, HERMES_COMMANDS

CSS = """
.composer { padding: 12px 14px; }
.composer textview, .composer text { background: transparent; }
.composer textview, .hint { font-size: 1.12em; }
.thread { padding: 18px; }
.question { background: color-mix(in srgb, var(--accent-bg-color) 13%, transparent); padding: 9px 13px; border-radius: 16px; }
.permission { padding: 12px 18px; }
@keyframes float-in {
    from { opacity: 0; transform: translateY(5px); }
    to { opacity: 1; transform: translateY(0); }
}
@keyframes pop-in {
    0% { opacity: 0; transform: scale(0.88); }
    70% { opacity: 1; transform: scale(1.025); }
    100% { transform: scale(1); }
}
@keyframes thinking {
    0%, 60%, 100% { opacity: 0.42; transform: translateY(1px); }
    30% { opacity: 1; transform: translateY(-2px); }
}
@keyframes recording {
    from { transform: scale(0.92); opacity: 0.75; }
    to { transform: scale(1.08); opacity: 1; }
}
.motion .arrive { animation: float-in 165ms ease-out; }
.motion .pop { animation: pop-in 190ms ease-out; }
.motion .send.suggested-action image { animation: pop-in 170ms ease-out; }
.motion .star image { transition: transform 180ms ease-out; }
.motion .star:hover image { transform: rotate(-14deg) scale(1.12); }
.motion .star:active image { transform: scale(0.88); }
.star.recording { color: var(--error-color); }
.motion .star.recording image { animation: recording 560ms ease-in-out infinite alternate; }
.dot { border-radius: 50%; min-height: 4px; min-width: 4px; background-color: var(--accent-color); }
.motion .dot { animation: thinking 1050ms ease-in-out infinite; }
.motion .dot.second { animation-delay: 130ms; }
.motion .dot.third { animation-delay: 260ms; }
"""
VERTICAL = Gtk.Orientation.VERTICAL
CENTER = Gtk.Align.CENTER
END = Gtk.Align.END


def markup(text):
    """Render a small Markdown subset without interpreting model-provided HTML."""
    escape = GLib.markup_escape_text
    blocks = text.split("```")
    for i, part in enumerate(blocks):
        if i % 2:
            if "\n" in part:
                part = part.split("\n", 1)[1]
            blocks[i] = "<tt>" + escape(part.rstrip("\n")) + "</tt>"
        else:
            part = escape(part)
            part = re.sub(r"(?m)^#{1,6} (.+)$", r"<b>\1</b>", part)
            part = re.sub(r"(?m)^[-*] ", "• ", part)
            part = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", part)
            blocks[i] = re.sub(r"`([^`\n]+)`", r"<tt>\1</tt>", part)
    result = "".join(blocks)
    try:
        Pango.parse_markup(result, -1, "\x00")
    except GLib.Error:
        return escape(text)
    return result


def label(text="", *styles):
    return Gtk.Label(label=text, selectable=True, wrap=True, xalign=0,
                     wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=list(styles))


def scroll(child, limit):
    return Gtk.ScrolledWindow(child=child, propagate_natural_height=True,
                              max_content_height=limit, hscrollbar_policy=Gtk.PolicyType.NEVER)


def tool_text(call):
    parts = []
    for item in call.get("content") or []:
        if item.get("type") == "content":
            parts.append(item["content"].get("text", ""))
        elif item.get("type") == "diff":
            path = item["path"]
            parts.append(path)
            parts.extend(difflib.unified_diff(
                (item.get("oldText") or "").splitlines(), item["newText"].splitlines(),
                fromfile=path, tofile=path, lineterm=""
            ))
    return "\n".join(filter(None, parts)) or str(call.get("rawOutput") or call.get("rawInput") or "")


class Launcher(Adw.Application, Desktop, Palette):
    def __init__(self):
        super().__init__(application_id="io.github.HermesLauncher")
        self.initial_request = None
        self.install_launch_options()
        self.frame = None
        self.pending_selection = False
        self.screenshot_pending = False
        self.window = None
        self.backend = Hermes(self.event)

    def install_launch_options(self):
        options = [("background", "Start hidden"), ("show", "Show without toggling")]
        options.extend((name, title) for name, title, _ in CAPTURES)
        for name, description in options:
            self.add_main_option(name, 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE,
                                 description, None)
            if name != "background":
                action = Gio.SimpleAction.new(name, None)
                action.connect("activate", lambda a, _: self.launch_request(a.get_name()))
                self.add_action(action)

    def do_handle_local_options(self, options):
        # Keep plain launches on GApplication.Activate, including when an older
        # process still owns the bus name after an in-place upgrade.
        requests = [name for name in ("background", "show", *(n for n, _, _ in CAPTURES))
                    if options.contains(name)]
        if not requests:
            return -1
        if len(requests) != 1:
            return 2
        request = requests[0]
        self.register(None)
        if not self.get_is_remote():
            self.initial_request = request
            return -1
        if request == "background":
            return 0
        if self.has_action(request):
            self.activate_action(request, None)
        elif self.has_action("show"):
            # An earlier launcher can show the current draft, but can't capture.
            self.activate_action("show", None)
            print("Quit Hermes with Ctrl+Q and reopen to use capture shortcuts.", file=sys.stderr)
        else:
            self.activate()
        return 0

    def launch_request(self, request):
        if self.window is None:
            self.build()
        if request == "show":
            self.present_launcher()
        elif request != "background":
            self.capture_context(request)

    def capture_context(self, name):
        if self.window is None:
            self.build()
        if self.modal or self.window.get_visible_dialog() or self.screenshot_pending:
            return
        if name == "screen":
            self.screenshot()
            return
        # Wayland offers the primary selection only once we have keyboard focus.
        self.pending_selection = True
        self.present_launcher()
        if self.window.is_active():
            self.consume_selection()

    def consume_selection(self):
        if self.pending_selection:
            self.pending_selection = False
            self.selection()

    def do_activate(self):
        if self.initial_request:
            request, self.initial_request = self.initial_request, None
            self.launch_request(request)
            return
        if self.window is None:
            self.build()
        elif self.window.get_visible():
            self.window.hide()
            return
        self.present_launcher()

    def present_launcher(self):
        self.withdraw_notification('hermes-turn')
        self.window.present()
        self.editor.grab_focus()

    def update_motion(self, *_):
        enabled = (self.get_setting("animate") and
                   self.window.get_settings().get_property("gtk-enable-animations"))
        if enabled:
            self.root.add_css_class("motion")
        else:
            self.root.remove_css_class("motion")
            if self.fade:
                self.fade.skip()
        self.reveal.set_transition_duration(145 if enabled else 0)

    def animate_open(self, *_):
        if self.fade:
            self.fade.skip()
        if not self.root.has_css_class("motion"):
            return
        target = Adw.PropertyAnimationTarget.new(self.root, "opacity")
        self.fade = Adw.TimedAnimation.new(self.root, 0.3, 1.0, 135, target)
        self.fade.set_easing(Adw.Easing.EASE_OUT_CUBIC)
        self.fade.play()

    def activity(self):
        dots = Gtk.Box(spacing=3, valign=CENTER)
        for name in ("first", "second", "third"):
            dots.append(Gtk.Box(css_classes=["dot", name]))
        return dots

    def build(self):
        display = Gdk.Display.get_default()
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        monitors = display.get_monitors()
        sizes = [m.get_geometry() for m in monitors]
        width = min([640] + [m.width - 48 for m in sizes])
        self.limit = min([480] + [int(m.height * .5) for m in sizes])
        self.window = Adw.ApplicationWindow(application=self, title="Hermes Launcher",
            default_width=width, default_height=1, resizable=False, hide_on_close=True)
        self.window.connect("notify::is-active", self.focus_changed)
        self.window.connect("hide", self.hidden)
        self.was_active = False
        keys = Gtk.EventControllerKey.new()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.key)
        keys.connect("key-released", self.released)
        self.window.add_controller(keys)
        root = Gtk.Box(orientation=VERTICAL, width_request=width)
        self.root = root
        self.fade = None
        self.window.set_content(root)
        self.thread = Gtk.Box(orientation=VERTICAL, spacing=14, css_classes=["thread"])
        self.history = scroll(self.thread, self.limit)
        self.adj = self.history.get_vadjustment()
        self.follow = True
        self.adj.connect("changed", self.scroll_end)
        self.adj.connect("value-changed", self.track_scroll)
        root.append(self.history)
        self.permissions = Gtk.Box(orientation=VERTICAL, spacing=10, css_classes=["permission"])
        root.append(self.permissions)
        self.line = Gtk.Separator()
        root.append(self.line)
        self.init_palette(root)
        self.update_motion()
        self.window.get_settings().connect("notify::gtk-enable-animations", self.update_motion)
        self.root.connect("map", self.animate_open)
        bar = Gtk.Box(spacing=9, css_classes=["composer"])
        root.append(bar)
        self.mark = Gtk.Button(icon_name="star-new-symbolic", css_classes=["flat", "circular", "accent", "star"],
                          valign=CENTER, tooltip_text="Quick actions (/) · Hold Ctrl+Space to dictate")
        self.mark.connect("clicked", lambda *_: self.toggle_menu())
        bar.append(self.mark)
        self.pin_icon = Gtk.Button(icon_name="view-pin-symbolic", css_classes=["flat", "circular"],
                                   visible=False, valign=CENTER, tooltip_text="Unpin (Ctrl+P)")
        self.pin_icon.connect("clicked", lambda *_: self.pin())
        bar.append(self.pin_icon)
        self.editor = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False,
                                   top_margin=5, bottom_margin=5)
        self.buffer = self.editor.get_buffer()
        self.buffer.connect("changed", self.changed)
        overlay = Gtk.Overlay(hexpand=True, valign=CENTER)
        entry_scroll = scroll(self.editor, 110)
        entry_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.EXTERNAL)
        overlay.set_child(entry_scroll)
        self.hint = Gtk.Label(xalign=0, can_target=False, css_classes=["hint", "dim-label"])
        overlay.add_overlay(self.hint)
        bar.append(overlay)
        self.button = Gtk.Button(valign=CENTER, css_classes=["circular", "send"], focus_on_click=False,
                                 width_request=36, height_request=36)
        self.button.connect("clicked", lambda *_: self.action())
        bar.append(self.button)
        self.reset()

    def hidden(self, *_):
        self.pending_selection = False
        self.voice_end(True)
        self.was_active = False

    def focus_changed(self, window, *_):
        if window.is_active():
            self.was_active = True
            self.consume_selection()
        elif self.was_active and not self.modal:
            self.voice_end(True)
            if not self.pinned and self.get_setting("dismiss"):
                window.hide()

    def key(self, controller, key, code, mods):
        if self.window.get_visible_dialog():
            return False
        if self.quick_key(key, mods):
            return True
        if key == Gdk.KEY_Escape:
            self.window.hide()
        elif (key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and self.editor.has_focus()
              and not mods & Gdk.ModifierType.SHIFT_MASK):
            if not self.busy:
                self.action()
        else:
            return False
        return True

    def reset(self):
        self.generation += 1
        self.voice_end(True)
        self.show_rows([])
        self.backend.close()
        self.items.clear()
        self.draw_chips()
        self.last_answer = ""
        self.notice("")
        while child := self.thread.get_first_child():
            self.thread.remove(child)
        self.history.hide()
        self.line.hide()
        self.approvals = {}
        self.permissions.hide()
        self.tools = {}
        self.response = None
        self.busy = False
        self.hint.set_label("Ask Hermes…")
        self.buffer.set_text("")
        self.changed()
        self.editor.grab_focus()

    def changed(self, *_):
        self.refresh()
        empty = self.buffer.get_char_count() == 0
        self.hint.set_visible(empty)
        self.button.set_sensitive(self.busy or not empty)
        self.button.set_icon_name("media-playback-stop-symbolic" if self.busy else "go-up-symbolic")
        self.button.set_tooltip_text("Stop (Ctrl+.)" if self.busy else "Send (Enter)")
        if empty and not self.busy:
            self.button.remove_css_class("suggested-action")
        else:
            self.button.add_css_class("suggested-action")

    def track_scroll(self, adj):
        self.follow = adj.get_upper() - adj.get_page_size() - adj.get_value() < 24

    def scroll_end(self, *_):
        if self.follow:
            self.adj.set_value(max(0, self.adj.get_upper() - self.adj.get_page_size()))

    def stop(self):
        if self.busy:
            self.status.set_label("Stopping…")
            self.approvals.clear()
            self.show_permission()
            self.backend.cancel()

    def action(self):
        if self.busy:
            self.stop()
            return
        if self.rows:
            self.navigate(Gdk.KEY_Return)
            return
        text = self.input().strip()
        word = text.partition(" ")[0]
        if text.startswith("=") or word[1:] in SEARCH and text.startswith("/"):
            self.notice("Choose a local result or refine your search.")
            return
        if self.items and word.startswith("/") and word[1:] in HERMES_COMMANDS:
            self.notice("Remove attachments before running a Hermes command.")
            return
        if text.startswith("/") and text[1:] in ACTIONS:
            self.run_action(text[1:])
            return
        self.submit_prompt()

    def submit_prompt(self):
        if self.busy or self.recording:
            return
        text = self.input().strip()
        if not text:
            return
        self.generation += 1
        self.sessions = None
        self.index.close()
        self.show_rows([])
        self.notice("")
        self.last_answer = ""
        self.follow = True
        self.busy = True
        self.sent = text
        self.response = None
        self.tools = {}
        self.history.show()
        self.line.show()
        self.sent_items = self.items[:]
        self.items.clear()
        self.draw_chips()
        names = " · ".join(name for name, _ in self.sent_items)
        q = label((names + "\n" if names else "") + text, "question")
        q.add_css_class("arrive")
        q.set_halign(END)
        q.set_max_width_chars(48)
        self.thread.append(q)
        self.progress = Gtk.Box(spacing=8)
        self.progress.append(self.activity())
        self.status = Gtk.Label(label="Thinking…" if self.backend.session else "Connecting to Hermes…",
                                css_classes=["dim-label"])
        self.progress.append(self.status)
        self.thread.append(self.progress)
        self.buffer.set_text("")
        self.hint.set_label("Ask a follow-up…")
        self.editor.grab_focus()
        self.backend.submit(text, [item for _, item in self.sent_items])

    def add(self, child):
        self.thread.insert_child_after(child, self.progress.get_prev_sibling())

    def render_answer(self):
        self.frame = None
        if self.response is not None:
            self.response.set_markup(markup(self.answer))
        return False

    def event(self, kind, value):
        if kind != "text" and self.frame is not None:
            GLib.source_remove(self.frame)
            self.render_answer()
        if kind == "replay":
            role, text = value
            message = label()
            if role == "user_message_chunk":
                message.set_label(text)
                message.add_css_class("question")
                message.set_halign(END)
                message.set_max_width_chars(48)
            else:
                message.set_markup(markup(text))
                self.last_answer = text
            self.add(message)
        elif kind == "offline":
            self.thread.append(label(value, "dim-label"))
            self.hint.set_label("Start a new conversation…")
        elif kind == "ready":
            self.status.set_label("Thinking…")
            self.hint.set_tooltip_text(value)
        elif kind == "text" and value:
            if self.response is None:
                self.response = label("", "arrive")
                self.answer = ""
                self.add(self.response)
            self.answer += value
            self.last_answer += value
            if self.frame is None:
                self.frame = GLib.timeout_add(40, self.render_answer)
            self.status.set_label("Writing…")
        elif kind == "tool":
            self.update_tool(value)
        elif kind == "approval":
            ident, call = value
            self.inform("Hermes needs your approval")
            self.approvals[ident] = call
            self.show_permission()
        elif kind in ("done", "error"):
            self.inform("Hermes encountered an error" if kind == "error" else "Hermes finished")
            self.busy = False
            self.approvals.clear()
            self.show_permission()
            self.thread.remove(self.progress)
            self.sessions = None
            if value:
                self.thread.append(label(value, "error" if kind == "error" else "dim-label"))
            if kind == "error":
                self.hint.set_label("Start a new conversation…")
            if kind == "error" and not self.buffer.get_char_count():
                if self.sent and not self.items:
                    self.items = self.sent_items
                    self.draw_chips()
                self.buffer.set_text(self.sent)
            self.changed()

    def update_tool(self, call):
        ident = call["toolCallId"]
        if ident not in self.tools:
            title = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, max_width_chars=46,
                              css_classes=["dim-label"])
            body = label("", "monospace", "caption")
            self.add(Gtk.Expander(label_widget=title, child=body, css_classes=["arrive"]))
            self.tools[ident] = (title, body, {})
            self.response = None
        title, body, data = self.tools[ident]
        data.update({k: v for k, v in call.items() if v is not None})
        status = data.get("status", "in_progress")
        symbol = {"completed": "✓", "failed": "×", "pending": "○"}.get(status, "⋯")
        title.set_text(symbol + "  " + data.get("title", "Tool"))
        title.set_tooltip_text(data.get("title", "Tool") + " · " + status.replace("_", " "))
        body.set_text(tool_text(data) or data.get("title", ""))
        if status in ("pending", "in_progress"):
            self.status.set_label("Working…")

    def show_permission(self):
        while child := self.permissions.get_first_child():
            self.permissions.remove(child)
        self.permissions.set_visible(bool(self.approvals))
        self.history.set_max_content_height(self.limit // 2 if self.approvals else self.limit)
        if not self.approvals:
            return
        ident, call = next(iter(self.approvals.items()))
        self.permissions.append(Gtk.Label(label="Allow this action?", xalign=0, css_classes=["heading"]))
        details = tool_text(call) or call.get("title", "Tool request")
        self.permissions.append(scroll(label(details, "monospace"), 120))
        buttons = Gtk.Box(halign=END, spacing=8, css_classes=["arrive"])
        for allow, name in [(False, "Deny"), (True, "Allow once")]:
            btn = Gtk.Button(label=name)
            btn.connect("clicked", self.decide, ident, allow)
            buttons.append(btn)
        self.permissions.append(buttons)

    def decide(self, button, ident, allow):
        self.backend.decide(ident, allow)
        self.approvals.pop(ident, None)
        self.show_permission()
        self.editor.grab_focus()

    def do_shutdown(self):
        if self.window:
            self.voice_end(True)
            self.index.close()
        self.backend.close()
        Adw.Application.do_shutdown(self)


if __name__ == "__main__":
    app = Launcher()
    sys.exit(app.run(sys.argv))
