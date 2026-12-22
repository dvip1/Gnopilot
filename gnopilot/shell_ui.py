"""Shell mode in the composer: "!" runs a command in the chat's folder, with its output in the thread."""
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, Gtk
import shlex

from . import desktops, shell
from .activity import COMMAND_SECONDS, duration
from .answers import SHORT_COMMAND, SHORT_OUTPUT, CopyButton, selectable
from .const import TOOL_PANEL_HEIGHT
from .desktop import TextBlock, home_path, keycap
from .tabs import bound, in_front

VERTICAL = Gtk.Orientation.VERTICAL
REMEMBERED = 200    # Commands Up can bring back. In memory only: a command can hold a password.
ATTACHED = 3        # The latest commands go with the next message by themselves.
REDRAW_MS = 90
SHOWN_LINES = 500   # Thousands of short lines take too long to lay out. Copy Output has more.
LIVE = 4_000, 100   # Characters and lines shown while it runs, when every bit of new output is drawn.
SHELL_CSS = """
.shell-mark { min-width: 34px; min-height: 34px; padding: 0; border-radius: 17px; color: var(--accent-color);
              background: color-mix(in srgb, var(--accent-color) 18%, transparent); }
/* Nothing to expand: no arrow. */
.shell-run.closed image.expander-row-arrow { -gtk-icon-size: 1px; min-width: 0; margin: 0; opacity: 0; }
.shell-run row.header label.title { font-family: monospace; font-size: 95%; }
.shell-run .tool-footer button.toggle:checked { opacity: 1; }
"""


class ShellDraft(str):
    """A draft written in shell mode, so that bringing it back also brings back the mode."""


class ShellBlock(TextBlock):
    """A command's output as an attachment: `content` is what the preview shows and what the agent reads."""
    icon = "utilities-terminal-symbolic"

    def __init__(self, content, summary, failed):
        super().__init__({"type": "text", "text": shell.shell_context(content)}, content)
        self.summary = summary
        self.failed = failed


def name_button(button, text):
    button.set_tooltip_text(text)
    button.update_property([Gtk.AccessibleProperty.LABEL], [text])
    return button


class ShellRun(Gtk.ListBox):
    """One command of the user's: its state, live output, and what can be done with it."""

    def __init__(self, app, text, folder, place):
        super().__init__(selection_mode=Gtk.SelectionMode.NONE)
        for name in ("boxed-list", "activity-list", "shell-run", "arrive"):
            self.add_css_class(name)
        self.text, self.folder, self.place = text, folder, place
        self.limit = app.settings.replies.tool_output_limit
        self.command = None
        self.error = ""
        self.item = None
        self.follow = True

        first, more, _ = text.partition("\n")
        self.row = Adw.ExpanderRow(title=first + (" …" if more else ""), use_markup=False, title_lines=1,
                                   subtitle_lines=1, expanded=True)
        self.row.add_css_class("action")
        self.row.set_tooltip_text(home_path(folder))
        self.state = Gtk.Stack(valign=Gtk.Align.CENTER)
        self.state.add_named(Adw.Spinner(width_request=16, height_request=16), "running")
        self.state_icon = Gtk.Image(pixel_size=16)
        self.state.add_named(self.state_icon, "icon")
        self.row.add_prefix(self.state)
        self.time = Gtk.Label(visible=False, css_classes=["caption", "numeric", "dim-label"])
        self.row.add_suffix(self.time)
        self.stop = name_button(Gtk.Button(label="Stop", valign=Gtk.Align.CENTER, focus_on_click=False),
                                "Stop Command (Ctrl+.)")
        self.stop.connect("clicked", lambda *_: self.stop_command())
        self.row.add_suffix(self.stop)
        self.terminal = Gtk.Button(label="Run in Terminal", valign=Gtk.Align.CENTER, visible=False,
                                   focus_on_click=False)
        self.terminal.connect("clicked", bound(app, lambda *_: app.open_terminal(folder, text)))
        self.row.add_suffix(self.terminal)

        content = Gtk.Box(orientation=VERTICAL, css_classes=["tool-content"])
        if more or len(first) > SHORT_COMMAND:
            source = Gtk.Box(spacing=6, css_classes=["well", "tool-command"])
            source.append(Gtk.Label(label="$", valign=Gtk.Align.START,
                                    css_classes=["monospace", "caption", "tool-command-prefix"]))
            full = selectable("monospace", "caption", "tool-command-text")
            full.set_hexpand(True)
            full.set_text(text)
            source.append(full)
            content.append(source)
        self.body = selectable("monospace", "caption")
        self.body.set_valign(Gtk.Align.START)
        self.body.set_yalign(0)
        self.scroll = Gtk.ScrolledWindow(child=self.body, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                         max_content_height=TOOL_PANEL_HEIGHT, propagate_natural_height=True,
                                         overlay_scrolling=False)
        adjustment = self.scroll.get_vadjustment()
        adjustment.connect("value-changed", self._scrolled)
        adjustment.connect("changed", self._grown)
        self.well = Gtk.Box(orientation=VERTICAL, css_classes=["well", "tool-output"], visible=False)
        self.well.append(self.scroll)
        content.append(self.well)
        footer = Gtk.Box(spacing=2, css_classes=["tool-footer"])
        self.summary = Gtk.Label(xalign=0, hexpand=True, css_classes=["caption", "dim-label"])
        footer.append(self.summary)
        self.attach = Gtk.ToggleButton(icon_name="mail-attachment-symbolic", focus_on_click=False, visible=False,
                                       valign=Gtk.Align.CENTER)
        self.attach.add_css_class("flat")
        self.attach.add_css_class("quiet")
        self.attach.connect("toggled", bound(app, lambda button: app.toggle_output(self, button.get_active())))
        footer.append(self.attach)
        self.again = name_button(Gtk.Button(icon_name="view-refresh-symbolic", focus_on_click=False, visible=False,
                                            valign=Gtk.Align.CENTER, css_classes=["flat", "quiet"]), "Run Again")
        self.again.connect("clicked", bound(app, lambda *_: app.run_command(text, folder)))
        footer.append(self.again)
        self.copy = CopyButton("Copy Output", self.output)
        footer.append(self.copy)
        content.append(footer)
        self.row.add_row(Gtk.ListBoxRow(activatable=False, selectable=False, child=content,
                                        css_classes=["action-detail"]))
        self.append(self.row)
        self.set_attached(False)

    def output(self):
        return self.command.output.text(shell.KEEP_HEAD + shell.KEEP_TAIL)[0] if self.command else ""

    def _scrolled(self, adjustment):
        self.follow = adjustment.get_upper() - adjustment.get_page_size() - adjustment.get_value() < 16

    def _grown(self, adjustment):
        end = max(0, adjustment.get_upper() - adjustment.get_page_size())
        if self.follow and end != adjustment.get_value():
            adjustment.set_value(end)
            GLib.idle_add(self.scroll.get_child().queue_allocate)  # As in Launcher.scroll_end.

    def stop_command(self):
        if self.command is None or self.command.done:
            return
        self.command.stop(now=self.command.stopped)  # Pressed again: don't wait for it to finish cleanly.
        self.draw()

    def set_attached(self, on):
        if self.attach.get_active() != on:
            self.attach.set_active(on)
        name_button(self.attach, "Leave Out of Next Message" if on else "Attach to Next Message")

    def needs_terminal(self):
        """It was not run: it would only fail without a terminal."""
        self.row.set_subtitle("Needs a terminal, so it was not run here")
        self.state_icon.set_from_icon_name("utilities-terminal-symbolic")
        self.state_icon.add_css_class("dim-label")
        self.state.set_visible_child_name("icon")
        self.stop.set_visible(False)
        self.terminal.set_visible(True)
        self.row.set_expanded(False)
        self.row.set_enable_expansion(False)
        self.add_css_class("closed")

    def draw(self):
        command = self.command
        done = command is None or command.done
        text, shortened = command.output.text(*((self.limit, SHOWN_LINES) if done else LIVE)) if command else (self.error, False)
        if text != self.body.get_text():
            self.body.set_text(text)
        self.well.set_visible(bool(text))
        short = sum(max(1, (len(line) + 71) // 72) for line in text.split("\n")) <= SHORT_OUTPUT
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.NEVER if short else Gtk.PolicyType.AUTOMATIC)
        self.scroll.set_min_content_height(-1 if short else TOOL_PANEL_HEIGHT)

        failed = command is None or command.failed
        no_terminal = bool(done and failed and command and shell.TTY_ERROR.search(text[-4000:]))
        if not done:
            where = "Stopping…" if command.stopped else f"Running in {self.place}"
        elif command is None:
            where = f"Could not run in {self.place}"
        elif command.stopped:
            where = f"Stopped in {self.place}"
        elif no_terminal:
            where = "Failed because it needs a terminal"
        elif failed:
            how = "with " + shell.outcome(command).lower() if command.code > 0 else (
                f"by signal {-command.code}")
            where = f"{'Failed' if command.code > 0 else 'Ended'} {how} in {self.place}"
        else:
            where = f"Done in {self.place}"
        self.row.set_subtitle(where)
        self.row.update_property([Gtk.AccessibleProperty.LABEL], [f"{self.row.get_title()}, {where}"])
        self.terminal.set_visible(no_terminal)
        self.stop.set_visible(not done)
        self.stop.set_label("Force Stop" if command and command.stopped else "Stop")
        self.state.set_visible_child_name("icon" if done else "running")
        self.state_icon.set_from_icon_name(
            "media-playback-stop-symbolic" if command and command.stopped else
            "dialog-error-symbolic" if failed else "utilities-terminal-symbolic")
        self.state_icon.set_css_classes(["error" if failed and done else "dim-label"])
        self.tick()

        lines = command.output.lines if command and text else 0
        parts = [f"{lines:,} line" + ("" if lines == 1 else "s")] if lines else []
        if not text:
            parts = ["No output" if done else "Waiting for output…"]
        if shortened and done:
            parts.append("shortened")
        self.summary.set_label(", ".join(parts))
        self.again.set_visible(done)
        self.copy.set_visible(bool(command and text))

    def tick(self):
        seconds = self.command.seconds if self.command else 0
        self.time.set_label(duration(seconds))
        self.time.set_visible(seconds >= COMMAND_SECONDS)
        return bool(self.command and not self.command.done)


class Shell:
    """Mixin on Launcher, ahead of the palette: shell mode, its history, and the commands of each chat."""

    def init_shell(self):
        """What every chat shares."""
        self.shell_history = []

    def build_shell(self, line, placeholder):
        """The parts of one composer: the mark that takes Pip's place, and the placeholder."""
        self.shell_runs = []
        self.shell_mark = Gtk.Button(icon_name="utilities-terminal-symbolic", valign=Gtk.Align.START, visible=False,
                                     focus_on_click=False)
        for name in ("flat", "circular", "shell-mark"):
            self.shell_mark.add_css_class(name)
        name_button(self.shell_mark, "Exit Shell Mode (Esc)")
        self.shell_mark.connect("clicked", bound(self, lambda *_: (self.leave_shell(), self.editor.grab_focus())))
        line.insert_child_after(self.shell_mark, self.mark)
        self.shell_hint = Gtk.Box(spacing=12, visible=False, hexpand=True)
        self.shell_hint_label = Gtk.Label(xalign=0, hexpand=True, ellipsize=3, css_classes=["hint", "dim-label"])
        self.shell_hint.append(self.shell_hint_label)
        leave = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER, margin_end=4,
                        css_classes=["slash-hint", "caption", "dim-label"])
        leave.append(keycap("Esc", dim=False))
        leave.append(Gtk.Label(label="Exit Shell"))
        self.shell_hint.append(leave)
        placeholder.append(self.shell_hint)
        self.buffer.connect("insert-text", bound(self, self.shell_typed))

    # The folder

    def chat_folder(self):
        """Where this chat works, and what to call it."""
        folder = Path(self._agent_workspace or self.backend.cwd)
        if project := self.project_map().owner(folder):
            return folder, self.project_map().label(project)
        if info := self.current_space_info():
            return folder, self.topic_name(info)
        if folder == self.scratch_dir():
            return folder, "the chat folder"
        return folder, home_path(folder)

    def open_terminal(self, folder=None, command=None):
        folder = Path(folder or self.chat_folder()[0])
        if folder == self.scratch_dir():
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not folder.is_dir():
            self.notice("Folder unavailable.")
            return
        preferred = [GLib.getenv("TERMINAL")]
        source = Gio.SettingsSchemaSource.get_default()
        prefix = {"cinnamon": "org.cinnamon.desktop.default-applications", "mate": "org.mate.applications"}.get(
            desktops.detect(), "org.gnome.desktop.default-applications")
        schema = prefix + ("-terminal" if prefix == "org.mate.applications" else ".terminal")
        if source is not None and source.lookup(schema, True):
            preferred.append(Gio.Settings.new(schema).get_string("exec"))
        argv = shell.terminal_argv(folder, command, preferred)
        if argv is None:
            self.notice("No terminal app found.")
            return
        self.launch_terminal(argv)

    def launch_terminal(self, argv):
        try:
            # "%" would start a desktop-file code here.
            app = Gio.AppInfo.create_from_commandline(shlex.join(argv).replace("%", "%%"), "Terminal",
                                                      Gio.AppInfoCreateFlags.SUPPORTS_STARTUP_NOTIFICATION)
            app.launch([], self.window.get_display().get_app_launch_context())
        except GLib.Error as error:
            self.notice(error.message)

    # The mode

    def input(self):
        text = super().input()
        return ShellDraft(text) if self.shell_mode else text

    def fill(self, text):
        """Text put in the composer is a message, unless it was written as a command."""
        self._shell_filling = True
        try:
            (self.enter_shell if isinstance(text, ShellDraft) else self.leave_shell)()
            super().fill(text)
        finally:
            self._shell_filling = False

    def refresh(self):
        if not self.shell_mode:
            super().refresh()
            return
        self.search_id += 1  # A path or an "=" starts no search here.
        if self.reveal.get_reveal_child():
            self.show_rows([])

    def shell_typed(self, buffer, _where, text, _length):
        """Switch to shell mode when "!" is the first thing typed or pasted, instead of inserting it."""
        if (self.shell_mode or self._shell_filling or buffer.get_char_count() or self.saved_draft is not None
                or not text.startswith("!") or text.startswith("![")):  # That is a picture in Markdown.
            return
        buffer.stop_emission_by_name("insert-text")
        self.enter_shell()
        if text[1:]:
            buffer.insert_at_cursor(text[1:])

    def start_shell(self):
        """From quick actions, where there may be a draft."""
        if self.input():
            self.notice("Send or clear your draft before running a command.")
            return
        self.enter_shell()
        self.editor.grab_focus()

    def enter_shell(self):
        if self.shell_mode:
            return
        self.shell_mode = True
        self._shell_at = None
        self.mark.set_visible(False)
        self.shell_mark.set_visible(True)
        self.editor.add_css_class("monospace")
        prompt = f"Run a command in {self.chat_folder()[1]}"
        self.shell_hint_label.set_label(prompt)
        self.editor.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                    [prompt, "Enter runs · Up brings back earlier commands · Escape exits shell mode"])
        self.editor.announce("Shell mode. " + prompt, Gtk.AccessibleAnnouncementPriority.MEDIUM)
        self.changed()

    def leave_shell(self):
        """Back to a message. A command typed so far stays as text."""
        if not self.shell_mode:
            return
        self.shell_mode = False
        self.shell_mark.set_visible(False)
        self.mark.set_visible(True)
        self.editor.remove_css_class("monospace")
        self.editor.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                    ["Message to agent", "Enter sends · Shift+Enter adds a line · / opens quick actions"])
        self.changed()

    def shell_button(self):
        """The round button runs the command. With nothing typed it still stops the agent."""
        if not self.shell_mode or self.busy and not self.buffer.get_char_count():
            return
        self.button.set_icon_name("media-playback-start-symbolic")
        name_button(self.button, "Run")
        self.button.set_tooltip_text("Run (Enter)")
        self.button.remove_css_class("busy")
        if self.buffer.get_char_count():
            self.button.set_sensitive(True)
            self.button.add_css_class("suggested-action")

    def shell_key(self, key, modifiers):
        """Keys that mean something else in shell mode. True when the key was used."""
        if not self.shell_mode or self.window.get_focus() is not self.editor or modifiers:
            return False
        insert = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        if key == Gdk.KEY_Escape and not self.recording:
            self.leave_shell()
        elif key == Gdk.KEY_BackSpace and insert.is_start() and not self.buffer.get_has_selection():
            self.leave_shell()  # Deletes the "!" that is no longer shown.
        elif key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.run_shell()
        elif key == Gdk.KEY_Up and insert.get_line() == 0:
            return self.recall(-1)
        elif key == Gdk.KEY_Down and insert.get_line() == self.buffer.get_line_count() - 1:
            return self.recall(1)
        else:
            return False
        return True

    def recall(self, step):
        """Earlier commands from any chat, and back down to what was being typed."""
        past = self.shell_history
        at = len(past) if self._shell_at is None else self._shell_at
        if not 0 <= at + step <= len(past):
            return bool(past)
        if at == len(past):
            self._shell_typing = str(self.input())
        at += step
        self.fill(ShellDraft(past[at] if at < len(past) else self._shell_typing))
        self._shell_at = at if at < len(past) else None
        return True

    # Commands

    def run_shell(self):
        """Enter or Run. Shell mode ends here, so the next line typed is a message unless it starts with "!"."""
        text = self.input().strip()
        if not text or self.recording:
            return
        self.expire_undo()
        self.fill("")
        if text in self.shell_history:
            self.shell_history.remove(text)
        self.shell_history = [*self.shell_history, text][-REMEMBERED:]
        self.run_command(text)

    def run_command(self, text, folder=None):
        place = self.chat_folder()
        if folder is not None and folder != place[0]:
            project = self.project_map().owner(folder)
            place = folder, self.project_map().label(project) if project else home_path(folder)
        run = ShellRun(self, text, *place)
        if shell.needs_terminal(text):
            run.needs_terminal()
        else:
            self._start_command(run)
        self.notice("")
        self.follow = True
        self.history.show()
        if self.busy and self.progress is not None and self.progress.get_parent() is self.thread:
            self.add(run)  # The agent's status stays last.
        else:
            self.thread.append(run)
        self.update_divider()
        self.resize_thread()
        self.schedule_compact_fit()
        self.queue_tabs()
        return run

    def _start_command(self, run):
        waiting = []
        redraw = bound(self, lambda: self._command_changed(run, waiting))

        def notify():  # Called from the command's thread, as often as it prints.
            if not waiting:
                waiting.append(True)
                GLib.timeout_add(REDRAW_MS, redraw)
        try:
            if run.folder == self.scratch_dir():
                run.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            run.command = shell.Command(run.text, run.folder, notify)
        except (OSError, ValueError) as error:
            run.error = "Folder unavailable" if not run.folder.is_dir() else str(error)
            run.draw()
            return
        self.shell_runs.append(run)
        run.draw()
        GLib.timeout_add_seconds(1, bound(self, run.tick))

    def _command_changed(self, run, waiting):
        waiting.clear()
        if run not in self.shell_runs:
            return False  # The chat was cleared meanwhile.
        done = run.command.done
        run.draw()
        self.schedule_compact_fit()
        if not self.follow and self.history.get_visible() and not self.unseen:
            self.mark_unseen(True)
        if done:
            self._command_ended(run)
        return False

    def _command_ended(self, run):
        command = run.command
        self.shell_runs.remove(run)
        if self.agent_ready():
            seconds = command.seconds
            run.item = (f"Output of {run.row.get_title()}", ShellBlock(
                shell.summary(command, home_path(run.folder), duration(seconds) if seconds >= 1 else ""),
                f"{shell.outcome(command)}, {run.summary.get_label().lower()}", command.failed))
            run.attach.set_visible(True)
            self.attach_output(run)
        if not in_front(self):
            self.chat.ran = True
        elif self.workspace is not None:
            self.workspace.queue_refresh()
        self.queue_tabs()
        run.announce(f"{run.row.get_title()}. {run.row.get_subtitle()}", Gtk.AccessibleAnnouncementPriority.LOW)
        if not command.stopped:
            self.inform("Command Failed" if command.failed else "Command Finished",
                        "oops" if command.failed else "done")

    def stop_command(self):
        """Ctrl+. when the agent has nothing to stop: the command started last."""
        if self.shell_runs:
            self.shell_runs[-1].stop_command()

    def end_shell(self):
        """The chat is cleared or closed: stop what it started, and don't report back."""
        for run in self.shell_runs or ():
            run.command.stop(now=True)
        self.shell_runs = []
        if not self.chat.closed:
            self.leave_shell()

    # What goes with the next message

    def agent_ready(self):
        return not (self.local_only or self.backend.unavailable and not self.backend.command)

    def output_items(self):
        return [item for item in self.items if isinstance(item[1], ShellBlock)]

    def own_items(self, items=None):
        """What the user attached. Command output arrives by itself, so it is no draft to protect."""
        return [item for item in (self.items if items is None else items) if not isinstance(item[1], ShellBlock)]

    def drop_outputs(self):
        if self.output_items():
            self.items[:] = self.own_items()
            self.draw_chips()

    def attach_output(self, run):
        """The latest commands go along by themselves; what the user attached is never pushed out."""
        if run.item in self.items:
            return
        shown = self.output_items()
        if len(shown) >= ATTACHED or shown and len(self.items) >= 8:
            self.items.remove(shown[0])
            self.draw_chips()
        if len(self.items) < 8:
            self.attach(*run.item)
        self.sync_outputs()

    def toggle_output(self, run, on):
        if run.item is None or on == (run.item in self.items):
            return
        if on:
            self.attach(*run.item)
        else:
            self.remove_item(None, run.item)
        self.sync_outputs()

    def sync_outputs(self):
        """A chip was removed or sent: show it on the command too."""
        child = self.thread.get_first_child()
        while child:
            if isinstance(child, ShellRun):
                child.set_attached(child.item is not None and child.item in self.items)
            child = child.get_next_sibling()

    def output_suggestions(self):
        """What to ask about the last command, when its output is attached."""
        if not self.items or not isinstance(self.items[-1][1], ShellBlock):
            return []
        fix = [("Fix", "This command failed. Find out why and fix it.")] if self.items[-1][1].failed else []
        return [*fix, ("Explain", "Explain the output of this command.")]

    # From a reply

    def use_command(self, text):
        """Put a command from a reply in the composer. Only the user's Enter runs it."""
        if self.busy:
            self.notice("Wait for the reply to finish before using its command.")
        elif self.input() and self.input() != text or self.saved_draft is not None:
            self.notice("Send or clear your draft before using this command.")
        else:
            self.fill(ShellDraft(text))
