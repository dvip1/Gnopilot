"""LaTeX in replies: finding it, and writing simple formulas as ordinary text.

A formula inside a sentence becomes Pango markup, so it wraps, selects and themes like the words around
it. Formulas on their own line become a "math" block, which math_web draws."""
from functools import lru_cache
import re

from gi.repository import GLib

MAX_TEX = 4000
MAX_LINES = 200  # A display formula longer than this is a stray delimiter.

_GREEK = {name: chr(code) for name, code in zip(
    "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho varsigma sigma "
    "tau upsilon phi chi psi omega".split(), range(0x3B1, 0x3CA))}
_GREEK |= {name.capitalize(): chr(ord(char) - 32) for name, char in _GREEK.items() if name != "varsigma"}
_GREEK |= {"varepsilon": "ε", "epsilon": "ϵ", "vartheta": "ϑ", "varphi": "φ", "phi": "ϕ", "varrho": "ϱ",
           "varkappa": "ϰ", "varpi": "ϖ"}
_ORDINARY = {
    "infty": "∞", "partial": "∂", "nabla": "∇", "forall": "∀", "exists": "∃", "nexists": "∄", "emptyset": "∅",
    "varnothing": "∅", "hbar": "ℏ", "ell": "ℓ", "Re": "ℜ", "Im": "ℑ", "aleph": "ℵ", "angle": "∠", "degree": "°",
    "circ": "∘", "bullet": "•", "ldots": "…", "dots": "…", "cdots": "⋯", "dotsc": "…", "dotsb": "⋯", "vdots": "⋮",
    "ddots": "⋱", "prime": "′", "neg": "¬", "lnot": "¬", "top": "⊤", "bot": "⊥", "star": "⋆", "ast": "∗",
    "dagger": "†", "square": "□", "Box": "□", "triangle": "△", "checkmark": "✓", "imath": "ı", "jmath": "ȷ",
    "sum": "∑", "prod": "∏", "coprod": "∐", "int": "∫", "iint": "∬", "iiint": "∭", "oint": "∮",
    "bigcup": "⋃", "bigcap": "⋂", "bigoplus": "⨁", "bigotimes": "⨂", "bigvee": "⋁", "bigwedge": "⋀",
    "lbrace": "{", "rbrace": "}", "{": "{", "}": "}", "langle": "⟨", "rangle": "⟩", "lfloor": "⌊", "rfloor": "⌋",
    "lceil": "⌈", "rceil": "⌉", "vert": "|", "Vert": "‖", "|": "‖", "lvert": "|", "rvert": "|", "lVert": "‖",
    "rVert": "‖", "backslash": "\\", "%": "%", "$": "$", "&": "&", "#": "#", "_": "_", "lbrack": "[", "rbrack": "]"}
_SPACED = {
    "pm": "±", "mp": "∓", "times": "×", "div": "÷", "cdot": "·", "cup": "∪", "cap": "∩", "setminus": "∖",
    "wedge": "∧", "land": "∧", "vee": "∨", "lor": "∨", "oplus": "⊕", "ominus": "⊖", "otimes": "⊗", "odot": "⊙",
    "le": "≤", "leq": "≤", "leqslant": "≤", "ge": "≥", "geq": "≥", "geqslant": "≥", "ne": "≠", "neq": "≠",
    "ll": "≪", "gg": "≫", "approx": "≈", "sim": "∼", "simeq": "≃", "cong": "≅", "equiv": "≡", "propto": "∝",
    "doteq": "≐", "triangleq": "≜", "coloneqq": "≔", "prec": "≺", "succ": "≻", "preceq": "⪯", "succeq": "⪰",
    "in": "∈", "notin": "∉", "ni": "∋", "subset": "⊂", "supset": "⊃", "subseteq": "⊆", "supseteq": "⊇",
    "subsetneq": "⊊", "supsetneq": "⊋", "mid": "∣", "nmid": "∤", "parallel": "∥", "perp": "⊥", "vdash": "⊢",
    "models": "⊨", "to": "→", "rightarrow": "→", "leftarrow": "←", "gets": "←", "leftrightarrow": "↔",
    "Rightarrow": "⇒", "Leftarrow": "⇐", "Leftrightarrow": "⇔", "implies": "⟹", "impliedby": "⟸", "iff": "⟺",
    "longrightarrow": "⟶", "longleftarrow": "⟵", "mapsto": "↦", "uparrow": "↑", "downarrow": "↓",
    "hookrightarrow": "↪", "rightharpoonup": "⇀", "rightleftharpoons": "⇌", "therefore": "∴", "because": "∵",
    "bmod": "mod"}
_FUNCTIONS = frozenset("""arccos arcsin arctan arg cos cosh cot coth csc deg det dim exp gcd hom inf ker lg lim
    liminf limsup ln log max min Pr sec sin sinh sup tan tanh""".split())
_SPACES = {",": "\u2009", ":": "\u2005", ";": "\u2004", " ": " ", "quad": "\u2003", "qquad": "\u2003\u2003",
           "!": "", "enspace": "\u2002", "thinspace": "\u2009"}
_ACCENTS = {"hat": "\u0302", "widehat": "\u0302", "bar": "\u0304", "vec": "\u20d7", "tilde": "\u0303",
            "widetilde": "\u0303", "dot": "\u0307", "ddot": "\u0308", "check": "\u030c", "breve": "\u0306",
            "acute": "\u0301", "grave": "\u0300", "mathring": "\u030a"}
_DOUBLE = {"C": "ℂ", "H": "ℍ", "N": "ℕ", "P": "ℙ", "Q": "ℚ", "R": "ℝ", "Z": "ℤ"}
_SCRIPT = {"B": "ℬ", "E": "ℰ", "F": "ℱ", "H": "ℋ", "I": "ℐ", "L": "ℒ", "M": "ℳ", "R": "ℛ"}
_IGNORED = frozenset(("displaystyle", "textstyle", "scriptstyle", "limits", "nolimits", "big", "Big", "bigg", "Bigg",
                      "bigl", "bigr", "Bigl", "Bigr", "biggl", "biggr", "Biggl", "Biggr", "bigm", "Bigm", "middle"))
_TOKEN = re.compile(r"\\(?:[A-Za-z]+\*?|.)|\s+|\d+(?:[.,]\d+)*|.", re.S)
_TEXT = frozenset(("text", "textrm", "textnormal", "mathrm", "operatorname", "operatorname*", "mbox", "mathsf",
                   "textsf", "textit", "textbf", "texttt", "mathtt"))


class _TooHard(Exception):
    """This formula needs real typesetting."""


class _Reader:
    def __init__(self, tex):
        self.tokens = _TOKEN.findall(tex)
        self.at = 0
        self.depth = 0

    def peek(self):
        while self.at < len(self.tokens) and self.tokens[self.at].isspace():
            self.at += 1
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def raw_group(self):
        """The characters of {…}, for \\text and names."""
        if self.peek() != "{":
            raise _TooHard
        depth, out = 1, []
        self.at += 1
        while self.at < len(self.tokens):
            token = self.tokens[self.at]
            self.at += 1
            depth += (token == "{") - (token == "}")
            if not depth:
                return "".join(out)
            if token.startswith("\\") and token[1:] not in ("%", "$", "&", "#", "_", " ", ","):
                raise _TooHard
            out.append(token.lstrip("\\") if token != "\\," else " ")
        raise _TooHard

    def argument(self):
        """One argument: a group or a single token. Returns its atoms."""
        token = self.peek()
        if token is None or token in ("}", "^", "_", "&"):
            raise _TooHard
        self.depth += 1
        if self.depth > 12:
            raise _TooHard
        if token == "{":
            self.at += 1
            out = self.atoms("}")
        else:
            out = [self.atom()]
        self.depth -= 1
        return out

    def atoms(self, until=None):
        out = []
        while (token := self.peek()) is not None:
            if token == until:
                self.at += 1
                return out
            if token in "^_" and len(token) == 1:
                self.at += 1
                tag = "sup" if token == "^" else "sub"
                inner = _plain(self.argument(), tight=True)
                if tag == "sup" and re.sub(r"<[^>]*>", "", inner) in ("∘", "′", "″", "∗"):
                    out.append(("ord", "°" if "∘" in inner else inner))  # Already raised by itself.
                else:
                    out.append(("script", f"<{tag}>{inner}</{tag}>"))
                continue
            out.append(self.atom())
        if until is not None:
            raise _TooHard
        return out

    def atom(self):
        token = self.peek()
        self.at += 1
        if token == "{":
            return "ord", _plain(self.atoms("}"))
        if token in ("}", "&", "\\\\"):
            raise _TooHard
        if not token.startswith("\\"):
            if token == "'":
                return "script", "′"
            if token == "~":
                return "space", "\u00a0"
            if token in "=<>":
                return "rel", GLib.markup_escape_text(token)
            if token in "+-*":
                return "bin", {"-": "−", "*": "∗"}.get(token, token)
            if token == "," or token == ";":
                return "punct", token
            if token.isalpha() and token.isascii():
                return "ord", f"<i>{token}</i>"
            return ("open" if token in "([|" else "close" if token in ")]" else "ord"), GLib.markup_escape_text(token)
        name = token[1:]
        if name in _GREEK:
            char = _GREEK[name]
            return "ord", f"<i>{char}</i>" if name[0].islower() else char
        if name in _ORDINARY:
            return ("op" if _ORDINARY[name] in "∑∏∐∫∬∭∮⋃⋂⨁⨂⋁⋀" else "ord"), GLib.markup_escape_text(_ORDINARY[name])
        if name in _SPACED:
            return "bin" if name in ("pm", "mp") else "rel", _SPACED[name]
        if name in _FUNCTIONS:
            return "name", name
        if name in _SPACES:
            return "space", _SPACES[name]
        if name in _IGNORED:
            return "space", ""
        if name in ("left", "right"):
            token = self.peek()
            if token == ".":
                self.at += 1
                return "space", ""
            if token is None:
                raise _TooHard
            return "open" if name == "left" else "close", self.atom()[1]
        if name in ("frac", "dfrac", "tfrac", "cfrac"):
            top, bottom = self.argument(), self.argument()
            top_text, bottom_text = _plain(top), _plain(bottom)
            if top_text.isdigit() and bottom_text.isdigit():
                return "ord", f"<sup>{top_text}</sup>⁄<sub>{bottom_text}</sub>"
            return "frac", f"{_wrapped(top, product=True)}/{_wrapped(bottom)}"
        if name == "sqrt":
            index = ""
            if self.peek() == "[":
                self.at += 1
                index = f"<sup>{_plain(self.atoms(']'), tight=True)}</sup>"
            return "ord", f"{index}√{_wrapped(self.argument())}"
        if name in _TEXT:
            text = GLib.markup_escape_text(self.raw_group())
            return "name" if name.startswith("operatorname") else "ord", \
                f"<b>{text}</b>" if name == "textbf" else f"<i>{text}</i>" if name == "textit" else text
        if name in ("mathbf", "boldsymbol", "bm", "mathit", "pmod", "overline"):
            inner = _plain(self.argument())
            if name == "pmod":
                return "ord", f" (mod {inner})"
            if name == "overline":
                return "ord", f'<span overline="single">{inner}</span>'
            return "ord", inner if name == "mathit" else f"<b>{inner}</b>"
        if name in ("mathbb", "mathcal", "mathscr"):
            text = self.raw_group() if self.peek() == "{" else self.argument()[0][1]
            letter = re.sub(r"<[^>]*>", "", text)
            if not (len(letter) == 1 and "A" <= letter <= "Z"):
                raise _TooHard
            if name == "mathbb":
                return "ord", _DOUBLE.get(letter) or chr(0x1D538 + ord(letter) - 65)
            return "ord", _SCRIPT.get(letter) or chr(0x1D49C + ord(letter) - 65)
        if name in _ACCENTS:
            inner = _plain(self.argument())
            if len(re.sub(r"<[^>]*>", "", inner)) != 1:
                raise _TooHard
            return "ord", re.sub(r"([^<>])(?=<|$)(?![^<]*>)", lambda m: m[1] + _ACCENTS[name], inner, count=1) \
                if "<" in inner else inner + _ACCENTS[name]
        if name == "not" and self.peek() in ("=", "\\in", "\\subset", "\\equiv"):
            return "rel", {"=": "≠", "\\in": "∉", "\\subset": "⊄", "\\equiv": "≢"}[self.tokens[self.at_next()]]
        raise _TooHard

    def at_next(self):
        self.at += 1
        return self.at - 1


def _plain(atoms, tight=False):
    """Join atoms with the spaces mathematics needs: around operators, not after an opening sign."""
    out = []
    before = None  # Kind of the last visible atom.
    for i, (kind, text) in enumerate(atoms):
        if kind == "bin" and before in (None, "rel", "bin", "open", "punct", "name"):
            kind = "sign"
        beside = ("ord", "op", "name", "frac", "open", "close", "script")
        if kind == "frac" and (before in ("ord", "frac", "close", "script")
                               or next((k for k, _ in atoms[i + 1:] if k != "space"), None) in beside[:5] + beside[6:]):
            text = f"({text})"  # Something is multiplied by it, or it has a power.
        if kind in ("rel", "bin"):
            out.append(text if tight else f" {text} ")
        elif kind == "punct":
            out.append(text if tight else text + " ")
        elif kind == "name":
            out.append(("\u2009" if before in ("ord", "script", "close", "frac") else "") + text)
        else:
            joined = before == "name" and kind in ("ord", "frac", "op") or \
                before == "script" and kind != "script" and i > 1 and any(k in ("op", "name") for k, _ in atoms[max(0, i - 3):i])
            out.append(("\u2009" if joined else "") + text)
        if kind != "space":
            before = kind
    return re.sub(r" {2,}", " ", "".join(out)).strip(" ")


def _wrapped(atoms, product=False):
    """A numerator, denominator or root: in brackets unless it is one thing, or a product where that is clear."""
    inner = _plain(atoms)
    depth, outside = 0, []  # Kinds that are not inside brackets of their own.
    for kind, _ in atoms:
        depth -= kind == "close"
        if depth == 0 and kind not in ("script", "space"):
            outside.append(kind)
        depth += kind == "open"
    call = outside in (["ord"], ["ord", "open", "close"], ["open", "close"])
    simple = product and not {"bin", "rel", "punct", "name", "frac", "op"} & set(outside)
    # A group is one atom, so its own text may still hold a sum.
    clear = all(" " not in text for kind, text in atoms if kind == "ord")
    return inner if (call or simple) and clear else f"({inner})"


@lru_cache(maxsize=1024)
def math_markup(tex):
    """A formula as Pango markup, or None when text cannot show it properly."""
    if len(tex) > MAX_TEX or "\\begin" in tex:
        return None
    try:
        result = _plain(_Reader(tex.strip()).atoms())
    except (_TooHard, IndexError, RecursionError):
        return None
    return result or None


# Finding formulas

_MATH_SIGN = re.compile(r"[\\^_=+<>]")
_WORDS = re.compile(r"(?<![\\A-Za-z{])[A-Za-z]{2,}\s+(?:[A-Za-z]{2,}|\d)|^\d[\d.,]*[a-zA-Z]*\s*[,;]?\s+[A-Za-z]{2,}")
_ENVIRONMENT = re.compile(r"\\begin\{(equation|align|gather|alignat|multline|eqnarray|displaymath|math|cases|"
                          r"aligned|gathered|split|[bpvBV]?matrix|smallmatrix|array)(\*?)\}")


def _is_math(tex):
    """Tell a formula from words that happen to stand between two delimiters."""
    return bool(tex.strip()) and bool(_MATH_SIGN.search(tex) or not re.search(r"[A-Za-z]{2,}", tex))


def inline_math(text, i):
    """The formula starting at text[i] as (LaTeX, end), or None. Prices and shell variables are not formulas."""
    if text.startswith("\\(", i):
        end = text.find("\\)", i + 2)
        tex = text[i + 2:end]
        # An escaped bracket around words is only that.
        if end < 0 or len(tex) > MAX_TEX or not _is_math(tex):
            return None
        return tex, end + 2
    if text.startswith("\\[", i):
        end = text.find("\\]", i + 2)
        tex = text[i + 2:end]
        return (tex, end + 2) if end > 0 and len(tex) <= MAX_TEX and _MATH_SIGN.search(tex) else None
    if text.startswith("$$", i):
        end = text.find("$$", i + 2)
        tex = text[i + 2:end]
        return (tex, end + 2) if end > 0 and len(tex) <= MAX_TEX and _is_math(tex) else None
    if text[i] != "$" or i and (text[i - 1].isalnum() or text[i - 1] in "$\\"):
        return None
    end = i + 1
    while end < len(text) and text[end] != "$":
        end += 2 if text[end] == "\\" else 1
    tex = text[i + 1:end]
    if (end >= len(text) or not tex or len(tex) > MAX_TEX or tex[0].isspace() or tex[-1].isspace()
            or text[end + 1:end + 2].isalnum() or text[end + 1:end + 2] == "$" or "\n\n" in tex or "`" in tex):
        return None
    if not re.search(r"[\\^_=]", tex) and (_WORDS.search(tex) or re.fullmatch(r"[A-Z_]{2,}\W*", tex)):
        return None
    if re.match(r"[A-Z_][A-Z0-9_]+(?:[/:=\s\"']|$)", tex):  # $HOME/$USER, $PATH=$x
        return None
    return tex, end + 1


_CODE_FENCE = re.compile(r"^\s*(?:(?:[-*+]|\d+[.)])\s+)?(`{3,}|~{3,})(.*)$")
_MARKER = re.compile(r"^(\s*(?:[-*+]|\d+[.)])\s+)")


def _opener(line):
    """The first display formula opening on this line, outside inline code: (start, content start, closer)."""
    i = 0
    while i < len(line):
        if line[i] == "`":
            run = len(line[i:]) - len(line[i:].lstrip("`"))
            end = re.compile(rf"(?<!`)`{{{run}}}(?!`)").search(line, i + run)
            i = end.end() if end else i + run
        elif line.startswith("$$", i) and not line.startswith("$$$", i):
            return i, i + 2, "$$"
        elif line.startswith("\\[", i):
            return i, i + 2, "\\]"
        elif match := _ENVIRONMENT.match(line, i):
            return i, i, f"\\end{{{match[1]}{match[2]}}}"
        elif line[i] == "$" and (found := inline_math(line, i)):
            if "\\begin{" in found[0]:
                return i, i + 1, "$"  # Too tall for a line of text.
            i = found[1]
        else:
            i += 2 if line[i] == "\\" and line[i + 1:i + 2] not in ("(", "") else 1
    return None


def split_display_math(text, streaming=False):
    """Put every display formula in a fenced "math" block, which the Markdown parser already understands."""
    if "$" not in text and "\\[" not in text and "\\begin{" not in text:
        return text
    lines = text.split("\n")
    out = []
    fence = None
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        match = _CODE_FENCE.match(line)
        if fence:
            if match and match[1].startswith(fence) and not match[2].strip():
                fence = None
            out.append(line)
            continue
        if match and (match[1][0] == "~" or "`" not in match[2]):
            fence = match[1]
            out.append(line)
            continue
        stripped = line.lstrip()
        if stripped.startswith((">", "|", "#")) or line.startswith("    ") and not (out and _MARKER.match(out[-1]) or line[4:5] == " ") \
                and not stripped.startswith(("$$", "\\[", "\\begin")):
            out.append(line)
            continue
        alone = re.fullmatch(r"\$([^$\n]+)\$[.,]?", stripped)
        if (alone and (i < 2 or not lines[i - 2].strip()) and (i == len(lines) and not streaming or i < len(lines) and not lines[i].strip())
                and inline_math(stripped, 0) and re.search(r"\\(?:[dt]?frac|sum|int|prod|sqrt|lim)", stripped)):
            opener = len(line) - len(stripped), len(line) - len(stripped) + 1, "$"  # A formula on its own line.
        else:
            opener = _opener(line)
        if opener is None:
            out.append(line)
            continue
        start, begin, closer = opener
        rest, last = line[begin:], i
        end = rest.find(closer)
        while end < 0 and last < len(lines) and last - i < MAX_LINES:
            if _CODE_FENCE.match(lines[last]) or lines[last].lstrip().startswith(">"):
                break
            searched = max(0, len(rest) - len(closer))
            rest += "\n" + lines[last]
            last += 1
            end = rest.find(closer, searched)
        if end < 0:
            if not (streaming and last == len(lines) and not line[:start].strip()):
                out.append(line)
                continue
            tex, after, closed = rest, "", False  # Still being written: keep it apart as source.
        else:
            if closer.startswith("\\end"):
                end += len(closer)
                tex, after = rest[:end], rest[end:]
            else:
                tex, after = rest[:end], rest[end + len(closer):]
            closed = True
        if closed and (not _is_math(tex) or closer == "\\]" and not _MATH_SIGN.search(tex)):
            out.append(line)
            continue
        i = last
        if punctuation := re.match(r"\s*[.,;:](?=\s|$)", after):
            tex, after = tex.rstrip() + punctuation[0].strip(), after[punctuation.end():]
        before = line[:start]
        marker = _MARKER.match(line)
        column = len((marker[1] if marker else before[:len(before) - len(before.lstrip())]).expandtabs(4))
        pad = " " * column
        # A bare item keeps the fence on its own line, so the formula sits beside the marker.
        if marker and before.strip() == marker[1].strip():
            out.append(before + "~~~math")
        else:
            if before.strip():
                out.append(before.rstrip())
            out.append(pad + "~~~math")
        out += [pad + part.strip() for part in tex.strip().split("\n")]
        if closed:
            out.append(pad + "~~~")
            if after.strip():
                lines.insert(i, pad + after.strip())
    return "\n".join(out)
