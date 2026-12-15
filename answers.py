"""Selectable, streaming Markdown replies and compact tool activity."""
import difflib
import re
from itertools import groupby

from gi.repository import Adw, Gtk, GLib, Pango

VERTICAL = Gtk.Orientation.VERTICAL
CODE = '<span font_family="monospace" background="#808080" bgalpha="16%">'
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
INLINE = re.compile(r"`([^`\n]+)`|\*\*([^*\n]+)\*\*")


def blocks(text):
    """Yield (language or None for prose, content), including an open streaming fence."""
    lines = []
    fence = None
    for line in text.replace("\r\n", "\n").split("\n"):
        match = FENCE.match(line)
        if not match:
            lines.append(line)
        elif fence is None:
            prose = "\n".join(lines).strip("\n")
            if prose:
                yield None, prose
            lines = []
            fence, info = match.groups()
            language = info.strip().split(maxsplit=1)[0] if info.strip() else ""
        elif match[1].startswith(fence) and not match[2].strip():
            yield language, "\n".join(lines)
            lines = []
            fence = None
        else:
            lines.append(line)
    tail = "\n".join(lines)
    if fence:
        yield language, tail
    elif tail.strip("\n"):
        yield None, tail.strip("\n")


def prose_markup(text):
    """Escape before inserting Pango tags. Never parse user HTML or style code as prose."""
    def inline(match):
        if match[1] is not None:
            return CODE + match[1] + "</span>"
        return "<b>" + match[2] + "</b>"

    def heading(match):
        size = ("x-large", "large", "medium")[min(len(match[1]), 3) - 1]
        return f'<span size="{size}" weight="bold">{match[2]}</span>'

    text = GLib.markup_escape_text(text)
    text = re.sub(r"(?m)^([ \t]*)[-*+][ \t]+(?=\S)", r"\1•  ", text)
    text = re.sub(r"(?m)^([ \t]*\d+[.)])[ \t]+", r"<b>\1</b>  ", text)
    text = INLINE.sub(inline, text)
    return re.sub(r"(?m)^(#{1,6})[ \t]+(.+)$", heading, text)


def markup(text):
    """Plain Pango version of the same Markdown subset for a single label."""
    return "\n".join(prose_markup(body) if lang is None else CODE + GLib.markup_escape_text(body) + "</span>"
                     for lang, body in blocks(text))


def selectable(*styles):
    return Gtk.Label(selectable=True, wrap=True, xalign=0, wrap_mode=Pango.WrapMode.WORD_CHAR,
                     css_classes=list(styles))


class CodeBlock(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=VERTICAL, spacing=4, css_classes=["code"])
        bar = Gtk.Box(spacing=6, css_classes=["answer-actions"])
        self.language = Gtk.Label(hexpand=True, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                  css_classes=["caption", "dim-label"])
        bar.append(self.language)
        copy = Gtk.Button(label="Copy code", css_classes=["flat"], focus_on_click=False)
        copy.connect("clicked", self.copy_code)
        bar.append(copy)
        self.append(bar)
        self.body = selectable("monospace")
        self.append(self.body)
        self.timeout = None

    def copy_code(self, button):
        def restore():
            button.set_label("Copy code")
            button.remove_css_class("done")
            self.timeout = None
            return False

        self.get_clipboard().set(self.body.get_text())
        button.set_label("Copied")
        button.add_css_class("done")
        if self.timeout:
            GLib.source_remove(self.timeout)
        self.timeout = GLib.timeout_add(1400, restore)


class AnswerView(Gtk.Box):
    def __init__(self, text):
        super().__init__(orientation=VERTICAL, spacing=9, css_classes=["arrive"] if not text else [])
        self.parts = []
        self.render(text)

    def render(self, text):
        # Replies grow by appending tokens. Preserve selections and copy feedback in earlier blocks.
        parts = list(blocks(text))
        for i, (lang, body) in enumerate(parts):
            if i < len(self.parts):
                widget, old = self.parts[i]
                if old == (lang, body):
                    continue
                if isinstance(widget, CodeBlock) != (lang is not None):
                    while len(self.parts) > i:
                        self.remove(self.parts.pop()[0])
            if i == len(self.parts):
                widget = selectable("answer") if lang is None else CodeBlock()
                self.append(widget)
                self.parts.append((widget, None))
            if lang is None:
                widget.set_markup(prose_markup(body))
            else:
                widget.language.set_text(lang or "Code")
                widget.body.set_text(body)
            self.parts[i] = widget, (lang, body)
        while len(self.parts) > len(parts):
            self.remove(self.parts.pop()[0])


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


class Tool(Gtk.Expander):
    def __init__(self):
        head = Gtk.Box(spacing=8)
        self.state = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE,
                              css_classes=["tool-state"], valign=Gtk.Align.CENTER)
        self.state.add_named(Adw.Spinner(width_request=14, height_request=14), "in_progress")
        for name, icon in [("completed", "object-select-symbolic"), ("failed", "dialog-error-symbolic"),
                           ("pending", "document-open-recent-symbolic")]:
            self.state.add_named(Gtk.Image(icon_name=icon, pixel_size=14), name)
        self.title = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, max_width_chars=46, xalign=0,
                               css_classes=["dim-label"])
        head.append(self.state)
        head.append(self.title)
        self.body = selectable("monospace", "tool-body")
        super().__init__(label_widget=head, child=self.body, css_classes=["tool"])
        self.data = {}

    def update(self, call, motion):
        self.data.update({k: v for k, v in call.items() if v is not None})
        status = self.data.get("status", "in_progress")
        self.state.set_transition_duration(180 if motion else 0)
        self.state.set_visible_child_name(status if self.state.get_child_by_name(status) else "in_progress")
        for name in ("completed", "failed"):
            (self.state.add_css_class if status == name else self.state.remove_css_class)(name)
        title = self.data.get("title", "Tool")
        self.title.set_text(title)
        self.title.set_tooltip_text(title + " · " + status.replace("_", " "))
        self.body.set_text(tool_text(self.data) or title)
        return status

    def completed(self):
        return self.data.get("status") == "completed"


class ToolRun(Gtk.Box):
    """Consecutive tool calls between two pieces of assistant text."""
    def __init__(self):
        super().__init__(orientation=VERTICAL, spacing=5, css_classes=["arrive"])
        self.cards = []
        self.groups = []

    def regroup(self):
        # Calls can complete out of order. Keep failed and active calls in their original positions.
        expanded = {card for group, cards in self.groups if group.get_expanded() for card in cards}
        for card in self.cards:
            card.get_parent().remove(card)
        for group, _ in self.groups:
            self.remove(group)
        self.groups.clear()
        for done, run in groupby(self.cards, Tool.completed):
            cards = list(run)
            if not done or len(cards) == 1:
                for card in cards:
                    self.append(card)
                continue
            body = Gtk.Box(orientation=VERTICAL, spacing=3)
            for card in cards:
                body.append(card)
            head = Gtk.Box(spacing=8)
            head.append(Gtk.Image(icon_name="object-select-symbolic", pixel_size=14, css_classes=["success"]))
            head.append(Gtk.Label(label=f"Completed {len(cards)} actions", css_classes=["dim-label"]))
            group = Gtk.Expander(label_widget=head, child=body, css_classes=["tool"],
                                 expanded=any(c in expanded or c.get_expanded() for c in cards))
            self.groups.append((group, cards))
            self.append(group)


class Answers:
    def answer_view(self, text=""):
        return AnswerView(text)

    def update_tool(self, call):
        ident = call["toolCallId"]
        if ident not in self.tools:
            run = self.progress.get_prev_sibling()
            if not isinstance(run, ToolRun):
                run = ToolRun()
                self.add(run)
            card = Tool()
            run.cards.append(card)
            run.append(card)
            self.tools[ident] = run, card
            self.response = None
        run, card = self.tools[ident]
        was_done = card.completed()
        status = card.update(call, self.root.has_css_class("motion"))
        if len(run.cards) > 1 and card.completed() != was_done:
            run.regroup()
        if status in ("pending", "in_progress"):
            self.status.set_label("Working…")
