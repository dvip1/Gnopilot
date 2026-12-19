"""Selectable, streaming Markdown replies and compact tool activity."""
import difflib
import os
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
import re
import xml.etree.ElementTree as ET
from itertools import groupby

from gi.repository import Adw, Gtk, GLib, Pango, Gio

from .const import TOOL_OUTPUT_LIMIT, TOOL_PANEL_HEIGHT
from .interactive import Card

VERTICAL = Gtk.Orientation.VERTICAL
CODE = '<span font_family="monospace" size="90%" background="#808080" bgalpha="12%">'
FILE_CHIP = '<span font_family="monospace" size="90%" background="#808080" bgalpha="11%">'
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
RULE_LINE = re.compile(r"^ {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$")
QUOTE_LINE = re.compile(r"^ {0,3}>[ ]?(.*)$")
HEADING_LINE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*)$")
TASK_LINE = re.compile(r"^([ \t]*)[-*+][ \t]+\[([ xX])\][ \t]+(.*)$")
BULLET_LINE = re.compile(r"^([ \t]*)[-*+][ \t]+(?=\S)(.*)$")
NUMBERED_LINE = re.compile(r"^([ \t]*)(\d+[.)])[ \t]+(.*)$")
FILE_SCHEME = "gnopilot-file://"
LINE_FRAGMENT = re.compile(r"^L(\d+)(?:-L?(\d+))?$", re.I)
PATH_LINE_SUFFIX = re.compile(r":(\d+(?:-\d+)?)$")


PENDING = object()
CARD = object()
TABLE = object()
RULE = object()
QUOTE = object()
ALERT = object()
HEADING = object()
LIST = object()
TABLE_RULE = re.compile(r":?-{1,}:?")
ALERT_MARKER = re.compile(r"^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\](?:\n|$)", re.I)
MAX_INLINE_DEPTH = 16


def _heading_match(line):
    """Parse an ATX heading in linear time, stripping optional closing #'s only after whitespace."""
    match = HEADING_LINE.match(line)
    if not match:
        return None
    level = len(match[1])
    text = match[2].rstrip(" \t")
    if text:
        i = len(text)
        while i > 0 and text[i - 1] == "#":
            i -= 1
        if i == 0:
            text = ""
        elif i < len(text) and text[i - 1] in (" ", "\t"):
            text = text[:i].rstrip(" \t")
    if not text:
        return None
    return level, text


def blocks(text, streaming=False):
    """Yield (language or None for prose, content), including an open streaming fence."""
    lines = []
    fence = None
    for line in text.replace("\r\n", "\n").split("\n"):
        match = FENCE.match(line)
        if not match:
            lines.append(line)
        elif fence is None:
            cand_fence, info = match.groups()
            # CommonMark §4.5: backtick fence info strings cannot contain backticks.
            if cand_fence[0] == "`" and "`" in info:
                lines.append(line)
                continue
            prose = "\n".join(lines).strip("\n")
            if prose:
                yield None, prose
            lines = []
            fence = cand_fence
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


def parse_file_link(url):
    """Parse a file:// or local path Markdown link into (Path, line_suffix) or None."""
    if not url or any(ord(c) < 32 or c == "\x7f" for c in url):
        return None
    line_suffix = ""
    if url.startswith("file://"):
        try:
            parsed = urlsplit(url)
        except ValueError:
            return None
        if parsed.netloc not in ("", "localhost") or not parsed.path:
            return None
        raw_path = unquote(parsed.path)
        if parsed.fragment:
            m = LINE_FRAGMENT.match(parsed.fragment)
            if m:
                line_suffix = f"{m[1]}-{m[2]}" if m[2] else m[1]
    elif url.startswith("/") and not url.startswith("//") or url.startswith("~/"):
        raw_path = url
        m = PATH_LINE_SUFFIX.search(raw_path)
        if m:
            line_suffix = m[1]
            raw_path = raw_path[:m.start()]
    else:
        return None
    if not raw_path or "\x00" in raw_path:
        return None
    try:
        return Path(raw_path).expanduser(), line_suffix
    except (OSError, ValueError):
        return None


def existing_local_path(path):
    try:
        resolved = path.resolve(strict=True)
        if resolved.is_file() or resolved.is_dir():
            return resolved
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def format_file_label(label, path, line_suffix):
    """Clean display text for a file link: basename or label, plus :line if absent."""
    text = label.strip()
    if len(text) >= 2 and text[0] == "`" and text[-1] == "`":
        text = text[1:-1].strip()
    if text.startswith("file://"):
        text = path.name or text
    elif text.startswith("/") and "/" in text[1:]:
        root = str(Path.home())
        if text == root or text.startswith(root + "/"):
            text = "~" + text[len(root):]
    if line_suffix and not re.search(r"(?::|#L)\d+(?:-L?\d+)?$", text, re.I):
        text = f"{text}:{line_suffix}"
    return text


def _match_brackets_on_line(text, start, end):
    """Precompute matching '[' -> ']' indices on one line in O(N), skipping escapes and code spans."""
    pairs = {}
    stack = []
    i = start
    while i < end:
        ch = text[i]
        if ch == "\\" and i + 1 < end:
            i += 2
            continue
        if ch == "`":
            close = text.find("`", i + 1, end)
            if close == -1:
                i += 1
            else:
                i = close + 1
            continue
        if ch == "[":
            stack.append(i)
        elif ch == "]" and stack:
            pairs[stack.pop()] = i
        i += 1
    return pairs


def _scan_link(text, pos, pairs=None, eol=None):
    """Scan [label](dest) at pos, supporting nested brackets, <dest> and balanced parens."""
    n = len(text) if eol is None else eol
    if pos >= n or text[pos] != "[":
        return None
    if pairs is not None:
        i = pairs.get(pos)
        if i is None or i + 1 >= n or text[i + 1] != "(":
            return None
    else:
        i = pos + 1
        depth = 1
        while i < n and text[i] != "\n":
            ch = text[i]
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "`":
                end = text.find("`", i + 1, n)
                if end == -1 or "\n" in text[i:end]:
                    i += 1
                else:
                    i = end + 1
                continue
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        if depth != 0 or i + 1 >= n or text[i + 1] != "(":
            return None
    label = text[pos + 1:i]
    j = i + 2
    if j < n and text[j] == "<":
        end = text.find(">", j + 1, n)
        if end == -1 or "\n" in text[j:end] or end + 1 >= n or text[end + 1] != ")":
            return None
        return label, text[j + 1:end], end + 2
    paren = 0
    k = j
    while k < n and text[k] != "\n":
        ch = text[k]
        if ch == "\\" and k + 1 < n:
            k += 2
            continue
        if ch == "(":
            paren += 1
        elif ch == ")":
            if paren == 0:
                return label, text[j:k], k + 1
            paren -= 1
        k += 1
    return None


def _find_delim(text, start, delim, word_boundary=False, eol=None):
    """Find matching closing delimiter on the same line, skipping code spans."""
    n = len(text) if eol is None else eol
    dlen = len(delim)
    i = start
    while i < n and text[i] != "\n":
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "`":
            ticks = 1
            while i + ticks < n and text[i + ticks] == "`":
                ticks += 1
            close = text.find("`" * ticks, i + ticks, n)
            if close != -1 and "\n" not in text[i:close]:
                i = close + ticks
                continue
        if text.startswith(delim, i) and i > start and not text[i - 1].isspace():
            # Do not split a '**' or '__' run when looking for single '*' or '_'.
            if dlen == 1 and (text[i - 1] == delim or (i + 1 < n and text[i + 1] == delim)):
                i += 1
                continue
            after = i + dlen
            if not word_boundary or after >= n or not (text[after].isalnum() or text[after] == "_"):
                return i
        i += 1
    return -1


def inline_markup(text, links=False, _depth=0):
    """Recursive inline Markdown to Pango/Gtk.Label markup with safe web and file links."""
    if _depth >= MAX_INLINE_DEPTH:
        return GLib.markup_escape_text(text)
    parts = []
    n = len(text)
    i = 0
    buf = []
    line_start = 0
    line_end = text.find("\n")
    if line_end == -1:
        line_end = n
    bracket_pairs = None
    missing_delims = set()

    def flush():
        if buf:
            parts.append(GLib.markup_escape_text("".join(buf)))
            buf.clear()

    def advance_line(pos):
        nonlocal line_start, line_end, bracket_pairs, missing_delims
        if pos > line_end:
            line_start = pos
            nxt = text.find("\n", pos)
            line_end = n if nxt == -1 else nxt
            bracket_pairs = None
            missing_delims = set()

    while i < n:
        if i > line_end:
            advance_line(i)
        ch = text[i]
        # Backslash escape of ASCII punctuation
        if ch == "\\" and i + 1 < n and text[i + 1] in r"\`*_{}[]()#+-.!~|":
            buf.append(text[i + 1])
            i += 2
            continue
        # Inline code span (`...` or ``...``)
        if ch == "`":
            ticks = 1
            while i + ticks < line_end and text[i + ticks] == "`":
                ticks += 1
            close = text.find("`" * ticks, i + ticks, line_end)
            if close != -1:
                code = text[i + ticks:close]
                if len(code) >= 2 and code.startswith(" ") and code.endswith(" ") and code.strip():
                    code = code[1:-1]
                flush()
                parts.append(CODE + GLib.markup_escape_text(code) + "</span>")
                i = close + ticks
                continue
        # Markdown link [label](url)
        if ch == "[":
            if bracket_pairs is None:
                bracket_pairs = _match_brackets_on_line(text, line_start, line_end)
            scanned = _scan_link(text, i, bracket_pairs, line_end)
            if scanned is not None:
                label, url, end = scanned
                if web_link(url):
                    flush()
                    rendered = inline_markup(label, links=False, _depth=_depth + 1)
                    parts.append(f'<a href="{GLib.markup_escape_text(url)}">{rendered}</a>' if links else rendered)
                    i = end
                    continue
                file_ref = parse_file_link(url)
                if file_ref is not None:
                    path, line_suffix = file_ref
                    flush()
                    display = GLib.markup_escape_text(format_file_label(label, path, line_suffix))
                    resolved = existing_local_path(path) if links else None
                    if resolved is not None:
                        href = FILE_SCHEME + quote(str(resolved), safe="/")
                        if line_suffix:
                            href += "#L" + line_suffix
                        parts.append(f'<a href="{GLib.markup_escape_text(href)}">'
                                     f'{FILE_CHIP}{display}</span></a>')
                    else:
                        parts.append(f"{FILE_CHIP}{display}</span>")
                    i = end
                    continue
        # Strikethrough ~~...~~
        if "~~" not in missing_delims and text.startswith("~~", i) and i + 2 < line_end and not text[i + 2].isspace():
            close = _find_delim(text, i + 2, "~~", eol=line_end)
            if close != -1:
                flush()
                parts.append("<s>" + inline_markup(text[i + 2:close], links=links, _depth=_depth + 1) + "</s>")
                i = close + 2
                continue
            missing_delims.add("~~")
        # Bold+Italic ***...***
        if "***" not in missing_delims and text.startswith("***", i) and i + 3 < line_end and not text[i + 3].isspace():
            close = _find_delim(text, i + 3, "***", eol=line_end)
            if close != -1:
                flush()
                parts.append("<b><i>" + inline_markup(text[i + 3:close], links=links, _depth=_depth + 1) + "</i></b>")
                i = close + 3
                continue
            missing_delims.add("***")
        # Bold **...** or __...__
        if text.startswith(("**", "__"), i) and i + 2 < line_end and not text[i + 2].isspace():
            delim = text[i:i + 2]
            boundary = delim == "__"
            if delim not in missing_delims and (
                    not boundary or i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")):
                close = _find_delim(text, i + 2, delim, word_boundary=boundary, eol=line_end)
                if close != -1:
                    flush()
                    parts.append("<b>" + inline_markup(text[i + 2:close], links=links, _depth=_depth + 1) + "</b>")
                    i = close + 2
                    continue
                missing_delims.add(delim)
        # Italic *...* or _..._
        if ch in ("*", "_") and i + 1 < line_end and text[i + 1] != ch and not text[i + 1].isspace():
            boundary = ch == "_"
            if ch not in missing_delims and (
                    not boundary or i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")):
                close = _find_delim(text, i + 1, ch, word_boundary=boundary, eol=line_end)
                if close != -1:
                    flush()
                    parts.append("<i>" + inline_markup(text[i + 1:close], links=links, _depth=_depth + 1) + "</i>")
                    i = close + 1
                    continue
                missing_delims.add(ch)
        buf.append(ch)
        i += 1
    flush()
    return "".join(parts)


def _indent_level(prefix):
    spaces = len(prefix.replace("\t", "    "))
    return min(spaces // 2, 3)


def prose_markup(text, links=False):
    """Escape model content before inserting Pango or Gtk.Label markup."""
    out = []
    bullets = ("•", "◦", "▪", "▪")
    for line in text.split("\n"):
        if heading := _heading_match(line):
            level, heading_text = heading
            inner = inline_markup(heading_text, links)
            if level <= 3:
                size = ("x-large", "large", "medium")[level - 1]
                out.append(f'<span size="{size}" weight="bold">{inner}</span>')
            else:
                out.append(f"<b>{inner}</b>")
        elif match := TASK_LINE.match(line):
            pad = "   " * _indent_level(match[1])
            mark = "☑" if match[2].lower() == "x" else "☐"
            out.append(f"{pad}{mark}  {inline_markup(match[3], links)}")
        elif match := BULLET_LINE.match(line):
            level = _indent_level(match[1])
            pad = "   " * level
            out.append(f"{pad}{bullets[level]}  {inline_markup(match[2], links)}")
        elif match := NUMBERED_LINE.match(line):
            pad = "   " * _indent_level(match[1])
            out.append(f"{pad}<b>{GLib.markup_escape_text(match[2])}</b>  {inline_markup(match[3], links)}")
        else:
            out.append(inline_markup(line, links))
    return "\n".join(out)


def table_cells(line):
    line = line.strip()
    if "|" not in line:
        return []
    cells = []
    buf = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n and line[i + 1] in ("|", "\\"):
            buf.append(line[i + 1])
            i += 2
            continue
        if ch == "|":
            cells.append("".join(buf).strip())
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    if line.startswith("|"):
        cells.pop(0)
    # Strip trailing empty cell from a closing unescaped pipe.
    if cells and cells[-1] == "" and line.endswith("|"):
        backslashes = 0
        j = len(line) - 2
        while j >= 0 and line[j] == "\\":
            backslashes += 1
            j -= 1
        if backslashes % 2 == 0:
            cells.pop()
    return cells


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


def markdown_blocks(text, streaming=False):
    """Split prose into pipe tables, horizontal rules, blockquotes, and text."""
    for kind, content in markdown_tables(text, streaming=streaming):
        if kind is not None:
            yield kind, content
            continue
        lines = content.split("\n")
        stable = len(lines) - int(streaming)
        prose = []

        def emit_prose():
            chunk = "\n".join(prose).strip("\n")
            prose.clear()
            if chunk:
                yield None, chunk

        index = 0
        while index < len(lines):
            line = lines[index]
            if index < stable and RULE_LINE.match(line):
                yield from emit_prose()
                yield RULE, ""
                index += 1
                continue
            if QUOTE_LINE.match(line):
                yield from emit_prose()
                quoted = []
                while index < len(lines):
                    qm = QUOTE_LINE.match(lines[index])
                    if not qm:
                        break
                    quoted.append(qm[1])
                    index += 1
                yield QUOTE, "\n".join(quoted).strip("\n")
                continue
            prose.append(line)
            index += 1
        yield from emit_prose()


def split_prose_blocks(text):
    """Split a prose chunk into semantic (kind, payload) blocks: HEADING, LIST, or paragraph (None)."""
    bullets = ("•", "◦", "▪", "▪")
    para = []
    items = []

    def flush_para():
        if para:
            yield None, "\n".join(para)
            para.clear()

    def flush_list():
        if items:
            yield LIST, tuple(items)
            items.clear()

    lines = text.split("\n")
    for idx, line in enumerate(lines):
        if heading := _heading_match(line):
            yield from flush_para()
            yield from flush_list()
            yield HEADING, heading
        elif match := TASK_LINE.match(line):
            yield from flush_para()
            mark = "☑" if match[2].lower() == "x" else "☐"
            items.append((_indent_level(match[1]), "task", mark, match[3]))
        elif match := BULLET_LINE.match(line):
            yield from flush_para()
            level = _indent_level(match[1])
            items.append((level, "bullet", bullets[level], match[2]))
        elif match := NUMBERED_LINE.match(line):
            yield from flush_para()
            items.append((_indent_level(match[1]), "ordered", match[2], match[3]))
        elif not line.strip():
            yield from flush_para()
            # Keep a single blank line inside a list if another list item follows immediately.
            nxt = lines[idx + 1] if idx + 1 < len(lines) else ""
            if items and not (TASK_LINE.match(nxt) or BULLET_LINE.match(nxt) or NUMBERED_LINE.match(nxt)):
                yield from flush_list()
        else:
            yield from flush_list()
            para.append(line)
    yield from flush_para()
    yield from flush_list()


def answer_blocks(source_parts, streaming=False, ends_with_newline=False):
    """Expand raw fenced/prose parts into renderable semantic blocks."""
    last = len(source_parts) - 1
    for i, (lang, body) in enumerate(source_parts):
        if lang is not None:
            yield lang, body
            continue
        tail_streaming = streaming and i == last and not ends_with_newline
        for kind, content in markdown_blocks(body, streaming=tail_streaming):
            if kind is QUOTE:
                if alert := ALERT_MARKER.match(content):
                    yield ALERT, (alert[1].lower(), content[alert.end():].strip("\n"))
                else:
                    yield QUOTE, content
            elif kind is None:
                yield from split_prose_blocks(content)
            else:
                yield kind, content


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


ALERT_META = {
    "note": ("dialog-information-symbolic", "Note"),
    "tip": ("starred-symbolic", "Tip"),
    "important": ("emblem-important-symbolic", "Important"),
    "warning": ("dialog-warning-symbolic", "Warning"),
    "caution": ("dialog-error-symbolic", "Caution"),
}

_LANG_ALIASES = {
    "py": "python", "python": "python", "python3": "python",
    "js": "c_like", "javascript": "c_like", "jsx": "c_like",
    "ts": "c_like", "typescript": "c_like", "tsx": "c_like",
    "rs": "c_like", "rust": "c_like", "go": "c_like",
    "c": "c_like", "cpp": "c_like", "h": "c_like", "hpp": "c_like",
    "java": "c_like", "cs": "c_like", "css": "c_like",
    "sh": "shell", "bash": "shell", "zsh": "shell", "fish": "shell", "shell": "shell",
    "json": "json", "yaml": "shell", "yml": "shell", "toml": "shell",
    "sql": "sql", "diff": "diff", "patch": "diff",
}

_KEYWORDS = {
    "python": ("False|None|True|and|as|assert|async|await|break|class|continue|def|del|elif|else|"
               "except|finally|for|from|global|if|import|in|is|lambda|nonlocal|not|or|pass|raise|"
               "return|try|while|with|yield"),
    "c_like": ("as|async|await|break|case|catch|class|const|continue|default|defer|do|else|enum|"
               "export|extends|false|finally|fn|for|from|func|function|if|impl|import|in|interface|"
               "let|match|mut|new|null|package|pub|return|self|static|struct|switch|this|throw|"
               "true|try|type|typeof|undefined|use|var|void|while"),
    "shell": ("case|do|done|elif|else|esac|export|fi|for|function|if|in|local|readonly|return|"
              "select|then|time|until|while|true|false"),
    "json": "true|false|null",
    "sql": ("SELECT|FROM|WHERE|INSERT|INTO|VALUES|UPDATE|SET|DELETE|CREATE|TABLE|DROP|ALTER|"
            "JOIN|LEFT|RIGHT|INNER|ON|GROUP|BY|ORDER|LIMIT|AS|AND|OR|NOT|NULL|TRUE|FALSE"),
}

_TOKEN_REGEXES = {}


def _token_regex(family):
    if family not in _TOKEN_REGEXES:
        parts = []
        if family in ("python", "shell"):
            parts.append(r"(?P<comment>#[^\n]*)")
        elif family == "c_like":
            parts.append(r"(?P<comment>//[^\n]*|/\*[\s\S]*?(?:\*/|\Z))")
        elif family == "sql":
            parts.append(r"(?P<comment>--[^\n]*)")
        parts.append(r'(?P<string>"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\')')
        if kw := _KEYWORDS.get(family):
            flags = re.I if family == "sql" else 0
            parts.append(rf"(?P<keyword>\b(?:{kw})\b)")
            parts.append(r"(?P<number>\b\d+(?:\.\d+)?\b)")
            _TOKEN_REGEXES[family] = re.compile("|".join(parts), flags)
        else:
            _TOKEN_REGEXES[family] = re.compile("|".join(parts))
    return _TOKEN_REGEXES[family]


def highlight_code(code, language):
    """Return Pango markup for a code block, adapting token colors to light/dark theme."""
    family = _LANG_ALIASES.get((language or "").strip().lower())
    if not family or len(code) > 64_000:
        return GLib.markup_escape_text(code)
    dark = Adw.StyleManager.get_default().get_dark()
    palette = {
        "comment": "#8b949e" if dark else "#57606a",
        "string": "#a5d6ff" if dark else "#0a3069",
        "keyword": "#ff7b72" if dark else "#cf222e",
        "number": "#79c0ff" if dark else "#0550ae",
        "add": "#3fb950" if dark else "#1a7f37",
        "del": "#f85149" if dark else "#cf222e",
        "hunk": "#d2a8ff" if dark else "#8250df",
    }
    if family == "diff":
        out = []
        for line in code.split("\n"):
            esc = GLib.markup_escape_text(line)
            if line.startswith("+") and not line.startswith("+++"):
                out.append(f'<span foreground="{palette["add"]}">{esc}</span>')
            elif line.startswith("-") and not line.startswith("---"):
                out.append(f'<span foreground="{palette["del"]}">{esc}</span>')
            elif line.startswith("@@"):
                out.append(f'<span foreground="{palette["hunk"]}">{esc}</span>')
            else:
                out.append(esc)
        return "\n".join(out)
    regex = _token_regex(family)
    out = []
    pos = 0
    for m in regex.finditer(code):
        if m.start() > pos:
            out.append(GLib.markup_escape_text(code[pos:m.start()]))
        color = palette.get(m.lastgroup)
        esc = GLib.markup_escape_text(m.group(0))
        out.append(f'<span foreground="{color}">{esc}</span>' if color else esc)
        pos = m.end()
    if pos < len(code):
        out.append(GLib.markup_escape_text(code[pos:]))
    return "".join(out)


class Visual(Gtk.Box):
    def __init__(self, kind, rows, markdown=False, on_link=None):
        is_md_table = markdown and kind == "table"
        super().__init__(orientation=VERTICAL, spacing=4 if is_md_table else 8,
                         css_classes=["md-table"] if is_md_table else ["visual"])
        grid = Gtk.Grid(row_spacing=8 if kind == "steps" else 0, column_spacing=0 if is_md_table else 6)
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
                if is_md_table:
                    cell.set_valign(Gtk.Align.START)
                    if j == 0:
                        cell.add_css_class("col-first")
                    if j == len(row) - 1:
                        cell.add_css_class("col-last")
                if markdown:
                    if on_link:
                        cell.connect("activate-link", on_link)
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
        super().__init__(orientation=VERTICAL, spacing=2, css_classes=["code"])
        self._language = ""
        self._code = ""
        self._style_id = None
        bar = Gtk.Box(spacing=4, css_classes=["code-header", "answer-actions"])
        self.language = Gtk.Label(hexpand=True, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                  css_classes=["caption", "dim-label", "monospace"])
        bar.append(self.language)
        self.wrap_toggle = Gtk.ToggleButton(label="Wrap", css_classes=["flat", "caption"],
                                            focus_on_click=False, tooltip_text="Wrap lines")
        self.wrap_toggle.connect("toggled", self._on_wrap_toggled)
        bar.append(self.wrap_toggle)
        self.body = selectable("monospace", "code-body")
        self.body.set_wrap(False)
        bar.append(CopyButton("Copy code", self.body.get_text, "caption"))
        self.append(bar)
        self.scroll = Gtk.ScrolledWindow(child=self.body, hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                                         vscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True)
        self.append(self.scroll)

    def do_root(self):
        Gtk.Box.do_root(self)
        if self._style_id is None:
            self._style_id = Adw.StyleManager.get_default().connect("notify::dark", self._on_theme_changed)

    def do_unroot(self):
        if self._style_id is not None:
            Adw.StyleManager.get_default().disconnect(self._style_id)
            self._style_id = None
        Gtk.Box.do_unroot(self)

    def _on_theme_changed(self, *_):
        self.body.set_markup(highlight_code(self._code, self._language))

    def _on_wrap_toggled(self, button):
        wrapped = button.get_active()
        self.body.set_wrap(wrapped)
        self.scroll.set_policy(
            Gtk.PolicyType.NEVER if wrapped else Gtk.PolicyType.AUTOMATIC,
            Gtk.PolicyType.NEVER,
        )

    def set_code(self, language, body):
        self._language = language
        self._code = body
        self.language.set_text(language or "Code")
        self.body.set_markup(highlight_code(body, language))


# Only offer inert local documents and media — never active web formats, scripts or binaries.
EXPORT_TYPES = set("""
    .xlsx .xls .ods .csv .tsv .docx .doc .odt .rtf .pdf .pptx .ppt .odp
    .txt .md .json .png .jpg .jpeg .gif .webp .mp3 .wav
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
        super().__init__(orientation=VERTICAL, spacing=8,
                         css_classes=["answer-view", "arrive"] if not text else ["answer-view"])
        self.notice = notice
        self.files = {}
        self.parts = []
        self.render(text, replay=replay)

    def _linked_label(self, *styles):
        lbl = selectable(*styles)
        lbl.connect("activate-link", self.activate_link)
        return lbl

    def _sync_list(self, box, items):
        rows = getattr(box, "_items", None)
        if rows is None:
            rows = box._items = []
        for idx, item in enumerate(items):
            level, kind, marker, text = item
            if idx < len(rows):
                row, mark, body, prev = rows[idx]
                if prev == item:
                    continue
                if prev[0] != level:
                    row.set_margin_start(level * 16)
                if prev[1] != kind:
                    mark.set_css_classes(["md-marker", f"md-marker-{kind}"])
                if prev[2] != marker:
                    mark.set_label(marker)
                if prev[3] != text:
                    body.set_markup(inline_markup(text, links=True))
                rows[idx] = (row, mark, body, item)
            else:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8,
                              margin_start=level * 16, css_classes=["md-li"])
                mark = Gtk.Label(label=marker, valign=Gtk.Align.START, xalign=0,
                                 css_classes=["md-marker", f"md-marker-{kind}"])
                body = self._linked_label("answer")
                body.set_hexpand(True)
                body.set_markup(inline_markup(text, links=True))
                row.append(mark)
                row.append(body)
                box.append(row)
                rows.append((row, mark, body, item))
        while len(rows) > len(items):
            box.remove(rows.pop()[0])

    def render(self, text, streaming=False, completed=False, replay=False):
        # Replies grow by appending tokens. Preserve selections and copy feedback in earlier blocks.
        source_parts = list(blocks(text, streaming=streaming))
        if self.host and (completed or replay) and not streaming:
            candidates = [i for i, (lang, _) in enumerate(source_parts) if lang == "hermes-ui"]
            if len(candidates) == 1:
                index = candidates[0]
                body = source_parts[index][1]
                if self.host.eligible(body, replay):
                    source_parts[index] = CARD, body
        parts = list(answer_blocks(source_parts, streaming=streaming,
                                   ends_with_newline=text.endswith("\n")))
        for i, (lang, body) in enumerate(parts):
            if i < len(self.parts):
                widget, old = self.parts[i]
                if old == (lang, body):
                    continue
                if (lang in ("hermes-html", CARD, TABLE, RULE) or lang != old[0]
                        or (lang is HEADING and body[0] != old[1][0])
                        or (lang is ALERT and body[0] != old[1][0])):
                    while len(self.parts) > i:
                        self.remove(self.parts.pop()[0])
            if i == len(self.parts):
                data = visual_data(body) if lang == "hermes-html" else None
                if lang is CARD:
                    source = CodeBlock()
                    source.set_code("HTML", body)
                    widget = Card(self.host, body, source)
                elif lang is TABLE:
                    widget = Visual("table", body, markdown=True, on_link=self.activate_link)
                elif lang is RULE:
                    widget = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL, css_classes=["md-rule"])
                elif lang is QUOTE:
                    widget = Gtk.Box(orientation=VERTICAL, css_classes=["md-quote"])
                    widget.append(self._linked_label("answer"))
                elif lang is ALERT:
                    alert_kind, _ = body
                    icon_name, title = ALERT_META[alert_kind]
                    widget = Gtk.Box(orientation=VERTICAL, spacing=4,
                                     css_classes=["md-alert", f"md-alert-{alert_kind}"])
                    head = Gtk.Box(spacing=6, css_classes=["md-alert-title"])
                    head.append(Gtk.Image(icon_name=icon_name, pixel_size=15))
                    head.append(Gtk.Label(label=title, xalign=0))
                    widget.append(head)
                    widget.append(self._linked_label("answer"))
                elif lang is HEADING:
                    widget = self._linked_label("answer", f"md-h{min(body[0], 6)}")
                elif lang is LIST:
                    widget = Gtk.Box(orientation=VERTICAL, spacing=4, css_classes=["md-list"])
                elif data:
                    widget = Visual(*data)
                elif lang is PENDING:
                    widget = selectable("answer")
                elif lang is None:
                    widget = self._linked_label("answer")
                else:
                    widget = CodeBlock()
                self.append(widget)
                self.parts.append((widget, None))
            if lang is PENDING:
                widget.set_text("Preparing visual…")
            elif lang is None:
                widget.set_markup(inline_markup(body, links=True))
            elif lang is HEADING:
                widget.set_markup(inline_markup(body[1], links=True))
            elif lang is LIST:
                self._sync_list(widget, body)
            elif lang is QUOTE:
                widget.get_first_child().set_markup(prose_markup(body, links=True))
            elif lang is ALERT:
                body_lbl = widget.get_last_child()
                body_lbl.set_visible(bool(body[1]))
                if body[1]:
                    body_lbl.set_markup(prose_markup(body[1], links=True))
            elif isinstance(widget, CodeBlock):
                widget.set_code(lang, body)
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

    def activate_link(self, widget, uri):
        if not uri.startswith(FILE_SCHEME):
            return False
        raw = unquote(urlsplit(uri).path)
        if not raw or "\x00" in raw or any(ord(c) < 32 for c in raw):
            return True
        path = existing_local_path(Path(raw))
        if path is None:
            self.notice(f"File not found: {Path(raw).name}")
            return True
        context = widget.get_display().get_app_launch_context()
        try:
            if path.is_dir():
                Gio.AppInfo.launch_default_for_uri(path.as_uri(), context)
            elif export_file(str(path)) == path:
                Gio.AppInfo.launch_default_for_uri(path.as_uri(), context)
            else:
                # Never execute scripts or binaries from a reply link; open in text editor or folder.
                editor = Gio.AppInfo.get_default_for_type("text/plain", False)
                if editor:
                    editor.launch_uris([path.as_uri()], context)
                else:
                    Gio.AppInfo.launch_default_for_uri(path.parent.as_uri(), context)
        except GLib.Error as exc:
            self.notice(exc.message)
        return True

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
