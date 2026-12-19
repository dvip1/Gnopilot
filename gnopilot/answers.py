"""Selectable, streaming Markdown replies and compact tool activity."""
import difflib
import os
from pathlib import Path
from urllib.parse import unquote, urlsplit
import re
import xml.etree.ElementTree as ET
from itertools import groupby

from gi.repository import Adw, Gtk, GLib, Pango, Gio

from .const import TOOL_OUTPUT_LIMIT, TOOL_PANEL_HEIGHT
from .interactive import Card

VERTICAL = Gtk.Orientation.VERTICAL
CODE = '<span font_family="monospace" background="#808080" bgalpha="16%">'
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
INLINE = re.compile(r"`([^`\n]+)`|\*\*([^*\n]+)\*\*|\[([^\]\n]+)\]\(([^)\n]+)\)")
BULLET = re.compile(r"(?m)^([ \t]*)[-*+][ \t]+(?=\S)")
NUMBERED = re.compile(r"(?m)^([ \t]*\d+[.)])[ \t]+")
HEADING = re.compile(r"(?m)^(#{1,6})[ \t]+(.+)$")


PENDING = object()
CARD = object()
TABLE = object()
TABLE_RULE = re.compile(r":?-{3,}:?")


def blocks(text, streaming=False):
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
            yield PENDING if streaming and language == "hermes-ui" else language, "\n".join(lines)
            lines = []
            fence = None
        else:
            lines.append(line)
    tail = "\n".join(lines)
    if fence:
        if streaming and language in ("hermes-ui", "hermes-html"):
            yield PENDING, tail
        else:
            yield "html" if language == "hermes-ui" else language, tail
    elif tail.strip("\n"):
        yield None, tail.strip("\n")


def web_link(url):
    if any(c.isspace() or ord(c) < 32 or c in '\\"<>\x7f' for c in url):
        return False
    try:
        parsed = urlsplit(url)
        return parsed.scheme in ("https", "http") and bool(parsed.hostname)
    except ValueError:
        return False


def inline_markup(text, links=False):
    parts = []
    offset = 0
    for match in INLINE.finditer(text):
        parts.append(GLib.markup_escape_text(text[offset:match.start()]))
        code, bold, label, url = match.groups()
        if code is not None:
            part = CODE + GLib.markup_escape_text(code) + "</span>"
        elif bold is not None:
            part = "<b>" + GLib.markup_escape_text(bold) + "</b>"
        elif web_link(url):
            label = GLib.markup_escape_text(label)
            part = f'<a href="{GLib.markup_escape_text(url)}">{label}</a>' if links else label
        else:
            part = GLib.markup_escape_text(match[0])
        parts.append(part)
        offset = match.end()
    parts.append(GLib.markup_escape_text(text[offset:]))
    return "".join(parts)


def prose_markup(text, links=False):
    """Escape model content before inserting Pango or Gtk.Label markup."""
    def heading(match):
        size = ("x-large", "large", "medium")[min(len(match[1]), 3) - 1]
        return f'<span size="{size}" weight="bold">{match[2]}</span>'

    text = inline_markup(text, links)
    text = BULLET.sub(r"\1•  ", text)
    text = NUMBERED.sub(r"<b>\1</b>  ", text)
    return HEADING.sub(heading, text)


def table_cells(line):
    line = line.strip()
    if "|" not in line:
        return []
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith(r"\|"):
        line = line[:-1]
    return [cell.strip().replace(r"\|", "|") for cell in re.split(r"(?<!\\)\|", line)]


def markdown_tables(text, streaming=False):
    """Split prose into pipe tables and text once the delimiter line is complete."""
    lines = text.split("\n")
    stable = len(lines) - int(streaming)
    start = index = 0
    while index + 1 < stable:
        header = table_cells(lines[index])
        rule = table_cells(lines[index + 1])
        if not (header and len(header) == len(rule) and all(TABLE_RULE.fullmatch(c) for c in rule)):
            index += 1
            continue
        prose = "\n".join(lines[start:index]).strip("\n")
        if prose:
            yield None, prose
        rows = [header]
        index += 2
        while index < stable:
            row = table_cells(lines[index])
            if len(row) != len(header):
                break
            rows.append(row)
            index += 1
        yield TABLE, rows
        start = index
    prose = "\n".join(lines[start:]).strip("\n")
    if prose:
        yield None, prose


def markup(text):
    """Plain Pango version of the same Markdown subset for a single label."""
    return "\n".join(prose_markup(body) if lang is None else CODE + GLib.markup_escape_text(body) + "</span>"
                     for lang, body in blocks(text))


def selectable(*styles):
    return Gtk.Label(selectable=True, wrap=True, xalign=0, wrap_mode=Pango.WrapMode.WORD_CHAR,
                     css_classes=list(styles))


VISUAL_HINT = """

[Launcher GUI formatting preference, unless the user requests otherwise: Keep simple replies short. For comparisons, numeric charts or procedures, include a fenced ```hermes-html block with one plain element: <table><tr><th>Label</th><th>Value</th></tr><tr><td>A</td><td>12</td></tr></table>, or <ol><li>First step</li><li>Next step</li></ol>. For bars use <table data-view="bars"> with two columns, units in the header and nonnegative numbers only in column two. Use real data only. Text only in cells, escape ampersands, no styles or scripts. Max 20 rows and 6 columns.]"""


def visual_data(body):
    """Decode a small inert HTML subset. No browser, resource loading or markup in cells."""
    if len(body) > 16000 or "<!" in body or "<?" in body:
        return None
    try:
        root = ET.fromstring(body)
    except (ET.ParseError, ValueError):
        return None

    def container(node):
        return not (node.text or "").strip() and not any((c.tail or "").strip() for c in node)

    def leaf(node, tag):
        return node.tag == tag and not node.attrib and not len(node) and bool((node.text or "").strip())

    if not container(root) or not 1 <= len(root) <= 20:
        return None
    if root.tag == "ol" and not root.attrib and all(leaf(c, "li") for c in root):
        return "steps", [[c.text.strip()] for c in root]
    if root.tag != "table" or root.attrib not in ({}, {"data-view": "bars"}):
        return None
    if len(root) < 2 or not 1 <= len(root[0]) <= 6:
        return None
    rows = []
    for i, row in enumerate(root):
        if row.tag != "tr" or row.attrib or not container(row) or len(row) != len(root[0]):
            return None
        if not all(leaf(cell, "td" if i else "th") for cell in row):
            return None
        rows.append([cell.text.strip() for cell in row])
    if root.attrib:
        if len(rows[0]) != 2 or not all(re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,12})?", r[1])
                                        for r in rows[1:]):
            return None
        return "bars", rows
    return "table", rows


class CopyButton(Gtk.Button):
    def __init__(self, label, content, *styles):
        super().__init__(label=label, css_classes=["flat", *styles], focus_on_click=False)
        self.idle_label = label
        self.timeout = None
        self.connect("clicked", self.copy, content)

    def copy(self, button, content):
        self.get_clipboard().set(content())
        self.reset()
        self.set_label("Copied")
        self.add_css_class("done")
        self.timeout = GLib.timeout_add(1400, self.restore)

    def restore(self):
        self.timeout = None
        self.set_label(self.idle_label)
        self.remove_css_class("done")
        return GLib.SOURCE_REMOVE

    def reset(self):
        if self.timeout is not None:
            GLib.source_remove(self.timeout)
            self.restore()

    def do_unroot(self):
        self.reset()
        Gtk.Button.do_unroot(self)


class Visual(Gtk.Box):
    def __init__(self, kind, rows, markdown=False):
        super().__init__(orientation=VERTICAL, spacing=8, css_classes=["visual"])
        grid = Gtk.Grid(row_spacing=8 if kind == "steps" else 0, column_spacing=6)
        if kind == "table":
            scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                                        vscrollbar_policy=Gtk.PolicyType.NEVER, child=grid)
            self.append(scroll)
        else:
            self.append(grid)
        if kind == "bars":
            peak = max(float(row[1]) for row in rows[1:]) or 1
        for i, row in enumerate(rows):
            if kind == "steps":
                grid.attach(Gtk.Label(label=str(i+1), valign=Gtk.Align.START, css_classes=["node"]), 0, i, 1, 1)
            elif kind == "bars" and i:
                bar = Gtk.ProgressBar(fraction=float(row[1])/peak, hexpand=True,
                                      valign=Gtk.Align.CENTER)
                bar.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.VALUE_TEXT],
                                    [f"{row[0]} ({rows[0][1]})", row[1]])
                grid.attach(bar, 1, i, 1, 1)
            for j, value in enumerate(row):
                cell = selectable("cell" if kind != "steps" else "answer")
                if markdown:
                    cell.set_markup(inline_markup(value, links=True))
                else:
                    cell.set_text(value)
                cell.set_hexpand(kind != "bars")
                cell.set_max_width_chars(24 if kind == "bars" else 60)
                if kind == "table":
                    cell.set_width_chars(min(12, max(len(r[j]) for r in rows)))
                if kind != "steps" and not i:
                    cell.add_css_class("heading")
                if (kind == "bars" and j) or (kind == "table" and re.fullmatch(r"[+-]?[\d.,]+%?", value)):
                    cell.set_xalign(1)
                col = {"steps": 1, "bars": j*2, "table": j}[kind]
                grid.attach(cell, col, i, 1, 1)
        text = "\n".join(f"{i+1}. {r[0]}" if kind == "steps" else "\t".join(r) for i, r in enumerate(rows))
        actions = Gtk.Box(halign=Gtk.Align.END, css_classes=["answer-actions"])
        actions.append(CopyButton("Copy " + kind, lambda: text, "caption"))
        self.append(actions)


class CodeBlock(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=VERTICAL, spacing=4, css_classes=["code"])
        bar = Gtk.Box(spacing=6, css_classes=["answer-actions"])
        self.language = Gtk.Label(hexpand=True, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                  css_classes=["caption", "dim-label"])
        bar.append(self.language)
        self.body = selectable("monospace")
        bar.append(CopyButton("Copy code", self.body.get_text))
        self.append(bar)
        self.append(self.body)


# Only offer local documents and media, never arbitrary URI schemes or launchers.
EXPORT_TYPES = set("""
    .xlsx .xls .ods .csv .tsv .docx .doc .odt .rtf .pdf .pptx .ppt .odp
    .txt .md .json .html .htm .png .jpg .jpeg .gif .webp .svg .mp3 .wav
    .mp4 .webm .mov .zip .epub
""".split())
FILE_REFERENCE = re.compile(
    r"`([^`\n]+)`|\]\(([^)\n]+)\)|(?<![\w:/])((?:file:///|~/|/)[^\s`<>\"']+)"
)


def export_file(value):
    try:
        if value.startswith("file:///"):
            value = unquote(value[7:])
        if not value.startswith(("/", "~/")) or any(ord(c) < 32 for c in value):
            return None
        path = Path(value).expanduser()
        if path.suffix.lower() not in EXPORT_TYPES:
            return None
        path = path.resolve(strict=True)
        if path.suffix.lower() in EXPORT_TYPES and path.is_file() and not os.access(path, os.X_OK):
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def reply_files(parts):
    found = {}
    for lang, body in parts:
        if lang is not None:
            continue
        for match in FILE_REFERENCE.finditer(body):
            value = match[1] or match[2] or match[3].rstrip(".,;:!?)]}*")
            path = export_file(value)
            if path:
                found[path] = None
                if len(found) == 8:
                    return list(found)
    return list(found)


class AnswerView(Gtk.Box):
    def __init__(self, text, notice, host=None, replay=False):
        self.host = host
        super().__init__(orientation=VERTICAL, spacing=9, css_classes=["arrive"] if not text else [])
        self.notice = notice
        self.files = {}
        self.parts = []
        self.render(text, replay=replay)

    def render(self, text, streaming=False, completed=False, replay=False):
        # Replies grow by appending tokens. Preserve selections and copy feedback in earlier blocks.
        parts = list(blocks(text, streaming=streaming))
        if self.host and (completed or replay) and not streaming:
            candidates = [i for i, (lang, _) in enumerate(parts) if lang == "hermes-ui"]
            if len(candidates) == 1:
                index = candidates[0]
                body = parts[index][1]
                if self.host.eligible(body, replay):
                    parts[index] = CARD, body
        source_parts = parts
        parts = [
            part
            for i, (lang, body) in enumerate(source_parts)
            for part in (markdown_tables(body, streaming and i == len(source_parts) - 1
                                          and not text.endswith("\n"))
                         if lang is None else [(lang, body)])
        ]
        for i, (lang, body) in enumerate(parts):
            if i < len(self.parts):
                widget, old = self.parts[i]
                if old == (lang, body):
                    continue
                if lang in ("hermes-html", CARD, TABLE) or lang != old[0]:
                    while len(self.parts) > i:
                        self.remove(self.parts.pop()[0])
            if i == len(self.parts):
                data = visual_data(body) if lang == "hermes-html" else None
                if lang is CARD:
                    source = CodeBlock()
                    source.language.set_text("HTML")
                    source.body.set_text(body)
                    widget = Card(self.host, body, source)
                elif lang is TABLE:
                    widget = Visual("table", body, markdown=True)
                elif data:
                    widget = Visual(*data)
                elif lang in (None, PENDING):
                    widget = selectable("answer")
                else:
                    widget = CodeBlock()
                self.append(widget)
                self.parts.append((widget, None))
            if lang is PENDING:
                widget.set_text("Preparing visual…")
            elif lang is None:
                widget.set_markup(prose_markup(body, links=True))
            elif isinstance(widget, CodeBlock):
                widget.language.set_text(lang or "Code")
                widget.body.set_text(body)
            self.parts[i] = widget, (lang, body)
        while len(self.parts) > len(parts):
            self.remove(self.parts.pop()[0])

        paths = [] if streaming else reply_files(source_parts)
        for path in list(self.files):
            if path not in paths:
                self.remove(self.files.pop(path))
        for path in paths:
            if path in self.files:
                continue
            row = Gtk.Box(spacing=4, css_classes=["answer-actions"])
            button = Gtk.Button(css_classes=["flat"], tooltip_text=str(path))
            content = Gtk.Box(spacing=7)
            content.append(Gtk.Image(icon_name="document-open-symbolic"))
            content.append(Gtk.Label(label=f"Open {path.name}", ellipsize=Pango.EllipsizeMode.MIDDLE,
                                     max_width_chars=48, css_classes=["accent"]))
            button.set_child(content)
            button.connect("clicked", self.open_file, path)
            row.append(button)
            folder = Gtk.Button(icon_name="folder-open-symbolic", css_classes=["flat"],
                                tooltip_text=f"Open folder · {path.parent}")
            folder.connect("clicked", self.open_file, path, True)
            row.append(folder)
            self.files[path] = row
            self.append(row)

    def open_file(self, button, path, folder=False):
        if export_file(str(path)) != path:
            self.notice(f"File moved or unavailable: {path.name}")
            return
        target = path.parent if folder else path
        try:
            context = button.get_display().get_app_launch_context()
            Gio.AppInfo.launch_default_for_uri(target.as_uri(), context)
        except GLib.Error as exc:
            self.notice(exc.message)


def tool_text(call):
    parts = []
    for item in call.get("content") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "content" and isinstance(item.get("content"), dict):
            text = item["content"].get("text")
            if isinstance(text, str) and text:
                parts.append(text)
        elif item.get("type") == "diff" and isinstance(item.get("newText"), str):
            path = str(item.get("path") or "file")
            parts.append(path)
            parts.extend(difflib.unified_diff(
                (item.get("oldText") or "").splitlines(), item["newText"].splitlines(),
                fromfile=path, tofile=path, lineterm=""
            ))
    if parts:
        return "\n".join(parts)
    for field in ("rawOutput", "rawInput"):
        raw = call.get(field)
        if isinstance(raw, dict):
            for key in ("combinedOutput", "combined_output", "stdout", "output", "CommandLine", "command", "commandLine", "command_line"):
                val = raw.get(key)
                if isinstance(val, str) and val.strip():
                    return val
        if raw:
            return str(raw)
    return ""


class Tool(Gtk.Expander):
    def __init__(self, limit=TOOL_OUTPUT_LIMIT):
        self.limit = limit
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
        self.body = selectable("monospace", "tool-body", "caption")
        output = Gtk.ScrolledWindow(child=self.body, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                    max_content_height=TOOL_PANEL_HEIGHT, propagate_natural_height=True)
        super().__init__(label_widget=head, child=output, css_classes=["tool"])
        self.data = {}

    def update(self, call, motion):
        was_failed = self.data.get("status") == "failed"
        self.data.update({k: v for k, v in call.items() if v is not None})
        status = self.data.get("status", "in_progress")
        self.state.set_transition_duration(180 if motion else 0)
        self.state.set_visible_child_name(status if self.state.get_child_by_name(status) else "in_progress")
        for name in ("completed", "failed"):
            (self.state.add_css_class if status == name else self.state.remove_css_class)(name)
        title = self.data.get("title", "Tool")
        self.title.set_text(title)
        self.title.set_tooltip_text(title + " · " + status.replace("_", " "))
        output = tool_text(self.data) or title
        if len(output) > self.limit:
            half = self.limit // 2
            output = output[:half] + "\n… Output truncated …\n" + output[-half:]
        self.body.set_text(output)
        if status == "failed" and not was_failed:
            self.set_expanded(True)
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
    def answer_view(self, text="", replay=False):
        return AnswerView(text, self.notice, self.card_host, replay)

    def update_tool(self, call):
        ident = call["toolCallId"]
        if ident not in self.tools:
            run = self.progress.get_prev_sibling()
            if not isinstance(run, ToolRun):
                run = ToolRun()
                self.add(run)
            card = Tool(self.settings.replies.tool_output_limit)
            run.cards.append(card)
            run.append(card)
            self.tools[ident] = run, card
            self.response = None
        run, card = self.tools[ident]
        was_done = card.completed()
        status = card.update(call, self.root.has_css_class("motion"))
        if len(run.cards) > 1 and card.completed() != was_done:
            run.regroup()
