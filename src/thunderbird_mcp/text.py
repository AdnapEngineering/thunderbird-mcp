"""Turns a message body into the text its reader would see.

Text that only a program sees is a common way to slip instructions to an AI, so hidden HTML elements and
invisible characters are dropped. This lowers the risk but doesn't remove it. Text hidden by a stylesheet
(class, id or tag rules) is not caught, since only the element's own style is read. Nor is text hidden by
matching or transparent colours, by clipping or scaling, or by moving it only a little off-screen. Nor
is a plain-text version that says something else than the HTML version most mail programs show.
"""

from __future__ import annotations

import html
import math
import re
from email.message import EmailMessage
from html.parser import HTMLParser
from typing import NamedTuple

MAX_URL = 100  # tracking links run to many hundreds of characters
MAX_DEPTH = 200  # real mail stays well under this; keeps a broken one from taking minutes

# ---------------------------------------------------------------- characters

# Unicode's "default ignorable" characters, which draw nothing, plus control characters except tab and newline.
_INVISIBLE = (
    "\x00-\x08\x0e-\x1f\x7f\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufffb\U0001bca0-\U0001bca3\U0001d173-\U0001d17a"
    "\U000e0000-\U000e0fff\ud800-\udfff"  # the last range is half characters, which can't be sent on
)
_EMOJI = (
    "[\u00a9\u00ae\u203c\u2049\u2122\u2139\u2190-\u2bff\u3030\u303d\u3297\u3299\U0001f000-\U0001faff]"
    "[\ufe0e\ufe0f]?"  # asks for the plain or the coloured version
)
# Arabic, Persian, Hindi and other scripts where a joiner changes how the letter before it is drawn.
_JOINING = (
    "[\u0620-\u085f\u0870-\u0dff\u1000-\u109f\u1780-\u17b3\u17b6-\u180a\u1820-\u18af\ua840-\uabff"
    "\U00010a00-\U00011fff]"
)
_CLEAN = re.compile(f"({_EMOJI}(?:\u200d{_EMOJI})*|[0-9#*]\ufe0f\u20e3|{_JOINING}[\u200c\u200d])|[{_INVISIBLE}]+")
# Mail labelled Latin-1 is often really Windows-1252, where these codes are curly quotes, dashes and the euro sign.
_WINDOWS = {n: bytes([n]).decode("cp1252", "ignore") for n in range(0x80, 0xA0)}


def clean(text: str) -> str:
    """Remove characters that draw nothing. Joiners stay in emoji and in scripts that need them."""
    text = re.sub(r"\r\n?|[\x0b\x0c]", "\n", text).translate(_WINDOWS)
    return _CLEAN.sub(lambda m: m[1] or "", text)


def short(text: str, limit: int = 300) -> str:
    """A header value ready to show: clean, and cut if a sender made it very long."""
    text = clean(text)
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


# ---------------------------------------------------------------- styles

_LENGTH = re.compile(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)([a-z]*|%)")
_UNITS = {"": 1, "px": 1, "pt": 4 / 3, "pc": 16, "in": 96, "cm": 38, "mm": 3.8, "em": 16, "rem": 16, "ex": 8, "ch": 8}
# For the last few, what they contain is only for programs that can't show the element itself.
_NEVER_SHOWN = set("script style title template datalist noembed noframes iframe audio video canvas".split())
_TABLE_PARTS = {"table", "caption", "thead", "tbody", "tfoot", "tr", "td", "th"}


def _sized_tags(stylesheet: str) -> set[str]:
    """The tags a stylesheet gives a font size. What size is not read."""
    tags = set()
    for rule in _without_comments(stylesheet).lower().split("}"):
        selectors, _, body = rule.rpartition("{")
        if re.search(r"font(-size)?\s*:", body):
            tags.update(re.findall(r"(?<![\w.#:-])[a-z][a-z0-9]*|\*", selectors))
    return tags


def _px(value: str | None, percent: float = 1) -> float:
    """A CSS length in pixels, roughly. NaN if it can't be told, so that any comparison with it is false."""
    m = _LENGTH.fullmatch(value or "")
    if not m:
        return math.nan
    return float(m[1]) * (percent if m[2] == "%" else _UNITS.get(m[2], math.nan if float(m[1]) else 1))


def _without_comments(css: str) -> str:
    """Not a regular expression, because many comments left open would make that take minutes."""
    parts, pos = [], 0
    while (start := css.find("/*", pos)) >= 0:
        parts.append(css[pos:start])
        end = css.find("*/", start + 2)
        if end < 0:
            return "".join(parts)
        pos = end + 2
    return "".join(parts) + css[pos:]


def _style(tag: str, attrs: dict) -> dict[str, str]:
    """An element's own style, in lower case. As in browsers, !important wins, and otherwise the last one."""
    css = {"display": "none"} if "hidden" in attrs or (tag == "dialog" and "open" not in attrs) else {}
    important = set()
    for rule in _without_comments(attrs.get("style") or "").lower().split(";"):
        name, _, value = rule.partition(":")
        value, bang, _ = value.partition("!")
        name, value = name.strip(), value.strip()
        if name == "font":  # sets the size along with the rest: "bold 14px/1.2 Arial"
            sizes = [s for s in re.split(r"[\s/]+", value) if _px(s) == 0 or re.match(r"[\d.]+([a-z]|%)", s)]
            name, value = "font-size", sizes[0] if sizes else value
        if value and (bang or name not in important):
            css[name] = value
            if bang:
                important.add(name)
    return css


def _hides(tag: str, attrs: dict, css: dict[str, str]) -> bool:
    """Whether an element hides everything in it, whatever the elements inside say."""
    if tag in _NEVER_SHOWN or css.get("display") == "none":
        return True
    if _px(css.get("opacity"), 0.01) < 0.05:
        return True
    moves = ["text-indent", "margin-left", "margin-top"]
    if css.get("position", "static") != "static":
        moves += ["left", "top", "right", "bottom"]
        for edge in ("left", "top"):  # left:50% with a negative margin is the usual way to centre something
            if css.get(edge, "").endswith("%") and _px(css[edge]) > 0:
                moves.remove(f"margin-{edge}")
    if any(_px(css.get(k)) <= -500 or _px(css.get(k)) >= 5000 for k in moves):
        return True
    if not any(css.get(k, "").startswith(("hidden", "clip")) for k in ("overflow", "overflow-x", "overflow-y")):
        return False

    def small(name):  # a percentage depends on the space around it, so only zero counts
        size = _px(css.get(name))
        return size == 0 or (size < 2 and not css[name].endswith("%"))

    if tag in _TABLE_PARTS:  # these grow to fit their text, unless only max-width is given
        return small("max-width") and "width" not in css and "width" not in attrs
    # A minimum size wins over the others. A box without height can get one from its padding.
    room = {"width": ["min-width"], "height": ["min-height", "padding-top", "padding-bottom"]}
    return any(
        (small(side) or small(f"max-{side}")) and not any(_px(css.get(k)) >= 2 for k in room[side]) for side in room
    )


def _unseen(css: dict[str, str]) -> bool | None:
    """Whether an element is invisible. None if that depends on the element around it, which it can overrule."""
    value = css.get("visibility")
    return None if value in (None, "inherit", "unset") else value in ("hidden", "collapse")


def _tiny(tag: str, attrs: dict, css: dict[str, str], sized: set[str]) -> bool | None:
    """Whether an element makes its text too small to read. None if that depends on the element around it."""
    size = css.get("font-size")
    if size is None:
        # A class may set a size in the stylesheet, which isn't read. Better to show the text than to lose it.
        if attrs.keys() & {"class", "id"} or (tag == "font" and "size" in attrs) or sized & {tag, "*"}:
            return False
        return None
    if 0 <= _px(size, 0.16) < 2:
        return True
    return None if re.search(r"%$|(?<!r)em$|ex$|ch$|er$|inherit|unset", size) else False


# ---------------------------------------------------------------- HTML

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_BLOCK = _TABLE_PARTS | set(
    "address article aside blockquote body center dd details dialog dir div dl dt fieldset figcaption figure footer"
    " form h1 h2 h3 h4 h5 h6 head header hr html li main menu nav ol p pre section summary ul".split()
)
_FORMATTING = set("a b big code em font i nobr s small strike strong tt u".split())
# Start tags that end an open element, for when its end tag was left out.
_SIBLINGS = {"li": ("li",), "dt": ("dt", "dd"), "dd": ("dt", "dd"), "a": ("a",), "body": ("head",)}
# Starting one of these ends everything still open in the table, back to the part it belongs in.
_ROW_GROUPS = {"thead", "tbody", "tfoot"}
_BELONGS_IN = {
    **dict.fromkeys(["caption", *_ROW_GROUPS], {"table"}),
    "tr": {"table"} | _ROW_GROUPS,
    **dict.fromkeys(["td", "th"], {"table", "tr"} | _ROW_GROUPS),
}
# An end tag can't close an element outside of these.
_CELL = {"table", "caption", "td", "th"}
_LIMITS = {
    **dict.fromkeys(_TABLE_PARTS, {"table"}),
    "table": set(),
    "li": _CELL | {"ul", "ol"},
    "p": _BLOCK,  # every block ends an open <p>, so there is never one further out
    **dict.fromkeys(["dt", "dd"], _CELL | {"dl"}),
}


class _Open(NamedTuple):
    """An open element: what its own style says, then what that comes to with the elements around it."""

    tag: str
    hides: bool
    tiny: bool | None
    unseen: bool | None
    is_hidden: bool = False
    is_tiny: bool = False
    is_unseen: bool = False


_VISIBLE = _Open("", False, False, False)


class _Text(HTMLParser):
    """Collects the visible text.

    HTMLParser only reports tags, so this keeps the list of open elements and closes them by the main rules
    browsers use for missing and misplaced end tags. Without them, one unclosed hidden tag could hide the rest
    of a message, and a stray end tag could reveal hidden text.
    """

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.open: list[_Open] = []
        self.sized: set[str] = set()  # tags that a stylesheet gives a font size
        self.link: tuple[str, int] | None = None  # (target, where its label starts in parts)

    def handle_starttag(self, tag, attrs):
        attrs = dict(reversed(attrs))  # the first of two attributes with the same name counts
        if tag in _BELONGS_IN:
            part = next((i for i in range(len(self.open) - 1, -1, -1) if self.open[i].tag in _BELONGS_IN[tag]), None)
            if part is None:
                return  # not in a table, so browsers ignore it
            del self.open[part + 1 :]
        elif tag in _BLOCK:
            self._close("p")
        for sibling in _SIBLINGS.get(tag, ()):
            self._close(sibling)
        if tag == "a":
            self.link = ((attrs.get("href") or "").strip(), len(self.parts))
        if tag not in _VOID:
            css = _style(tag, attrs)
            self._push(_Open(tag, _hides(tag, attrs, css), _tiny(tag, attrs, css, self.sized), _unseen(css)))
        self._space(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)  # browsers ignore the slash: <div/> is still open

    def handle_endtag(self, tag):
        if tag == "a" and self.link:
            self._show_target(*self.link)
            self.link = None
        self._space(tag)
        self._close(tag)

    def handle_data(self, data):
        inner = self.open[-1] if self.open else _VISIBLE
        if inner.tag == "style":
            self.sized |= _sized_tags(data)
        elif not (inner.is_hidden or inner.is_tiny or inner.is_unseen):
            self.parts.append(data)

    def _push(self, element: _Open):
        around = self.open[-1] if self.open else _VISIBLE
        if len(self.open) < MAX_DEPTH or (element.hides and not around.is_hidden):
            self.open.append(
                element._replace(
                    is_hidden=element.hides or around.is_hidden,
                    is_tiny=around.is_tiny if element.tiny is None else element.tiny,
                    is_unseen=around.is_unseen if element.unseen is None else element.unseen,
                )
            )

    def _close(self, tag):
        limits = _LIMITS.get(tag, _CELL)
        for i in range(len(self.open) - 1, -1, -1):
            name = self.open[i].tag
            if name == tag:
                inside = self.open[i + 1 :]
                del self.open[i:]
                # Everything inside ends too, with two exceptions. An inline end tag like </b> doesn't end a block,
                # and formatting like <b> or <font> goes on until its own end tag or the end of the table cell.
                in_block = False
                for element in inside:
                    in_block = in_block or (element.tag in _BLOCK and tag not in _BLOCK)
                    has_effect = element.hides or element.tiny or element.unseen
                    goes_on = element.tag in _FORMATTING and tag not in _TABLE_PARTS and has_effect
                    if in_block or goes_on:
                        self._push(element)
                return
            if name in limits:
                return

    def _space(self, tag):
        """Keep the text of separate blocks, lines and table cells apart."""
        if self.open and (self.open[-1].is_hidden or self.open[-1].is_unseen):
            return
        if tag in ("td", "th"):
            self.parts.append(" ")
        elif tag == "br" or (tag in _BLOCK and self.parts and not self.parts[-1].endswith("\n")):
            self.parts.append("\n")

    def _show_target(self, target, start):
        """Put a link's target after its label, unless the label already says it."""
        label = "".join(self.parts[start:])
        shown = clean(label).strip()

        def bare(s):
            return re.sub(r"^(https?://|mailto:)?(www\.)?", "", s.lower()).rstrip("/")

        if not shown or not re.match(r"https?:|mailto:", target, re.I) or bare(shown) == bare(target):
            return
        target = re.sub(r"\s", "", target)
        if len(target) > MAX_URL:
            target = target[:MAX_URL] + "..."
        text = label.rstrip()
        self.parts[start:] = [text, f" <{target}>", label[len(text) :]]

    def parse_comment(self, i, report=True):
        # Browsers end a comment at once at <!--> but HTMLParser goes on to the next -->, losing what is between.
        short = re.compile(r"<!---?>").match(self.rawdata, i)
        return short.end() if short else super().parse_comment(i, report)


def without_targets(text: str) -> str:
    """The text without the link targets html_to_text adds, so a phrase with a link in it can be found."""
    return re.sub(r" <(?:https?|mailto):[^<>\s]*>", "", text, flags=re.I)


def html_to_text(s: str) -> str:
    p = _Text()
    try:
        # HTMLParser drops everything up to ]]>, or to the end. Browsers only drop the tag.
        p.feed(s.replace("<![CDATA[", "<!["))
        p.close()
        text = "".join(p.parts)
    except Exception:
        text = html.unescape(re.sub(r"<[^>]+>", " ", s))
    text = re.sub(r"[^\S\n]+", " ", clean(text))
    return re.sub(r"\n{3,}", "\n\n", re.sub(r" ?\n ?", "\n", text)).strip()


def body_text(msg: EmailMessage, max_chars: int) -> str:
    part = None
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
    except Exception:
        pass
    if part is None:
        return ""
    try:
        content = part.get_content()
    except Exception:
        payload = part.get_payload(decode=True) or b""
        try:
            content = payload.decode(part.get_content_charset() or "utf-8", "replace")
        except LookupError:  # a character set Python doesn't know
            content = payload.decode("utf-8", "replace")
    content = html_to_text(content) if part.get_content_type() == "text/html" else clean(content)
    return content[:max_chars]
