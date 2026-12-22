#!/usr/bin/python3
import difflib
import os
import sqlite3
import sys
from pathlib import Path

if __name__ == "__main__" and sys.argv[1:2] == ["--doctor"]:
    from .doctor import main as _doctor_main
    sys.exit(_doctor_main(sys.argv[2:]))

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk, Gdk, Gio, GLib, Pango

from .onboarding import Onboarding
from .mcp_bridge import Bridge, strip_hint
from .activity import describe, tool_command, tool_paths
from .answers import (AnswerView, CopyButton, SelectableLabel, SelectionManager, ToolRun, Visual, VISUAL_HINT,
                      Answers, strip_visual_hint, tool_diffs, tool_text)
from .backend import TIMED_OUT, Hermes
from .interactive import CARD_HINT, LEGACY_HINT, CardHost
from . import companion
from .const import COMPACT_MIN_HEIGHT, LEGACY_CONFIG_DIR, SETTINGS_FILE
from .agents import PROVIDER_PREFIX, driver_name
from . import desktops
from .appmode import TIGHTEN_BELOW, AppMode, recenter
from .settings import Settings, settings_path
from .shell import kill_all, strip_shell_output
from .shell_ui import SHELL_CSS, Shell
from .shortcuts import CAPTURES, action_tip, configured, global_bindings, gnome_bindings
from .desktop import Desktop, home_path, keycap
from .palette import Palette, ACTIONS, ICONS, SEARCH, HERMES_COMMANDS, UNTITLED
from .spaces import (
    detect_space_change,
    effective_cwd,
    get_space,
    snapshot_scratch,
    space_prompt_context,
    strip_space_hint,
    write_readme,
)
from .sidebar import Sidebar
from .spaces_ui import SpacesUI
from .subagents_ui import Subagents
from .tabs import ChatEditor, Tabs, bound, in_front, install, next_generation
from .workspace_tracking import workspace_prompt

CSS = """
/* Colours come from libadwaita's named colours, so light, dark and the app themes all work.
   Text sizes follow its type scale (.caption 82%, .title-4 118%, .title-2 136%); the draft
   keeps the platform body size. Three radii: 6 keycap, 8 control, 12 card. */

/* Composer: the draft on top, a quiet toolbar underneath */
.motion .pip-button:active { transform: scale(0.9); }
.composer { padding: 10px 12px 10px 12px; }
.composer-tools { min-height: 34px; }
.quiet { min-width: 32px; min-height: 32px; padding: 0; border-radius: 8px; }
.quiet:not(:hover):not(:focus-visible):not(:checked) { opacity: var(--dim-opacity); }
.mic-button.recording { color: var(--accent-color); }
.dropping { box-shadow: inset 0 0 0 2px var(--accent-color); }
.composer textview, .composer text { background: transparent; }
.motion .composer { transition: padding 240ms ease-out; }
/* A one-line draft must not inherit the scrollbar's minimum height, or the cursor rides above the
   placeholder. The slider still shows once a long draft scrolls. */
.composer scrollbar.vertical slider, .well scrollbar.vertical slider { min-height: 12px; }
/* The keycap is taller than a line of text; it must not push the placeholder off the cursor. */
.slash-hint { margin-top: -5px; margin-bottom: -5px; }
.agent-pill, .space-pill { min-height: 30px; padding: 0 8px 0 10px; border-radius: 99px; }
.agent-pill image { opacity: var(--dim-opacity); }
.agent-pill image.agent-icon, .agent-icon { opacity: 1; }
.space-pill { box-shadow: inset 0 0 0 1px var(--border-color); margin-right: 2px; }
.space-pill.set { color: var(--accent-color); box-shadow: inset 0 0 0 1px var(--accent-color); }
.agent-popover > contents { padding: 6px 6px 4px 6px; }
.agent-popover list { background: none; }
.agent-popover row { border-radius: 8px; min-height: 34px; padding: 0 8px; }
.model-list > viewport > list { background: none; box-shadow: none; border-radius: 0; }
.agent-popover .check, .agent-picker .check { color: var(--accent-color); }
.agent-popover .empty { margin: 2px 8px 6px 8px; }
.agent-popover .footer { margin-top: 6px; padding-top: 4px; border-top: 1px solid var(--border-color); }
.agent-popover .footer button { font-weight: normal; }
.agent-popover .section { margin: 8px 8px 4px 8px; }
.agent-picker, .agent-picker-surface { background-color: var(--dialog-bg-color, var(--window-bg-color));
                                       border-radius: 12px; }
.pip-button { min-width: 34px; min-height: 34px; padding: 0; border-radius: 17px; background: none; }
.pip-button.attention { background: color-mix(in srgb, var(--warning-color) 20%, transparent); }
.pip-button.oops { background: color-mix(in srgb, var(--error-color) 12%, transparent); }
.divider { background: var(--border-color); }
.send { min-width: 34px; min-height: 34px; padding: 0; margin-left: 2px; }
.motion .send { transition: background-color 160ms ease-out, color 160ms ease-out; }
.send.busy { color: var(--error-color); }

/* Thread */
.conversation { padding: 6px 20px 6px 20px; }
.conversation button { min-width: 32px; min-height: 32px; padding: 0; }
.thread { padding: 8px 20px 16px 20px; }
/* One card for everything that sits on the page: libadwaita's fill and shadow, no outline. */
.question, .visual, .attachment-chip, .permission, .app .composer {
    background-color: var(--card-bg-color); border-radius: 12px;
    box-shadow: 0 0 0 1px rgb(0 0 6 / 3%), 0 1px 3px 1px rgb(0 0 6 / 7%), 0 2px 6px 2px rgb(0 0 6 / 3%); }
/* One sunken surface for everything monospace: code, commands, output and diffs. */
.well { background-color: var(--shade-color); border-radius: 8px; }
.question { padding: 10px 14px; }
.answer { line-height: 140%; }
.answer-view > .md-h1:first-child, .answer-view > .md-h2:first-child,
.answer-view > .md-h3:first-child, .answer-view > .md-h4:first-child,
.answer-view > .md-h5:first-child, .answer-view > .md-h6:first-child { margin-top: 0; }
.md-h1, .md-h2, .md-h3, .md-h4, .md-h5, .md-h6 { font-weight: 700; line-height: 130%; margin-top: 10px; }
.md-h1 { font-size: 136%; }
.md-h2 { font-size: 118%; }
.md-h5, .md-h6 { font-weight: 600; }
.md-list { margin: 2px 0; }
.md-marker { min-width: 14px; line-height: 140%; font-variant-numeric: tabular-nums; opacity: 0.78; }
.md-marker-task { opacity: 0.9; }
.answer-actions { margin: -4px 0 0 -8px; }  /* The first icon lines up with the answer's text. */
button.done { color: var(--success-color); }
.progress { padding: 2px 0; }
.progress image { opacity: .7; }
.jump.pill { padding: 0 14px; min-height: 32px; }
.undo { padding: 2px 14px 2px 20px; }
.undo button { min-height: 28px; padding: 0 10px; border-radius: 8px; }
/* Agent activity: a quiet line, opening to a list of actions */
.activity title { min-height: 32px; margin: -4px 0 -4px -6px; padding: 0 10px 0 6px; border-radius: 8px; }
.activity title:hover { background: color-mix(in srgb, currentColor 7%, transparent); }
.activity title > expander { opacity: var(--dim-opacity); }
.activity-line { margin-left: 6px; }
.activity-body { padding-top: 6px; }
.subagent-card { padding: 12px; }
.subagent-card > button { margin: 0 0 -4px -10px; }
.subagent-note { padding: 12px; }
.activity-list row.action { min-height: 0; }
.activity-list row.action row.header, .activity-list row.action row.header box.header { min-height: 44px; }
.tool-content { padding: 10px 12px; }
.tool-content.solo { padding: 0; }
.tool-content > * + * { margin-top: 8px; }
.tool-command, .tool-output { padding: 10px 12px; }
.tool-command-prefix { opacity: var(--dim-opacity); }
.tool-diff-head { padding: 8px 12px 2px 12px; }
.tool-diff-body { padding: 4px 0 8px 0; }
.tool-footer { padding: 0 0 0 2px; }
.diff-line { padding: 0 12px; }
.diff-more { padding: 4px 12px 8px 12px; }
.diff-more-inline { opacity: .8; }
.diff-add { background: color-mix(in srgb, var(--success-color) 12%, transparent); }
.diff-del { background: color-mix(in srgb, var(--error-color) 14%, transparent); }
.diff-hunk .diff-text { color: var(--accent-color); }
.visual { padding: 14px 16px; }
.visual .cell { padding: 7px 9px; border-bottom: 1px solid var(--border-color); }
.visual .node { color: var(--accent-color); box-shadow: inset 0 0 0 1px var(--accent-color);
    min-width: 26px; min-height: 26px; border-radius: 13px; font-weight: 600; }
.visual progressbar trough, .visual progressbar progress { min-height: 10px; border-radius: 5px; }
.reply-table { margin: 2px 0; }
.math { margin: 2px 0; }
.math-source { font-family: monospace; font-size: 90%; }
.reply-table > .visual-actions { margin: -4px 0 -8px 0; }  /* No wider a gap than between paragraphs. */
.reply-table .cell { padding: 5px 10px; line-height: 140%;
                     border-bottom: 1px solid var(--border-color); }
.reply-table .cell.heading { font-weight: 600;
                             background: color-mix(in srgb, var(--window-fg-color) 6%, transparent); }
.reply-table .cell.heading.col-first { border-top-left-radius: 7px; }
.reply-table .cell.heading.col-last { border-top-right-radius: 7px; }
.reply-table .cell.row-last { border-bottom-color: transparent; }
.code { border-radius: 12px; padding: 0; }
.code-header { padding: 4px 4px 0 14px; }
.code-body { padding: 4px 14px 12px 14px; line-height: 140%; }
.md-rule { margin: 4px 0; background: var(--border-color); }
.md-quote { padding: 1px 0 1px 12px;
            border-left: 2px solid color-mix(in srgb, var(--window-fg-color) 35%, transparent); }
.md-alert { padding: 8px 12px; border-left: 3px solid var(--accent-color);
            background: color-mix(in srgb, var(--card-bg-color) 65%, transparent);
            border-radius: 0 8px 8px 0; }
.md-alert-title { font-weight: 700; }
.md-alert-note .md-alert-title { color: var(--accent-color); }
.md-alert-tip { border-left-color: var(--success-color); }
.md-alert-tip .md-alert-title { color: var(--success-color); }
.md-alert-important { border-left-color: color-mix(in srgb, var(--window-fg-color) 50%, var(--purple-3)); }
.md-alert-warning { border-left-color: var(--warning-color); }
.md-alert-warning .md-alert-title { color: var(--warning-color); }
.md-alert-caution { border-left-color: var(--error-color); }
.md-alert-caution .md-alert-title { color: var(--error-color); }

/* Permission request: pinned above the composer, so it cannot scroll away */
.permission { margin: 0 20px 12px 20px; padding: 14px; }
.permission-detail { padding: 10px 12px; }

/* Palette */
.palette list { background: transparent; }
.palette row { border-radius: 10px; margin: 1px 8px; }
/* Selection is the neutral fill the sidebar uses; blue is kept for the one suggested action. */
.palette row:selected { background-color: color-mix(in srgb, currentColor 10%, transparent); color: inherit; }
.palette row:selected .row-icon { opacity: 1; }
.palette .row-icon { opacity: 0.75; }
.palette .row-title { font-weight: 600; }
.palette-footer { padding: 8px 20px; margin-top: 6px; border-top: 1px solid var(--border-color); }
.note { padding: 2px 0; }

/* Attachments and suggestions */
.attachment-chip { font-weight: normal; padding: 3px; min-height: 48px; }
.attachment-chip.attachment-blob { min-height: 64px; }
.attachment-open { padding: 0; min-height: 0; border-radius: 10px; }
.attachment-card { padding: 3px 4px 3px 2px; }
.chips-scroll { background: none; }
.chips-scroll scrollbar.vertical slider { min-height: 12px; }
.attachment-thumb { border-radius: 8px; background: color-mix(in srgb, var(--card-fg-color) 8%, transparent); }
.attachment-fallback { opacity: var(--dim-opacity); }
.attachment-title { font-weight: 600; }
.attachment-preview { opacity: .8; }
.attachment-chip .chip-close { opacity: 0.55; min-width: 26px; min-height: 26px; padding: 0;
                               border-radius: 99px; }
.attachment-chip .chip-close:hover { opacity: 1; color: var(--error-color); }
.preview-picture { border-radius: 8px; }
.suggestion { border-radius: 8px; padding: 0 12px; min-height: 30px; }

/* App window: a reading column with a floating composer */
.app .thread { padding: 18px 24px 24px 24px; }
.app .composer { margin: 0 24px 18px 24px; padding: 8px 10px; }
/* In line with the composer's card: 12px of their own margin, and the rest here. */
.app .chips-scroll { margin: 0 10px 0 12px; }
.app .suggestions { margin: 0 12px 8px 12px; }
.app .permission { margin: 0 24px 12px 24px; }
.side-heading { margin: 14px 6px 4px 6px; }
/* Sidebar: libadwaita's 6px gutter (header buttons, row inset) with 12px headings */
.agent-filter { margin: 0 6px 6px 6px; }
.agent-filter > button { padding: 0 6px; min-height: 32px; font-weight: normal; }
.chat-popover > contents { padding: 6px; }
.chat-popover .chat-results { background: none; }
/* Search dialog, after Builder's: a large frameless field over the results. The entry keeps
   libadwaita's focus outline so keyboard focus stays visible. */
.search-dialog-top { padding: 8px 12px 8px 16px; }
.search-dialog-entry { background: none; box-shadow: none; min-height: 44px; font-size: 118%; }
.search-dialog-entry > image:first-child { -gtk-icon-size: 22px; margin-right: 8px; }
.search-dialog .chat-results { background: none; padding: 6px; }
.chat-popover .check { color: var(--accent-color); }
.popover-heading { margin: 6px 8px 4px 8px; }
.more-row { min-height: 0; padding-top: 4px; padding-bottom: 4px; }
.chat-day { margin: 12px 12px 4px 12px; }
.chats { padding-bottom: 12px; }
.chat-row { padding-top: 6px; padding-bottom: 6px; }
.chat-count { padding: 8px 12px 12px 12px; }
.context { padding: 4px 14px 18px 14px; }
.context row { min-height: 48px; }

/* Empty chat: Pip, a question and a few starting points */
.empty-chat { padding: 24px; }
.empty-chat .pip-stage { padding: 0 40px; }
.empty-chat .pip-hero { min-width: 132px; min-height: 132px; padding: 0; border-radius: 66px; background: none; }
.empty-chat .pip-shadow { min-width: 72px; min-height: 9px; margin-top: -4px; border-radius: 50%;
                          background: color-mix(in srgb, var(--window-fg-color) 12%, transparent); }
.empty-chat .sparkle { color: var(--accent-color); font-size: 150%; }
.empty-chat .sparkle-1 { font-size: 100%; }
.empty-chat .sparkle-2 { font-size: 75%; color: color-mix(in srgb, var(--window-fg-color) 45%, transparent); }
.motion .empty-chat .pip-hero { animation: float 3600ms ease-in-out infinite; }
.motion .empty-chat .pip-shadow { animation: shadow 3600ms ease-in-out infinite; }
.motion .empty-chat .sparkle { animation: twinkle 2600ms ease-in-out infinite; }
.motion .empty-chat .sparkle-1 { animation-delay: 900ms; }
.motion .empty-chat .sparkle-2 { animation-delay: 1700ms; }
@keyframes float { 0%, 100% { transform: none; } 50% { transform: translateY(-8px); } }
@keyframes shadow { 0%, 100% { transform: none; opacity: 1; } 50% { transform: scale(0.8, 0.7); opacity: 0.6; } }
@keyframes twinkle {
    0%, 100% { opacity: 0.25; transform: scale(0.6); }
    50% { opacity: 1; transform: scale(1.1) rotate(25deg); }
}

/* Spaces: Topics sidebar, breadcrumb, filing badge, and README layers */
.open-chat-card { padding: 6px; }
.open-chat-card.current { outline: 2px solid var(--accent-bg-color); outline-offset: -2px; }
.open-chat { padding: 6px 8px; font-weight: normal; }
tabbar tab.needs-attention label { font-weight: bold; }
.topic-section { margin: 14px 12px 2px 12px; }
.topic-header { margin: 6px 6px 0 6px; }
.topic-header-btn { padding: 0 6px; min-height: 32px; border-radius: 6px; font-weight: normal; }
.topic-header .topic-name { font-weight: 600; }
.topic-add { min-width: 28px; min-height: 28px; padding: 0; border-radius: 6px; }
.topic-add:not(:hover):not(:focus-visible) { opacity: var(--dim-opacity); }
.topic-chat-row { padding-left: 6px; }
row.collapsed-anchor { min-height: 0; padding: 0; margin: 0; }
/* A chat's move is a quiet line, like the agent's own activity. */
.filed > image, .filed > label { opacity: var(--dim-opacity); }
.filed-act { min-height: 28px; padding: 0 8px; }
.readme-view.editing { box-shadow: inset 0 0 0 1px var(--accent-color); }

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
INSTRUCTIONS = "\n\n[Standing instructions from the user's Gnopilot settings:\n"
VERTICAL = Gtk.Orientation.VERTICAL
CENTER = Gtk.Align.CENTER
END = Gtk.Align.END
PLACEHOLDER = "Ask anything…"
# One status line, derived from what the agent is actually doing. (text, icon)
PHASES = {
    "connecting": ("Connecting to agent…", "network-transmit-receive-symbolic"),
    "waiting": ("Waiting for agent…", "content-loading-symbolic"),
    "thinking": ("Thinking…", "content-loading-symbolic"),
    "writing": ("Writing…", "document-edit-symbolic"),
    "tool": ("{}…", "applications-utilities-symbolic"),
    "approval": ("Waiting for your permission", "dialog-warning-symbolic"),
    "stopping": ("Stopping…", "process-stop-symbolic"),
    "restoring": ("Restoring conversation…", "document-open-recent-symbolic"),
}
PHASE_TEXT = {text: phase for phase, (text, _) in PHASES.items() if "{}" not in text}
ESCAPE_SECONDS = 4
ESCAPE_NOTICE = "Permission request waiting — press Esc again to hide."
OOPS_SECONDS = 5
WELCOME_MS = 240


def label(text="", *styles):
    return SelectableLabel(label=text, selectable=True, wrap=True, xalign=0,
                           wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=list(styles))


def icon_button(icon, tooltip, clicked):
    """A quiet icon button for things the user can do to a message."""
    button = Gtk.Button(icon_name=icon, tooltip_text=tooltip, css_classes=["flat", "quiet"],
                        focus_on_click=False, valign=CENTER)
    button.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
    button.connect("clicked", clicked)
    return button


def scroll(child, limit):
    return Gtk.ScrolledWindow(child=child, propagate_natural_height=True,
                              max_content_height=limit, hscrollbar_policy=Gtk.PolicyType.NEVER)


def instructions_hint(text):
    """Custom instructions for agents that take no system prompt: sent once, with the first message."""
    return f"{INSTRUCTIONS}{text}]"


def permission_detail(call):
    """Exactly what will happen: the command, the change, or the raw request."""
    if command := tool_command(call):
        return command
    changes = []
    entries = [entry for entry in tool_diffs(call) if entry["new"] is not None]
    for entry in entries:
        lines = list(difflib.unified_diff(entry["old"].splitlines(), entry["new"].splitlines(), lineterm=""))[2:]
        if len(entries) > 1:
            changes.append(entry["path"])
        # The question names the file; the line markers only help when changes are far apart.
        changes += lines[1:] if sum(line.startswith("@@") for line in lines) == 1 else lines
    text = "\n".join(changes) or (tool_text(call) or "").strip()
    return "" if text == str(call.get("title") or "").strip() else text


def strip_instructions(text):
    head, found, _ = text.rpartition(INSTRUCTIONS)
    return head if found else text


class Launcher(Adw.Application, Shell, Desktop, Palette, Answers, AppMode, Sidebar, Onboarding, SpacesUI, Tabs,
               Subagents):
    def __init__(self):
        super().__init__(application_id="io.github.Gnopilot", flags=Gio.ApplicationFlags.HANDLES_OPEN)
        self.initial_request = None
        self.install_launch_options()
        self.init_chats()
        self._idle_warm_timer = None
        self.pending_selection = False
        self.screenshot_pending = False
        self.window = None
        self.welcome = None
        self.features = frozenset()  # Desktop.features, filled in when the window is shown.
        self.backend = Hermes(self.event)

    def install_launch_options(self):
        options = [("background", "Start hidden"), ("show", "Show without toggling"),
                   ("welcome", "Show the welcome tour")]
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
        requests = [name for name in ("background", "show", "welcome", *(n for n, _, _ in CAPTURES))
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
            print("Quit Gnopilot with Ctrl+Q and reopen to use capture shortcuts.", file=sys.stderr)
        else:
            self.activate()
        return 0

    def launch_request(self, request):
        if request == "welcome":
            self.show_welcome()
            return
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
        if self.welcome is not None:
            self.welcome.shortcut_pressed()
            return
        if self.needs_welcome():
            self.show_welcome()
            return
        if self.window is None:
            self.build()
        elif self.window.get_visible():
            # Copilot always means "show or hide Hermes". The app window is minimized rather than
            # closed, so its chat and size stay where they are; a later press brings it back.
            if not self.app_mode:
                self.window.hide()
                return
            # Without the launcher there is no toggle key: opening Gnopilot always shows it.
            if self.settings.general.launcher and self.window.is_active() and not self.window.is_suspended():
                self.window.minimize()
                return
        self.present_launcher()

    def load_settings(self):
        """Settings normally load with the window; the welcome needs them before it exists."""
        if not hasattr(self, "settings"):
            self.preferences_path = settings_path()
            self.settings = Settings.load(self.preferences_path)
        return self.settings

    def needs_welcome(self):
        """First run on any desktop. Saved settings, chats or a shortcut mean Gnopilot is set up already."""
        if os.environ.get("GNOPILOT_NO_WELCOME") or self.load_settings().general.welcomed:
            return False
        state = Path(GLib.get_user_state_dir()) / "gnopilot/history-v1.sqlite3"
        legacy = self.preferences_path.parent.parent / LEGACY_CONFIG_DIR / SETTINGS_FILE
        if any(path.exists() for path in (self.preferences_path, legacy, state)):
            return False
        return "toggle" not in global_bindings() and "toggle" not in gnome_bindings()

    def set_launcher(self, on, done=lambda result: None):
        """Turn the compact launcher on or off, with its global shortcut.

        done(desktops.Result) is called once the desktop's shortcuts have changed. The setting stays
        as chosen even if that fails, so the message is worth showing. Returns whether it was saved;
        otherwise it applies to this session, as other settings do.
        """
        self.settings.general.launcher = on
        try:
            self.settings.save(self.preferences_path)
            saved = True
        except OSError:
            saved = False
        if self.window is not None:
            self.sync_fullscreen()  # The chat menu offers the launcher only when there is one.
            self.leave_launcher()

        def changed(result):
            if self.window is not None:
                self.update_tool_tips()
            done(result)
        desktops.rebind(changed) if on else desktops.unbind(changed, remember=True)
        return saved

    def leave_launcher(self):
        """Move to the app window once the launcher is turned off, and not under an open dialog."""
        if (self.window is not None and not self.settings.general.launcher and not self.app_mode
                and not self.modal and self.dialog_visible() is None):
            self.set_app_mode(True)
        return False

    def show_welcome(self):
        self.load_settings()
        if self.welcome is None:
            from .welcome import Welcome
            self.welcome = Welcome(self)
            self.welcome.connect("close-request", self.welcome_closed)
        self.welcome.present()

    def welcome_closed(self, *_):
        # Closing the tour early still counts: it reopens only with --welcome.
        self.welcome = None
        if not self.settings.general.welcomed:
            self.settings.general.welcomed = True
            try:
                self.settings.save(self.preferences_path)
            except OSError:
                pass  # The tour shows again next time; nothing else depends on it.
        return False

    def welcome_finished(self, agent):
        self.welcome_closed()
        if self.window is None:
            self.build()
        if agent:
            self.select_agent(agent)
        self.present_launcher()

    def draw_pip(self, *_):
        state = self.window.pip_state
        label = companion.LABELS[state]
        self.mark.set_child(companion.Pip(state, 24))
        # The round well behind Pip picks up the state's colour, so the mood reads at a glance.
        self.mark.set_css_classes(["flat", "circular", "pip-button", state.removesuffix("-img")])
        self.mark.set_tooltip_text(label + " · Quick actions (/) · Hold Ctrl+Space to dictate")
        self.mark.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                  [label, "Quick actions (/) · Hold Ctrl+Space to dictate"])
        self.draw_hero()

    def update_pip(self):
        if getattr(self, "mic_button", None) is not None:
            self.sync_mic()
        state = companion.status(self.approvals, self.slumped, self.recording, self.busy,
                                 self.caught, self.answer_ready, self.backend.unavailable)
        if in_front(self) and state != self.window.pip_state:
            self.window.pip_state = state

    def catch_context(self, state=None):
        if self.catch_timer:
            GLib.source_remove(self.catch_timer)
        self.caught = state
        self.catch_timer = GLib.timeout_add(1500, bound(self, self.release_context)) if state else None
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
            self.oops_timer = GLib.timeout_add_seconds(OOPS_SECONDS, bound(self, self.recover))
        self.update_pip()

    def recover(self):
        self.oops_timer = None
        self.slumped = False
        self.update_pip()
        return False

    def perk_pip(self, *_):
        if self.buffer.get_char_count() and self.window.pip_state == "idle":
            self.mark.get_child().perk()
            self.perk_hero()

    def present_launcher(self):
        """Show the window: the launcher or the app window, whichever is in use."""
        self.leave_launcher()
        self.sync_features()
        if self.window.get_visible() and not self.window.is_active():
            # Wayland won't let a shortcut raise, unminimize, or move an already-mapped window to
            # the focused monitor: the command has no activation token, so present() is ignored.
            # Remapping lets the compositor place it fresh in the center of the focused monitor.
            self.raising = True
            self.window.hide()
            self.raising = False
        if not self.window.get_visible():
            # GTK remembers a minimize across unmapping; clear it so the window maps normally.
            self.window.unminimize()
        if self._idle_warm_timer is not None:
            GLib.source_remove(self._idle_warm_timer)
            self._idle_warm_timer = None
        if not self.busy and not self.local_only:
            self.backend.warm()
        self.answer_ready = False
        if self.slumped and not self.oops_timer:
            self.slump(True)
        self.update_pip()
        self.withdraw_notices()
        self.update_tool_tips()
        self.window.present()
        self.editor.grab_focus()
        if not getattr(self, "app_mode", False):
            def center():
                if self.window and self.window.get_visible() and not getattr(self, "app_mode", False):
                    recenter(self.window, self.launcher_width, max(COMPACT_MIN_HEIGHT, self.window.get_height()))
                return False
            GLib.idle_add(center)
            GLib.timeout_add(40, center)

    def _release_idle_warm(self):
        self._idle_warm_timer = None
        if self.window and not self.window.get_visible():
            for _ in self.each_chat():
                if self.backend.is_unused_warm():
                    self.backend.close()
        return False

    def update_motion(self, *_):
        enabled = (self.settings.appearance.animate and
                   self.window.get_settings().get_property("gtk-enable-animations"))
        for _ in self.each_chat():
            self.sync_motion(enabled)

    def sync_motion(self, enabled):
        if enabled:
            self.root.add_css_class("motion")
        else:
            self.root.remove_css_class("motion")
            if self.fade:
                self.fade.skip()
            if self.resize_animation:
                self.resize_animation.skip()
        self.reveal.set_transition_duration(170 if enabled else 0)
        host = getattr(self, "card_host", None)
        if host is not None and hasattr(host, "retint"):
            host.retint()

    def animate_open(self, *_):
        if self.app_mode and len(self.chats) > 1:
            return  # Switching tabs is not opening the window.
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
        css.load_from_string(CSS + companion.CSS + SHELL_CSS)
        Gtk.IconTheme.get_for_display(display).add_search_path(str(companion.ICONS))
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        monitors = display.get_monitors()
        sizes = [m.get_geometry() for m in monitors]
        width = min([730] + [m.width - 48 for m in sizes])
        self.launcher_width = width
        self.screen_width = min([m.width for m in sizes] or [width + 48])
        screen_height = min([m.height for m in sizes] or [900])
        self.room = min(1080, screen_height) - 96
        # Only the GNOME Shell extension moves the launcher as it grows. Elsewhere it starts
        # vertically centered and expands downward, so cap its height safely on-screen.
        self.compact_room = self.room if desktops.detect() == "gnome" else max(260, screen_height // 2 + 24)
        self.limit = min(480, int(screen_height * .5), max(160, self.compact_room - 180))
        self.window = companion.LauncherWindow(application=self, title="Gnopilot",
            default_width=width, default_height=0, resizable=False, hide_on_close=True,
            width_request=width, height_request=COMPACT_MIN_HEIGHT)
        self.window.connect("notify::is-active", self.focus_changed)
        self.window.connect("hide", self.hidden)
        self.was_active = False
        keys = Gtk.EventControllerKey.new()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.key)
        keys.connect("key-released", self.released)
        self.window.add_controller(keys)
        self.app_mode = False
        self.setup_desktop()
        self.init_library()
        self.init_shell()
        self.init_agents()
        self.init_spaces_ui()
        self.build_chat()
        self.window.set_content(self.root)
        self.window.connect("notify::pip-state", self.draw_pip)
        self.window.get_settings().connect("notify::gtk-enable-animations", self.update_motion)
        self.init_app_mode()
        self.reset()

    def build_chat(self):
        """One chat's page: its conversation, permission card, quick actions and composer."""
        root = Gtk.Box(orientation=VERTICAL, width_request=self.launcher_width, css_classes=["hermes"])
        self.root = root
        self.clamp = Adw.Clamp(maximum_size=self.settings.layout.reading_width, tightening_threshold=TIGHTEN_BELOW)
        self.thread = Gtk.Box(orientation=VERTICAL, spacing=14, css_classes=["thread"])
        self.thread_selection = SelectionManager(self.thread)
        self.history = scroll(self.thread, self.limit)
        self.adj = self.history.get_vadjustment()
        self.history.connect("notify::visible", lambda h, _: setattr(self, "grow_pending", h.get_visible()))
        self.history.connect("map", self.grow_history)
        self.adj.connect("changed", self.scroll_end)
        self.adj.connect("value-changed", self.track_scroll)
        self.heading = Gtk.Box(spacing=8, css_classes=["conversation"])
        self.title_label = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END,
                                     css_classes=["caption-heading", "dim-label"])
        self.heading.append(self.title_label)
        root.append(self.heading)
        overlay = Gtk.Overlay(child=self.history)
        jump = Gtk.Box(spacing=6, halign=CENTER)
        jump.append(Gtk.Image(icon_name="go-down-symbolic"))
        self.jump_label = Gtk.Label(label="New output", visible=False)
        jump.append(self.jump_label)
        self.jump = Gtk.Button(child=jump, tooltip_text="Jump to Latest",
                               css_classes=["circular", "osd", "jump"], visible=False, halign=CENTER,
                               valign=END, margin_bottom=10)
        self.jump.update_property([Gtk.AccessibleProperty.LABEL], ["Jump to Latest"])
        self.jump.connect("clicked", self.jump_latest)
        overlay.add_overlay(self.jump)
        root.append(overlay)
        self.permissions = Gtk.Box(orientation=VERTICAL, spacing=12, css_classes=["permission"])
        root.append(self.permissions)
        self.line = Gtk.Separator(css_classes=["divider"])
        root.append(self.line)
        self.init_palette(root)
        self.build_undo()
        root.insert_child_after(self.undo_bar, self.note)
        self.card_host = CardHost(self)
        self.reveal.connect("notify::reveal-child", self.search_title)
        self.reveal.connect("notify::child-revealed", self.search_title)
        self.sync_motion(self.settings.appearance.animate
                         and self.window.get_settings().get_property("gtk-enable-animations"))
        self.root.connect("map", self.animate_open)
        bar = Gtk.Box(orientation=VERTICAL, spacing=2, css_classes=["composer"])
        self.composer = bar
        root.append(bar)
        line = Gtk.Box(spacing=6)
        bar.append(line)
        self.mark = Gtk.Button(css_classes=["flat", "circular", "pip-button"], valign=Gtk.Align.START,
                               focus_on_click=False)
        self.draw_pip()
        self.mark.connect("clicked", lambda *_: self.toggle_menu())
        line.append(self.mark)
        self.editor = ChatEditor(self, wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False,
                                   top_margin=6, bottom_margin=6)
        self.editor.update_property(
            [Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
            ["Message to agent", "Enter sends · Shift+Enter adds a line · / opens quick actions"])
        self.editor.connect("paste-clipboard", self.paste_clipboard)
        self.buffer = self.editor.get_buffer()
        self.buffer.connect("changed", self.changed)
        self.buffer.connect("changed", self.perk_pip)
        self.buffer.connect("changed", self.draft_edited)
        self.buffer.connect("changed", self._schedule_editor_height)
        overlay = Gtk.Overlay(hexpand=True, valign=CENTER)
        # Long drafts scroll inside the composer, with a scrollbar, instead of growing the launcher.
        self.entry_scroll = scroll(self.editor, 110)
        self.entry_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        overlay.set_child(self.entry_scroll)
        # The placeholder sits on the editor's first line, at the same margin and font, so its
        # baseline matches the cursor. The "/ actions" hint shares its row, so the two never overlap.
        placeholder = Gtk.Box(spacing=12, valign=Gtk.Align.START, can_target=False,
                              margin_top=self.editor.get_top_margin())
        self.hint = Gtk.Label(xalign=0, valign=Gtk.Align.START, hexpand=True, ellipsize=Pango.EllipsizeMode.END,
                              css_classes=["hint", "dim-label"])
        placeholder.append(self.hint)
        self.slash = Gtk.Box(spacing=6, valign=CENTER, hexpand=True, halign=END,
                             css_classes=["slash-hint", "caption", "dim-label"], margin_end=4)
        self.slash.append(keycap("/", dim=False))
        self.slash.append(Gtk.Label(label="Actions"))
        placeholder.append(self.slash)
        self.build_shell(line, placeholder)
        overlay.add_overlay(placeholder)
        line.append(overlay)
        bar.append(self.build_tools())
        self.reveal.connect("notify::reveal-child", self.update_welcome)
        self.build_empty_chat()
        for widget in (self.history, self.chips, self.mic):
            widget.connect("notify::visible", self.update_welcome)

    def quiet_button(self, icon, accessible, callback, toggle=False):
        kind = Gtk.ToggleButton if toggle else Gtk.Button
        button = kind(icon_name=icon, valign=CENTER, focus_on_click=False, css_classes=["flat", "quiet"])
        button.update_property([Gtk.AccessibleProperty.LABEL], [accessible])
        button.connect("toggled" if toggle else "clicked", callback)
        return button

    def build_tools(self):
        """The composer's bottom row: context on the left; agent, voice, window actions and Send on the right."""
        tools = Gtk.Box(spacing=2, css_classes=["composer-tools"])
        self.tool_buttons = {}
        self.attach_rows = {}
        # One attach menu keeps the three context actions discoverable without crowding the row.
        attach = Gtk.MenuButton(icon_name="mail-attachment-symbolic", valign=Gtk.Align.CENTER,
                                focus_on_click=False, css_classes=["flat", "quiet"],
                                tooltip_text="Attach Files (Ctrl+O)")
        attach.update_property([Gtk.AccessibleProperty.LABEL], ["Attach Files"])
        attach_menu = Gtk.Popover(css_classes=["background", "attach-menu"])
        attach_box = Gtk.Box(orientation=VERTICAL, spacing=2, margin_top=6, margin_bottom=6,
                             margin_start=6, margin_end=6)
        for action, title in (("attach", "Choose Files…"), ("clipboard", "Attach Clipboard Text"),
                              ("selection", "Attach Selected Text"), ("screen", "Capture Screen")):
            row = Gtk.Button(label=title, css_classes=["flat"], halign=Gtk.Align.FILL)
            row.connect("clicked", lambda _, name=action: (attach_menu.popdown(), self.run_action(name)))
            attach_box.append(row)
            self.attach_rows[action] = row
            self.tool_buttons["files" if action == "attach" else action] = row
        attach_menu.set_child(attach_box)
        attach.set_popover(attach_menu)
        self.tool_buttons["attach"] = attach
        self.attach_menu = attach
        tools.append(attach)
        history = self.quiet_button("system-search-symbolic", "Search Chats",
                                    lambda *_: self.run_action("history"))
        self.tool_buttons["history"] = history
        # The app window keeps recent chats in its sidebar instead.
        self.recent = history
        tools.append(history)
        tools.append(Gtk.Box(hexpand=True))
        tools.append(self.build_space_button())
        tools.append(self.build_agent_button())
        self.mic_button = self.quiet_button("audio-input-microphone-symbolic", "Dictate", self.toggle_voice)
        self.mic_button.add_css_class("mic-button")
        tools.append(self.mic_button)
        # Compact only: open in a window, and pin against focus loss.
        self.expand = self.quiet_button("focus-windows-symbolic", "Open in a Window",
                                        lambda *_: self.set_app_mode(True))
        self.expand.set_tooltip_text("Open in a Window (Ctrl+E)")
        tools.append(self.expand)
        self.pin_icon = self.quiet_button("view-pin-symbolic", "Pin Window",
                                          lambda button: self.set_pinned(button.get_active()), toggle=True)
        self.pin_icon.add_css_class("pin")
        self.sync_pin()
        tools.append(self.pin_icon)
        self.button = Gtk.Button(valign=CENTER, css_classes=["circular", "send"], focus_on_click=False)
        self.button.connect("clicked", lambda *_: self.action())
        tools.append(self.button)
        self.update_tool_tips()
        return tools

    def update_tool_tips(self):
        """Tooltips name the shortcuts that work on this desktop right now, global ones included."""
        found = configured()
        tips = {"files": action_tip("Choose Files", "attach"),
                "clipboard": action_tip("Attach Clipboard Text", "clipboard"),
                "selection": action_tip("Attach Selected Text", "selection", found),
                "screen": action_tip("Capture Screen", "screen", found),
                "attach": action_tip("Attach Files", "attach"),
                "history": action_tip("Search Chats", "history")}
        for action, tip in tips.items():
            button = self.tool_buttons.get(action) if action in ("attach", "history") else self.attach_rows.get(
                "attach" if action == "files" else action)
            button.set_tooltip_text(tip)
        self.sync_mic()

    def toggle_voice(self, *_):
        if self.recording:
            self.voice_end()
            return
        self.voice_start()
        if self.recording:
            self.notice("Listening… Click the microphone again to finish, or press Esc to discard.")
        self.editor.grab_focus()

    def sync_mic(self):
        recording = bool(self.recording)
        (self.mic_button.add_css_class if recording else self.mic_button.remove_css_class)("recording")
        self.mic_button.set_tooltip_text("Finish Dictating" if recording
                                         else "Dictate (Click, or Hold Ctrl+Space)")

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
        def step(value):
            self.history.set_max_content_height(round(value))
            self.compact_fit()

        update = Adw.CallbackAnimationTarget.new(step)
        self.resize_animation = Adw.TimedAnimation.new(self.history, 1, target, WELCOME_MS, update)
        self.resize_animation.set_easing(Adw.Easing.EASE_OUT_CUBIC)
        self.resize_animation.play()

    def _schedule_editor_height(self, *_):
        if self._editor_height_idle is None:
            self._editor_height_idle = GLib.idle_add(bound(self, self._sync_editor_height))

    def _sync_editor_height(self):
        self._editor_height_idle = None
        if self.window is None:
            return False
        if self.buffer.get_char_count() == 0:
            if self.entry_scroll.get_min_content_height() != -1:
                self.entry_scroll.set_min_content_height(-1)
            return False
        width = self.entry_scroll.get_width() or max(200, self.launcher_width - 80)
        _, natural, _, _ = self.editor.measure(VERTICAL, width)
        target = min(110, natural) if natural > 38 else -1
        if self.entry_scroll.get_min_content_height() != target:
            self.entry_scroll.set_min_content_height(target)
        if natural <= 110:
            self.entry_scroll.get_vadjustment().set_value(0)
        if hasattr(self, "schedule_compact_fit"):
            self.schedule_compact_fit()
        return False

    def update_welcome(self, *_):
        empty = not self.buffer.get_char_count()
        start = not (self.history.get_visible() or self.reveal.get_reveal_child()
                     or self.busy or self.recording or self.items)
        # Show the subtle "/ actions" hint whenever the composer is empty and idle, including on first open.
        show_slash = (empty and not self.busy and not self.recording and not self.shell_mode
                      and not self.history.get_visible() and not self.reveal.get_reveal_child())
        if self.slash.get_visible() != show_slash:
            self.slash.set_visible(show_slash)
        show_hint = empty and not self.recording and not self.shell_mode
        self.shell_hint.set_visible(empty and not self.recording and self.shell_mode)
        if self.hint.get_visible() != show_hint:
            self.hint.set_visible(show_hint)
        if start != self.root.has_css_class("starting"):
            (self.root.add_css_class if start else self.root.remove_css_class)("starting")
        if getattr(self, "empty_chat", None) is not None:
            self.sync_empty_chat(start)

    def hidden(self, *_):
        if getattr(self, "raising", False):
            return
        self.card_host.stop()
        self.root.remove_css_class("opening")
        self.pending_selection = False
        self.voice_end(True)
        self.was_active = False
        self._reapply_pin = bool(self.pinned and not getattr(self, "app_mode", False))
        if self._idle_warm_timer is None and any(self.backend.is_unused_warm() for _ in self.each_chat()):
            self._idle_warm_timer = GLib.timeout_add_seconds(300, self._release_idle_warm)

    def focus_changed(self, window, *_):
        if window.is_active():
            self.was_active = True
            if getattr(self, "_reapply_pin", False):
                self._reapply_pin = False
                if self.pinned and not getattr(self, "app_mode", False):
                    self.bridge("Pin", GLib.Variant("(b)", (True,)), lambda *_: None, quiet=True)
            self.consume_selection()
            if getattr(self, "workspace", None) is not None and getattr(self, "app_mode", False):
                self.workspace.queue_refresh()
        elif (self.was_active and not getattr(self, "raising", False) and not self.modal
              and not window.get_visible_dialog()
              and not (getattr(self, "_space_popover", None) and self._space_popover.get_visible())
              and not (getattr(self, "attach_menu", None) and self.attach_menu.get_popover()
                       and self.attach_menu.get_popover().get_visible())
              and not (self.card_host.active and self.card_host.active.dialog)):
            self.voice_end(True)
            if not self.pinned and not self.app_mode and self.settings.general.dismiss:
                window.hide()

    def key(self, controller, key, code, mods):
        focus = self.window.get_focus()
        if (self.window.get_visible_dialog() or self.modal
                or (focus and focus.get_ancestor(Gtk.Popover))):
            return False
        modifiers = mods & Gtk.accelerator_get_default_mod_mask()
        if self.approvals and modifiers == Gdk.ModifierType.ALT_MASK and Gdk.keyval_to_lower(key) in (
                Gdk.KEY_d, Gdk.KEY_l):
            # Mnemonics for the permission card, so a keyboard user never has to focus Allow.
            self.decide(None, next(iter(self.approvals)), Gdk.keyval_to_lower(key) == Gdk.KEY_l)
            return True
        if (self.undo is not None and modifiers == Gdk.ModifierType.CONTROL_MASK
                and Gdk.keyval_to_lower(key) == Gdk.KEY_z
                and (focus is None or focus is self.editor or focus.is_ancestor(self.editor))):
            self.undo_new_chat()
            return True
        if modifiers == Gdk.ModifierType.CONTROL_MASK and Gdk.keyval_to_lower(key) == Gdk.KEY_c:
            has_editable_sel = False
            if isinstance(focus, Gtk.TextView):
                has_editable_sel = focus.get_buffer().get_has_selection()
            elif isinstance(focus, Gtk.Editable):
                ok, s, e = focus.get_selection_bounds()
                has_editable_sel = bool(ok and s != e)
            if not has_editable_sel and not self.focus_in_workspace(focus) and getattr(self, "thread_selection", None) is not None:
                selected = self.thread_selection.selected_text()
                if selected:
                    self.window.get_clipboard().set(selected)
                    return True
        if modifiers == Gdk.ModifierType.CONTROL_MASK and Gdk.keyval_to_lower(key) == Gdk.KEY_a:
            if (focus is not None and not isinstance(focus, (Gtk.TextView, Gtk.Editable))
                    and getattr(self, "thread_selection", None) is not None):
                answer = focus.get_ancestor(AnswerView)
                if answer is not None:
                    self.thread_selection.select_all(answer)
                    return True
        if self.shell_key(key, modifiers) or self.quick_key(key, mods):
            return True
        # While set_app_mode() reparents the composer, GTK can briefly focus None or a toolbar button.
        # Forward immediate typing to the editor so Ctrl+E never drops early characters.
        refocus_until = getattr(self, "_refocus_until", 0)
        if refocus_until:
            if GLib.get_monotonic_time() >= refocus_until or self.focus_in_workspace(focus):
                self._refocus_until = 0
            elif ((not self.editor.has_focus() or not self.editor.get_mapped())
                  and (focus is self.editor or not isinstance(focus, (Gtk.TextView, Gtk.Editable)))):
                if key in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab, Gdk.KEY_Escape):
                    self._refocus_until = 0
                elif not (modifiers & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK
                                       | Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.META_MASK)):
                    codepoint = Gdk.keyval_to_unicode(key)
                    if codepoint >= 32 and codepoint != 127:
                        self.window.set_focus(self.editor)
                        self.editor.grab_focus()
                        self.buffer.delete_selection(True, True)
                        self.buffer.insert_at_cursor(chr(codepoint))
                        return True
                    if key == Gdk.KEY_BackSpace:
                        self.window.set_focus(self.editor)
                        self.editor.grab_focus()
                        if not self.buffer.delete_selection(True, True):
                            self.buffer.backspace(self.buffer.get_iter_at_mark(self.buffer.get_insert()), True, True)
                        return True
                    if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                        self.window.set_focus(self.editor)
                        self.editor.grab_focus()
                        if mods & Gdk.ModifierType.SHIFT_MASK:
                            self.buffer.delete_selection(True, True)
                            self.buffer.insert_at_cursor("\n")
                        elif not self.busy:
                            self.action()
                        return True
        if key == Gdk.KEY_Escape:
            self.escape(focus)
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
            self.window.set_title("Gnopilot")
        else:
            self.window.set_title("Quick actions — Gnopilot" if searching else "Gnopilot")

    def name_chat(self, prompt):
        """A chat goes by its first prompt until the agent reports a name for it."""
        self.chat_name = " ".join(prompt.split())[:200]
        self.set_title(self.chat_name or UNTITLED)

    def set_title(self, title):
        self.title_label.set_label(" ".join(title.split())[:120])
        if in_front(self):
            self.app_title.set_title(self.title_label.get_label() or "New Chat")
        self.queue_tabs()
        self.heading.set_visible(not self.app_mode)
        self.follow = True
        self.resize_thread()

    def resize_thread(self, *, schedule=True):
        scroll = getattr(self, "chips_scroll", None)
        if getattr(self, "app_mode", False) or not in_front(self):
            # The app window's thread simply fills the space above the composer.
            self.panel.set_max_content_height(min(320, self.room // 3))
            if scroll is not None and scroll.get_max_content_height() != -1:
                scroll.set_max_content_height(-1)
            return
        # Measure all visible chrome so compact conversations and permission cards stay on-screen.
        width = getattr(self, "launcher_width", 0) or self.root.get_width() or self.root.get_size_request()[0]
        history_parent = self.history.get_parent()
        reveal_open = bool(self.reveal.get_reveal_child() or self.reveal.get_child_revealed())
        fixed = 0
        child = self.root.get_first_child()
        while child:
            if (child.get_visible() and child is not history_parent
                    and child is not self.reveal and child is not scroll):
                fixed += child.measure(VERTICAL, width).natural
            child = child.get_next_sibling()
        room = getattr(self, "compact_room", self.room)
        chips_visible = bool(scroll is not None and self.chips.get_visible())
        history_visible = self.history.get_visible()
        reserve = (48 if self.approvals else 80) if history_visible else 0
        if reveal_open:
            unbounded_chips = scroll.measure(VERTICAL, width).natural if chips_visible else 0
            panel_room = room - fixed - unbounded_chips - 16
            panel_max = max(80, min(270, panel_room - 80))
            if self.panel.get_max_content_height() != panel_max:
                self.panel.set_max_content_height(panel_max)
        reveal_child = self.reveal.get_child()
        reveal_natural = ((reveal_child or self.reveal).measure(VERTICAL, width).natural
                          if reveal_open else 0)
        if scroll is not None and chips_visible:
            # Bound the wrapped cards so the composer, toolbar and palette stay in the window.
            cap = max(48, room - fixed - reveal_natural - 16 - reserve)
            if scroll.get_max_content_height() != cap:
                scroll.set_max_content_height(cap)
        elif scroll is not None and scroll.get_max_content_height() != -1:
            scroll.set_max_content_height(-1)
        chrome = fixed + reveal_natural
        if scroll is not None and chips_visible:
            chrome += scroll.measure(VERTICAL, width).natural
        available = room - chrome - 16
        if reveal_open:
            target = min(self.limit // 2, available)
        elif self.approvals:
            target = min(self.limit // 2, available)
        else:
            target = min(self.limit, available)
        target = max(48 if self.approvals else 80, target)
        self._history_target = target
        if self.resize_animation:
            if self.resize_animation.get_value_to() == target:
                if schedule:
                    self.compact_fit()
                return
            if self.resize_animation.get_state() == Adw.AnimationState.PLAYING:
                self.resize_animation.pause()
            self.resize_animation = None
        current = self.history.get_max_content_height()
        if target != current:
            if target < current or not self.history.get_mapped() or not self.root.has_css_class("motion"):
                self.history.set_max_content_height(target)
            else:
                def step(value):
                    self.history.set_max_content_height(round(value))
                    self.compact_fit()

                update = Adw.CallbackAnimationTarget.new(step)
                self.resize_animation = Adw.TimedAnimation.new(self.history, current, target, 170, update)
                self.resize_animation.set_easing(Adw.Easing.EASE_OUT_CUBIC)
                self.resize_animation.play()
        if schedule:
            self.compact_fit()

    def reset(self, *, _for_restore=False):
        self.expire_undo()
        self.end_shell()
        if self.visual_bridge:
            self.visual_bridge.cancel()
        self.card_host.stop()
        if self.frame is not None:
            GLib.source_remove(self.frame)
            self.frame = None
        self._answer_chunks.clear()
        self._turn_chunks.clear()
        self._replay_role = None
        self._replay_chunks.clear()
        self._agent_workspace = None
        self._project_votes = None
        self._workspace_probe = None
        self._workspace_confirmed = False
        self._button_state = None
        # Reset only conversation state. The window owns its mode across session loads.
        self.saved_draft = None
        self.sent = ""
        self.sent_items = []
        self._instructions_sent = False
        self.latest_actions = None
        self.latest_paste = None
        self.heading.hide()
        self.chat_name = ""
        self.title_label.set_label("")
        if in_front(self):
            self.app_title.set_title("New Chat")
        self._no_project = False
        self.queue_tabs()
        self.chat_items = []
        self.jump.hide()
        self.mark_unseen(False)
        self.disarm_escape()
        self.history.hide()
        self.generation = next_generation()
        self.busy = False
        self.voice_end(True)
        self.show_rows([])
        self.backend.new_session()
        self.close_space_popover()
        self.active_space = None
        self._space_snapshot = None
        self._space_context_sent = False
        self.backend.set_cwd(None)
        self._workspace_is_replay = False
        self._workspace_explicit_cwd = True
        self.system_hint = False
        self.backend.system_prompt_append = ""
        self.update_agent_button()
        if not _for_restore:
            self.update_space_ui()
            if hasattr(self, "sync_workspace"):
                self.sync_workspace(cwd=self.backend.cwd, is_replay=False, explicit_cwd=True)
            if getattr(self, "workspace", None) is not None:
                self.workspace.refresh_subagents()
        self.items.clear()
        if not _for_restore:
            self.draw_chips()
        self.last_answer = ""
        self.notice("")
        self.dismiss_offer()
        while child := self.thread.get_first_child():
            self.thread.remove(child)
        self.approvals = {}
        self.failed = self.answer_ready = False
        self.slump(False)
        self.catch_context()
        self.permissions.hide()
        self.tools = {}
        self.subagent_groups = {}
        self.denied = set()  # Tool calls the user refused; agents report those as plain failures.
        self.asked = None  # When the oldest waiting permission request appeared.
        self.edit_prompt = None
        self.response = None
        if not _for_restore:
            self.update_divider()
            self.hint.set_label(PLACEHOLDER)
            self.buffer.set_text("")
            self.changed()
            self.draw_context()
            self.editor.grab_focus()
        elif self.buffer.get_char_count():
            self.buffer.set_text("")
        if hasattr(self, "schedule_compact_fit"):
            self.schedule_compact_fit()

    def changed(self, *_):
        self.refresh()
        self.update_welcome()
        empty = self.buffer.get_char_count() == 0
        state = (self.busy, empty, self.reveal.get_reveal_child(), self.shell_mode)
        if state != self._button_state:
            self._button_state = state
            self.button.set_sensitive(self.busy or not empty)
            self.button.set_icon_name("media-playback-stop-symbolic" if self.busy else "go-up-symbolic")
            self.button.set_tooltip_text("Stop (Ctrl+.)" if self.busy else "Send (Enter)")
            self.button.update_property([Gtk.AccessibleProperty.LABEL], ["Stop" if self.busy else "Send"])
            if self.busy:
                self.button.remove_css_class("suggested-action")
                self.button.add_css_class("busy")
            elif empty:
                self.button.remove_css_class("suggested-action")
                self.button.remove_css_class("busy")
            else:
                self.button.remove_css_class("busy")
                self.button.add_css_class("suggested-action")
            self.shell_button()

        self.palette_button()
        self.update_suggestions()

    def update_divider(self):
        self.line.set_visible(not getattr(self, "app_mode", False) and (
            self.history.get_visible() or self.reveal.get_reveal_child() or bool(self.approvals)))
        if hasattr(self, "schedule_compact_fit"):
            self.schedule_compact_fit()

    def track_scroll(self, adj):
        self.follow = adj.get_upper() - adj.get_page_size() - adj.get_value() < 24
        if self.follow and self.unseen:
            self.mark_unseen(False)
        self.jump.set_visible(not self.follow and self.history.get_visible())

    def mark_unseen(self, unseen):
        """Turn the jump button into a "New output" pill while replies arrive out of view."""
        self.unseen = unseen
        self.jump_label.set_visible(unseen)
        (self.jump.remove_css_class if unseen else self.jump.add_css_class)("circular")
        (self.jump.add_css_class if unseen else self.jump.remove_css_class)("pill")
        text = "New Output Below · Jump to Latest" if unseen else "Jump to Latest"
        self.jump.set_tooltip_text(text)
        self.jump.update_property([Gtk.AccessibleProperty.LABEL], [text])

    def jump_latest(self, *_):
        self.follow = True
        self.mark_unseen(False)
        self.jump.hide()
        self.scroll_end()
        self.editor.grab_focus()

    def scroll_end(self, *_):
        end = max(0, self.adj.get_upper() - self.adj.get_page_size())
        if self.follow and end != self.adj.get_value():
            self.adj.set_value(end)
            # This often runs while GTK is laying the thread out, which then keeps the old position.
            GLib.idle_add(self.history.get_child().queue_allocate)

    def stop(self):
        if self.busy:
            self._workspace_probe = None
            self.failed = True
            self.set_status("stopping")
            self.drop_approvals()
            self.queue_tabs()
            self.show_permission()
            if self.visual_bridge:
                self.visual_bridge.cancel()
            self.backend.cancel()
        else:
            self.stop_command()

    def drop_approvals(self):
        """The turn is over. A subagent in the background may still be waiting for its answer."""
        for key in [key for key in self.approvals
                    if not str(key[-1]).startswith("background-") or key not in self.backend.permissions]:
            del self.approvals[key]

    def action(self):
        if self.shell_mode and self.buffer.get_char_count():
            self.run_shell()
            return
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
        if word.startswith("/") and word[1:] in HERMES_COMMANDS:
            if self.own_items():
                self.notice("Remove attachments before running a Hermes command.")
                return
            self.drop_outputs()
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
        if self.local_only or (self.backend.unavailable and not self.backend.command):
            self.show_setup()
            return
        if self.backend.pending and not self.backend.warming:
            self.notice("Wait for the agent to finish connecting.")
            return
        if any(block["type"] == "image" for _, block in self.items) and not self.backend.status.image:
            self.notice("This agent cannot accept images. Remove the image or switch agents."
                        if self.backend.initialized else "Checking image support. Try Send when connected.")
            if not self.backend.initialized:
                self.backend.warm()
            return
        self.expire_undo()
        self.saved_draft = None
        self.generation = next_generation()
        self._workspace_probe = None
        self._workspace_confirmed = False
        self.show_rows([])
        self.notice("")
        self.last_answer = ""
        self._answer_chunks.clear()
        self._turn_chunks.clear()
        self.follow = True
        self.busy = True
        if self.latest_actions:
            self.latest_actions.hide()
        if self.edit_prompt:
            self.edit_prompt.hide()
        if not self.backend.used:
            self.name_chat(text)
        self.sent = text
        self.chat.woken = False
        self.chat.listed = False
        self.response = None
        self.tools = {}
        self.denied = set()
        self.asked = None
        self.history.show()
        self.sent_items = self.items[:]
        self.chat_items.extend(item for item in self.sent_items if item not in self.chat_items)
        self.items.clear()
        self.draw_chips()
        self.thread.append(self.sent_bubble(text, [name for name, _ in self.sent_items]))
        self.start_progress("waiting" if self.backend.session else "connecting")
        self.queue_tabs()
        self.update_divider()
        self.buffer.set_text("")
        self.hint.set_label("Ask a follow-up…")
        self.resize_thread()
        self.editor.grab_focus()
        visuals = not text.startswith("/") and self.settings.replies.visuals
        self._space_snapshot = snapshot_scratch(self.scratch_dir())
        space_ctx = ""
        if not text.startswith("/"):
            if not self.backend.session:
                self.route_new_chat(text)
                if self.active_space:
                    self.backend.set_cwd(effective_cwd(self.scratch_dir(), self.active_space))
                    if hasattr(self, "sync_workspace"):
                        self.sync_workspace(cwd=self.backend.cwd, is_replay=False, explicit_cwd=True)
                space_ctx = space_prompt_context(self.scratch_dir(), self.active_space)
            elif not self._space_context_sent and self.active_space:
                space_ctx = space_prompt_context(self.scratch_dir(), self.active_space)
        instructions = (self.settings.replies.instructions.strip()
                        if not self._instructions_sent and not text.startswith("/") else "")
        if not self.backend.session:
            self.prepare_bridge()
            # Agents that accept a system prompt addition carry the visual hint for the whole
            # session, so it stays out of the visible prompt. Others get it with each message.
            system_append = self.backend.initialized and self.backend.status.system_prompt_append
            self.system_hint = bool(visuals and system_append)
            sys_parts = [VISUAL_HINT.strip()] if self.system_hint else []
            if instructions and system_append:
                sys_parts.insert(0, instructions)
                instructions = ""
                self._instructions_sent = True
            if space_ctx and self.backend.initialized and self.backend.status.system_prompt_append:
                sys_parts.append(space_ctx.strip())
                space_ctx = ""
                self._space_context_sent = True
            self.backend.system_prompt_append = "\n\n".join(sys_parts)
        prompt = text
        if instructions:
            prompt += instructions_hint(instructions)
            self._instructions_sent = True
        if visuals:
            if not self.system_hint:
                prompt += VISUAL_HINT
            if self.card_host.advertised():
                prompt += CARD_HINT
            if self.visual_bridge and self.backend.mcp_servers:
                prompt += self.visual_bridge.begin(self.backend.instance_id, self.backend.session)
        if space_ctx:
            prompt += space_ctx
            self._space_context_sent = True
        if not text.startswith("/") and not self.backend.instance_id.startswith(PROVIDER_PREFIX):
            folder = self._agent_workspace or (self.backend.cwd if self.project_map().owner(self.backend.cwd) else None)
            prompt += workspace_prompt(folder, self.project_folders())
        self.backend.submit(prompt, [item for _, item in self.sent_items])

    def prepare_bridge(self):
        self.backend.mcp_servers = []
        # This opt-in stays off for unverified live drivers during the fixture phase.
        if self.settings.replies.display_bridge and self.settings.replies.visuals:
            try:
                if self.visual_bridge is None:
                    self.visual_bridge = Bridge()
                self.backend.mcp_servers = [self.visual_bridge.server()]
            except OSError:
                self.notice("Local visuals unavailable. Continuing with text.")

    def bubble(self, text, names=()):
        box = Gtk.Box(orientation=VERTICAL, spacing=3, halign=END, css_classes=["question", "arrive"])
        if names:
            files = Gtk.Box(spacing=5, css_classes=["question-files", "caption", "dim-label"])
            files.append(Gtk.Image(icon_name="mail-attachment-symbolic", pixel_size=12))
            files.append(Gtk.Label(label=" · ".join(names), ellipsize=Pango.EllipsizeMode.END,
                                   max_width_chars=44, xalign=0))
            box.append(files)
        message = label(text)
        message.set_max_width_chars(48)
        box.append(message)
        return box

    def sent_bubble(self, text, names):
        """The latest prompt, with its Edit button beside it once the turn is over."""
        row = Gtk.Box(spacing=6, halign=END)
        self.edit_prompt = icon_button("document-edit-symbolic", "Edit Prompt", lambda *_: self.reuse_prompt(False))
        self.edit_prompt.set_visible(False)
        row.append(self.edit_prompt)
        row.append(self.bubble(text, names))
        return row

    def start_progress(self, phase):
        self.progress = Gtk.Box(spacing=8, css_classes=["arrive", "progress"],
                                accessible_role=Gtk.AccessibleRole.STATUS)
        self.failed = self.answer_ready = False
        self.slump(False)
        self.catch_context()
        self.status_icon = None
        self.status_phase = None
        self.live_run = None
        self.status = Gtk.Label(css_classes=["dim-label", "status"], xalign=0, wrap=True)
        self.progress.append(self.status)
        self.thread.append(self.progress)
        self.set_status(PHASE_TEXT.get(phase, phase))
        if hasattr(self, "schedule_compact_fit"):
            self.schedule_compact_fit()

    def set_status(self, phase, detail=None):
        """Show one event-derived status. A phase outside PHASES is shown as plain text."""
        text, icon = PHASES.get(phase, (phase, "content-loading-symbolic"))
        if "{}" in text:
            text = text.format(detail or "a tool")
        motion = self.root.has_css_class("motion") and phase != "approval"
        key = (phase, text, motion)
        if getattr(self, "status_phase", None) == key and self.status.get_label() == text:
            return
        self.status_phase = key
        self.status.set_label(text)
        (self.progress.add_css_class if phase == "approval" else self.progress.remove_css_class)("approval")
        # A spinner only while motion is on; otherwise a still icon that names the phase.
        if self.status_icon is not None:
            self.progress.remove(self.status_icon)
        if motion:
            self.status_icon = Adw.Spinner(width_request=14, height_request=14, valign=CENTER)
        else:
            self.status_icon = Gtk.Image(icon_name=icon, pixel_size=14, valign=CENTER)
        self.progress.prepend(self.status_icon)
        self.sync_activity()
        if hasattr(self, "schedule_compact_fit"):
            self.schedule_compact_fit()

    def sync_activity(self):
        """While tool calls are the newest thing in the thread, their line carries the status.
        Showing the separate status row as well would put two spinners on screen."""
        run = self.progress.get_prev_sibling()
        run = run if isinstance(run, ToolRun) else None
        if self.live_run is not None and self.live_run is not run:
            self.live_run.set_live(None)
        self.live_run = run
        self.progress.set_visible(run is None)
        if run is not None and self.status_phase:
            phase, text, motion = self.status_phase
            run.set_live(phase, PHASES["thinking"][0] if phase == "waiting" else text, motion)

    def reuse_prompt(self, retry, confirmed=False):
        if self.busy or self.recording or self.reveal.get_reveal_child():
            self.notice("Finish the current action first.")
            return
        outputs, items = self.output_items(), self.own_items()
        if (self.input() or items) and (self.input() != self.sent or items != self.own_items(self.sent_items)):
            self.notice("Clear your draft and attachments to reuse the last prompt.")
            return
        if retry and self.tools and not confirmed:
            confirm = Adw.AlertDialog(heading="Run This Prompt Again?",
                                      body="The agent may repeat actions it already finished")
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
        self.items = (self.sent_items + [item for item in outputs if item not in self.sent_items])[:8]
        self.draw_chips()
        self.fill(self.sent)
        if retry:
            self.submit_prompt()

    def answer_actions(self, failed=False):
        text = self.last_answer
        bar = Gtk.Box(spacing=2, css_classes=["answer-actions", "arrive"])
        if text.strip():
            bar.append(self.copy_button(text))
        self.latest_actions = Gtk.Box(spacing=2)
        if text.strip():
            self.latest_actions.append(self.paste_button(text))
        if self.sent:
            if self.edit_prompt:
                self.edit_prompt.show()
            # A failed reply carries its own Retry, unless actions may already have run.
            if not failed and not self.backend.outcome_unknown and not self.chat.woken:
                self.latest_actions.append(icon_button("view-refresh-symbolic", "Retry",
                                                       lambda *_: self.reuse_prompt(True)))
        if self.latest_actions.get_first_child():
            bar.append(self.latest_actions)
        if bar.get_first_child():
            self.thread.append(bar)

    def failure_row(self, message, was_busy, connecting):
        """One boxed row for a turn that ended in an error: what happened, then the next step."""
        agent = driver_name(self.backend.instance_id)
        unknown = self.backend.outcome_unknown
        if unknown:
            title, detail = "Connection Lost", "Some actions may have finished. Check before trying again"
        elif message == TIMED_OUT:
            title, detail = "Could Not Connect", f"{agent} did not respond"
        else:
            title = "Could Not Connect" if connecting else "Reply Failed" if was_busy else "Something Went Wrong"
            detail = message or "The agent gave no reason"
        row = Adw.ActionRow(title=title, subtitle=detail, use_markup=False, subtitle_selectable=True)
        row.add_prefix(Gtk.Image(icon_name="dialog-error-symbolic", css_classes=["error"]))
        action = None
        if unknown and not self.backend.instance_id.startswith(PROVIDER_PREFIX):
            action = ("Review Changes", self.review_changes)
        elif was_busy and self.sent and not self.chat.woken and not unknown and self.backend.status.auth != "unauthenticated":
            action = ("Retry", lambda: self.reuse_prompt(True))
        if action:
            button = Gtk.Button(label=action[0], valign=CENTER, focus_on_click=False)
            button.connect("clicked", lambda *_: action[1]())
            row.add_suffix(button)
        box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list", "failure", "arrive"])
        box.append(row)
        return box

    def review_changes(self):
        self.set_app_mode(True)
        if getattr(self, "workspace", None) is not None:
            self.workspace.show_page("diff")

    def copy_bar(self, text, accessible="Copy Earlier Answer"):
        bar = Gtk.Box(spacing=2, halign=Gtk.Align.START, css_classes=["answer-actions"])
        bar.append(self.copy_button(text, accessible))
        return bar

    def copy_button(self, text, accessible="Copy Answer"):
        return CopyButton(accessible, lambda: text, copied=lambda: self.editor.grab_focus())

    def add(self, child):
        self.thread.insert_child_after(child, self.progress.get_prev_sibling())
        self.sync_activity()
        if hasattr(self, "schedule_compact_fit"):
            self.schedule_compact_fit()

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
            # The final reply gets the normal action bar when loading ends.
            if self.last_answer:
                self.add(self.copy_bar(self.last_answer))
                self.last_answer = ""
            text, outputs = strip_shell_output(text)
            prompt = strip_hint(strip_space_hint(text)).removesuffix(CARD_HINT).removesuffix(LEGACY_HINT)
            prompt = strip_instructions(strip_visual_hint(prompt))
            message = self.bubble(prompt, outputs)
            if not self.chat_name and self.title_label.get_label() == UNTITLED:
                self.name_chat(prompt)
        else:
            message = self.answer_view(text, replay=True)
            self.last_answer = text
        self.add(message)

    def render_answer(self):
        self.frame = None
        self._flush_answer()
        if self.response is not None:
            self.response.render(self.answer, streaming=True)
        if hasattr(self, "schedule_compact_fit"):
            self.schedule_compact_fit()
        return False

    def event(self, kind, value):
        if kind == "catalog":
            # Metadata only: it must not split a replayed message or flush a streaming answer.
            self.store_catalog(value)
            return
        if self.busy and self.sent and not self.chat.listed and self.backend.session and kind not in ("done", "error"):
            self.chat.listed = True
            self.touch_session()  # A new chat is in the sidebar while it works, not only afterwards.
        if kind not in ("replay", "thinking") and self._replay_role is not None:
            self._flush_replay()
        if kind not in ("text", "thinking"):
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
            self.drop_approvals()
            self.show_permission()
            self.queue_tabs()
            self.thread.append(label(value, "dim-label", "arrive"))
            self.hint.set_label("Start a new conversation…")
        elif kind == "ready":
            if self.busy and self.status_phase and self.status_phase[0] == "connecting":
                self.set_status("waiting")
            if self.visual_bridge:
                self.visual_bridge.bind(self.backend.instance_id, self.backend.session)
            self.update_agent_button()
            if self.agent_picker is not None:
                self.fill_agent_picker()
            self.refresh_attachment_support()
            self.import_agent_chats()
            if getattr(self, "workspace", None) is not None:
                self.workspace.refresh_subagents()
        elif kind == "subagent":
            if getattr(self, "workspace", None) is not None:
                self.subagent_event(value)
        elif kind == "subagents_over":
            for record in self.workspace.end_subagents(*value) if getattr(self, "workspace", None) is not None else ():
                if record.subagent_id in self.subagent_groups:
                    self.subagent_groups[record.subagent_id].update(record)
            self.drop_approvals()
            self.show_permission()
            self.queue_tabs()
        elif kind == "withdrawn":
            if self.approvals.pop(value, None):
                self.show_permission()
                self.queue_tabs()
        elif kind == "wake":
            self.wake()
        elif kind == "thinking":
            phase = self.status_phase[0] if self.busy and self.status_phase else None
            if phase and phase not in ("approval", "stopping", "thinking") and not self.approvals:
                self.set_status("thinking")
        elif kind == "auth_url":
            self.show_auth_link(value)
        elif kind == "resumed":
            self.add(label("Earlier messages are unavailable here. They remain with the agent.", "dim-label"))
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
                self.frame = GLib.timeout_add(delay, bound(self, self.render_answer))
            if not self.follow and self.history.get_visible() and not self.unseen:
                self.mark_unseen(True)
            if not self.approvals and (not self.status_phase or self.status_phase[0] != "stopping"):
                self.set_status("writing")
        elif kind == "tool":
            # Agents often recover from a failed action, so it does not fail the whole reply.
            call = self.update_tool(value)
            if value.get("status") == "completed" and isinstance(call, dict):
                self.follow_workspace_tool(call)
                if getattr(self, "workspace", None) is not None:
                    self.workspace.queue_refresh()
            if not self.follow and self.history.get_visible() and not self.unseen:
                self.mark_unseen(True)
            if self.busy:
                self.tool_status(value)
        elif kind == "approval":
            ident, call = value
            if not self.approvals:
                self.asked = GLib.get_monotonic_time()
            self.approvals[ident] = call
            self.queue_tabs()
            self.show_permission()
            if self.busy:
                self.set_status("approval")
            self.announce_approval(call)
            self.inform("Agent Needs Your Approval", self.window.pip_state)
        elif kind in ("done", "error"):
            was_busy = self.busy
            if kind == "error" or value == "Stopped.":
                self.failed = self.failed or not self.backend.unavailable
            self.answer_ready = kind == "done" and not self.failed and not self.window.get_visible()
            self.busy = False
            self.chat.unread = bool(was_busy and self.sent and not in_front(self))
            self.queue_tabs()
            self.slumped = self.failed
            self.disarm_escape()
            self.drop_approvals()
            self.show_permission()
            self.slump(self.failed)
            title = "Agent Encountered an Error" if kind == "error" else "Agent Finished"
            if self.failed and kind == "done":
                title = "Agent Stopped"
            self.inform(title, "oops" if self.failed else "asleep" if kind == "error" else "done")
            self.update_agent_button()
            if self.agent_picker is not None:
                self.fill_agent_picker()
            self.refresh_attachment_support()
            if self.visual_bridge:
                if kind == "done" and not value and self.backend.turn_complete:
                    for display, rows in self.visual_bridge.finish(self.backend.instance_id, self.backend.session):
                        self.add(Visual(display, rows))
                else:
                    self.visual_bridge.cancel()
            self.end_wait()
            connecting = bool(was_busy and self.status_phase and self.status_phase[0] == "connecting")
            if getattr(self, "progress", None) is not None and self.progress.get_parent() is self.thread:
                self.thread.remove(self.progress)
            self.end_tools("stopped" if kind == "error" or value == "Stopped." else "unknown")
            if getattr(self, "live_run", None) is not None:
                self.live_run.set_live(None)
                self.live_run = None
            if kind == "error":
                self.thread.append(self.failure_row(value, was_busy, connecting))
            elif value and not (value == "Stopped." and any(c.ended == "stopped" for _, c in self.tools.values())):
                self.thread.append(label(value, "dim-label", "arrive"))
            if kind == "error":
                self.hint.set_label("Start a new conversation…")
                if self.backend.status.auth == "unauthenticated":
                    # The failure label above already says it once; the offer row carries only
                    # the action button (shown once when there is no server message).
                    if self.backend.instance_id.startswith(PROVIDER_PREFIX):
                        self.offer_action(value or "Check your API key in Preferences → API Providers.",
                                          "API Providers", lambda: self.preferences("providers"),
                                          show_message=not value)
                    else:
                        self.offer_action(value or "Sign in to continue.", "Sign in", self.show_setup,
                                          show_message=not value)
            if was_busy:
                self.answer_actions(failed=kind == "error")
            snap, self._space_snapshot = self._space_snapshot, None
            if kind == "done" and not value and snap is not None:
                change = detect_space_change(self.scratch_dir(), snap, self.active_space)
                if change is not None:
                    prev_space = self.active_space
                    self.active_space = change.space
                    info = get_space(self.scratch_dir(), change.space)
                    crumb = self.topic_name(info) if info else change.space
                    if change.space != prev_space:
                        if self.backend.session:
                            try:
                                self.index.set_space(self.backend.instance_id, self.backend.session, change.space)
                            except (OSError, sqlite3.Error):
                                pass
                        self.append_filed_pill(
                            f"Filed in <b>{GLib.markup_escape_text(crumb)}</b> and updated its notes",
                            icon_name="folder-symbolic",
                            on_view=True,
                            on_change=True,
                        )
                    else:
                        def revert_readme(ch=change):
                            if ch.previous_text is not None:
                                write_readme(self.scratch_dir(), ch.space, ch.previous_text)
                            elif ch.readme_path.exists():
                                ch.readme_path.unlink(missing_ok=True)
                            self.update_space_ui()
                            if hasattr(self, "draw_chats"):
                                self.draw_chats()
                            self.draw_context()

                        self.append_filed_pill(
                            f"Updated the notes in <b>{GLib.markup_escape_text(change.space)}</b>",
                            icon_name="document-edit-symbolic",
                            on_view=True,
                            on_undo=revert_readme,
                        )
            self.update_space_ui()
            if (was_busy and kind == "error" and self.sent and not self.chat.woken and not self.backend.outcome_unknown
                    and not self.buffer.get_char_count() and not self.own_items() and not self.shell_mode):
                self.reuse_prompt(False)
            self.changed()
            self.draw_context()
            self.touch_session()
            if getattr(self, "workspace", None) is not None:
                self.workspace.queue_refresh()
                self.workspace.refresh_subagents()
        if hasattr(self, "schedule_compact_fit"):
            self.schedule_compact_fit()

    def show_permission(self):
        self.update_pip()
        while child := self.permissions.get_first_child():
            self.permissions.remove(child)
        self.permissions.set_visible(bool(self.approvals))
        self.update_divider()
        if not self.approvals:
            self.resize_thread()
            return
        ident, call = next(iter(self.approvals.items()))
        if entry := self.tools.get(call.get("toolCallId")):
            # The running call knows its kind and files; some requests carry only a generic title.
            call = {**call, **{k: v for k, v in entry[1].data.items() if v}}
        always_only = self.backend.permission_scope(ident) == "always"
        title, caption = self.permission_text(call, always_only)
        if asker := call.get("subagent"):
            caption = f"Asked by the subagent “{asker}”" + (f", {caption[:1].lower()}{caption[1:]}" if caption else "")
        head = Gtk.Box(spacing=12)
        # Pip already shows the attention mood in the composer, so the card uses the plain warning icon.
        head.append(Gtk.Image(icon_name="dialog-warning-symbolic", valign=CENTER, css_classes=["warning"]))
        titles = Gtk.Box(orientation=VERTICAL, valign=CENTER, hexpand=True, spacing=2)
        titles.append(Gtk.Label(label=title, xalign=0, wrap=True, css_classes=["heading"]))
        if caption:
            titles.append(Gtk.Label(label=caption, xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE,
                                    css_classes=["caption", "dim-label"]))
        head.append(titles)
        if len(self.approvals) > 1:
            head.append(Gtk.Label(label=f"1 of {len(self.approvals)}", halign=END, valign=CENTER,
                                  css_classes=["caption", "dim-label", "numeric"]))
        self.permissions.append(head)
        details = permission_detail(call)
        if details:
            code = label(details, "monospace", "caption")
            code.set_hexpand(True)
            detail = Gtk.Box(css_classes=["well", "permission-detail"])
            detail.set_hexpand(True)
            if details.count("\n") < 5 and len(details) <= 240:
                detail.append(code)
            else:
                limit = 120 if self.app_mode else 64
                detail_code = scroll(code, limit)
                detail_code.set_hexpand(True)
                try:
                    line_height = code.create_pango_layout("Ag\nAg").get_pixel_size()[1] / 2 or 18
                except (AttributeError, TypeError, GLib.Error):
                    line_height = 18
                lines = sum(max(1, (len(line) + 71) // 72) for line in details.splitlines())
                detail_code.set_min_content_height(min(limit, max(24, int(lines * line_height) + 12)))
                detail.append(detail_code)
            self.permissions.append(detail)
        buttons = Gtk.Box(homogeneous=True, spacing=8)
        # Never focus or default Allow: a user still typing must not approve with Space or Enter.
        allow_text = "A_lways Allow" if always_only else "A_llow Once"
        allow_style = ["destructive-action"] if always_only else ["suggested-action"]
        allow_tip = "Always Allow (Alt+L)" if always_only else "Allow Once (Alt+L)"
        for allow, text, style, tip in [(False, "_Deny", [], "Deny (Alt+D)"),
                                        (True, allow_text, allow_style, allow_tip)]:
            btn = Gtk.Button(label=text, use_underline=True, css_classes=style, tooltip_text=tip,
                             focus_on_click=False)
            btn.connect("clicked", self.decide, ident, allow)
            buttons.append(btn)
        self.permissions.append(buttons)
        self.resize_thread()

    def permission_text(self, call, always_only):
        """(question, where it applies) in the user's words, not the protocol's."""
        agent = driver_name(self.backend.instance_id)
        kind, _, _ = describe(call)
        paths = tool_paths(call)
        name = f"{len(paths)} Files" if len(paths) > 1 else Path(paths[0]).name if paths else ""
        what = {"command": "Run This Command", "edit": f"Edit {name}" if name else "Change Files",
                "delete": f"Delete {name}" if name else "Delete Files", "move": f"Move {name}" if name else "Move Files",
                "read": f"Read {name}" if name else "Read Files"}.get(kind)
        raw = call.get("rawInput")
        folder = raw.get("cwd") if isinstance(raw, dict) else None
        where = folder if isinstance(folder, str) and folder else self.backend.cwd
        caption = f"In {home_path(str(where))}" if where and kind in ("command", "edit") else ""
        if what is None:
            tool = " ".join(str(call.get("title") or "").split())
            # A single word is a tool's name; a sentence reads better underneath the question.
            what, caption = (f"Use {tool}", caption) if tool and " " not in tool else ("Do This", tool)
        if always_only:
            return f"Always Allow {agent} to {what}?", f"{agent} will not ask again for this"
        return f"Allow {agent} to {what}?", caption

    def end_wait(self):
        """Take the time spent on the user's decision off the actions that were waiting."""
        since, self.asked = self.asked, None
        if since is None:
            return
        waited = GLib.get_monotonic_time() - since
        for run in {run for run, card in self.tools.values() if card.finished is None}:
            run.waited += waited
        for _, card in self.tools.values():
            if card.finished is None:
                card.waited += waited

    def decide(self, button, ident, allow):
        self.backend.decide(ident, allow)
        call = self.approvals.pop(ident, None)
        self.queue_tabs()
        if call and not allow:
            self.denied.add(call.get("toolCallId"))
            if entry := self.tools.get(call.get("toolCallId")):
                entry[1].denied = True
                entry[1].draw()
        if not self.approvals:
            self.end_wait()
        self.disarm_escape()
        self.show_permission()
        if self.busy and not self.approvals:
            self.set_status("waiting")
        self.editor.grab_focus()

    def tool_status(self, call):
        phase = self.status_phase[0] if self.status_phase else None
        if self.approvals:
            self.set_status("approval")
        elif phase == "stopping":
            self.set_status("stopping")
        elif call.get("status") in ("completed", "failed"):
            self.set_status("waiting")
        else:
            entry = self.tools.get(call.get("toolCallId"))
            self.set_status("tool", describe(entry[1].data if entry else call)[1])

    def announce_approval(self, call):
        """Tell assistive technology about the request without moving focus off the editor."""
        name = call.get("title") or "a tool"
        self.last_announcement = f"Agent needs your permission for {name}. Alt+D denies, Alt+L allows once."
        self.permissions.announce(self.last_announcement, Gtk.AccessibleAnnouncementPriority.HIGH)

    # Escape

    def escape(self, focus):
        """Escape backs out one step at a time and never closes the app window."""
        if self.app_mode:
            if (self.focus_in_workspace(focus) and self.inner.get_show_sidebar()
                    and getattr(self, "workspace", None) is not None
                    and self.workspace.handle_escape(focus)):
                return
            self.focus_editor()
            return
        if self.approvals and self.escape_timer is None:
            # A pending approval must not vanish on a stray Escape; the second press hides.
            self.escape_timer = GLib.timeout_add_seconds(ESCAPE_SECONDS, bound(self, self.disarm_escape))
            self.notice(ESCAPE_NOTICE)
            self.editor.grab_focus()
            return
        self.disarm_escape()
        self.window.hide()

    def disarm_escape(self):
        if self.escape_timer is not None:
            GLib.source_remove(self.escape_timer)
            self.escape_timer = None
        if getattr(self, "note", None) is not None and self.note.get_label() == ESCAPE_NOTICE:
            self.notice("")
        return False

    # Draft safety, shared by New Chat from the sidebar, the palette and Ctrl+N.

    def build_undo(self):
        self.undo = None
        self._undoing = False
        self.undo_bar = Gtk.Box(spacing=8, visible=False, css_classes=["undo", "caption"])
        self.undo_bar.append(Gtk.Label(label="Draft cleared", xalign=0, hexpand=True,
                                       css_classes=["dim-label"]))
        content = Gtk.Box(spacing=6)
        content.append(Gtk.Label(label="Undo"))
        content.append(keycap("Ctrl Z"))
        self.undo_button = Gtk.Button(child=content, css_classes=["flat"],
                                      tooltip_text="Bring Back the Draft and Attachments (Ctrl+Z)")
        self.undo_button.connect("clicked", lambda *_: self.undo_new_chat())
        self.undo_bar.append(self.undo_button)

    def draft_snapshot(self):
        """Text, cursor, selection bound and chips; the pre-palette draft while the palette is open."""
        if self.saved_draft is not None:
            text, cursor, bound = self.saved_draft
        else:
            text = self.input()
            cursor = self.buffer.props.cursor_position
            bound = self.buffer.get_iter_at_mark(self.buffer.get_selection_bound()).get_offset()
        return text, cursor, bound, self.items[:]

    def navigation_blocked(self, doing):
        """Explain, and return True, when switching now could lose or misdirect input."""
        if self.busy:
            reason = "Finish the current request"
        elif self.shell_runs:
            reason = "Stop the running command"
        elif self.running_subagents():
            reason = "Stop the running subagents or let them finish"
        elif self.recording:
            reason = "Finish dictating"
        elif self.capture is not None:
            reason = "Wait for transcription to finish"
        elif self.screenshot_pending or self.pending_selection:
            reason = "Wait for the capture to finish"
        else:
            return False
        self.notice(f"{reason} before {doing}.")
        return True

    def start_new_chat(self):
        """Start over at once, offering Undo when a draft or chips were cleared."""
        if self.navigation_blocked("starting a new chat"):
            return False
        snapshot = self.draft_snapshot()
        self.reset()
        if snapshot[0] or snapshot[3]:
            self.undo = snapshot
            self.undo_bar.set_visible(True)
            if hasattr(self.undo_bar, "announce"):
                self.undo_bar.announce("Draft cleared. Press Ctrl+Z to undo.",
                                       Gtk.AccessibleAnnouncementPriority.MEDIUM)
            self.resize_thread()
        return True

    def undo_new_chat(self):
        snapshot = self.undo
        self.expire_undo()
        if snapshot is None or self.busy:
            return
        text, cursor, bound, items = snapshot
        self._undoing = True
        try:
            self.items[:] = items
            self.draw_chips()
            self.fill(text)
            self.buffer.select_range(self.buffer.get_iter_at_offset(cursor),
                                     self.buffer.get_iter_at_offset(bound))
        finally:
            self._undoing = False
        self.editor.scroll_mark_onscreen(self.buffer.get_insert())
        self.editor.grab_focus()

    def expire_undo(self, *_):
        if getattr(self, "undo", None) is None or self._undoing:
            return
        self.undo = None
        self.undo_bar.set_visible(False)
        self.resize_thread()

    def draft_edited(self, *_):
        self.expire_undo()

    def draw_chips(self, added=False):
        self.expire_undo()
        Desktop.draw_chips(self, added)
        self.sync_outputs()

    def remove_item(self, button, item):
        self.expire_undo()
        Desktop.remove_item(self, button, item)
        self.sync_outputs()

    def do_shutdown(self):
        if self._idle_warm_timer is not None:
            GLib.source_remove(self._idle_warm_timer)
            self._idle_warm_timer = None
        if self.window:
            for _ in self.each_chat():
                self.card_host.stop()
                self.voice_end(True, sync=True)
                if self.visual_bridge:
                    self.visual_bridge.close()
            if getattr(self, "workspace", None) is not None:
                self.workspace.close()
            if self.app_mode:
                self.save_app_size()
        self.stop_refresh()
        kill_all()
        for _ in self.each_chat():
            self.backend.close()
        Adw.Application.do_shutdown(self)


install(Launcher)


def remove_shortcuts():
    """gnopilot --remove-shortcuts, for before a system package is removed. Opens no window."""
    problems = desktops.remove_everywhere()
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        print("Gnopilot’s shortcuts and autostart are removed, and your desktop has its keys back.")
    if desktops.backend().mode() == "manual":
        print("If you added a shortcut to your desktop’s settings yourself, remove it there.")
    return int(bool(problems))


def main(argv=None):
    argv = sys.argv if argv is None else argv
    if argv[1:] == ["--remove-shortcuts"]:
        return remove_shortcuts()
    return Launcher().run(argv)


if __name__ == "__main__":
    sys.exit(main())
