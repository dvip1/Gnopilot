"""Selectable, streaming Markdown replies and compact tool activity."""
import difflib
import os
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
import re
import xml.etree.ElementTree as ET
from itertools import groupby

from gi.repository import Adw, Gdk, Graphene, Gtk, GLib, Pango, Gio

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


def _selection_rgba(widget):
    """Resolve the current theme's selection highlight color (accent at 30% alpha)."""
    rgba = None
    # Libadwaita / Gnopilot themes override --accent-bg-color; fall back to StyleManager accent.
    root = widget.get_root()
    app = root.get_application() if hasattr(root, "get_application") else None
    themes = getattr(app, "themes", None) if app is not None else None
    if themes is not None and themes.theme != "adwaita":
        from .theme import palette
        accent = palette(themes.theme, Adw.StyleManager.get_default().get_dark())[3]
        parsed = Gdk.RGBA()
        if parsed.parse(accent):
            rgba = parsed
    if rgba is None:
        rgba = Adw.StyleManager.get_default().get_accent_color_rgba()
    out = Gdk.RGBA()
    out.red, out.green, out.blue, out.alpha = rgba.red, rgba.green, rgba.blue, 0.30
    return out


class SelectableLabel(Gtk.Label):
    """Gtk.Label with an additional Pango-layout highlight for cross-block selections."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._multi_sel = None  # (start_char, end_char) or None

    def set_multi_selection(self, start, end):
        if start is None or end is None or start == end:
            val = None
        else:
            val = (start, end) if start < end else (end, start)
        if val != self._multi_sel:
            self._multi_sel = val
            self.queue_draw()

    def get_multi_selection(self):
        return self._multi_sel

    def do_snapshot(self, snapshot):
        sel = self._multi_sel
        if sel is not None:
            text = self.get_text()
            if text:
                lo = max(0, min(sel[0], len(text)))
                hi = max(0, min(sel[1], len(text)))
                if lo < hi:
                    start_b = len(text[:lo].encode("utf-8"))
                    end_b = len(text[:hi].encode("utf-8"))
                    x_off, y_off = self.get_layout_offsets()
                    layout = self.get_layout()
                    rgba = _selection_rgba(self)
                    scale = float(Pango.SCALE)
                    rect = Graphene.Rect()
                    it = layout.get_iter()
                    while True:
                        line = it.get_line_readonly()
                        ls = line.start_index
                        le = ls + line.length
                        seg_s = max(ls, start_b)
                        seg_e = min(le, end_b)
                        if seg_s < seg_e:
                            x0 = line.index_to_x(seg_s, False)
                            x1 = line.index_to_x(seg_e, False)
                            y0, y1 = it.get_line_yrange()
                            lx = x_off + min(x0, x1) / scale
                            lw = abs(x1 - x0) / scale
                            ly = y_off + y0 / scale
                            lh = max(1.0, (y1 - y0) / scale)
                            rect.init(lx, ly, lw, lh)
                            snapshot.append_color(rgba, rect)
                        if not it.next_line():
                            break
        Gtk.Label.do_snapshot(self, snapshot)


def selectable(*styles):
    return SelectableLabel(selectable=True, wrap=True, xalign=0, wrap_mode=Pango.WrapMode.WORD_CHAR,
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
                if kind == "table":
                    cell._sel_meta = ("table", id(grid), i)
                elif kind == "steps":
                    cell._sel_meta = ("list", id(grid), f"{i + 1}. ")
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
        bar.append(CopyButton("Copy code", lambda: self._code, "caption"))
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
        if lang is not None or "/" not in body:
            continue
        for match in FILE_REFERENCE.finditer(body):
            value = match[1] or match[2] or match[3].rstrip(".,;:!?)]}*")
            path = export_file(value)
            if path:
                found[path] = None
                if len(found) == 8:
                    return list(found)
    return list(found)


def _label_char_at(label, local_x, local_y):
    """Map widget-local (x, y) on a Gtk.Label to a Python character offset."""
    text = label.get_text()
    if not text:
        return 0
    height = label.get_height()
    if local_y < 0:
        return 0
    if height > 0 and local_y > height:
        return len(text)
    x_off, y_off = label.get_layout_offsets()
    layout = label.get_layout()
    px = int(round((local_x - x_off) * Pango.SCALE))
    py = int(round((local_y - y_off) * Pango.SCALE))
    _inside, byte_idx, trailing = layout.xy_to_index(px, py)
    raw = text.encode("utf-8")
    clamped = max(0, min(byte_idx, len(raw)))
    char_idx = len(raw[:clamped].decode("utf-8", "ignore")) + trailing
    return max(0, min(char_idx, len(text)))


class SelectionManager:
    """Unified multi-block text selection & copy across Gtk.Label widgets in a container.

    Leaves single-click link activation, double-click word selection, triple-click paragraph
    selection, and single-label drags completely native; claims the drag the instant the
    pointer crosses into another block or starts on a list marker / inter-block gap.
    Uses SelectableLabel's custom Pango snapshot highlight for multi-block selections so
    multiple labels stay highlighted simultaneously without fighting GTK4's single primary
    selection owner.
    """

    def __init__(self, container):
        self.container = container
        container._selection_manager = self
        self._drag = None
        self._scroll_timer = None
        self._marker_label = None
        self._multi_labels = []  # Labels currently holding a custom multi-block highlight.
        self._context_menu = None

        self._gesture = Gtk.GestureDrag.new()
        self._gesture.set_button(1)
        self._gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._gesture.connect("drag-begin", self._on_drag_begin)
        self._gesture.connect("drag-update", self._on_drag_update)
        self._gesture.connect("drag-end", self._on_drag_end)
        self._gesture.connect("cancel", self._on_drag_cancel)
        container.add_controller(self._gesture)

        self._right_click = Gtk.GestureClick.new()
        self._right_click.set_button(3)
        self._right_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._right_click.connect("pressed", self._on_right_click)
        container.add_controller(self._right_click)

        container.connect("unmap", self._on_unmap)

    def _on_unmap(self, *_):
        self._stop_scroll()
        self._close_context_menu()

    def _close_context_menu(self):
        menu, self._context_menu = self._context_menu, None
        if menu is not None:
            menu.popdown()
            menu.unparent()

    def _collect_labels(self, root=None):
        root = root or self.container
        out = []

        def walk(widget):
            child = widget.get_first_child()
            while child is not None:
                if child.get_visible():
                    if isinstance(child, (Gtk.Button, Gtk.ToggleButton, Gtk.MenuButton, Card)):
                        pass
                    elif isinstance(child, Gtk.Expander):
                        if child.get_expanded() and child.get_child() is not None:
                            walk(child.get_child())
                    elif isinstance(child, Gtk.Label):
                        if child.get_selectable():
                            self._hook_label(child)
                            out.append(child)
                    else:
                        walk(child)
                child = child.get_next_sibling()

        walk(root)
        return out

    def _hook_label(self, label):
        if getattr(label, "_sel_hooked_mgr", None) is self:
            return
        label._sel_hooked_mgr = self
        label.connect("copy-clipboard", self._on_label_copy)

    def _on_label_copy(self, label):
        if getattr(label, "_sel_hooked_mgr", None) is not self:
            return
        selected = self._selected_entries()
        if len(selected) > 1 or (len(selected) == 1 and (
                isinstance(selected[0][0], SelectableLabel) and selected[0][0].get_multi_selection() is not None
                or (self._marker_label is selected[0][0] and selected[0][1] == 0))):
            text = self._format_entries(selected)
            if text:
                label.get_clipboard().set(text)
                label.stop_emission_by_name("copy-clipboard")

    def _selected_entries(self, root=None):
        entries = []
        for lbl in self._collect_labels(root):
            ms = lbl.get_multi_selection() if isinstance(lbl, SelectableLabel) else None
            if ms is not None:
                lo, hi = ms
                if lo != hi:
                    entries.append((lbl, lo, hi))
                    continue
            ok, start, end = lbl.get_selection_bounds()
            if ok and start != end:
                lo, hi = (start, end) if start <= end else (end, start)
                entries.append((lbl, lo, hi))
        return entries

    def _format_entries(self, selected):
        if not selected:
            return ""
        multi = len(selected) > 1
        out = []
        prev_meta = None
        for lbl, lo, hi in selected:
            chunk = lbl.get_text()[lo:hi]
            if not chunk:
                continue
            meta = getattr(lbl, "_sel_meta", ("block", None, ""))
            kind, group_id, extra = meta
            if kind == "list" and lo == 0 and (multi or self._marker_label is lbl):
                chunk = extra + chunk
            if out:
                if (kind == "list" and prev_meta and prev_meta[0] == "list"
                        and prev_meta[1] == group_id):
                    out.append("\n")
                elif (kind == "table" and prev_meta and prev_meta[0] == "table"
                      and prev_meta[1] == group_id):
                    out.append("\t" if prev_meta[2] == extra else "\n")
                else:
                    out.append("\n\n")
            out.append(chunk)
            prev_meta = meta
        return "".join(out)

    def selected_text(self, root=None):
        return self._format_entries(self._selected_entries(root))

    def has_selection(self, root=None):
        return bool(self._selected_entries(root))

    def _clear_multi(self):
        if self._multi_labels:
            for lbl in self._multi_labels:
                if isinstance(lbl, SelectableLabel):
                    lbl.set_multi_selection(None, None)
            self._multi_labels.clear()

    def clear_selection(self, *, keep=None):
        self._marker_label = None
        self._clear_multi()
        for lbl in self._collect_labels():
            if lbl is keep:
                continue
            if isinstance(lbl, SelectableLabel) and lbl.get_multi_selection() is not None:
                lbl.set_multi_selection(None, None)
            ok, start, end = lbl.get_selection_bounds()
            if ok and start != end:
                lbl.select_region(0, 0)

    def select_all(self, scope=None):
        target = scope or self.container
        target_labels = self._collect_labels(target)
        self.clear_selection()
        highlighted = []
        for lbl in target_labels:
            length = len(lbl.get_text())
            if length <= 0:
                continue
            if isinstance(lbl, SelectableLabel):
                lbl.set_multi_selection(0, length)
                highlighted.append(lbl)
            else:
                lbl.select_region(0, -1)
        self._multi_labels = highlighted
        text = self.selected_text(target)
        if text:
            display = self.container.get_display()
            if display is not None:
                display.get_primary_clipboard().set(text)

    def _on_right_click(self, gesture, n_press, x, y):
        if not self._multi_labels:
            return
        text = self.selected_text()
        if not text:
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._close_context_menu()
        box = Gtk.Box(orientation=VERTICAL, spacing=2)
        copy_btn = Gtk.Button(label="Copy", css_classes=["flat"], halign=Gtk.Align.FILL)
        copy_btn.get_child().set_xalign(0)
        def do_copy(*_):
            clip = self.container.get_clipboard()
            if clip is not None:
                clip.set(text)
            self._close_context_menu()
        copy_btn.connect("clicked", do_copy)
        box.append(copy_btn)
        sel_btn = Gtk.Button(label="Select All", css_classes=["flat"], halign=Gtk.Align.FILL)
        sel_btn.get_child().set_xalign(0)
        picked = self.container.pick(x, y, Gtk.PickFlags.DEFAULT)
        answer = picked.get_ancestor(AnswerView) if picked is not None else None
        def do_select_all(*_):
            self._close_context_menu()
            self.select_all(answer or self.container)
        sel_btn.connect("clicked", do_select_all)
        box.append(sel_btn)
        pop = Gtk.Popover(child=box, has_arrow=False, autohide=True)
        pop.set_parent(self.container)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        pop.set_pointing_to(rect)
        pop.connect("closed", lambda *_: self._close_context_menu())
        self._context_menu = pop
        pop.popup()

    def _is_interactive_target(self, x, y):
        widget = self.container.pick(x, y, Gtk.PickFlags.DEFAULT)
        while widget is not None and widget is not self.container:
            if isinstance(widget, (Gtk.Button, Gtk.ToggleButton, Gtk.MenuButton,
                                   Gtk.Scrollbar, Gtk.Editable, Gtk.TextView, Card)):
                return True
            parent = widget.get_parent()
            if isinstance(parent, Gtk.Expander) and parent.get_label_widget() is widget:
                return True
            widget = parent
        return False

    def _picked_marker_row(self, x, y):
        widget = self.container.pick(x, y, Gtk.PickFlags.DEFAULT)
        while widget is not None and widget is not self.container:
            if widget.has_css_class("md-marker"):
                return widget.get_parent()
            widget = widget.get_parent()
        return None

    def _collect_geometry(self):
        labels = self._collect_labels()
        entries = []
        rects = []
        for lbl in labels:
            ok, rect = lbl.compute_bounds(self.container)
            if not ok or rect.get_width() <= 0 or rect.get_height() <= 0:
                continue
            entries.append(lbl)
            rects.append((rect.get_x(), rect.get_y(), rect.get_width(), rect.get_height()))
        return entries, rects

    def _locate(self, entries, rects, x, y):
        """Map container (x, y) to (label_index, char_offset, exact_hit)."""
        if not entries:
            return None
        row_matches = []
        for idx, (rx, ry, rw, rh) in enumerate(rects):
            if ry <= y <= ry + rh:
                if rx <= x <= rx + rw:
                    return idx, _label_char_at(entries[idx], x - rx, y - ry), True
                row_matches.append((idx, rx, ry, rw, rh))
        if row_matches:
            row_matches.sort(key=lambda item: item[1])
            for idx, rx, ry, rw, rh in row_matches:
                if x < rx:
                    return idx, 0, False
                if x <= rx + rw:
                    return idx, _label_char_at(entries[idx], x - rx, y - ry), False
            last_idx, rx, ry, rw, rh = row_matches[-1]
            return last_idx, _label_char_at(entries[last_idx], x - rx, y - ry), False
        if y < rects[0][1]:
            return 0, 0, False
        if y > rects[-1][1] + rects[-1][3]:
            return len(entries) - 1, len(entries[-1].get_text()), False
        above_idx = 0
        below_idx = len(entries) - 1
        for idx, (rx, ry, rw, rh) in enumerate(rects):
            if ry + rh <= y:
                above_idx = idx
            elif ry >= y:
                below_idx = idx
                break
        dist_above = y - (rects[above_idx][1] + rects[above_idx][3])
        dist_below = rects[below_idx][1] - y
        if dist_above <= dist_below:
            return above_idx, len(entries[above_idx].get_text()), False
        return below_idx, 0, False

    def _apply_range(self, entries, a_idx, a_char, c_idx, c_char):
        if (c_idx, c_char) < (a_idx, a_char):
            s_idx, s_char, e_idx, e_char = c_idx, c_char, a_idx, a_char
        else:
            s_idx, s_char, e_idx, e_char = a_idx, a_char, c_idx, c_char
        highlighted = []
        for idx, lbl in enumerate(entries):
            # Clear any native Gtk.Label selection so there is never a double highlight.
            ok, ns, ne = lbl.get_selection_bounds()
            if ok and ns != ne:
                lbl.select_region(0, 0)
            if idx < s_idx or idx > e_idx:
                if isinstance(lbl, SelectableLabel):
                    lbl.set_multi_selection(None, None)
                continue
            tlen = len(lbl.get_text())
            if s_idx == e_idx:
                lo, hi = s_char, e_char
            elif idx == s_idx:
                lo, hi = s_char, tlen
            elif idx == e_idx:
                lo, hi = 0, e_char
            else:
                lo, hi = 0, tlen
            if isinstance(lbl, SelectableLabel):
                lbl.set_multi_selection(lo, hi)
                if lo != hi:
                    highlighted.append(lbl)
            elif lo != hi:
                lbl.select_region(lo, hi)
        self._multi_labels = highlighted

    def _on_drag_begin(self, gesture, start_x, start_y):
        self._stop_scroll()
        self._close_context_menu()
        self._drag = None
        if self._is_interactive_target(start_x, start_y):
            return
        entries, rects = self._collect_geometry()
        if not entries:
            return
        loc = self._locate(entries, rects, start_x, start_y)
        if loc is None:
            return
        anchor_idx, anchor_char, exact = loc
        anchor_lbl = entries[anchor_idx]
        marker_row = self._picked_marker_row(start_x, start_y)
        started_on_marker = marker_row is not None and anchor_lbl.get_parent() is marker_row
        if started_on_marker:
            anchor_char = 0
        self.clear_selection(keep=anchor_lbl if exact else None)
        self._marker_label = anchor_lbl if started_on_marker else None
        self._drag = {
            "entries": entries,
            "rects": rects,
            "start_x": start_x,
            "start_y": start_y,
            "cur_x": start_x,
            "cur_y": start_y,
            "anchor_idx": anchor_idx,
            "anchor_char": anchor_char,
            "anchor_rect": rects[anchor_idx],
            "exact": exact,
            "started_on_marker": started_on_marker,
            "claimed": False,
        }

    def _on_drag_update(self, gesture, offset_x, offset_y):
        drag = self._drag
        if drag is None:
            return
        cx = drag["start_x"] + offset_x
        cy = drag["start_y"] + offset_y
        drag["cur_x"] = cx
        drag["cur_y"] = cy
        if not drag["claimed"]:
            ax, ay, aw, ah = drag["anchor_rect"]
            if drag["exact"]:
                crossed_v = cy < ay - 2 or cy > ay + ah + 2
                crossed_h = (cx < ax - 4 or cx > ax + aw + 4) and any(
                    i != drag["anchor_idx"] and ry <= cy <= ry + rh
                    for i, (_rx, ry, _rw, rh) in enumerate(drag["rects"])
                )
                if not (crossed_v or crossed_h):
                    return
            else:
                if abs(offset_x) + abs(offset_y) < 4:
                    return
            drag["claimed"] = True
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._update_drag_selection()
        self._maybe_autoscroll()

    def _update_drag_selection(self):
        drag = self._drag
        if drag is None or not drag["claimed"]:
            return
        loc = self._locate(drag["entries"], drag["rects"], drag["cur_x"], drag["cur_y"])
        if loc is None:
            return
        cur_idx, cur_char, _ = loc
        self._apply_range(drag["entries"], drag["anchor_idx"], drag["anchor_char"], cur_idx, cur_char)

    def _maybe_autoscroll(self):
        scroll = self.container.get_ancestor(Gtk.ScrolledWindow)
        if scroll is None or self._drag is None:
            self._stop_scroll()
            return
        pt_in = Graphene.Point()
        pt_in.init(self._drag["cur_x"], self._drag["cur_y"])
        ok, pt = self.container.compute_point(scroll, pt_in)
        if not ok:
            self._stop_scroll()
            return
        sh = scroll.get_height()
        margin = 28
        delta = 0.0
        if pt.y < margin:
            delta = -max(4.0, (margin - pt.y) * 0.45)
        elif sh > 0 and pt.y > sh - margin:
            delta = max(4.0, (pt.y - (sh - margin)) * 0.45)
        if delta == 0.0:
            self._stop_scroll()
            return
        self._scroll_delta = delta
        if self._scroll_timer is None:
            self._scroll_timer = GLib.timeout_add(16, self._tick_scroll, scroll)

    def _tick_scroll(self, scroll):
        if self._drag is None or not self._drag["claimed"]:
            self._scroll_timer = None
            return False
        adj = scroll.get_vadjustment()
        old = adj.get_value()
        upper = max(0.0, adj.get_upper() - adj.get_page_size())
        new = max(0.0, min(upper, old + self._scroll_delta))
        if new == old:
            self._scroll_timer = None
            return False
        adj.set_value(new)
        self._drag["cur_y"] += new - old
        self._update_drag_selection()
        return True

    def _stop_scroll(self):
        if self._scroll_timer is not None:
            GLib.source_remove(self._scroll_timer)
            self._scroll_timer = None

    def _on_drag_end(self, gesture, offset_x, offset_y):
        self._stop_scroll()
        drag = self._drag
        self._drag = None
        if drag is None or not drag["claimed"]:
            return
        text = self.selected_text()
        if text:
            display = self.container.get_display()
            if display is not None:
                display.get_primary_clipboard().set(text)
        else:
            self._marker_label = None

    def _on_drag_cancel(self, gesture, sequence):
        self._stop_scroll()
        self._drag = None


class AnswerView(Gtk.Box):
    def __init__(self, text, notice, host=None, replay=False):
        self.host = host
        super().__init__(orientation=VERTICAL, spacing=8,
                         css_classes=["answer-view", "arrive"] if not text else ["answer-view"])
        self.notice = notice
        self.files = {}
        self.parts = []
        self._own_selection = None
        self.render(text, replay=replay)

    def do_root(self):
        Gtk.Box.do_root(self)
        # Attach a standalone SelectionManager only if no ancestor (e.g. Launcher.thread) manages selection.
        if self._own_selection is None:
            parent = self.get_parent()
            managed = False
            while parent is not None:
                if getattr(parent, "_selection_manager", None) is not None:
                    managed = True
                    break
                parent = parent.get_parent()
            if not managed:
                self._own_selection = SelectionManager(self)

    def _linked_label(self, *styles):
        lbl = selectable(*styles)
        lbl.connect("activate-link", self.activate_link)
        return lbl

    def _sync_list(self, box, items):
        rows = getattr(box, "_items", None)
        if rows is None:
            rows = box._items = []
        group_id = id(box)
        for idx, item in enumerate(items):
            level, kind, marker, text = item
            prefix = f"{'  ' * level}{marker} "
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
                body._sel_meta = ("list", group_id, prefix)
                rows[idx] = (row, mark, body, item)
            else:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8,
                              margin_start=level * 16, css_classes=["md-li"])
                mark = Gtk.Label(label=marker, valign=Gtk.Align.START, xalign=0,
                                 css_classes=["md-marker", f"md-marker-{kind}"])
                body = self._linked_label("answer")
                body.set_hexpand(True)
                body.set_markup(inline_markup(text, links=True))
                body._sel_meta = ("list", group_id, prefix)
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
