#!/usr/bin/python3
import random
import sys

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk, Gdk, Gio, GLib, Pango

from answers import VISUAL_HINT, Answers, markup, tool_text
from backend import Hermes
from interactive import CARD_HINT, LEGACY_HINT, CardHost
import companion
from appmode import AppMode
from shortcuts import CAPTURES
from desktop import Desktop
from palette import Palette, ACTIONS, ICONS, SEARCH, HERMES_COMMANDS

CSS = """
/* Tokens. One accent (the system's) marks the single primary action. Everything else sits on
   three neutral surfaces and uses four radii: 6 keycap, 8 control, 12 card, 18 window. */
.hermes { --surface: alpha(currentColor, .075); --raised: alpha(currentColor, .045);
          --sunken: alpha(black, .06); --hairline: alpha(currentColor, .08); }

/* Start view */
.handle { padding: 8px 7px 4px; }
.grip { background: alpha(currentColor, .16); border-radius: 2px; }
.handle:hover .grip { background: var(--accent-color); }
.pin:checked { color: var(--accent-color); background: alpha(var(--accent-color), .14); }
.starters { padding: 0 14px 14px; }
.starters button { border-radius: 12px; padding: 12px; background: var(--raised); font-weight: 600;
    transition: background-color 160ms ease-out, transform 160ms ease-out; }
.starters button:hover { background: var(--surface); }
.starters button image { opacity: .75; }
.motion .starters button:hover { transform: translateY(-1px); }
.motion .starters button:active { transform: scale(0.97); }
.motion .pip-button:active { transform: scale(0.9); }

.starting .composer { padding: 6px 14px 14px; }
.starting .composer textview, .starting .hint { font-size: 1.2em; }
.shortcuts { padding: 6px 8px; background: var(--sunken); box-shadow: inset 0 1px var(--hairline); }
.shortcuts button { padding: 0 10px; min-height: 32px; border-radius: 8px; font-weight: 400;
                    color: alpha(currentColor, .8); }
.shortcuts button:hover, .shortcuts button:focus-visible { color: currentColor; background: var(--raised); }
.shortcuts .keycap { margin-left: 2px; }

/* Composer */
.composer { padding: 10px 14px; }
.dropping { box-shadow: inset 0 0 0 2px var(--accent-color);
            background: alpha(var(--accent-bg-color), .1); }
.composer textview, .composer text { background: transparent; }
.motion .composer { transition: padding 240ms ease-out; }
.motion .composer textview, .motion .hint { transition: font-size 240ms ease-out; }
.composer textview, .hint { font-size: 1.12em; }
.hint .keycap { font-size: 0.78em; }
.pip-button { min-width: 44px; min-height: 44px; padding: 0; border-radius: 22px; background: var(--raised);
              transition: background-color 200ms ease-out; }
.pip-button:hover { background: var(--surface); }
.pip-button.attention { background: alpha(var(--warning-color), .2); }
.pip-button.listening { background: alpha(var(--accent-bg-color), .16); }
.pip-button.oops { background: alpha(var(--error-color), .12); }
.divider { background: var(--hairline); }
.send { min-width: 40px; min-height: 40px; padding: 0;
        transition: background-color 160ms ease-out, color 160ms ease-out; }
.send:disabled { background: var(--raised); color: alpha(currentColor, .4); }
.send.busy { background: alpha(var(--error-color), .14); color: var(--error-color); }
.send.busy:hover { background: alpha(var(--error-color), .22); }

/* Thread */
.conversation { padding: 6px 20px 6px 20px; }
.conversation button { min-width: 32px; min-height: 32px; padding: 0; }
.thread { padding: 8px 20px 16px 20px; }
.question { background: alpha(var(--accent-bg-color), .14); padding: 10px 14px; border-radius: 12px; }
.question-files { font-size: 0.85em; opacity: 0.75; }
.answer { line-height: 1.4; }
.answer-actions button { min-height: 30px; min-width: 30px; padding: 0 10px; border-radius: 8px; font-size: 0.9em; }
.answer-actions button.done { color: var(--success-color); }
.status { font-size: 0.92em; }
.failure { color: var(--error-color); background: alpha(var(--error-color), .09);
           padding: 10px 14px; border-radius: 12px; }
.tool { background: var(--raised); box-shadow: inset 0 0 0 1px var(--hairline); border-radius: 12px; padding: 0; }
.tool title { padding: 8px 12px; border-radius: 12px; }
.tool title:hover { background: var(--raised); }
.tool .tool { box-shadow: none; background: none; }
.tool .tool-body { padding: 2px 12px 10px 12px; font-size: 0.85em; }
.tool .tool-state.completed { color: var(--success-color); }
.tool .tool-state.failed { color: var(--error-color); }
.visual { padding: 14px 16px; border-radius: 12px; background: var(--raised);
          box-shadow: inset 0 0 0 1px var(--hairline); }
.visual .cell { padding: 7px 9px; border-bottom: 1px solid var(--hairline); }
.visual .node { background: alpha(var(--accent-color), .14); color: var(--accent-color);
    min-width: 26px; min-height: 26px; border-radius: 13px; font-weight: 600; }
.visual progressbar trough, .visual progressbar progress { min-height: 10px; border-radius: 5px; }
.code { background: var(--surface); border-radius: 8px; padding: 8px 10px; }

/* Permission card: the same card shape, tinted with the system warning colour */
.permission { margin: 0 14px 12px 14px; padding: 14px 16px; border-radius: 12px;
              background: color-mix(in srgb, var(--warning-color) 10%, var(--window-bg-color));
              box-shadow: inset 0 0 0 1px alpha(var(--warning-color), .4); }
.permission .warning-icon { color: var(--warning-color); }
.permission button { border-radius: 8px; padding: 0 14px; min-height: 34px; }

/* Palette */
.palette list { background: transparent; }
.palette row { border-radius: 10px; margin: 1px 8px; transition: background-color 110ms ease-out; }
.palette row:selected { background: alpha(var(--accent-bg-color), .14); }
.palette row:selected .row-icon { color: var(--accent-color); opacity: 1; }
.palette .row-icon { opacity: 0.75; }
.palette .row-title { font-weight: 600; }
.palette .row-sub { font-size: 0.88em; }
.keycap { font-size: 0.8em; font-weight: 600; padding: 1px 6px; border-radius: 6px; background: var(--surface);
          box-shadow: inset 0 -1px alpha(currentColor, .12); }
.palette-footer { padding: 8px 20px; margin-top: 6px; background: var(--sunken);
                  box-shadow: inset 0 1px var(--hairline); font-size: 0.82em; }
.note { padding: 2px 0; }

/* Attachments and suggestions */
.chip { font-weight: normal; padding: 0 4px 0 10px; min-height: 30px; border-radius: 99px; font-size: 0.9em;
        background: var(--surface); transition: background-color 130ms ease-out; }
.chip:hover { background: alpha(currentColor, .11); }
.chip .chip-close { opacity: 0.55; transition: opacity 130ms ease-out, color 130ms ease-out; }
.chip button { padding: 0 4px; min-width: 22px; min-height: 26px; font-weight: normal; border-radius: 99px; }
.chip .chip-close:hover { opacity: 1; color: var(--error-color); }
.suggestion { border-radius: 8px; padding: 0 12px; min-height: 30px; background: var(--raised); font-weight: 500; }
.suggestion:hover { background: var(--surface); }

/* App window: the same pieces, laid out as a reading column with a floating composer */
.app .thread { padding: 18px 24px 24px 24px; }
.app .composer { margin: 0 16px 12px 16px; padding: 10px 12px; border-radius: 18px; background: var(--raised);
                 box-shadow: inset 0 0 0 1px var(--hairline); }
.app .composer:focus-within { box-shadow: inset 0 0 0 1px alpha(var(--accent-color), .45); }
.app .starters { padding: 0 16px 12px; }
.app .shortcuts { background: none; box-shadow: none; padding: 0 12px 12px; }
.app .permission { margin: 0 16px 12px 16px; }
.app .palette-footer { background: none; }
.side-heading { margin: 14px 6px 4px 6px; font-size: .86em; }
.context { padding: 4px 14px 18px 14px; }
.context row { min-height: 48px; }

/* Motion */
@keyframes float-in {
    from { opacity: 0; transform: translateY(6px); }
    to { opacity: 1; transform: none; }
}
@keyframes bubble-in {
    0% { opacity: 0; transform: translate(12px, 8px) scale(0.9); }
    70% { opacity: 1; transform: translate(-1px, -1px) scale(1.02); }
    100% { transform: none; }
}
@keyframes drop-in {
    from { opacity: 0; transform: translateY(-6px) scale(0.985); }
    to { opacity: 1; transform: none; }
}
@keyframes pop-in {
    0% { opacity: 0; transform: scale(0.85); }
    65% { opacity: 1; transform: scale(1.08); }
    100% { transform: none; }
}
@keyframes rise {
    from { opacity: 0; transform: translateY(4px); }
    to { opacity: 1; transform: none; }
}
.motion.opening { animation: drop-in 190ms cubic-bezier(0.2, 0.9, 0.3, 1); }
.motion .arrive { animation: float-in 200ms cubic-bezier(0.2, 0.9, 0.3, 1); }
.motion .question.arrive { animation: bubble-in 280ms ease-out; }
.motion .pop { animation: pop-in 210ms ease-out; }
.motion .permission { animation: drop-in 200ms cubic-bezier(0.2, 0.9, 0.3, 1); }
.motion .send.suggested-action image, .motion .send.busy image { animation: pop-in 180ms ease-out; }
.motion .send:active { transform: scale(0.92); }
.motion .stagger { animation: rise 180ms ease-out backwards; }
.motion .stagger.d1 { animation-delay: 25ms; }
.motion .stagger.d2 { animation-delay: 50ms; }
.motion .stagger.d3 { animation-delay: 75ms; }
.motion .stagger.d4 { animation-delay: 100ms; }
.motion .stagger.d5 { animation-delay: 125ms; }
"""
VERTICAL = Gtk.Orientation.VERTICAL
CENTER = Gtk.Align.CENTER
END = Gtk.Align.END
GREETINGS = (
    "What are we up to today?",
    "Ask me anything, or drop a file in…",
    "Got a task? Describe it and I’ll get going…",
    "Hold Ctrl+Space and just say it…",
    "Curious about something? Ask away…",
)
WORKING = ("Thinking…", "Mulling it over…", "On it…", "Working on it…")
OOPS_SECONDS = 5
WELCOME_MS = 240


def label(text="", *styles):
    return Gtk.Label(label=text, selectable=True, wrap=True, xalign=0,
                     wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=list(styles))


def scroll(child, limit):
    return Gtk.ScrolledWindow(child=child, propagate_natural_height=True,
                              max_content_height=limit, hscrollbar_policy=Gtk.PolicyType.NEVER)


def keycap(text):
    return Gtk.Label(label=text, css_classes=["keycap", "dim-label"], valign=CENTER)


class Launcher(Adw.Application, Desktop, Palette, Answers, AppMode):
    def __init__(self):
        super().__init__(application_id="io.github.HermesLauncher", flags=Gio.ApplicationFlags.HANDLES_OPEN)
        self.initial_request = None
        self.install_launch_options()
        self.frame = None
        self._idle_warm_timer = None
        self._answer_chunks = []
        self._turn_chunks = []
        self._replay_role = None
        self._replay_chunks = []
        self._button_state = None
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

    def do_open(self, files, count, hint):
        self.launch_request("show")
        self.attach_files(files)

    def do_activate(self):
        if self.initial_request:
            request, self.initial_request = self.initial_request, None
            self.launch_request(request)
            return
        if self.window is None:
            self.build()
        elif self.window.get_visible():
            # Copilot always means "show or hide Hermes". The app window is minimized rather than
            # closed, so its chat and size stay where they are; a later press brings it back.
            if not self.app_mode:
                self.window.hide()
                return
            if self.window.is_active() and not self.window.is_suspended():
                self.window.minimize()
                return
        self.present_launcher()

    def draw_pip(self, *_):
        state = self.window.pip_state
        label = companion.LABELS[state]
        self.mark.set_child(companion.Pip(state, 30))
        # The round well behind Pip picks up the state's colour, so the mood reads at a glance.
        self.mark.set_css_classes(["flat", "circular", "pip-button", state.removesuffix("-img")])
        self.mark.set_tooltip_text(label + " · Quick actions (/) · Hold Ctrl+Space to dictate")
        self.mark.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                  [label, "Quick actions (/) · Hold Ctrl+Space to dictate"])

    def update_pip(self):
        state = companion.status(self.approvals, self.slumped, self.recording, self.busy,
                                 self.caught, self.answer_ready, self.backend.unavailable)
        if state != self.window.pip_state:
            self.window.pip_state = state

    def catch_context(self, state=None):
        if self.catch_timer:
            GLib.source_remove(self.catch_timer)
        self.caught = state
        self.catch_timer = GLib.timeout_add(1500, self.release_context) if state else None
        self.update_pip()

    def release_context(self):
        self.catch_timer = self.caught = None
        self.update_pip()
        return False

    def slump(self, failed):
        """Show the oops droop for a few seconds after a failed turn, then let Pip recover."""
        if self.oops_timer:
            GLib.source_remove(self.oops_timer)
            self.oops_timer = None
        self.slumped = failed
        if failed and self.window.get_visible():
            self.oops_timer = GLib.timeout_add_seconds(OOPS_SECONDS, self.recover)
        self.update_pip()

    def recover(self):
        self.oops_timer = None
        self.slumped = False
        self.update_pip()
        return False

    def perk_pip(self, *_):
        if self.buffer.get_char_count() and self.window.pip_state == "idle":
            self.mark.get_child().perk()

    def present_launcher(self):
        if self.app_mode and self.window.get_visible() and not self.window.is_active():
            # Wayland won't let a shortcut raise or unminimize a window that is already mapped:
            # the Copilot command has no activation token, so present() is ignored. A freshly
            # mapped window does get focus, so remap it, as the launcher does on every show.
            self.raising = True
            self.window.hide()
            self.raising = False
        if not self.window.get_visible():
            # GTK remembers a minimize across unmapping; clear it so the window maps normally.
            self.window.unminimize()
        if self._idle_warm_timer is not None:
            GLib.source_remove(self._idle_warm_timer)
            self._idle_warm_timer = None
        if not self.busy:
            self.backend.warm()
        self.answer_ready = False
        if self.slumped and not self.oops_timer:
            self.slump(True)
        self.update_pip()
        self.withdraw_notification('hermes-turn')
        self.window.present()
        self.editor.grab_focus()

    def _release_idle_warm(self):
        self._idle_warm_timer = None
        if self.window and not self.window.get_visible() and self.backend.is_unused_warm():
            self.backend.close()
        return False

    def update_motion(self, *_):
        enabled = (self.get_setting("animate") and
                   self.window.get_settings().get_property("gtk-enable-animations"))
        if enabled:
            self.root.add_css_class("motion")
        else:
            self.root.remove_css_class("motion")
            if self.fade:
                self.fade.skip()
            if self.resize_animation:
                self.resize_animation.skip()
        self.reveal.set_transition_duration(170 if enabled else 0)
        for row in self.welcome_rows:
            row.set_transition_duration(WELCOME_MS if enabled else 0)

    def animate_open(self, *_):
        if self.fade:
            self.fade.skip()
        self.root.remove_css_class("opening")
        if not self.root.has_css_class("motion"):
            return
        self.root.add_css_class("opening")
        target = Adw.PropertyAnimationTarget.new(self.root, "opacity")
        self.fade = Adw.TimedAnimation.new(self.root, 0.2, 1.0, 170, target)
        self.fade.set_easing(Adw.Easing.EASE_OUT_CUBIC)
        self.fade.play()

    def build(self):
        display = Gdk.Display.get_default()
        css = Gtk.CssProvider()
        css.load_from_string(CSS + companion.CSS)
        Gtk.IconTheme.get_for_display(display).add_search_path(str(companion.ICONS))
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        monitors = display.get_monitors()
        sizes = [m.get_geometry() for m in monitors]
        width = min([730] + [m.width - 48 for m in sizes])
        self.launcher_width = width
        self.screen_width = min([m.width for m in sizes] or [width + 48])
        self.limit = min([480] + [int(m.height * .5) for m in sizes])
        self.room = min([1080] + [m.height for m in sizes]) - 96
        self.resize_animation = None
        self.window = companion.LauncherWindow(application=self, title="Hermes Launcher",
            default_width=width, resizable=False, hide_on_close=True,
            width_request=width, height_request=120)
        self.window.connect("notify::is-active", self.focus_changed)
        self.window.connect("hide", self.hidden)
        self.was_active = False
        keys = Gtk.EventControllerKey.new()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.key)
        keys.connect("key-released", self.released)
        self.window.add_controller(keys)
        root = Gtk.Box(orientation=VERTICAL, width_request=width, css_classes=["hermes"])
        self.root = root
        self.fade = None
        self.welcome_rows = []
        self.grow_pending = False
        self.window.set_content(root)
        grip = Gtk.Box(width_request=36, height_request=4, halign=CENTER, css_classes=["grip"])
        self.handle = Gtk.WindowHandle(child=grip, css_classes=["handle"],
                                       tooltip_text="Drag to move · Pin to keep in place")
        root.append(self.handle)
        self.thread = Gtk.Box(orientation=VERTICAL, spacing=14, css_classes=["thread"])
        self.history = scroll(self.thread, self.limit)
        self.adj = self.history.get_vadjustment()
        self.history.connect("notify::visible", lambda h, _: setattr(self, "grow_pending", h.get_visible()))
        self.history.connect("map", self.grow_history)
        self.follow = True
        self.adj.connect("changed", self.scroll_end)
        self.adj.connect("value-changed", self.track_scroll)
        self.heading = Gtk.Box(spacing=8, css_classes=["conversation"])
        self.title_label = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END,
                                     css_classes=["caption-heading", "dim-label"])
        self.heading.append(self.title_label)
        root.append(self.heading)
        overlay = Gtk.Overlay(child=self.history)
        self.jump = Gtk.Button(icon_name="go-down-symbolic", tooltip_text="Jump to latest",
                               css_classes=["circular", "osd"], visible=False, halign=CENTER,
                               valign=END, margin_bottom=10)
        self.jump.connect("clicked", self.jump_latest)
        overlay.add_overlay(self.jump)
        root.append(overlay)
        self.permissions = Gtk.Box(orientation=VERTICAL, spacing=12, css_classes=["permission"])
        root.append(self.permissions)
        self.approvals = {}
        self.line = Gtk.Separator(css_classes=["divider"])
        root.append(self.line)
        self.init_palette(root)
        self.card_host = CardHost(self)
        self.reveal.connect("notify::reveal-child", self.search_title)
        self.reveal.connect("notify::child-revealed", self.search_title)
        self.update_motion()
        self.window.get_settings().connect("notify::gtk-enable-animations", self.update_motion)
        self.root.connect("map", self.animate_open)
        bar = Gtk.Box(spacing=8, css_classes=["composer"])
        root.append(bar)
        self.mark = Gtk.Button(css_classes=["flat", "circular", "pip-button"], valign=CENTER)
        self.caught = self.catch_timer = self.oops_timer = None
        self.slumped = False
        self.window.connect("notify::pip-state", self.draw_pip)
        self.draw_pip()
        self.mark.connect("clicked", lambda *_: self.toggle_menu())
        bar.append(self.mark)
        self.editor = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False,
                                   top_margin=5, bottom_margin=5)
        self.buffer = self.editor.get_buffer()
        self.buffer.connect("changed", self.changed)
        self.buffer.connect("changed", self.perk_pip)
        overlay = Gtk.Overlay(hexpand=True, valign=CENTER)
        entry_scroll = scroll(self.editor, 110)
        entry_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.EXTERNAL)
        overlay.set_child(entry_scroll)
        self.hint = Gtk.Label(xalign=0, can_target=False, ellipsize=Pango.EllipsizeMode.END, css_classes=["hint", "dim-label"])
        overlay.add_overlay(self.hint)
        self.slash = Gtk.Box(spacing=6, halign=END, valign=CENTER, can_target=False,
                             css_classes=["hint", "dim-label"], margin_end=4)
        self.slash.append(keycap("/"))
        self.slash.append(Gtk.Label(label="actions", css_classes=["caption"]))
        overlay.add_overlay(self.slash)
        bar.append(overlay)
        self.button = Gtk.Button(valign=CENTER, css_classes=["circular", "send"], focus_on_click=False)
        self.button.connect("clicked", lambda *_: self.action())
        self.pin_icon = Gtk.ToggleButton(icon_name="view-pin-symbolic", valign=CENTER,
                                         css_classes=["flat", "circular", "pin"],
                                         tooltip_text="Pin window (Ctrl+P)")
        self.pin_icon.connect("toggled", lambda button: self.set_pinned(button.get_active()))
        # Always beside the pin, in the start view and during a chat, so it is easy to find.
        self.expand = Gtk.Button(icon_name="focus-windows-symbolic", valign=CENTER,
                                       tooltip_text="Open in a window (Ctrl+E)", css_classes=["flat", "circular"])
        self.expand.connect("clicked", lambda *_: self.set_app_mode(True))
        bar.append(self.expand)
        bar.append(self.pin_icon)
        bar.append(self.button)
        self.starters = Gtk.Box(spacing=8, homogeneous=True, css_classes=["starters"])
        for title, prompt, icon in (
            ("Explain a concept", "Explain in plain language, with an example: ", "emoji-objects-symbolic"),
            ("Compare options", "Compare these options in a table and recommend one: ", "view-dual-symbolic"),
            ("Plan a task", "Show me the steps to ", "view-list-ordered-symbolic"),
        ):
            content = Gtk.Box(orientation=VERTICAL, spacing=10)
            content.append(Gtk.Image(icon_name=icon, pixel_size=16, halign=Gtk.Align.START))
            content.append(Gtk.Label(label=title, xalign=0, ellipsize=Pango.EllipsizeMode.END))
            button = Gtk.Button(child=content, css_classes=["flat"], tooltip_text=prompt.strip())
            button.connect("clicked", lambda _, draft=prompt: self.fill(draft))
            self.starters.append(button)
        root.append(self.welcome(self.starters))
        self.build_shortcuts()
        root.append(self.welcome(self.shortcuts))
        self.reveal.connect("notify::reveal-child", self.update_welcome)
        self.init_app_mode()
        self.reset()
        for widget in (self.history, self.chips, self.mic):
            widget.connect("notify::visible", self.update_welcome)

    def welcome(self, widget):
        """Wrap a start-view row so it folds away instead of vanishing in one frame."""
        reveal = Gtk.Revealer(child=widget, reveal_child=True,
                              transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
                              transition_duration=WELCOME_MS if self.root.has_css_class("motion") else 0)
        self.welcome_rows.append(reveal)
        return reveal

    def welcome_shown(self, widget):
        return widget.get_parent().get_reveal_child()

    def grow_history(self, *_):
        # The first message opens the thread from nothing, in step with the start view folding away.
        if not self.grow_pending or self.app_mode:
            return
        self.grow_pending = False
        if not self.root.has_css_class("motion"):
            return
        target = self.history.get_max_content_height()
        if self.resize_animation:
            self.resize_animation.skip()
        self.history.set_max_content_height(1)
        update = Adw.CallbackAnimationTarget.new(lambda value: self.history.set_max_content_height(round(value)))
        self.resize_animation = Adw.TimedAnimation.new(self.history, 1, target, WELCOME_MS, update)
        self.resize_animation.set_easing(Adw.Easing.EASE_OUT_CUBIC)
        self.resize_animation.play()

    def build_shortcuts(self):
        def shortcut(action, title):
            content = Gtk.Box(spacing=7)
            content.append(Gtk.Image(icon_name=ICONS[action]))
            content.append(Gtk.Label(label=title))
            button = Gtk.Button(child=content, css_classes=["flat"], tooltip_text=ACTIONS[action])
            button.connect("clicked", lambda *_: self.run_action(action))
            return button

        self.shortcuts = Gtk.Box(spacing=2, css_classes=["shortcuts"])
        actions = Adw.WrapBox(child_spacing=2, hexpand=True)
        for action, title in (("attach", "Attach"), ("clipboard", "Clipboard"),
                              ("screen", "Screenshot")):
            actions.append(shortcut(action, title))
        self.shortcuts.append(actions)
        self.recent = shortcut("history", "Recent chats")
        self.recent.get_child().append(keycap("Ctrl H"))
        self.recent.set_tooltip_text("Resume a conversation (Ctrl+H)")
        self.recent.set_valign(CENTER)
        self.shortcuts.append(self.recent)

    def update_welcome(self, *_):
        empty = not self.buffer.get_char_count()
        start = not (self.history.get_visible() or self.reveal.get_reveal_child()
                     or self.busy or self.recording or self.items)
        shortcuts_rev = self.shortcuts.get_parent()
        if shortcuts_rev.get_reveal_child() != start:
            shortcuts_rev.set_reveal_child(start)
        starters_rev = self.starters.get_parent()
        show_starters = start and empty
        if starters_rev.get_reveal_child() != show_starters:
            starters_rev.set_reveal_child(show_starters)
        show_slash = not start and empty and not self.busy and not self.history.get_visible()
        if self.slash.get_visible() != show_slash:
            self.slash.set_visible(show_slash)
        if start != self.root.has_css_class("starting"):
            (self.root.add_css_class if start else self.root.remove_css_class)("starting")

    def hidden(self, *_):
        if getattr(self, "raising", False):
            return
        self.card_host.stop()
        self.root.remove_css_class("opening")
        self.pending_selection = False
        self.voice_end(True)
        self.was_active = False
        if not self.busy and self.backend.is_unused_warm() and self._idle_warm_timer is None:
            self._idle_warm_timer = GLib.timeout_add_seconds(300, self._release_idle_warm)

    def focus_changed(self, window, *_):
        if window.is_active():
            self.was_active = True
            self.consume_selection()
        elif self.was_active and not self.modal and not (self.card_host.active and self.card_host.active.dialog):
            self.voice_end(True)
            if not self.pinned and not self.app_mode and self.get_setting("dismiss"):
                window.hide()

    def key(self, controller, key, code, mods):
        focus = self.window.get_focus()
        if self.window.get_visible_dialog() or (focus and focus.get_ancestor(Gtk.Popover)):
            return False
        if self.quick_key(key, mods):
            return True
        if key == Gdk.KEY_Escape:
            # Escape dismisses the launcher, but never closes the app window.
            if self.app_mode:
                self.editor.grab_focus()
            else:
                self.window.hide()
        elif (key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and self.editor.has_focus()
              and not mods & Gdk.ModifierType.SHIFT_MASK):
            if not self.busy:
                self.action()
        else:
            return False
        return True

    def search_title(self, drawer, *_):
        # The Shell extension anchors the composer while results change height.
        searching = drawer.get_reveal_child() or drawer.get_child_revealed()
        if getattr(self, "app_mode", False):
            self.window.set_title("Hermes")
        else:
            self.window.set_title("Quick actions — Hermes Launcher" if searching else "Hermes Launcher")

    def set_title(self, title):
        self.title_label.set_label(" ".join(title.split())[:120])
        self.app_title.set_title(self.title_label.get_label())
        self.heading.set_visible(not self.app_mode)
        self.follow = True
        self.resize_thread()

    def resize_thread(self):
        if getattr(self, "app_mode", False):
            # The app window's thread simply fills the space above the composer.
            self.panel.set_max_content_height(min(320, self.room // 3))
            return
        # Keep room for the composer, even with a permission or palette open.
        width = self.root.get_width() or self.root.get_size_request()[0]
        extras = sum(widget.measure(VERTICAL, width).natural for widget in
                     (self.chips, self.note, self.suggestions) if widget.get_visible())
        available = self.room - extras
        target = min(self.limit, available - 170)
        if self.approvals or self.reveal.get_reveal_child():
            self.panel.set_max_content_height(max(80, min(270, available - 290)))
            target = min(self.limit // 2, available - 480)
        target = max(80, target)
        if self.resize_animation:
            if self.resize_animation.get_value_to() == target:
                return
            if self.resize_animation.get_state() == Adw.AnimationState.PLAYING:
                self.resize_animation.pause()
            self.resize_animation = None
        current = self.history.get_max_content_height()
        if target == current:
            return
        if not self.history.get_mapped() or not self.root.has_css_class("motion"):
            self.history.set_max_content_height(target)
            return
        update = Adw.CallbackAnimationTarget.new(lambda value: self.history.set_max_content_height(round(value)))
        self.resize_animation = Adw.TimedAnimation.new(self.history, current, target, 170, update)
        self.resize_animation.set_easing(Adw.Easing.EASE_OUT_CUBIC)
        self.resize_animation.play()

    def reset(self):
        self.card_host.stop()
        if self.frame is not None:
            GLib.source_remove(self.frame)
            self.frame = None
        self._answer_chunks.clear()
        self._turn_chunks.clear()
        self._replay_role = None
        self._replay_chunks.clear()
        self._button_state = None
        # Reset only conversation state. The window owns its mode across session loads.
        self.saved_draft = None
        self.sent = ""
        self.sent_items = []
        self.latest_actions = None
        self.latest_paste = None
        self.heading.hide()
        self.title_label.set_label("")
        self.app_title.set_title("New chat")
        self.chat_items = []
        self.jump.hide()
        self.history.hide()
        self.generation += 1
        self.busy = False
        self.voice_end(True)
        self.show_rows([])
        self.backend.new_session()
        self.items.clear()
        self.draw_chips()
        self.last_answer = ""
        self.notice("")
        while child := self.thread.get_first_child():
            self.thread.remove(child)
        self.approvals = {}
        self.failed = self.answer_ready = False
        self.slump(False)
        self.catch_context()
        self.permissions.hide()
        self.tools = {}
        self.response = None
        self.update_divider()
        self.hint.set_label(random.choice(GREETINGS))
        self.buffer.set_text("")
        self.changed()
        self.draw_context()
        self.editor.grab_focus()

    def changed(self, *_):
        self.refresh()
        self.update_welcome()
        empty = self.buffer.get_char_count() == 0
        if self.hint.get_visible() != empty:
            self.hint.set_visible(empty)
        state = (self.busy, empty, self.reveal.get_reveal_child())
        if state != self._button_state:
            self._button_state = state
            self.button.set_sensitive(self.busy or not empty)
            self.button.set_icon_name("media-playback-stop-symbolic" if self.busy else "go-up-symbolic")
            self.button.set_tooltip_text("Stop (Ctrl+.)" if self.busy else "Send (Enter)")
            if self.busy:
                self.button.remove_css_class("suggested-action")
                self.button.add_css_class("busy")
            elif empty:
                self.button.remove_css_class("suggested-action")
                self.button.remove_css_class("busy")
            else:
                self.button.remove_css_class("busy")
                self.button.add_css_class("suggested-action")

        self.palette_button()
        self.update_suggestions()

    def update_divider(self):
        self.line.set_visible(not getattr(self, "app_mode", False) and (
            self.history.get_visible() or self.reveal.get_reveal_child() or bool(self.approvals)))

    def track_scroll(self, adj):
        self.follow = adj.get_upper() - adj.get_page_size() - adj.get_value() < 24
        self.jump.set_visible(not self.follow and self.history.get_visible())

    def jump_latest(self, *_):
        self.follow = True
        self.jump.hide()
        self.scroll_end()
        self.editor.grab_focus()

    def scroll_end(self, *_):
        if self.follow:
            self.adj.set_value(max(0, self.adj.get_upper() - self.adj.get_page_size()))

    def stop(self):
        if self.busy:
            self.failed = True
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
        if self.reveal.get_reveal_child():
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
        if not self.backend.used:
            self.sessions = None
            self.index.close()
        self.show_rows([])
        self.notice("")
        self.last_answer = ""
        self._answer_chunks.clear()
        self._turn_chunks.clear()
        self.follow = True
        self.busy = True
        if self.latest_actions:
            self.latest_actions.hide()
        if not self.backend.used:
            self.set_title(text)
        self.sent = text
        self.response = None
        self.tools = {}
        self.history.show()
        self.sent_items = self.items[:]
        self.chat_items.extend(item for item in self.sent_items if item not in self.chat_items)
        self.items.clear()
        self.draw_chips()
        self.thread.append(self.bubble(text, [name for name, _ in self.sent_items]))
        self.start_progress("Thinking…" if self.backend.session else "Connecting to Hermes…")
        self.update_divider()
        self.buffer.set_text("")
        self.hint.set_label("Ask a follow-up…")
        self.editor.grab_focus()
        prompt = text
        if not text.startswith("/") and self.get_setting("visuals"):
            prompt += VISUAL_HINT
            if self.card_host.advertised():
                prompt += CARD_HINT
        self.backend.submit(prompt, [item for _, item in self.sent_items])

    def bubble(self, text, names=()):
        box = Gtk.Box(orientation=VERTICAL, spacing=3, halign=END, css_classes=["question", "arrive"])
        if names:
            files = Gtk.Box(spacing=5, css_classes=["question-files"])
            files.append(Gtk.Image(icon_name="mail-attachment-symbolic", pixel_size=12))
            files.append(Gtk.Label(label=" · ".join(names), ellipsize=Pango.EllipsizeMode.END,
                                   max_width_chars=44, xalign=0))
            box.append(files)
        message = label(text)
        message.set_max_width_chars(48)
        box.append(message)
        return box

    def start_progress(self, text):
        self.progress = Gtk.Box(spacing=10, css_classes=["arrive"])
        self.failed = self.answer_ready = False
        self.slump(False)
        self.catch_context()
        self.status = Gtk.Label(label=text, css_classes=["dim-label", "status"])
        self.progress.append(self.status)
        self.thread.append(self.progress)

    def reuse_prompt(self, retry, confirmed=False):
        if self.busy or self.recording or self.reveal.get_reveal_child():
            self.notice("Finish the current action first.")
            return
        if (self.input() or self.items) and (self.input() != self.sent or self.items != self.sent_items):
            self.notice("Clear your draft and attachments to reuse the last prompt.")
            return
        if retry and self.tools and not confirmed:
            confirm = Adw.AlertDialog(heading="Send this prompt again?",
                                      body="Hermes may repeat actions it already performed.")
            confirm.add_response("cancel", "Cancel")
            confirm.add_response("retry", "Retry")
            confirm.set_default_response("cancel")
            confirm.set_close_response("cancel")
            confirm.connect("response", lambda _, response: self.reuse_prompt(True, True)
                            if response == "retry" else None)
            self.open_modal(confirm)
            confirm.connect("closed", lambda *_: self.dialog_closed(confirm))
            confirm.present(self.window)
            return
        self.items = self.sent_items[:]
        self.draw_chips()
        self.fill(self.sent)
        if retry:
            self.submit_prompt()

    def answer_actions(self):
        text = self.last_answer
        bar = Gtk.Box(spacing=4, css_classes=["answer-actions", "arrive"])
        if text.strip():
            bar.append(self.copy_button(text))
        self.latest_actions = Gtk.Box(spacing=4)
        if text.strip():
            self.latest_actions.append(self.paste_button(text))
        if self.sent:
            for retry, title, tip in [(False, "Edit prompt", "Bring the last prompt back to the editor"),
                                      (True, "Retry", "Send the last prompt and attachments again")]:
                btn = Gtk.Button(label=title, css_classes=["flat"], tooltip_text=tip, focus_on_click=False)
                btn.connect("clicked", lambda _, repeat=retry: self.reuse_prompt(repeat))
                self.latest_actions.append(btn)
        if self.latest_actions.get_first_child():
            bar.append(self.latest_actions)
            self.thread.append(bar)

    def copy_button(self, text):
        copy = Gtk.Button(css_classes=["flat"], tooltip_text="Copy answer", focus_on_click=False)
        content = Gtk.Box(spacing=6)
        icon = Gtk.Image(icon_name="edit-copy-symbolic", pixel_size=14)
        caption = Gtk.Label(label="Copy")
        content.append(icon)
        content.append(caption)
        copy.set_child(content)

        timer = [None]

        def restore():
            timer[0] = None
            icon.set_from_icon_name("edit-copy-symbolic")
            caption.set_label("Copy")
            copy.remove_css_class("done")
            return False

        def copied(*_):
            self.window.get_clipboard().set(text)
            icon.set_from_icon_name("object-select-symbolic")
            caption.set_label("Copied")
            copy.add_css_class("done")
            if timer[0] is not None:
                GLib.source_remove(timer[0])
            timer[0] = GLib.timeout_add(1400, restore)
            self.editor.grab_focus()
        copy.connect("clicked", copied)
        return copy

    def add(self, child):
        self.thread.insert_child_after(child, self.progress.get_prev_sibling())

    def _flush_answer(self):
        if self._answer_chunks:
            self.answer += "".join(self._answer_chunks)
            self._answer_chunks.clear()
        if self._turn_chunks:
            self.last_answer += "".join(self._turn_chunks)
            self._turn_chunks.clear()

    def _flush_replay(self):
        if self._replay_role is None:
            return
        role, text = self._replay_role, "".join(self._replay_chunks)
        self._replay_role = None
        self._replay_chunks.clear()
        if not text:
            return
        if role == "user_message_chunk":
            message = self.bubble(text.removesuffix(CARD_HINT).removesuffix(LEGACY_HINT).removesuffix(VISUAL_HINT))
        else:
            message = self.answer_view(text, replay=True)
            self.last_answer = text
        self.add(message)

    def render_answer(self):
        self.frame = None
        self._flush_answer()
        if self.response is not None:
            self.response.render(self.answer, streaming=True)
        return False

    def event(self, kind, value):
        if kind != "replay" and self._replay_role is not None:
            self._flush_replay()
        if kind != "text":
            if self.frame is not None:
                GLib.source_remove(self.frame)
                self.render_answer()
            else:
                self._flush_answer()
        if kind in ("tool", "done", "error") and self.response is not None:
            self.response.render(self.answer, completed=(kind == "done" and not value
                and self.backend.turn_complete and self.card_host.advertised()))
        if kind == "replay":
            role, text = value
            if role != self._replay_role:
                self._flush_replay()
                self._replay_role = role
            if text:
                self._replay_chunks.append(text)
        elif kind == "offline":
            self.update_pip()
            self.thread.append(label(value, "dim-label", "arrive"))
            self.hint.set_label("Start a new conversation…")
        elif kind == "ready":
            if self.busy:
                self.status.set_label(random.choice(WORKING))
            self.hint.set_tooltip_text(value)
        elif kind == "text" and value:
            if self.response is None:
                self.response = self.answer_view()
                self.answer = ""
                self._answer_chunks.clear()
                self.add(self.response)
            self._answer_chunks.append(value)
            self._turn_chunks.append(value)
            if self.frame is None:
                size = len(self.answer)
                delay = 40 if size < 3000 else (80 if size < 12000 else 120)
                self.frame = GLib.timeout_add(delay, self.render_answer)
            if self.status.get_label() != "Writing…":
                self.status.set_label("Writing…")
        elif kind == "tool":
            if value.get("status") == "failed":
                self.failed = True
                self.update_pip()
            self.update_tool(value)
        elif kind == "approval":
            ident, call = value
            self.approvals[ident] = call
            self.show_permission()
            self.inform("Hermes needs your approval", self.window.pip_state)
        elif kind in ("done", "error"):
            if kind == "error" or value == "Stopped.":
                self.failed = self.failed or not self.backend.unavailable
            self.answer_ready = kind == "done" and not self.failed and not self.window.get_visible()
            self.busy = False
            self.slumped = self.failed
            self.approvals.clear()
            self.show_permission()
            self.slump(self.failed)
            title = "Hermes encountered an error" if kind == "error" else "Hermes finished"
            if self.failed and kind == "done":
                title = "Hermes stopped" if value == "Stopped." else "A Hermes tool failed"
            self.inform(title, "oops" if self.failed else "asleep" if kind == "error" else "done")
            self.thread.remove(self.progress)
            if value:
                self.thread.append(label(value, "failure" if kind == "error" else "dim-label", "arrive"))
            if kind == "error":
                self.hint.set_label("Start a new conversation…")
            self.answer_actions()
            if kind == "error" and self.sent and not self.buffer.get_char_count() and not self.items:
                self.reuse_prompt(False)
            self.changed()
            self.draw_context()
            self.touch_session()

    def show_permission(self):
        self.update_pip()
        while child := self.permissions.get_first_child():
            self.permissions.remove(child)
        self.permissions.set_visible(bool(self.approvals))
        self.resize_thread()
        self.update_divider()
        if not self.approvals:
            return
        ident, call = next(iter(self.approvals.items()))
        head = Gtk.Box(spacing=10)
        # Pip already shows the attention mood in the composer, so the card uses the plain warning icon.
        head.append(Gtk.Image(icon_name="dialog-warning-symbolic", pixel_size=20, valign=CENTER,
                              css_classes=["warning-icon"]))
        titles = Gtk.Box(orientation=VERTICAL, valign=CENTER)
        titles.append(Gtk.Label(label="Allow this action?", xalign=0, css_classes=["heading"]))
        name = call.get("title")
        if name:
            titles.append(Gtk.Label(label=name, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                    css_classes=["caption", "dim-label"]))
        head.append(titles)
        if len(self.approvals) > 1:
            head.append(Gtk.Label(label=f"1 of {len(self.approvals)}", hexpand=True, halign=END,
                                  css_classes=["caption", "dim-label"]))
        self.permissions.append(head)
        details = tool_text(call) or call.get("title", "Tool request")
        code = label(details, "monospace", "caption")
        self.permissions.append(Gtk.Frame(child=scroll(code, 120), css_classes=["code", "flat"]))
        buttons = Gtk.Box(halign=END, spacing=8)
        for allow, text, style in [(False, "Deny", []), (True, "Allow once", ["suggested-action"])]:
            btn = Gtk.Button(label=text, css_classes=style)
            btn.connect("clicked", self.decide, ident, allow)
            buttons.append(btn)
        self.permissions.append(buttons)

    def decide(self, button, ident, allow):
        self.backend.decide(ident, allow)
        self.approvals.pop(ident, None)
        self.show_permission()
        self.editor.grab_focus()

    def do_shutdown(self):
        if self._idle_warm_timer is not None:
            GLib.source_remove(self._idle_warm_timer)
            self._idle_warm_timer = None
        if self.window:
            self.card_host.stop()
            self.voice_end(True, sync=True)
            if self.app_mode:
                self.save_app_size()
            self.index.close()
        self.backend.close()
        Adw.Application.do_shutdown(self)


if __name__ == "__main__":
    app = Launcher()
    sys.exit(app.run(sys.argv))
