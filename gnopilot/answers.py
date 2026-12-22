"""Selectable, streaming Markdown replies and compact tool activity."""
from dataclasses import dataclass
import difflib
from functools import lru_cache
from html import unescape
import math
import os
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from weakref import WeakKeyDictionary
import re
import xml.etree.ElementTree as ET

from gi.repository import Adw, Gdk, Graphene, Gsk, Gtk, GLib, Pango, Gio

from . import math_web
from .activity import (COMMAND_SECONDS, ICONS, RUN_SECONDS, describe, done_alone, duration, summarize,
                       tool_command, tool_path)
from .const import TOOL_OUTPUT_LIMIT, TOOL_PANEL_HEIGHT
from .interactive import Card
from .mathtext import inline_math, math_markup, split_display_math
from .shell import command_source

VERTICAL = Gtk.Orientation.VERTICAL
CODE = '<span font_family="monospace" size="90%" background="#808080" bgalpha="16%">'
FILE_CHIP = '<span font_family="monospace" size="90%" background="#808080" bgalpha="14%">'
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


LINE_BREAK = "\u2028"  # A single newline to keep, see soft_breaks().
PENDING = object()
CARD = object()
TABLE = object()
RULE = object()
QUOTE = object()
ALERT = object()
HEADING = object()
LIST = object()
TABLE_RULE = re.compile(r":?-{1,}:?")
SETEXT_LINE = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
ALERT_MARKER = re.compile(r"^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\](?:\n|$)", re.I)
MAX_INLINE_DEPTH = 16
MAX_BLOCK_DEPTH = 16


@dataclass
class MarkdownTable:
    rows: list[list[str]]
    alignments: tuple[float | None, ...]


def _code_spans(text):
    """Index the next matching backtick run for each opener."""
    ends = {}
    spans = {}
    for run in reversed(list(re.finditer(r"`+", text))):
        width = len(run[0])
        if width in ends:
            spans[run.start()] = (run.end(), ends[width], ends[width] + width)
        ends[width] = run.start()
    return spans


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


def _list_marker(line):
    return BULLET_LINE.match(line) or NUMBERED_LINE.match(line)


def _list_lines(lines):
    """Map each line that continues a list item to (item number, columns to remove).

    Paragraphs, tables, quotes and fenced code indented under an item belong to it, also when they
    follow a nested list. A line under several open items belongs to the deepest one it lines up with."""
    owned = {}
    items = []  # Open items, outermost first: (marker column, text column, item number)
    count = 0
    fence = owner = None  # An open fence, and the item it belongs to.
    for i, raw in enumerate(lines):
        line = raw.expandtabs(4)
        blank = not line.strip()
        column = len(line) - len(line.lstrip())
        if fence:
            if owner is None:
                close = FENCE.match(line)
            elif blank or column >= owner[1]:
                owned[i] = owner
                close = FENCE.match(line[owner[1]:])
            else:
                close = fence = None  # Text left of the item ends its code.
            if fence:
                if close and close[1].startswith(fence) and not close[2].strip():
                    fence = None
                continue
        if blank:
            continue
        # A marker indented like code under its item is still a nested item here, as models write it.
        if (marker := _list_marker(line)) and not RULE_LINE.match(line):
            while items and items[-1][0] >= column:
                items.pop()
            text = marker.start(marker.lastindex)
            items.append((column, text, count))
            opening = FENCE.match(line[text:])
            if opening and (opening[1][0] == "~" or "`" not in opening[2]):
                fence, owner = opening[1], (count, text)  # Code that starts right after the marker.
            count += 1
            continue
        item = next((item for item in reversed(items) if item[1] <= column), None)
        if item is None and column > 1:
            item = next((item for item in reversed(items) if item[0] < column), None)
        if item is None:
            items.clear()
            owner = None
        else:
            owner = owned[i] = (item[2], min(item[1], column))
        opening = FENCE.match(line[owner[1]:] if owner else line)
        if opening and (opening[1][0] == "~" or "`" not in opening[2]):
            fence = opening[1]
    return owned


def blocks(text, streaming=False):
    """Yield (language or None for prose, content), including an open streaming fence."""
    lines = []
    fence = None
    fence_indent = 0
    source = split_display_math(text.replace("\r\n", "\n"), streaming).split("\n")
    protected = _list_lines(source)
    for i, line in enumerate(source):
        match = FENCE.match(line) if fence is not None or i not in protected else None
        if not match:
            strip = min(fence_indent, len(line) - len(line.lstrip(" "))) if fence else 0
            lines.append(line[strip:])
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
            fence_indent = match.start(1)
            language = info.strip().split(maxsplit=1)[0] if info.strip() else ""
        elif match[1].startswith(fence) and not match[2].strip():
            yield PENDING if streaming and language == "hermes-ui" else language, "\n".join(lines)
            lines = []
            fence = None
        else:
            strip = min(fence_indent, len(line) - len(line.lstrip(" ")))
            lines.append(line[strip:])
    if streaming and fence and lines and fence.startswith(lines[-1].strip()):
        lines.pop()  # An empty line, or the closing fence on its way.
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


def parse_file_link(url, base_dir=None):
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
    elif (url.startswith("/") and not url.startswith("//") or url.startswith("~/")
          or (base_dir is not None and not url.startswith(("/", "#")) and "://" not in url)):
        raw_path = url
        if "#" in raw_path:
            head, frag = raw_path.split("#", 1)
            m = LINE_FRAGMENT.match(frag)
            if m:
                line_suffix = f"{m[1]}-{m[2]}" if m[2] else m[1]
                raw_path = head
        if not line_suffix:
            m = PATH_LINE_SUFFIX.search(raw_path)
            if m:
                line_suffix = m[1]
                raw_path = raw_path[:m.start()]
    else:
        return None
    if not raw_path or "\x00" in raw_path:
        return None
    try:
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            if base_dir is None or ":" in raw_path:
                return None
            path = Path(base_dir) / path
        return path, line_suffix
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
    if emphasis := re.fullmatch(r"(\*{1,3})([^*]+)\1", text):
        text = emphasis[2].strip()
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


def _bracket_pairs(text, code_spans):
    pairs = {}
    stack = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            i += 2
            continue
        if span := code_spans.get(i):
            i = span[2]
            continue
        if ch == "[":
            stack.append(i)
        elif ch == "]" and stack:
            pairs[stack.pop()] = i
        i += 1
    return pairs


def _scan_link(text, start, close):
    """Read an inline link destination with balanced parentheses or angle brackets."""
    if close is None or text[close + 1:close + 2] != "(":
        return None
    label = text[start + 1:close]
    j = close + 2
    if text[j:j + 1] == "<":
        end = text.find(">", j + 1)
        if end != -1 and text[end + 1:end + 2] == ")" and "\n" not in text[j:end]:
            return label, text[j + 1:end], end + 2
        return None
    depth = 0
    i = j
    while i < len(text) and text[i] != "\n":
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            i += 2
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            if not depth:
                return label, text[j:i], i + 1
            depth -= 1
        i += 1
    return None


@dataclass
class _Delimiter:
    marker: str
    count: int
    can_open: bool
    can_close: bool
    before: str = ""
    after: str = ""

    def markup(self):
        return self.before + self.marker * self.count + self.after


_EMPHASIS = {1: ("<i>", "</i>"), 2: ("<b>", "</b>"), 3: ("<b><i>", "</i></b>")}
_ESCAPE = frozenset(r"""!"#$%&'()*+,-./:;<=>?@[\]^_`{|}~""")
_ENTITY = re.compile(r"&(?:#[0-9]{1,8}|#[xX][0-9a-fA-F]{1,8}|[A-Za-z][A-Za-z0-9]{1,32});")
_INLINE_TAG = re.compile(r"<(br\s*/?|/?(?:sup|sub))>", re.IGNORECASE)
_WEB_URL = re.compile(r"""https?://[^\s<>"\\]+""", re.IGNORECASE)


def _inline_tags(text):
    """Index line breaks and matching pairs without interpreting arbitrary HTML."""
    tags = {}
    stack = []
    for match in _INLINE_TAG.finditer(text):
        tag = match[1].lower()
        if tag.startswith("br"):
            tags[match.start()] = ("br", match.end(), match.end(), match.end())
        elif tag.startswith("/"):
            if stack and stack[-1][0] == tag[1:]:
                name, start, content = stack.pop()
                tags[start] = (name, content, match.start(), match.end())
        else:
            stack.append((tag, match.start(), match.end()))
    return tags


def _emphasis(parts):
    active = []
    openers = {ch: [] for ch in "*_~"}
    for part in parts:
        if not isinstance(part, _Delimiter):
            continue
        candidates = openers[part.marker]
        while part.can_close and candidates and part.count:
            opener = candidates[-1]
            if part.marker == "~":
                if part.count < 2 or opener.count < 2:
                    break
                width, tags = 2, ("<s>", "</s>")
            else:
                width = min(opener.count, part.count)
                if width > 3:
                    break
                tags = _EMPHASIS[width]
            while active[-1] is not opener:
                skipped = active.pop()
                openers[skipped.marker].pop()
            opener.count -= width
            part.count -= width
            opener.after = tags[0] + opener.after
            part.before += tags[1]
            if not opener.count:
                active.pop()
                candidates.pop()
        if part.can_open and part.count:
            active.append(part)
            candidates.append(part)
    return "".join(part if isinstance(part, str) else part.markup() for part in parts)


def _web_destination(text, index):
    if text[max(0, index - 2):index] == "](":
        return None
    if text[index] == "<":
        match = _WEB_URL.match(text, index + 1)
        if match and text[match.end():match.end() + 1] == ">" and web_link(match[0]):
            return match[0], match.end() + 1
    elif (index == 0 or not (text[index - 1].isalnum() or text[index - 1] in "_/")):
        if match := _WEB_URL.match(text, index):
            url = match[0].rstrip(".,:;!?*_~")
            for opening, closing in (("(", ")"), ("[", "]")):
                excess = url.count(closing) - url.count(opening)
                while excess > 0 and url.endswith(closing):
                    url = url[:-1]
                    excess -= 1
            if web_link(url):
                return url, index + len(url)
    return None


def inline_markup(text, links=False, *, flow=False, file_lookup=existing_local_path,
                  base_dir=None, _depth=0):
    """Convert inline Markdown to escaped Pango markup, with validated link destinations."""
    if _depth >= MAX_INLINE_DEPTH:
        return GLib.markup_escape_text(text)
    parts = []
    buf = []
    spans = _code_spans(text) if "`" in text else {}
    pairs = _bracket_pairs(text, spans) if "[" in text else {}
    tags = _inline_tags(text) if "<" in text else {}

    def flush():
        if buf:
            parts.append(GLib.markup_escape_text("".join(buf)))
            buf.clear()

    def render(inner, inner_links=links):
        return inline_markup(inner, inner_links, flow=flow, file_lookup=file_lookup,
                             base_dir=base_dir, _depth=_depth + 1)

    def link(url, label):
        return f'<a href="{GLib.markup_escape_text(url)}">{label}</a>' if links else label

    i = 0
    while i < len(text):
        ch = text[i]
        escaped_break = False
        if ch in "$\\" and (formula := inline_math(text, i)):
            tex, end = formula
            tex = tex.replace(LINE_BREAK, " ").replace("\n", " ")
            flush()
            parts.append(math_markup(tex) or CODE + GLib.markup_escape_text(text[i:end].replace(LINE_BREAK, " ")) + "</span>")
            i = end
            continue
        if ch == "\\" and i + 1 < len(text):
            if text[i + 1] in _ESCAPE:
                buf.append(text[i + 1])
                i += 2
                continue
            if flow and text[i + 1] in ("\n", LINE_BREAK):
                escaped_break = True
                i += 1
                ch = "\n"
        if ch in ("\n", LINE_BREAK) and flow:
            hard = escaped_break or ch == LINE_BREAK or text[max(0, i - 2):i] == "  "
            while buf and buf[-1] in (" ", "\t"):
                buf.pop()
            buf.append("\n" if hard else " ")
            i += 1
            while i < len(text) and text[i] in (" ", "\t"):
                i += 1
            continue
        if span := spans.get(i):
            begin, end, i = span
            code = text[begin:end].replace("\n", " ").replace(LINE_BREAK, " ")
            if code.startswith(" ") and code.endswith(" ") and code.strip():
                code = code[1:-1]
            flush()
            parts.append(CODE + GLib.markup_escape_text(code) + "</span>")
            continue
        if ch == "[" or text.startswith("![", i):
            image = ch == "!"
            start = i + int(image)
            scanned = _scan_link(text, start, pairs.get(start))
            if scanned is not None:
                label, url, end = scanned
                if web_link(url):
                    flush()
                    fallback = label or ("Image" if image else url)
                    parts.append(link(url, render(fallback, False)))
                    i = end
                    continue
                if file_ref := parse_file_link(url, base_dir):
                    path, line_suffix = file_ref
                    flush()
                    display = GLib.markup_escape_text(format_file_label(label, path, line_suffix))
                    resolved = file_lookup(path) if links else None
                    if resolved is not None:
                        href = FILE_SCHEME + quote(str(resolved), safe="/")
                        if line_suffix:
                            href += "#L" + line_suffix
                        parts.append(link(href, f"{FILE_CHIP}{display}</span>"))
                    else:
                        parts.append(f"{FILE_CHIP}{display}</span>")
                    i = end
                    continue
                if local := parse_file_link(url.removeprefix("sandbox:"), "/"):
                    # A file we cannot find from here: its name reads better than raw Markdown.
                    flush()
                    display = format_file_label(label or ("Image" if image else url), *local)
                    parts.append(f"{FILE_CHIP}{GLib.markup_escape_text(display)}</span>")
                    i = end
                    continue
                buf.append(text[i:end])
                i = end
                continue
        if ch in ("<", "h", "H") and (destination := _web_destination(text, i)):
            url, i = destination
            flush()
            parts.append(link(url, GLib.markup_escape_text(url)))
            continue
        if match := tags.get(i):
            tag, start, end, i = match
            if tag == "br":
                buf.append("\n")
            else:
                flush()
                parts.append(f"<{tag}>" + render(text[start:end]) + f"</{tag}>")
            continue
        if ch == "&" and (match := _ENTITY.match(text, i)):
            buf.append(unescape(match[0]))
            i = match.end()
            continue
        if ch in "*_~":
            end = i + 1
            while end < len(text) and text[end] == ch:
                end += 1
            prev = text[i - 1] if i else " "
            next_char = text[end] if end < len(text) else " "
            prev_punct = not (prev.isalnum() or prev.isspace())
            next_punct = not (next_char.isalnum() or next_char.isspace())
            left = not next_char.isspace() and (not next_punct or prev.isspace() or prev_punct)
            right = not prev.isspace() and (not prev_punct or next_char.isspace() or next_punct)
            can_open = left and (ch != "_" or not right or prev_punct)
            can_close = right and (ch != "_" or not left or next_punct)
            flush()
            parts.append(_Delimiter(ch, end - i, can_open, can_close))
            i = end
            continue
        buf.append(ch)
        i += 1
    flush()
    return _emphasis(parts)


def soft_breaks(text):
    """Mark the line breaks of a paragraph that were meant to be seen.

    Markdown joins such lines, but agents write signatures and "**Label**" lines without the two trailing
    spaces. Lines continuing in lower case are one sentence, and a paragraph wrapped at a fixed width
    is joined throughout."""
    if "\n" not in text:
        return text
    lines = text.split("\n")

    def continues(line):
        start = line.lstrip()
        return start[:1].islower() and not start.lower().startswith(("http://", "https://"))
    if any(len(line) >= 60 and continues(after) for line, after in zip(lines, lines[1:])):
        return text
    return lines[0] + "".join(("\n" if continues(line) else LINE_BREAK) + line for line in lines[1:])


_OPEN_LINK = re.compile(r"!?\[([^\[\]\n]*)\]\([^()\s]*(?:\([^()\s]*\)?[^()\s]*)?$")


def close_inline(text):
    """Complete the Markdown still being typed at the end of a streaming paragraph.

    Without this, asterisks, backticks and web addresses show up and vanish again as a reply arrives."""
    spans = _code_spans(text) if "`" in text else {}
    plain = []  # The text outside code, where emphasis and links count.
    i = 0
    while i < len(text):
        if text[i] == "\\":
            plain.append("  ")
            i += 2
        elif span := spans.get(i):
            plain.append(" " * (span[2] - i))
            i = span[2]
        elif text[i] == "`":
            end = i + len(text[i:]) - len(text[i:].lstrip("`"))
            # An open code span runs to the end of the text.
            text = text + text[i:end] if text[end:].strip() else text[:i]
            plain.append(" " * (len(text) - i))
            break
        else:
            plain.append(text[i])
            i += 1
    plain = "".join(plain)[:len(text)]
    if link := _OPEN_LINK.search(plain):
        start, end = link.span(1)
        text = text[:link.start()] + text[start:end]
        plain = plain[:link.start()] + plain[start:end]
    marks = len(plain) - len(plain.rstrip("*"))
    if marks:
        text, plain = text[:-marks], plain[:-marks]
    if plain.count("**") % 2 and (opened := text[plain.rfind("**") + 2:]) and not opened[0].isspace():
        text = text.rstrip() + "**"
    return text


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
    split = False
    i = 0
    n = len(line)
    spans = _code_spans(line) if "`" in line else {}
    while i < n:
        ch = line[i]
        if span := spans.get(i):
            end = span[2]
            buf.append(line[i:end].replace(r"\|", "|"))
            i = end
            continue
        if ch == "\\" and i + 1 < n and line[i + 1] in ("|", "\\", "`"):
            if line[i + 1] == "`":
                buf.append(ch)
            buf.append(line[i + 1])
            i += 2
            continue
        if ch == "|":
            split = True
            cells.append("".join(buf).strip())
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    if not split:
        return []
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
    protected = _list_lines(lines)
    stable = len(lines) - int(streaming)
    start = index = 0
    while index + 1 < stable:
        if index in protected or index + 1 in protected or QUOTE_LINE.match(lines[index]):
            index += 1
            continue
        header = table_cells(lines[index])
        rule = table_cells(lines[index + 1])
        if not (header and len(header) == len(rule) and all(TABLE_RULE.fullmatch(c) for c in rule)):
            index += 1
            continue
        prose = "\n".join(lines[start:index]).strip("\n")
        if prose:
            yield None, prose
        alignments = tuple(
            0.5 if cell.startswith(":") and cell.endswith(":") else
            0.0 if cell.startswith(":") else 1.0 if cell.endswith(":") else None
            for cell in rule
        )
        rows = [header]
        index += 2
        columns = len(header)
        while index < stable:
            row = table_cells(lines[index])
            if not row or index in protected or QUOTE_LINE.match(lines[index]):
                break
            rows.append((row + [""] * max(0, columns - len(row)))[:columns])
            index += 1
        yield TABLE, MarkdownTable(rows, alignments)
        # A partial pipe-delimited row belongs to this table once its newline arrives.
        if index == stable < len(lines) and lines[index].lstrip().startswith("|"):
            index += 1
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
        protected = _list_lines(lines)
        stable = len(lines) - int(streaming and text.endswith(content))
        prose = []

        def emit_prose():
            chunk = "\n".join(prose).strip("\n")
            prose.clear()
            if chunk:
                yield None, chunk

        index = 0
        while index < len(lines):
            line = lines[index]
            if index in protected:
                prose.append(line)
                index += 1
                continue
            if (index < stable and prose and prose[-1].strip() and (match := SETEXT_LINE.match(line))
                    and not _heading_match(prose[-1])
                    and not any(pattern.match(prose[-1]) for pattern in (BULLET_LINE, NUMBERED_LINE))):
                title = []
                while prose and prose[-1].strip() and not (
                        _heading_match(prose[-1]) or BULLET_LINE.match(prose[-1])
                        or NUMBERED_LINE.match(prose[-1])):
                    title.append(prose.pop().strip())
                yield from emit_prose()
                yield HEADING, (1 if match[1][0] == "=" else 2, " ".join(reversed(title)))
                index += 1
                continue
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
    owned = _list_lines(lines)
    levels = []  # Indent level of every item so far, by item number.
    owner = None  # The item number the last row belongs to.
    for idx, line in enumerate(lines):
        if items and idx in owned:
            number, column = owned[idx]
            if number != owner:
                # Back to an outer item after its nested list: a row that lines up with its text.
                items.append((levels[number], "more", "", line.expandtabs(4)[column:]))
                owner = number
                continue
            level, kind, marker, body = items[-1]
            items[-1] = (level, kind, marker, body + "\n" + line.expandtabs(4)[column:])
            continue
        if (match := _list_marker(line)) and not RULE_LINE.match(line):
            owner = len(levels)
            levels.append(_indent_level(match[1]))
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
            nxt = next((i for i in range(idx + 1, len(lines)) if lines[i].strip()), None)
            if items and nxt is not None and not _list_marker(lines[nxt]):
                if nxt not in owned:
                    yield from flush_list()
                elif owned[nxt][0] == owner:
                    level, kind, marker, body = items[-1]
                    items[-1] = (level, kind, marker, body + "\n")
        else:
            yield from flush_list()
            para.append(line if para or line.startswith("    ") else line.lstrip(" "))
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


def selectable(*styles, **properties):
    return SelectableLabel(selectable=True, wrap=True, xalign=0, wrap_mode=Pango.WrapMode.WORD_CHAR,
                           css_classes=list(styles), **properties)


LEGACY_VISUAL_HINT = """

[Launcher GUI formatting preference, unless the user requests otherwise: Keep simple replies short. For comparisons, numeric charts or procedures, include a fenced ```hermes-html block with one plain element: <table><tr><th>Label</th><th>Value</th></tr><tr><td>A</td><td>12</td></tr></table>, or <ol><li>First step</li><li>Next step</li></ol>. For bars use <table data-view="bars"> with two columns, units in the header and nonnegative numbers only in column two. Use real data only. Text only in cells, escape ampersands, no styles or scripts. Max 20 rows and 6 columns.]"""
VISUAL_HINT = """

[Launcher GUI formatting preference, unless the user requests otherwise: Use Markdown tables for comparisons and numbered lists for procedures. For a bar chart with real numeric data, use a fenced hermes-html block with <table data-view="bars">, two columns and units in the value header. Use <th> for headers, <td> for cells, and only nonnegative numbers in the second column. Use plain text, escape ampersands, and keep it to 20 rows.]"""


def strip_visual_hint(text):
    for hint in (VISUAL_HINT, LEGACY_VISUAL_HINT, LEGACY_VISUAL_HINT.replace("Launcher GUI", "Hermes GUI")):
        if text.endswith(hint):
            return text.removesuffix(hint)
    return text


@dataclass
class LegacyCell:
    markup: str


def visual_data(body):
    """Decode a small inert HTML subset without loading resources."""
    if len(body) > 16000 or "<!" in body or "<?" in body:
        return None
    try:
        root = ET.fromstring(re.sub(r"<br\s*>", "<br/>", body))
    except (ET.ParseError, ValueError):
        return None

    def container(node):
        return not (node.text or "").strip() and not any((c.tail or "").strip() for c in node)

    def leaf(node, tag):
        return node.tag == tag and not node.attrib and not len(node) and bool((node.text or "").strip())

    styles = {"b": ("<b>", "</b>"), "strong": ("<b>", "</b>"), "i": ("<i>", "</i>"),
              "em": ("<i>", "</i>"), "code": (CODE, "</span>"),
              "sub": ("<sub>", "</sub>"), "sup": ("<sup>", "</sup>")}

    def cell_markup(node, depth=0):
        if node.attrib or depth >= MAX_INLINE_DEPTH:
            return None
        parts = [GLib.markup_escape_text(node.text or "")]
        for child in node:
            if child.tag == "br" and not (child.attrib or child.text or len(child)):
                parts.append("\n")
            elif child.tag in styles and (inner := cell_markup(child, depth + 1)) is not None:
                opening, closing = styles[child.tag]
                parts.extend((opening, inner, closing))
            else:
                return None
            parts.append(GLib.markup_escape_text(child.tail or ""))
        return "".join(parts)

    if not container(root) or not 1 <= len(root) <= 20:
        return None
    if root.tag == "ol" and not root.attrib and all(leaf(c, "li") for c in root):
        return "steps", [[c.text.strip()] for c in root]
    if root.tag != "table" or root.attrib not in ({}, {"data-view": "bars"}):
        return None
    table_rows = []
    for node in root:
        if node.tag in ("thead", "tbody") and not root.attrib and not node.attrib and container(node):
            table_rows.extend(node)
        else:
            table_rows.append(node)
    if not 2 <= len(table_rows) <= 20 or not 1 <= len(table_rows[0]) <= 6:
        return None
    rows = []
    for i, row in enumerate(table_rows):
        if row.tag != "tr" or row.attrib or not container(row) or len(row) != len(table_rows[0]):
            return None
        values = []
        for cell in row:
            if cell.tag != ("td" if i else "th") or cell.attrib:
                return None
            if not len(cell):
                values.append((cell.text or "").strip())
            elif not root.attrib and (markup := cell_markup(cell)) is not None:
                values.append(LegacyCell(markup.strip()))
            else:
                return None
        rows.append(values)
    if root.attrib:
        if (len(rows[0]) != 2 or not all(all(row) for row in rows)
                or not all(re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,12})?", r[1]) for r in rows[1:])):
            return None
        return "bars", rows
    return "table", rows


class CopyButton(Gtk.Button):
    """The one copy button: an icon that turns into a tick for a moment."""
    def __init__(self, tooltip, content, *styles, copied=None):
        super().__init__(icon_name="edit-copy-symbolic", css_classes=["flat", "quiet", *styles],
                         focus_on_click=False, valign=Gtk.Align.CENTER)
        self.content = content
        self.copied = copied
        self.timeout = None
        self.set_idle(tooltip)
        self.connect("clicked", self.copy)

    def describe(self, text):
        self.set_tooltip_text(text)
        self.update_property([Gtk.AccessibleProperty.LABEL], [text])

    def set_idle(self, tooltip):
        self.idle = tooltip
        self.reset()
        self.describe(tooltip)

    def copy(self, *_):
        self.get_clipboard().set(self.content())
        self.reset()
        self.set_icon_name("object-select-symbolic")
        self.describe("Copied")
        self.add_css_class("done")
        self.timeout = GLib.timeout_add(1400, self.restore)
        if self.copied:
            self.copied()

    def restore(self):
        self.timeout = None
        self.set_icon_name("edit-copy-symbolic")
        self.describe(self.idle)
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
    "js": "javascript", "javascript": "javascript", "jsx": "javascript",
    "ts": "javascript", "typescript": "javascript", "tsx": "javascript",
    "rs": "c_like", "rust": "c_like", "go": "c_like",
    "c": "c_like", "cpp": "c_like", "h": "c_like", "hpp": "c_like",
    "java": "c_like", "cs": "c_like", "css": "css",
    "sh": "shell", "bash": "shell", "zsh": "shell", "fish": "shell", "shell": "shell",
    "json": "json", "yaml": "config", "yml": "config", "toml": "config",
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
    "config": "true|false|null",
    "sql": ("SELECT|FROM|WHERE|INSERT|INTO|VALUES|UPDATE|SET|DELETE|CREATE|TABLE|DROP|ALTER|"
            "JOIN|LEFT|RIGHT|INNER|ON|GROUP|BY|ORDER|LIMIT|AS|AND|OR|NOT|NULL|TRUE|FALSE"),
}

_TOKEN_REGEXES = {}


def _token_regex(family):
    if family not in _TOKEN_REGEXES:
        parts = []
        if family in ("python", "shell", "config"):
            parts.append(r"(?P<comment>#[^\n]*)")
        elif family in ("c_like", "javascript"):
            parts.append(r"(?P<comment>//[^\n]*|/\*[\s\S]*?(?:\*/|\Z))")
        elif family == "css":
            parts.append(r"(?P<comment>/\*[\s\S]*?(?:\*/|\Z))")
        elif family == "sql":
            parts.append(r"(?P<comment>--[^\n]*)")
        strings = [r'"(?:\\.|[^"\\\n])*"', r"'(?:\\.|[^'\\\n])*'"]
        if family in ("python", "config"):
            strings.insert(0, r'''(?P<triple>"{3}|'{3})(?:\\[\s\S]|(?!(?P=triple))[^\\])*(?:(?P=triple)|\Z)''')
        elif family == "javascript":
            strings.insert(0, r"`(?:\\[\s\S]|[^`\\])*(?:`|\Z)")
        parts.append("(?P<string>" + "|".join(strings) + ")")
        keywords = _KEYWORDS.get("c_like" if family == "javascript" else family)
        if family in ("css", "config"):
            parts.append(r"(?P<key>(?<![-\w])[-\w]+(?=[ \t]*[:=]))")
        if keywords:
            parts.append(rf"(?P<keyword>\b(?:{keywords})\b)")
        parts.append(r"(?P<number>\b\d+(?:\.\d+)?\b)")
        _TOKEN_REGEXES[family] = re.compile("|".join(parts), re.I if family == "sql" else 0)
    return _TOKEN_REGEXES[family]


def highlight_code(code, language):
    """Return Pango markup for a code block, adapting token colors to light/dark theme."""
    family = _LANG_ALIASES.get((language or "").strip().lower())
    if not family or len(code) > 64_000:
        return GLib.markup_escape_text(code)
    dark = Adw.StyleManager.get_default().get_dark()
    palette = {
        "comment": "#a6aeb8" if dark else "#57606a",
        "string": "#a5d6ff" if dark else "#0a3069",
        "keyword": "#ff7b72" if dark else "#cf222e",
        "key": "#d2a8ff" if dark else "#6e40c9",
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


class TableScroll(Gtk.ScrolledWindow):
    """Measure the wrapping grid at the viewport width used during allocation."""

    def __init__(self, grid):
        super().__init__(child=grid, hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                         vscrollbar_policy=Gtk.PolicyType.NEVER, overlay_scrolling=False)

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL or self.get_child() is None:
            minimum, natural, _, _ = Gtk.ScrolledWindow.do_measure(self, orientation, for_size)
            return minimum, natural, -1, -1
        grid = self.get_child().get_child()
        min_width, natural_width, _, _ = grid.measure(Gtk.Orientation.HORIZONTAL, -1)
        if for_size < 0:
            for_size = natural_width  # Without a width GTK wants the least height, or a list row leaves a gap.
        minimum, natural, _, _ = grid.measure(orientation, max(for_size, min_width))
        if for_size < min_width:
            scroll_min, scroll_nat, _, _ = self.get_hscrollbar().measure(orientation, -1)
            minimum += scroll_min
            natural += scroll_nat
        return minimum, natural, -1, -1


class Visual(Gtk.Box):
    def __init__(self, kind, rows, markdown=False, on_link=None, set_inline=None):
        classes = ["reply-table"] if kind == "table" else ["visual"]
        if markdown and kind == "table":
            classes.append("md-table")
        super().__init__(orientation=VERTICAL, spacing=4 if kind == "table" else 8, css_classes=classes)
        grid = Gtk.Grid(row_spacing=8 if kind == "steps" else 0, column_spacing=6)
        if kind == "table":
            grid.set_column_spacing(0)
            grid.set_accessible_role(Gtk.AccessibleRole.TABLE)
            self._table_grid = grid
            self._table_rows = []
            self._on_link = on_link
            self._markdown = markdown
            self._set_inline = set_inline
            self.append(TableScroll(grid))
            self.sync_table(rows)
            self._add_copy(kind, self._table_text)
            return
        self.append(grid)
        if kind == "bars":
            peak = max(float(row[1]) for row in rows[1:]) or 1
        for i, row in enumerate(rows):
            if kind == "steps":
                grid.attach(Gtk.Label(label=str(i + 1), valign=Gtk.Align.START, css_classes=["node"]),
                            0, i, 1, 1)
            elif i:
                bar = Gtk.ProgressBar(fraction=float(row[1]) / peak, hexpand=True, valign=Gtk.Align.CENTER)
                bar.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.VALUE_TEXT],
                                    [f"{row[0]} ({rows[0][1]})", row[1]])
                grid.attach(bar, 1, i, 1, 1)
            for j, value in enumerate(row):
                cell = selectable("answer" if kind == "steps" else "cell")
                cell.set_text(value)
                cell.set_hexpand(kind == "steps")
                cell.set_max_width_chars(60 if kind == "steps" else 24)
                if kind == "steps":
                    cell._sel_meta = ("list", id(grid), f"{i + 1}. ")
                else:
                    if not i:
                        cell.add_css_class("heading")
                    cell.set_xalign(float(bool(j)))
                col = 1 if kind == "steps" else j * 2
                grid.attach(cell, col, i, 1, 1)
        text = "\n".join(f"{i + 1}. {r[0]}" if kind == "steps" else "\t".join(r)
                         for i, r in enumerate(rows))
        self._add_copy(kind, lambda: text)

    def _add_copy(self, kind, content):
        actions = Gtk.Box(halign=Gtk.Align.END, css_classes=["visual-actions"])
        actions.append(CopyButton(f"Copy {kind.title()}", content))
        self.append(actions)

    def _table_text(self):
        return "\n".join("\t".join(cell.get_text().replace("\n", " ").replace("\t", " ") for cell in cells)
                         for _, cells in self._table_rows if cells[0].get_visible())

    def sync_table(self, data):
        grid = self._table_grid
        rows = data.rows if isinstance(data, MarkdownTable) else data
        columns = len(rows[0])
        explicit = data.alignments if isinstance(data, MarkdownTable) else (None,) * columns
        current = self._table_rows
        while current and (len(current) > len(rows) or len(current[0][1]) != columns):
            _, cells = current.pop()
            for cell in cells:
                grid.remove(cell)

        for i, values in enumerate(rows):
            if i < len(current):
                previous, cells = current[i]
                if previous == values:
                    continue
            else:
                previous = [None] * columns
                cells = []
                for j in range(columns):
                    role = Gtk.AccessibleRole.CELL if i else Gtk.AccessibleRole.COLUMN_HEADER
                    cell = selectable("cell", accessible_role=role, yalign=0, max_width_chars=60)
                    if not i:
                        cell.add_css_class("heading")
                    if j == 0:
                        cell.add_css_class("col-first")
                    if j == columns - 1:
                        cell.add_css_class("col-last")
                    if self._on_link:
                        cell.connect("activate-link", self._on_link)
                    cell._sel_meta = ("table", id(grid), i)
                    cell.update_relation([Gtk.AccessibleRelation.ROW_INDEX, Gtk.AccessibleRelation.COL_INDEX],
                                         [i + 1, j + 1])
                    grid.attach(cell, j, i, 1, 1)
                    cells.append(cell)
                current.append((values, cells))
            for cell, value, old in zip(cells, values, previous):
                if value == old:
                    continue
                if self._set_inline:
                    self._set_inline(cell, value)
                elif self._markdown:
                    cell.set_markup(inline_markup(value, links=True))
                elif isinstance(value, LegacyCell):
                    cell.set_markup(value.markup)
                else:
                    cell.set_text(value)
            current[i] = values, cells

        # Key and value lists come with an empty header row; an empty bar says nothing.
        titled = any(cell.get_text().strip() for cell in current[0][1])
        for cell in current[0][1]:
            cell.set_visible(titled or len(rows) == 1)
        grid.update_relation([Gtk.AccessibleRelation.ROW_COUNT, Gtk.AccessibleRelation.COL_COUNT],
                             [len(rows), columns])
        for j, alignment in enumerate(explicit):
            cells = [cells[j] for _, cells in current]
            lengths = [max(map(len, cell.get_text().split("\n"))) for cell in cells]
            width = max(lengths)
            if alignment is None:
                values = [cell.get_text().strip() for cell in cells[1:] if cell.get_text().strip()]
                alignment = float(bool(values) and all(_NUMBER_CELL.fullmatch(value) for value in values))
            for i, cell in enumerate(cells):
                cell.set_xalign(alignment)
                cell.set_hexpand(width >= 16)
                cell.set_width_chars(min(12, max(1, width)))
                if i == len(cells) - 1 and i:
                    cell.add_css_class("row-last")
                else:
                    cell.remove_css_class("row-last")


_NUMBER_CELL = re.compile(r"[+−-]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)%?")  # Not addresses or versions.


LANGUAGES = {"sh": "Shell", "bash": "Shell", "shell": "Shell", "zsh": "Shell", "fish": "Shell", "console": "Shell",
             "py": "Python", "python": "Python", "js": "JavaScript", "javascript": "JavaScript", "ts": "TypeScript",
             "typescript": "TypeScript", "json": "JSON", "html": "HTML", "css": "CSS", "xml": "XML", "yaml": "YAML",
             "yml": "YAML", "toml": "TOML", "sql": "SQL", "c": "C", "cpp": "C++", "rust": "Rust", "rs": "Rust",
             "go": "Go", "java": "Java", "diff": "Diff", "md": "Markdown", "markdown": "Markdown", "text": "Text", "txt": "Text",
             "plaintext": "Text", "powershell": "PowerShell", "pwsh": "PowerShell", "ps1": "PowerShell",
             "jsx": "JSX", "tsx": "TSX", "cs": "C#", "csharp": "C#", "php": "PHP", "ruby": "Ruby", "rb": "Ruby",
             "kotlin": "Kotlin", "swift": "Swift", "lua": "Lua", "http": "HTTP", "nginx": "nginx", "ini": "INI",
             "csv": "CSV", "latex": "LaTeX", "tex": "LaTeX", "dockerfile": "Dockerfile", "makefile": "Makefile"}


class CodeBlock(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=VERTICAL, spacing=2, css_classes=["well", "code"])
        self._language = ""
        self._code = ""
        self._style_id = None
        bar = Gtk.Box(spacing=4, css_classes=["code-header"])
        self.language = Gtk.Label(hexpand=True, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                  css_classes=["caption", "dim-label"])
        bar.append(self.language)
        self.wrap_toggle = Gtk.ToggleButton(icon_name="format-justify-left-symbolic", css_classes=["flat", "quiet"],
                                            focus_on_click=False, tooltip_text="Wrap Lines")
        self.wrap_toggle.connect("toggled", self._on_wrap_toggled)
        bar.append(self.wrap_toggle)
        self.body = selectable("monospace", "code-body")
        self.body.set_wrap(False)
        # For a short shell command: put it in the composer to check. It never runs from here.
        self.command = Gtk.Button(icon_name="utilities-terminal-symbolic", css_classes=["flat", "quiet"],
                                  focus_on_click=False, visible=False, tooltip_text="Edit as Command")
        self.command.update_property([Gtk.AccessibleProperty.LABEL], ["Edit as Command"])
        self.command.connect("clicked", self._use_command)
        bar.append(self.command)
        bar.append(CopyButton("Copy Code", lambda: self._code))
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

    def _use_command(self, *_):
        app, text = Gio.Application.get_default(), command_source(self._language, self._code)
        if text and hasattr(app, "use_command"):
            app.use_command(text)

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
        self.language.set_text(LANGUAGES.get(language.lower(), language) if language else "Code")
        self.body.set_markup(highlight_code(body, language))
        self.command.set_visible(command_source(language, body) is not None)


class Formula(SelectableLabel):
    """A drawn formula that still selects and copies as its LaTeX. Until it is drawn it shows that source."""

    def __init__(self):
        super().__init__(selectable=True, wrap=True, xalign=0, wrap_mode=Pango.WrapMode.WORD_CHAR,
                         css_classes=["math-source"], halign=Gtk.Align.CENTER)
        self.drawing = None

    def show_drawing(self, drawing):
        if drawing is self.drawing:
            return
        self.drawing = drawing
        (self.remove_css_class if drawing else self.add_css_class)("math-source")
        self.queue_resize()

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        if self.drawing is None:
            minimum, natural, *_ = Gtk.Label.do_measure(self, orientation, for_size)
            return minimum, natural, -1, -1
        size = self.drawing.width if orientation == Gtk.Orientation.HORIZONTAL else self.drawing.height
        return math.ceil(size), math.ceil(size), -1, -1

    def do_snapshot(self, snapshot):
        drawing = self.drawing
        if drawing is None:
            SelectableLabel.do_snapshot(self, snapshot)
            return
        area = Graphene.Rect().init(0, 0, drawing.width, drawing.height)
        if self.get_multi_selection() or self.get_selection_bounds()[0]:
            snapshot.append_color(_selection_rgba(self), area)
        page = Graphene.Rect().init(0, 0, drawing.page, drawing.page * drawing.texture.get_height()
                                    / drawing.texture.get_width())
        snapshot.push_clip(area)
        snapshot.push_mask(Gsk.MaskMode.ALPHA)
        snapshot.append_texture(drawing.texture, page)
        snapshot.pop()
        snapshot.append_color(self.get_color(), area)
        snapshot.pop()
        snapshot.pop()


class MathBlock(Gtk.Overlay):
    """A formula on its own line, with its LaTeX one click away."""

    def __init__(self):
        super().__init__(css_classes=["math"])
        self.tex = ""
        self.settled = False
        self.surface = None
        row = Gtk.Box(spacing=4)
        self.formula = Formula()
        self.scroll = TableScroll(self.formula)
        self.scroll.set_hexpand(True)
        row.append(self.scroll)
        row.append(CopyButton("Copy LaTeX", lambda: self.tex))
        self.set_child(row)
        self.connect("map", lambda *_: self.draw())
        self.connect("notify::scale-factor", lambda *_: self.draw())

    def do_unroot(self):
        math_web.renderer.forget(self)
        Gtk.Overlay.do_unroot(self)

    def set_formula(self, tex, streaming):
        """While its end is still being written the formula stays as source."""
        changed = tex != self.tex
        self.tex, self.settled = tex, not streaming
        if changed:
            self.formula.show_drawing(None)
            self.formula.set_text(tex)
            self.formula.update_property([Gtk.AccessibleProperty.LABEL], [f"Formula: {tex}"])
        self.draw()

    def draw(self):
        if not (self.settled and self.get_mapped() and self.tex.strip()):
            return
        tex = self.tex
        surface = self.get_native().get_surface()

        def drawn(drawing):
            if tex == self.tex and self.settled:
                self.formula.show_drawing(drawing)
        font = self.formula.get_pango_context().get_font_description()
        size = font.get_size() / Pango.SCALE * (1 if font.get_size_is_absolute() else 96 / 72)
        # Mathematics fonts look smaller than the interface font at the same size.
        math_web.renderer.request(self, tex, (size or 15) * 1.2, surface.get_scale() if surface else 1, drawn)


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
        started_on_marker = marker_row is not None and anchor_lbl.is_ancestor(marker_row)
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
    def __init__(self, text, notice, host=None, replay=False, base_dir=None, on_open_file=None):
        self.host = host
        super().__init__(orientation=VERTICAL, spacing=8,
                         css_classes=["answer-view", "arrive"] if not text else ["answer-view"])
        self.notice = notice
        self.base_dir = base_dir
        self.on_open_file = on_open_file
        self._file_lookup = lru_cache(maxsize=128)(existing_local_path)
        self._pending_file_links = WeakKeyDictionary()
        self._file_link_sources = WeakKeyDictionary()
        self._streaming = False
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

    def _linked_label(self, *styles, **properties):
        lbl = selectable(*styles, **properties)
        lbl.connect("activate-link", self.activate_link)
        return lbl

    def _set_inline(self, label, text, flow=False):
        self._pending_file_links.pop(label, None)
        self._file_link_sources.pop(label, None)
        if "](" in text:
            self._file_link_sources[label] = (text, flow)  # Relative links wait for their folder.

        def lookup(path):
            if self._streaming:
                self._pending_file_links[label] = (text, flow)
                return None
            return self._file_lookup(path)

        label.set_markup(inline_markup(text, links=True, flow=flow, file_lookup=lookup,
                                       base_dir=self.base_dir))

    def set_link_base(self, directory):
        if self.base_dir == directory:
            return
        self.base_dir = directory
        self._file_lookup.cache_clear()
        for label, (text, flow) in list(self._file_link_sources.items()):
            if label.is_ancestor(self):
                self._set_inline(label, text, flow)

    def _fragment(self, *, spacing=6):
        box = Gtk.Box(orientation=VERTICAL, spacing=spacing, hexpand=True)
        box._blocks = []
        return box

    def _sync_fragment(self, box, text, depth, streaming=False):
        if depth >= MAX_BLOCK_DEPTH:
            parts = [(None, text)] if text else []
        else:
            source = list(blocks(text, streaming=streaming))
            parts = list(answer_blocks(source, streaming=streaming, ends_with_newline=text.endswith("\n")))
        self._sync_blocks(box, box._blocks, parts, streaming, depth)

    def _sync_list(self, box, items, streaming, depth):
        rows = box._items
        for idx, item in enumerate(items):
            level, kind, marker, text = item
            if idx < len(rows):
                row, mark, body, previous = rows[idx]
                if previous[0] != level:
                    box._markers[previous[0]].remove_widget(mark)
                    box._markers[level].add_widget(mark)
                    row.set_margin_start(level * 16)
                if previous[1] != kind:
                    mark.set_css_classes(["md-marker", f"md-marker-{kind}"])
                if previous[2] != marker:
                    mark.set_label(marker)
            else:
                row = Gtk.Box(spacing=8, margin_start=level * 16, css_classes=["md-li"])
                mark = Gtk.Label(label=marker, valign=Gtk.Align.START, xalign=1,
                                 css_classes=["md-marker", f"md-marker-{kind}"])
                box._markers[level].add_widget(mark)
                body = self._fragment()
                row.append(mark)
                row.append(body)
                box.append(row)
                rows.append(None)
            self._sync_fragment(body, text, depth + 1, streaming and idx == len(items) - 1)
            if isinstance(first := body.get_first_child(), SelectableLabel):
                first._sel_meta = ("list", id(box), f"{'  ' * level}{marker or ' '} ")
            rows[idx] = (row, mark, body, item)
        while len(rows) > len(items):
            row, mark, _, (level, *_) = rows.pop()
            box._markers[level].remove_widget(mark)
            box.remove(row)

    def _make_block(self, lang, body):
        if lang is CARD:
            source = CodeBlock()
            source.set_code("HTML", body)
            return Card(self.host, body, source)
        if lang is TABLE:
            return Visual("table", body, markdown=True, on_link=self.activate_link, set_inline=self._set_inline)
        if lang is RULE:
            return Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL, css_classes=["md-rule"])
        if lang is QUOTE:
            quote_box = self._fragment()
            quote_box.add_css_class("md-quote")
            return quote_box
        if lang is ALERT:
            icon_name, title = ALERT_META[body[0]]
            widget = Gtk.Box(orientation=VERTICAL, spacing=4,
                             css_classes=["md-alert", f"md-alert-{body[0]}"])
            head = Gtk.Box(spacing=6, css_classes=["md-alert-title"])
            head.append(Gtk.Image(icon_name=icon_name, pixel_size=15))
            head.append(Gtk.Label(label=title, xalign=0))
            widget.append(head)
            widget.append(self._fragment())
            return widget
        if lang is HEADING:
            level = body[0]
            widget = self._linked_label("answer", f"md-h{level}", accessible_role=Gtk.AccessibleRole.HEADING)
            widget.update_property([Gtk.AccessibleProperty.LEVEL], [level])
            return widget
        if lang is LIST:
            widget = Gtk.Box(orientation=VERTICAL, spacing=4, css_classes=["md-list"])
            widget._items = []
            widget._markers = tuple(Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL) for _ in range(4))
            return widget
        if lang is None:
            return self._linked_label("answer")
        if lang is PENDING:
            widget = selectable("answer")
            widget.set_text("Preparing visual…")
            return widget
        if lang == "hermes-html" and (data := visual_data(body)):
            return Visual(*data)
        if lang == "math":
            return MathBlock()
        return CodeBlock()

    @staticmethod
    def _inline_source(lang, body, streaming):
        text = body[1] if lang is HEADING else body
        if streaming:
            text = close_inline(text)
        return text if lang is HEADING else soft_breaks(text)

    def _sync_blocks(self, container, previous, parts, streaming, depth=0):
        for i, (lang, body) in enumerate(parts):
            old = previous[i][1] if i < len(previous) else None
            tail_streaming = streaming and i == len(parts) - 1
            if old == (lang, body, tail_streaming):
                continue
            if old is not None:
                widget = previous[i][0]
                if (lang != old[0] or lang in ("hermes-html", CARD) and body != old[1]
                        or (lang in (HEADING, ALERT) and body[0] != old[1][0])):
                    while len(previous) > i:
                        container.remove(previous.pop()[0])
                    old = None
            if old is None:
                widget = self._make_block(lang, body)
                child_before = previous[i - 1][0] if i else None
                container.insert_child_after(widget, child_before)
                previous.append((widget, None))

            if lang is TABLE and old is not None and body != old[1]:
                widget.sync_table(body)
            elif lang is None or lang is HEADING:
                text = self._inline_source(lang, body, tail_streaming)
                if old is None or text != self._inline_source(lang, old[1], old[2]):
                    self._set_inline(widget, text, flow=True)
            elif lang is LIST:
                self._sync_list(widget, body, tail_streaming, depth)
            elif lang is QUOTE:
                self._sync_fragment(widget, body, depth + 1, tail_streaming)
            elif lang is ALERT:
                fragment = widget.get_last_child()
                fragment.set_visible(bool(body[1]))
                self._sync_fragment(fragment, body[1], depth + 1, tail_streaming)
            elif isinstance(widget, MathBlock):
                widget.set_formula(body, tail_streaming)
            elif isinstance(widget, CodeBlock) and (old is None or body != old[1]):
                widget.set_code(lang, body)
            previous[i] = widget, (lang, body, tail_streaming)
        while len(previous) > len(parts):
            container.remove(previous.pop()[0])

    def render(self, text, streaming=False, completed=False, replay=False):
        # Replies grow by appending tokens. Preserve selections and copy feedback in earlier blocks.
        self._streaming = streaming
        if not streaming:
            self._file_lookup.cache_clear()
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
        self._sync_blocks(self, self.parts, parts, streaming and not text.endswith("\n"))
        if not streaming:
            # Local paths can live on slow mounts. Resolve them once the reply has settled.
            for label, (source, flow) in list(self._pending_file_links.items()):
                if label.is_ancestor(self):
                    self._set_inline(label, source, flow)
            self._pending_file_links.clear()

        paths = [] if streaming else reply_files(source_parts)
        for path in list(self.files):
            if path not in paths:
                self.remove(self.files.pop(path))
        for path in paths:
            if path in self.files:
                continue
            row = Gtk.Box(spacing=4, css_classes=["answer-actions"])
            label = f"Open {path.name}"
            button = Gtk.Button(css_classes=["flat", "link"], tooltip_text=str(path))
            button.set_child(Gtk.Label(label=label, ellipsize=Pango.EllipsizeMode.MIDDLE,
                                       max_width_chars=48, xalign=0))
            button.update_property([Gtk.AccessibleProperty.LABEL], [label])
            button.connect("clicked", self.open_file, path)
            row.append(button)
            folder = Gtk.Button(icon_name="folder-open-symbolic", css_classes=["flat"],
                                tooltip_text=f"Open Folder · {path.parent}")
            folder.update_property([Gtk.AccessibleProperty.LABEL],
                                   [f"Open Folder for {path.name}"])
            folder.connect("clicked", self.open_file, path, True)
            row.append(folder)
            self.files[path] = row
            self.append(row)

    def activate_link(self, widget, uri):
        if not uri.startswith(FILE_SCHEME):
            return False
        parsed = urlsplit(uri)
        raw = unquote(parsed.path)
        if not raw or "\x00" in raw or any(ord(c) < 32 for c in raw):
            return True
        line = 1
        if parsed.fragment:
            m = LINE_FRAGMENT.match(parsed.fragment)
            if m:
                line = max(1, int(m.group(1)))
        path = existing_local_path(Path(raw))
        if path is None:
            self.notice(f"File not found: {Path(raw).name}")
            return True
        if path.is_file() and self.on_open_file is not None and self.on_open_file(path, line):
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
        if not folder and self.on_open_file is not None and self.on_open_file(path, 1):
            return
        target = path.parent if folder else path
        try:
            context = button.get_display().get_app_launch_context()
            Gio.AppInfo.launch_default_for_uri(target.as_uri(), context)
        except GLib.Error as exc:
            self.notice(exc.message)


TOOL_COMMAND_HEIGHT = 108
SHORT_OUTPUT = 8  # Lines. Anything longer scrolls inside its panel.
SHORT_COMMAND = 60  # Longer commands are cut in the title, so the details show them in full.
DIFF_LINE_CHARS = 300
MAX_DIFF_ROWS = 200


def tool_source(call):
    """The command or path that identifies what a tool call acted on."""
    return tool_command(call) or tool_path(call)


def tool_output_text(call):
    """Combined text output of a tool call, excluding its input command."""
    parts = []
    for item in call.get("content") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "content" and isinstance(item.get("content"), dict):
            text = item["content"].get("text")
            if isinstance(text, str) and text:
                parts.append(text)
        elif item.get("type") == "text" and isinstance(item.get("text"), str) and item["text"]:
            parts.append(item["text"])
    if parts:
        return "\n".join(parts)
    raw = call.get("rawOutput")
    if isinstance(raw, dict):
        for key in ("combinedOutput", "combined_output", "stdout", "output"):
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                return value
    if isinstance(raw, str) and raw.strip():
        return raw
    return ""


def tool_diffs(call):
    diffs = []
    for item in call.get("content") or []:
        if not isinstance(item, dict) or item.get("type") != "diff":
            continue
        path = str(item.get("path") or "file")
        old = item.get("oldText")
        old = old if isinstance(old, str) else ""
        new = item.get("newText")
        if isinstance(new, str):
            diffs.append({"path": path, "old": old, "new": new, "binary": False})
        else:
            diffs.append({"path": path, "old": old, "new": None, "binary": True})
    return diffs or edit_diffs(call)


def edit_diffs(call):
    """Claude Code sends no diff, but an edit's input holds the text before and after."""
    raw = call.get("rawInput")
    path = tool_path(call)
    if not isinstance(raw, dict) or not path or call.get("status") == "failed":
        return []
    edits = raw.get("edits") if isinstance(raw.get("edits"), list) else [raw]
    return [{"path": path, "old": item["old_string"], "new": item["new_string"], "binary": False}
            for item in edits if isinstance(item, dict)
            and isinstance(item.get("old_string"), str) and isinstance(item.get("new_string"), str)]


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
            old = item.get("oldText")
            old = old if isinstance(old, str) else ""
            parts.append(path)
            parts.extend(difflib.unified_diff(
                old.splitlines(), item["newText"].splitlines(),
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


def _clear_box(box):
    while child := box.get_first_child():
        box.remove(child)


def _pango_line_height(widget, default=18):
    try:
        return widget.create_pango_layout("Ag\nAg").get_pixel_size()[1] / 2 or default
    except (AttributeError, TypeError, GLib.Error):
        return default


class Tool(Adw.ExpanderRow):
    """One action: a plain title, its state as an icon, and the output or diff underneath."""
    def __init__(self, limit=TOOL_OUTPUT_LIMIT):
        super().__init__(use_markup=False, title_lines=1, subtitle_lines=1)
        self.add_css_class("action")  # css_classes= would drop the row's own "expander" class.
        self.limit = limit
        self.state = Gtk.Stack(valign=Gtk.Align.CENTER, css_classes=["action-state"])
        self.state.add_named(Adw.Spinner(width_request=16, height_request=16), "running")
        self.state_icon = Gtk.Image(pixel_size=16)
        self.state.add_named(self.state_icon, "icon")
        self.add_prefix(self.state)
        self.stats = Gtk.Box(spacing=6, visible=False)
        self.added = Gtk.Label(css_classes=["caption", "numeric", "success"])
        self.removed = Gtk.Label(css_classes=["caption", "numeric", "error"])
        self.stats.append(self.added)
        self.stats.append(self.removed)
        self.add_suffix(self.stats)
        self.time = Gtk.Label(visible=False, css_classes=["caption", "numeric", "dim-label"])
        self.add_suffix(self.time)

        content = Gtk.Box(orientation=VERTICAL, spacing=0, css_classes=["tool-content"])
        self.command_box = Gtk.Box(css_classes=["tool-command-wrap"])
        self.command_chip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6,
                                    css_classes=["well", "tool-command"])
        self.command_prefix = Gtk.Label(label="$", valign=Gtk.Align.START,
                                       css_classes=["monospace", "caption", "tool-command-prefix"])
        self.command_inline = selectable("monospace", "caption", "tool-command-text")
        self.command_inline.set_hexpand(True)
        self.command_inline.set_valign(Gtk.Align.START)
        self.command_inline.set_yalign(0)
        self.command_long = selectable("monospace", "caption", "tool-command-text")
        self.command_long.set_hexpand(True)
        self.command_long.set_valign(Gtk.Align.START)
        self.command_long.set_yalign(0)
        self.command = self.command_inline
        self.command_scroll = Gtk.ScrolledWindow(
            child=self.command_long, hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC, max_content_height=TOOL_COMMAND_HEIGHT,
            propagate_natural_height=True, overlay_scrolling=False)
        self.command_scroll.set_hexpand(True)
        self.command_chip.append(self.command_prefix)
        self.command_chip.append(self.command_inline)
        self.command_chip.append(self.command_scroll)
        self.command_inline.set_visible(False)
        self.command_scroll.set_visible(False)
        self.command_box.append(self.command_chip)
        self.command_box.set_visible(False)
        content.append(self.command_box)

        self.body = selectable("monospace", "caption")
        self.body.set_valign(Gtk.Align.START)
        self.body.set_yalign(0)
        self.scroll = Gtk.ScrolledWindow(child=self.body, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                         vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                                         max_content_height=TOOL_PANEL_HEIGHT, propagate_natural_height=True,
                                         overlay_scrolling=False)
        self.output_box = Gtk.Box(orientation=VERTICAL, css_classes=["well", "tool-output"])
        self.output_box.append(self.scroll)
        content.append(self.output_box)

        self.diff_list = Gtk.Box(orientation=VERTICAL, spacing=6, css_classes=["tool-diffs"])
        content.append(self.diff_list)

        self.footer = Gtk.Box(spacing=8, css_classes=["tool-footer"])
        self.summary = Gtk.Label(xalign=0, hexpand=True, css_classes=["caption", "dim-label"])
        self.footer.append(self.summary)
        self.copy = CopyButton("Copy Output", self.copy_payload)
        self.footer.append(self.copy)
        content.append(self.footer)
        self.nothing = Gtk.Label(label="No output", xalign=0, css_classes=["dim-label", "tool-nothing"])
        content.append(self.nothing)

        self.content = content
        self.row = Gtk.ListBoxRow(activatable=False, selectable=False, child=content, css_classes=["action-detail"])
        self.add_row(self.row)
        self.data = {}
        self.denied = False
        self.ended = None  # Why a call without a result is over: "stopped" or "unknown".
        self.started = GLib.get_monotonic_time()
        self.finished = None
        self.waited = 0  # Microseconds spent on the user's decision, not on the action.
        self._diff_data = None
        self._diff_stats = []
        self._diff_truncated = False

    def _diff_block(self, entry, budget):
        path, old, new = entry["path"], entry["old"], entry["new"]
        box = Gtk.Box(orientation=VERTICAL, spacing=0, css_classes=["well", "tool-diff"])
        header = Gtk.Box(spacing=6, css_classes=["tool-diff-head"])
        name = Gtk.Label(label=path, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END,
                         css_classes=["caption", "monospace"])
        name.set_tooltip_text(path)
        header.append(name)
        if entry["binary"]:
            box.append(header)
            rows = Gtk.Box(orientation=VERTICAL, css_classes=["tool-diff-body"])
            rows.append(Gtk.Label(label="Binary file or diff unavailable", xalign=0,
                                  css_classes=["caption", "dim-label", "diff-line"]))
            scroller = Gtk.ScrolledWindow(child=rows, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                          vscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                                          overlay_scrolling=False)
            box.append(scroller)
            return box, 0, 0, 0, False, True
        lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(),
                                          fromfile=path, tofile=path, lineterm=""))
        body_lines = lines[2:] if len(lines) > 2 else lines
        added = sum(1 for line in body_lines if line.startswith("+"))
        removed = sum(1 for line in body_lines if line.startswith("-"))
        if added or removed:
            header.append(Gtk.Label(label=f"+{added}", css_classes=["caption", "success"]))
            header.append(Gtk.Label(label=f"−{removed}", css_classes=["caption", "error"]))
        box.append(header)
        rows = Gtk.Box(orientation=VERTICAL, css_classes=["tool-diff-body"])
        used = 0
        truncated = False
        more_lines = 0
        if not body_lines:
            rows.append(Gtk.Label(label="No changes", xalign=0,
                                  css_classes=["caption", "dim-label", "diff-line"]))
        else:
            shown_rows = 0
            for index, line in enumerate(body_lines):
                remaining_lines = len(body_lines) - index
                if shown_rows >= MAX_DIFF_ROWS or budget <= 0:
                    truncated = True
                    more_lines = remaining_lines
                    break
                shown = line[:DIFF_LINE_CHARS]
                line_truncated = len(shown) < len(line)
                if len(shown) > budget:
                    shown = shown[:budget]
                    line_truncated = True
                used += len(shown)
                budget -= len(shown)
                row = Gtk.Box(spacing=6, css_classes=["diff-line"])
                text = selectable("monospace", "caption", "diff-text")
                text.set_wrap(False)
                text.set_ellipsize(Pango.EllipsizeMode.END)
                text.set_hexpand(True)
                text.set_text(shown)
                if line_truncated or len(line) > 100:
                    text.set_tooltip_text(line)
                text._sel_meta = ("list", id(rows), "")
                if line.startswith("+"):
                    row.add_css_class("diff-add")
                elif line.startswith("-"):
                    row.add_css_class("diff-del")
                elif line.startswith("@@"):
                    row.add_css_class("diff-hunk")
                row.append(text)
                if line_truncated:
                    truncated = True
                    marker = Gtk.Label(label=f"… {len(line) - len(shown)} more characters",
                                       valign=Gtk.Align.CENTER,
                                       css_classes=["caption", "dim-label", "diff-more-inline"])
                    row.append(marker)
                rows.append(row)
                shown_rows += 1
        scroller = Gtk.ScrolledWindow(child=rows, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                      vscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                                      overlay_scrolling=False)
        box.append(scroller)
        if more_lines:
            box.append(Gtk.Label(label=f"… {more_lines} more lines", xalign=0,
                                 css_classes=["caption", "dim-label", "diff-more"]))
        return box, added, removed, used, truncated, bool(added or removed)

    def copy_payload(self):
        parts = []
        output = tool_output_text(self.data)
        if output:
            parts.append(output)
        for entry in tool_diffs(self.data):
            path = entry["path"]
            if entry["binary"]:
                parts.append(f"{path}: binary file or diff unavailable")
            elif entry["old"] == entry["new"]:
                parts.append(f"{path}: no changes")
            else:
                parts.append("\n".join(difflib.unified_diff(
                    entry["old"].splitlines(), entry["new"].splitlines(),
                    fromfile=path, tofile=path, lineterm="")))
        return "\n\n".join(parts)

    def give_content(self):
        """Lend the details to a run that shows its only action without a list."""
        self.row.set_child(None)
        return self.content

    def take_content(self):
        self.row.set_child(self.content)

    def outcome(self):
        status = self.data.get("status")
        if status == "completed":
            return "completed"
        if self.denied and (status == "failed" or self.ended):
            return "denied"
        return "failed" if status == "failed" else self.ended or "running"

    def end(self, reason):
        """The turn is over. A call that never reported a result must not keep spinning."""
        if self.outcome() == "running":
            self.ended = reason
            self.finished = GLib.get_monotonic_time()
            self.draw()

    def seconds(self):
        end = self.finished or GLib.get_monotonic_time()
        return max(0, end - self.started - self.waited) / 1_000_000

    def draw(self):
        """Title, subtitle, icon and time. Colour is never the only sign of a problem."""
        outcome = self.outcome()
        kind, running, done = describe(self.data)
        title = running if outcome == "running" and kind != "command" else done
        self.set_title(title)
        self.set_tooltip_text(title)
        subtitle = {"failed": {"command": "Command failed", "edit": "Edit failed"}.get(kind, "Failed"),
                    "denied": "You denied this", "stopped": "Stopped",
                    "unknown": "No result reported"}.get(outcome, "")
        self.set_subtitle(subtitle)
        self.state.set_visible_child_name("running" if outcome == "running" else "icon")
        self.state_icon.set_from_icon_name({
            "failed": "dialog-error-symbolic", "denied": "action-unavailable-symbolic",
            "stopped": "media-playback-stop-symbolic", "unknown": "dialog-question-symbolic",
        }.get(outcome, ICONS[kind]))
        self.state.set_css_classes(["action-state", "error" if outcome == "failed" else "dim-label"])
        seconds = self.seconds()
        timed = kind == "command" and outcome in ("completed", "failed") and seconds >= COMMAND_SECONDS
        self.time.set_label(duration(seconds) if timed else "")
        self.time.set_visible(timed)
        self.update_property([Gtk.AccessibleProperty.LABEL],
                             [", ".join(filter(None, (title, subtitle or ("Running" if outcome == "running" else "Done"))))])
        self.nothing.set_label("Waiting for output…" if outcome == "running" else "No output")

    def update(self, call, motion=False):
        self.data.update({k: v for k, v in call.items() if v is not None})
        status = self.data.setdefault("status", "in_progress")
        if status in ("completed", "failed"):
            self.finished = self.finished or GLib.get_monotonic_time()
        else:
            self.finished = None
        self.state.set_transition_duration(180 if motion else 0)
        self.state.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        diffs = tool_diffs(self.data)
        command = tool_command(self.data)
        path = tool_path(self.data)
        if not command and diffs and path in {entry["path"] for entry in diffs}:
            path = ""
        # The title already carries a short command.
        if command and "\n" not in command and len(command) <= SHORT_COMMAND:
            command = ""
        source = command or path
        self.command_box.set_visible(bool(source))
        if source:
            self.command_prefix.set_visible(bool(command))
            wrapped = sum(max(1, (len(line) + 71) // 72) for line in source.splitlines())
            line_height = _pango_line_height(self.command_inline)
            height = min(TOOL_COMMAND_HEIGHT, max(24, int(min(wrapped, 1000) * line_height) + 12))
            scroll_mode = wrapped > 5
            self.command_inline.set_visible(not scroll_mode)
            self.command_scroll.set_visible(scroll_mode)
            if scroll_mode:
                self.command_scroll.set_min_content_height(height)
                self.command_scroll.set_max_content_height(height)
            target = self.command_long if scroll_mode else self.command_inline
            other = self.command_inline if scroll_mode else self.command_long
            other.set_text("")
            other.set_tooltip_text(None)
            other.update_property([Gtk.AccessibleProperty.DESCRIPTION], [""])
            target.set_text(source)
            target.set_tooltip_text(source)
            target.update_property([Gtk.AccessibleProperty.DESCRIPTION], [source])
            self.command = target

        full_output = tool_output_text(self.data)
        output = full_output
        truncated = len(output) > self.limit
        if truncated:
            half = self.limit // 2
            output = output[:half] + "\n… Output truncated …\n" + output[-half:]
        self.body.set_text(output)
        self.output_box.set_visible(bool(output))
        if output:
            wrapped = sum(max(1, (len(line) + 71) // 72) for line in output.splitlines())
            short = wrapped <= SHORT_OUTPUT
            # Short output takes the height it needs. Only long output gets a scrolling panel.
            self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.NEVER if short else Gtk.PolicyType.AUTOMATIC)
            line_height = _pango_line_height(self.body)
            self.scroll.set_min_content_height(
                -1 if short else min(TOOL_PANEL_HEIGHT, int(wrapped * line_height) + 12))

        if diffs != self._diff_data:
            _clear_box(self.diff_list)
            budget = self.limit
            stats = []
            diff_truncated = False
            for entry in diffs:
                block, added, removed, used, cut, changed = self._diff_block(entry, budget)
                self.diff_list.append(block)
                budget = max(0, budget - used)
                diff_truncated = diff_truncated or cut
                stats.append((entry, added, removed, changed))
            self._diff_data = diffs
            self._diff_stats = stats
            self._diff_truncated = diff_truncated
        self.diff_list.set_visible(bool(diffs))

        added = sum(entry[1] for entry in self._diff_stats)
        removed = sum(entry[2] for entry in self._diff_stats)
        self.stats.set_visible(bool(added or removed))
        for widget, count, sign in ((self.added, added, "+"), (self.removed, removed, "−")):
            widget.set_label(f"{sign}{count}")
            widget.set_visible(bool(count))

        summary = []
        raw = self.data.get("rawInput")
        exit_code = raw.get("exitCode") if isinstance(raw, dict) else None
        if isinstance(exit_code, int) and exit_code:
            summary.append(f"Exit code {exit_code}")
        if full_output:
            count = len(full_output.splitlines())
            summary.append(f"{count} line" + ("" if count == 1 else "s"))
        if diffs:
            changed = sum(1 for _, _, _, is_changed in self._diff_stats if is_changed)
            if changed:
                summary.append(f"{changed} file" + ("" if changed == 1 else "s") + " changed")
            else:
                summary.append("No changes")
        if truncated or self._diff_truncated:
            summary.append("shortened")
        self.summary.set_label(", ".join(summary))
        self.footer.set_visible(bool(full_output or diffs))
        self.nothing.set_visible(not full_output and not diffs and not source)
        self.copy.set_idle("Copy Diff" if diffs and not full_output else
                           "Copy Details" if diffs else "Copy Output")
        self.draw()
        return status

    def completed(self):
        return self.data.get("status") == "completed"


class ToolRun(Gtk.Box):
    """Consecutive tool calls between two pieces of answer text, folded into one quiet line.

    While the agent works, the line says what it is doing. Afterwards it says what it did. One
    action opens straight to its details; several open to a list."""
    def __init__(self):
        super().__init__(orientation=VERTICAL, css_classes=["activity-run", "arrive"])
        self.cards = []
        self.live = None
        self.waited = 0
        head = Gtk.Box(spacing=8, css_classes=["activity-line"])
        self.lead = Gtk.Stack(visible=False, valign=Gtk.Align.CENTER)
        self.lead.add_named(Adw.Spinner(width_request=16, height_request=16), "spinner")
        self.lead_icon = Gtk.Image(pixel_size=16)
        self.lead.add_named(self.lead_icon, "icon")
        head.append(self.lead)
        self.text = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, css_classes=["dim-label"])
        head.append(self.text)
        # Separate labels, so a long summary is cut before the part that matters.
        self.failures = Gtk.Label(visible=False, css_classes=["error"])
        head.append(self.failures)
        self.note = Gtk.Label(visible=False, css_classes=["dim-label"])
        head.append(self.note)
        self.body = Gtk.Box(orientation=VERTICAL, css_classes=["activity-body"])
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list", "activity-list"])
        self.expander = Gtk.Expander(label_widget=head, child=self.body, css_classes=["activity"])
        self.append(self.expander)

    def add_card(self, card):
        self.cards.append(card)
        if len(self.cards) == 1:
            self.body.append(card.give_content())
            card.content.add_css_class("solo")
            return
        if len(self.cards) == 2:
            first = self.cards[0]
            self.body.remove(first.content)
            first.content.remove_css_class("solo")
            first.take_content()
            self.body.append(self.list)
            self.list.append(first)
        self.list.append(card)

    def seconds(self):
        ends = [card.finished for card in self.cards]
        if not ends or not all(ends):
            return 0
        return max(0, max(ends) - min(card.started for card in self.cards) - self.waited) / 1_000_000

    def set_live(self, phase, text="", motion=False):
        """Mirror the turn's status on this line, or show the summary when phase is None."""
        self.live = (phase, text, motion) if phase else None
        self.draw()

    def draw(self):
        if not self.cards:
            return
        outcomes = [card.outcome() for card in self.cards]
        self.lead.set_visible(bool(self.live))
        failures = notes = ""
        if self.live:
            phase, text, motion = self.live
            waiting = phase == "approval"
            self.lead.set_visible_child_name("spinner" if motion and not waiting else "icon")
            self.lead_icon.set_from_icon_name("dialog-warning-symbolic" if waiting else "content-loading-symbolic")
            self.lead.set_css_classes(["warning"] if waiting else [])
        else:
            kept = [card.data for card, outcome in zip(self.cards, outcomes) if outcome != "denied"]
            denied = outcomes.count("denied")
            if len(self.cards) == 1:
                text = done_alone(self.cards[0].data)
            else:
                text = summarize(kept) if kept else f"{denied} actions denied"
            failed = outcomes.count("failed")
            failures = ("failed" if len(self.cards) == 1 else f"{failed} failed") if failed else ""
            extra = []
            if denied and (kept or len(self.cards) == 1):
                extra.append("denied" if len(self.cards) == 1 else f"{denied} denied")
            if "stopped" in outcomes:
                extra.append("stopped")
            if self.seconds() >= RUN_SECONDS:
                extra.append(duration(self.seconds()))
            notes = ", ".join(extra)
        self.text.set_label(text + ("," if failures or notes else ""))
        self.text.set_tooltip_text(text)
        self.failures.set_label(failures + ("," if failures and notes else ""))
        self.failures.set_visible(bool(failures))
        self.note.set_label(notes)
        self.note.set_visible(bool(notes))
        self.expander.update_property([Gtk.AccessibleProperty.LABEL],
                                      [", ".join(filter(None, (text, failures, notes)))])


class Answers:
    def answer_view(self, text="", replay=False):
        base_dir = (self.workspace_base_dir(replay=replay) if hasattr(self, "workspace_base_dir")
                    else (None if replay else self.backend.cwd))
        on_open_file = getattr(self, "open_workspace_file_link", None)
        return AnswerView(text, self.notice, self.card_host, replay,
                          base_dir=base_dir, on_open_file=on_open_file)

    def update_tool(self, call):
        ident = call["toolCallId"]
        if ident not in self.tools:
            run = self.progress.get_prev_sibling()
            if not isinstance(run, ToolRun):
                run = ToolRun()
                self.add(run)
            card = Tool(self.settings.replies.tool_output_limit)
            card.denied = ident in self.denied
            run.add_card(card)
            self.tools[ident] = run, card
            self.response = None
        run, card = self.tools[ident]
        card.update(call, self.root.has_css_class("motion"))
        run.draw()
        return card.data

    def end_tools(self, reason):
        """Close every call that never reported a result once its turn is over."""
        for run, card in self.tools.values():
            card.end(reason)
            run.draw()
