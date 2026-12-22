"""How subagents look: one line each in the chat and in the panel, and a page with what one did."""
import re

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from .activity import duration  # noqa: E402
from .answers import CopyButton, Tool, selectable  # noqa: E402
from .const import TOOL_OUTPUT_LIMIT  # noqa: E402

VERTICAL = Gtk.Orientation.VERTICAL
SHOWN = 5          # Rows of one group in the chat before the rest folds away.
TASK_LINES = 4
LINE_CHARS = 56    # About one line of the task at the panel's usual width.
_MARKUP = re.compile(r"^[#>\-*\s]+|[*`]+|\[([^\]]+)\]\([^)]*\)")


def first_line(text):
    """The first line of a report, without its Markdown marks."""
    for line in text.splitlines():
        if plain := " ".join(_MARKUP.sub(lambda match: match[1] or "", line).split()):
            return plain[:200]
    return ""


def opening(text):
    """The start of a long task, about TASK_LINES lines of it."""
    lines, room = [], TASK_LINES
    for line in text.splitlines():
        if room <= 0:
            break
        lines.append(line if len(line) <= room * LINE_CHARS else line[:room * LINE_CHARS].rsplit(" ", 1)[0])
        room -= max(1, -(-len(line) // LINE_CHARS))
    short = "\n".join(lines).rstrip()
    return text if len(short) >= len(text.rstrip()) else short.rstrip(".,;:") + "…"


def describe_state(record):
    """What a subagent is doing, or how it ended, in one line."""
    if record.status == "pending":
        return "Starting…"
    if record.status == "running":
        return record.progress or "Working…"
    said = first_line(record.result)
    if record.status == "completed":
        return said or "Finished"
    if record.status == "failed":
        return f"Failed: {said}" if said else "Failed"
    return {"interrupted": "Stopped", "closed": "Closed", "unavailable": "Not found"}.get(
        record.status, said or "Outcome not reported")


class SubagentRow(Adw.ActionRow):
    """One subagent: state, name, what it is doing and for how long."""

    def __init__(self, ident, activate):
        super().__init__(use_markup=False, title_lines=1, subtitle_lines=1, activatable=True)
        self._subagent_id = ident
        self.record = None
        self.state = Gtk.Stack(valign=Gtk.Align.CENTER)
        self.state.add_named(Adw.Spinner(width_request=16, height_request=16), "running")
        self.icon = Gtk.Image(pixel_size=16)
        self.state.add_named(self.icon, "icon")
        self.add_prefix(self.state)
        self.time = Gtk.Label(valign=Gtk.Align.CENTER, visible=False, css_classes=["caption", "numeric", "dim-label"])
        self.add_suffix(self.time)
        self.add_suffix(Gtk.Image(icon_name="go-next-symbolic", css_classes=["dim-label"]))
        self.connect("activated", lambda *_: activate(self._subagent_id))

    def update(self, record):
        self.record = record
        text = describe_state(record)
        self.set_title(record.name)
        self.set_subtitle(text)
        self.set_tooltip_text(record.name)
        self.state.set_visible_child_name("running" if record.is_active else "icon")
        self.icon.set_from_icon_name(record.status_icon)
        self.icon.set_css_classes(["error" if record.status == "failed" else "dim-label"])
        self.update_property([Gtk.AccessibleProperty.LABEL], [f"{record.name}, {record.status_label}, {text}"])
        self.tick()

    def tick(self):
        seconds = self.record.seconds() if self.record else None
        self.time.set_visible(seconds is not None and seconds >= 1)
        self.time.set_label(duration(seconds) if seconds else "")


class Clock:
    """Keeps the times of running subagents going while `widget` is on screen."""

    def __init__(self, widget, rows):
        self.rows, self.widget, self.source = rows, widget, None
        widget.connect("map", lambda *_: self.wind())
        widget.connect("unmap", lambda *_: self.halt())

    def wind(self):
        if self.source is None and self.widget.get_mapped() and self.running():
            self.source = GLib.timeout_add_seconds(1, self.tick)

    def halt(self):
        if self.source is not None:
            GLib.source_remove(self.source)
            self.source = None

    def running(self):
        return any(row.record and row.record.is_active for row in self.rows())

    def tick(self):
        for row in self.rows():
            row.tick()
        if self.running():
            return True
        self.source = None
        return False


class SubagentGroup(Gtk.Box):
    """The subagents that were started at one point of a chat."""

    def __init__(self, activate):
        super().__init__(orientation=VERTICAL, css_classes=["arrive"])
        self.activate = activate
        self.rows = {}
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list", "subagents"])
        self.list.update_property([Gtk.AccessibleProperty.LABEL], ["Subagents"])
        self.append(self.list)
        self.more = Adw.ButtonRow(visible=False)
        self.more.connect("activated", self.show_all)
        self.list.append(self.more)
        self.open = False
        self.clock = Clock(self, lambda: self.rows.values())

    def show_all(self, *_):
        hidden = next((row for row in self.rows.values() if not row.get_visible()), None)
        self.open = True
        self.fold()
        if hidden:
            hidden.grab_focus()

    def fold(self):
        rows = list(self.rows.values())
        # A single extra row takes no more space than the button that would hide it.
        folded = not self.open and len(rows) > SHOWN + 1
        for index, row in enumerate(rows):
            row.set_visible(not folded or index < SHOWN)
        self.more.set_visible(folded)
        self.more.set_title(f"Show {len(rows) - SHOWN} More")

    def update(self, record):
        row = self.rows.get(record.subagent_id)
        if row is None:
            row = self.rows[record.subagent_id] = SubagentRow(record.subagent_id, self.activate)
            self.list.insert(row, len(self.rows) - 1)
            self.fold()
        row.update(record)
        self.clock.wind()

    def rename(self, old, new):
        """An agent may name a subagent only after it announced one."""
        self.rows = {new if ident == old else ident: row for ident, row in self.rows.items()}
        self.rows[new]._subagent_id = new

    def discard(self, ident):
        self.list.remove(self.rows.pop(ident))
        self.set_visible(bool(self.rows))
        self.fold()


class SubagentPage(Gtk.ScrolledWindow):
    """Everything known about one subagent: its task, its report, and what it did."""

    def __init__(self, app, open_file):
        super().__init__(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.app, self.open_file = app, open_file
        # Moving the focus through text to read it should not select all of it.
        Gtk.Settings.get_default().set_property("gtk-label-select-on-focus", False)
        self.box = Gtk.Box(orientation=VERTICAL, spacing=20,
                           margin_top=18, margin_bottom=20, margin_start=14, margin_end=14)
        self.set_child(Adw.Clamp(child=self.box, maximum_size=520))
        self.ident = None

        self.task_group = Adw.PreferencesGroup(title="Task")
        self.task = selectable()
        self.task.set_hexpand(True)
        self.task_text = ""
        self.task_more = Gtk.Button(label="Show All", halign=Gtk.Align.START, css_classes=["flat", "caption"])
        self.task_more.connect("clicked", lambda *_: self.unfold_task(True))
        self.about = Gtk.Label(xalign=0, wrap=True, css_classes=["caption", "dim-label"])
        self.task_group.add(self._card(self.task, self.task_more, self.about))

        self.result_group = Adw.PreferencesGroup(title="Result")
        self.copy = CopyButton("Copy Result", lambda: self.result_text)
        self.result_group.set_header_suffix(self.copy)
        self.result_slot = self._card()
        self.result_group.add(self.result_slot)
        self.result_text = ""

        self.files = None
        self.steps_group = Adw.PreferencesGroup(title="Activity")
        self.steps_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE,
                                      css_classes=["boxed-list", "activity-list"])
        self.steps_group.add(self.steps_list)
        for group in (self.task_group, self.result_group, self.steps_group):
            self.box.append(group)
        self.clear()

    @staticmethod
    def _card(*children):
        card = Gtk.Box(orientation=VERTICAL, spacing=6, css_classes=["card", "subagent-card"])
        for child in children:
            card.append(child)
        return card

    def clear(self):
        self.step_rows, self.seen = {}, {}
        self.steps_list.remove_all()
        self.empty = Adw.ActionRow(use_markup=False, css_classes=["dim-label"])
        self.steps_list.append(self.empty)
        self.result_text = None
        self.unfold_task(False)

    def unfold_task(self, everything):
        self.task_open = everything
        text = self.task_text if everything else opening(self.task_text)
        self.task.set_text(text)
        self.task_more.set_visible(text != self.task_text)

    def show(self, record, parent=None, related=()):
        adj = self.get_vadjustment()
        following = record.is_active and adj.get_value() + adj.get_page_size() >= adj.get_upper() - 24
        fresh = record.subagent_id != self.ident
        if fresh:
            self.ident = record.subagent_id
            self.clear()
            adj.set_value(0)
        task = record.task or record.title
        if self.task_text != task:
            self.task_text = task
            self.unfold_task(self.task_open)
        about = [record.kind.replace("-", " ").capitalize() if record.kind else "",
                 f"Started by {parent.name}" if parent else "",
                 f"{record.tokens:,} tokens" if record.tokens else ""]
        self.about.set_label(" · ".join(filter(None, about)))
        self.about.set_visible(any(about))
        self._show_result(record)
        self._show_steps(record)
        self._show_files(related)
        if following and not fresh:
            GLib.idle_add(lambda: adj.set_value(adj.get_upper() - adj.get_page_size()) and False)

    def _show_result(self, record):
        text = "" if record.is_active else record.result
        self.result_group.set_visible(bool(text))
        if text == self.result_text:
            return
        self.result_text = text
        while child := self.result_slot.get_first_child():
            self.result_slot.remove(child)
        self.result_group.set_title("Error" if record.status == "failed" else "Result")
        if text:
            self.result_slot.append(self.app.answer_view(text, replay=True))

    def _show_steps(self, record):
        steps = record.steps
        # The last message is the result, which has its own place above.
        if steps and not record.is_active and steps[-1].get("text", "").strip() == record.result.strip():
            steps = steps[:-1]
        wanted = {step["id"] for step in steps}
        for ident in [ident for ident in self.step_rows if ident not in wanted]:
            self.steps_list.remove(self.step_rows.pop(ident))
            self.seen.pop(ident)
        for step in steps:
            ident = step["id"]
            if self.seen.get(ident) is step:
                continue
            self.seen[ident] = step
            row = self.step_rows.get(ident)
            if step["kind"] == "tool":
                if row is None:
                    row = Tool(TOOL_OUTPUT_LIMIT)
                    self.steps_list.append(row)
                row.update(step["call"])
            else:
                if row is None:
                    row = self._note(step["kind"])
                    self.steps_list.append(row)
                row.text.set_text(step["text"].strip())
            self.step_rows[ident] = row
        for row in self.step_rows.values():
            if isinstance(row, Tool) and not record.is_active:
                row.end("stopped" if record.status == "interrupted" else "unknown")
        note = ("Waiting for its first action" if record.is_active else
                "Loading…" if record.has_more else "No steps reported") if not steps else (
                f"{record.dropped} earlier steps are not shown" if record.dropped else "")
        self.empty.set_title(note)
        self.empty.set_visible(bool(note))

    @staticmethod
    def _note(kind):
        row = Gtk.ListBoxRow(activatable=False, selectable=False)
        box = Gtk.Box(spacing=12, css_classes=["subagent-note"])
        icon = Gtk.Image(icon_name="dialog-error-symbolic" if kind == "error" else "chat-message-new-symbolic",
                         pixel_size=16, valign=Gtk.Align.START, css_classes=["error" if kind == "error" else "dim-label"])
        row.text = selectable()
        row.text.set_hexpand(True)
        box.append(icon)
        box.append(row.text)
        row.set_child(box)
        return row

    def _show_files(self, related):
        if getattr(self, "related", None) == related and self.files:
            return
        self.related = related
        if self.files:
            self.box.remove(self.files)
            self.files = None
        if related:
            self.files = Adw.PreferencesGroup(title="Related Files")
            for rel, line in related:
                row = Adw.ActionRow(title=rel.rsplit("/", 1)[-1], subtitle=rel if line <= 1 else f"{rel}:{line}",
                                    use_markup=False, activatable=True, title_lines=1, subtitle_lines=2)
                row.add_prefix(Gtk.Image(icon_name="text-x-generic-symbolic"))
                row.add_suffix(Gtk.Image(icon_name="go-next-symbolic", css_classes=["dim-label"]))
                row.connect("activated", lambda *_, path=rel, at=line: self.open_file(path, at))
                self.files.add(row)
            self.box.insert_child_after(self.files, self.result_group)


class Subagents:
    """The launcher's side: subagents in the chat, and turns an agent starts by itself."""

    def subagent_event(self, value):
        provider, session, payload = value
        workspace = getattr(self, "workspace", None)
        if workspace is None or provider != self.backend.instance_id or session not in (
                self.backend.session, self.backend.loading):
            return
        record = workspace.ingest_subagent(provider, session, payload)
        if record is None:
            return
        self.place_subagent(record)
        if self.busy and not self.approvals and self.status_phase and (
                self.status_phase[0] in ("waiting", "writing") or str(self.status_phase[0]).startswith("Waiting for")):
            running = self.running_subagents()
            if running and self.response is None:
                self.set_status(f"Waiting for {running} subagent" + ("" if running == 1 else "s"))
            elif not running and str(self.status_phase[0]).startswith("Waiting for"):
                self.set_status("waiting")

    def place_subagent(self, record):
        """Show it where it was started, once. Later news only changes that line."""
        ident = record.subagent_id
        if record.parent_id:
            return  # It is listed in the panel, with the subagent that started it.
        for early in (f"pending:{call}" for call in record.call_ids):
            if early != ident and early in self.subagent_groups:
                if ident in self.subagent_groups:
                    self.subagent_groups.pop(early).discard(early)  # It was already known by its own name.
                    continue
                group = self.subagent_groups[ident] = self.subagent_groups.pop(early)
                group.rename(early, ident)
        group = self.subagent_groups.get(ident)
        if group is None:
            working = self.progress is not None and self.progress.get_parent() is self.thread
            last = self.progress.get_prev_sibling() if working else self.thread.get_last_child()
            group = last if isinstance(last, SubagentGroup) else None
            if group is None:
                group = SubagentGroup(self.open_subagent)
                if working:
                    self.add(group)
                else:
                    self.thread.append(group)
            self.subagent_groups[ident] = group
            self.response = None
        group.update(record)

    def open_subagent(self, ident):
        self.set_app_mode(True)
        self.workspace.show_page("subagents")
        self.workspace.open_subagent(ident)

    def running_subagents(self):
        """How many subagents of this chat still work, also after the reply is finished."""
        workspace, backend = getattr(self, "workspace", None), self.backend
        if workspace is None or not backend.session:
            return 0
        return len(workspace.subagent_store.list_for(backend.instance_id, backend.session)[0])

    def wake(self):
        """The agent goes on by itself: a subagent finished after the reply did."""
        self.last_answer = ""
        self._answer_chunks.clear()
        self._turn_chunks.clear()
        self.busy = self.chat.woken = True
        if self.latest_actions:
            self.latest_actions.hide()
        if self.edit_prompt:
            self.edit_prompt.hide()
        self.response = None
        self.tools = {}
        self.denied = set()
        self.start_progress("waiting")
        self.changed()
        self.queue_tabs()
        self.resize_thread()
