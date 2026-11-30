"""Text safety and small file helpers.

Two rules live here:
  redact()  takes join links, passcodes and meeting IDs out of text. Everything znote writes
            (notes, logs, cached transcripts) goes through it.
  inert()   makes text safe to put in an Obsidian note. Text from a transcript or from the
            language model must never turn into a link, an embed, HTML or runnable code.
"""

from __future__ import annotations

import hashlib
import html
import os
import re
import shlex
import tempfile
import urllib.parse
from pathlib import Path

_ZOOM_HOSTS = r"(?:[a-z0-9-]+\.)*(?:zoom\.us|zoomgov\.com|zoom\.com|zoom\.com\.cn)"
_URL_TAIL = r"[^\s\"'<>\])]*"

# Any address on a Zoom domain. Used for redaction, so it is deliberately broad.
ZOOM_URL = re.compile(rf"https?://{_ZOOM_HOSTS}(?:/{_URL_TAIL})?", re.I)
# A Zoom address that names one meeting. Group 1 is the meeting ID or personal link name.
ZOOM_MEETING = re.compile(rf"https?://{_ZOOM_HOSTS}/(?:j|w|s|wc/join|wc|my)/([A-Za-z0-9._\-]+)({_URL_TAIL})", re.I)
# Outlook "Safe Links" wraps every address in mail and invites. The real one is in ?url=.
SAFELINK = re.compile(rf"https?://[a-z0-9.-]*safelinks\.protection\.outlook\.com/{_URL_TAIL}", re.I)
# Any other link with a Zoom domain inside it: a join link in some other wrapper or encoding.
# (Not every link with the word in it. "napari.org/howtos/zoom.html" is not a meeting.)
_WRAPPED_ZOOM = re.compile(
    rf"(?i)\bhttps?://[^\s\"'<>\])]*(?:(?<=[./@_=])|(?<=%2F)|(?<=%2E)|(?<=%40)|(?<=%3D))zoom(?:gov)?(?:\.|%2E)(?:us|com)(?:/|%2F)(?:j|w|s|wc|my|rec|meeting|launch|join)(?![a-z0-9-]){_URL_TAIL}"
)
# A Zoom link written without "https://", such as zoom.us/my/someone.
_BARE_ZOOM = re.compile(rf"(?i)(?<![\w@/.]){_ZOOM_HOSTS}/(?:j|w|s|wc|my)/{_URL_TAIL}")
OTHER_JOIN = re.compile(
    rf"(?:https?://|(?<![\w@/.]))(?:teams\.microsoft\.com/(?:l/meetup-join|meet)|teams\.live\.com/meet|meet\.google\.com|"
    rf"[a-z0-9.-]*webex\.com)/{_URL_TAIL}",
    re.I,
)
# Zoom's "one tap mobile" dial strings: +13125550100,,91234567890#,,,,*424242#
# It needs ",," or a "#" with more digits after it. "30000*384" is arithmetic, and "line 10000#" is a footnote.
_DIAL = re.compile(r"(?<!\w)\+?\d{5,}(?=[\d*]*(?:,,|#[,#*]*\d))(?:[,#*]+\d*)+")
_QUOTE = r"([\"'(\[]?)"
# The value: everything inside quotes when it is quoted, else the next word.
# An unquoted value runs to the next space and may hold dots ("abc.def"), but not the sentence's own last mark.
# Digits said in groups ("424 242") and digits said as words ("four two four two") are one value.
_DIGIT_WORDS = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
_VALUE = (
    r"((?<=\")[^\"\n]{1,60}(?=\")|(?<=')[^'\n]{1,60}(?=')"
    r"|\d{1,5}(?:[ -]\d{1,5}){1,7}(?!\w)"
    rf"|{_DIGIT_WORDS}(?:[ ,-]+{_DIGIT_WORDS}){{2,}}(?![a-z])"
    r"|[^\s\"')\]]*[^\s.,;:!?\"')\]])"
)
# After "the passcode is": words that say something about the passcode and are not the passcode.
_NOT_A_VALUE = frozenset(
    "a an the on in at for to of with by from as not no yes required optional needed necessary down up wrong right correct incorrect different "
    "same set shared sent posted there here available missing expired invalid valid still also only now being going protected stored kept "
    "written listed that this it what where which how why changed reset working broken empty blank unknown known fine ok okay good bad weak "
    "strong too very so just always never usually probably really your my our their his her its something anything everything back enabled "
    "disabled off pinned saved hidden visible public private secret safe unsafe long short new old none nothing na n/a tbd tba see ask "
    "check least most case every each all any some more less one".split()
)
_CLAUSE_END = re.compile(r"\s*(?:$|[.,;:!?)\]]|\b(?:and|but|or|so|then)\b)", re.I)
_NOT_A_LABEL_VALUE = frozenset("none nothing na n/a tbd tba see ask check not no at".split())
_SAYS_ABOUT = re.compile(r"(?i)\b(?:is|was|are|will be)\s*$")
_ALREADY = re.compile(r"\[?(?:removed|number removed|join link removed|dial-in removed)")
_EM = r"[*_`~]{0,3}"  # Markdown emphasis marks around a label or a value: **Passcode:** x, Passcode: `x`
_WORD = r"(?<![A-Za-z0-9])(pass\s?code|password)(?![A-Za-z0-9])"
# "passcode 424242": the next word, if it holds a digit.
_PASSCODE_NEXT = re.compile(rf"(?i){_WORD}({_EM}\s+{_EM}){_QUOTE}{_VALUE}")
# "passcode is X", "Passcode: X", "**Passcode:** X", "| Passcode | X |", "the passcode for next week is X": any X.
_PASSCODE_STATED = re.compile(
    rf"(?i){_WORD}({_EM}(?:(?!\[removed\])[^.\n]){{0,40}}?(?:\b(?:is|was|are|will be)\b\s*:?|[:=|\u2014\u2013]|\s-\s){_EM}\s*{_EM}){_QUOTE}{_VALUE}"
)
_PWD_PARAM = re.compile(r"(?i)\bpwd(?:=|%3D)[A-Za-z0-9._\-]+")
_MEETING_ID = re.compile(r"(?i)\b(meeting\s*id)\b\s*(?:is|:|#|=)?\s*\d[\d \-]{7,22}\d")  # Zoom has 9 to 11 digits, Teams up to 15
# A meeting ID written the way Zoom shows it, in groups: "912 3456 7890". Phone numbers match too.
# Ten or eleven digits (3-3-4, 3-4-4) are removed wherever they stand. Nine digits in threes ("130 160 185")
# are also three ordinary numbers in a row, so that form needs one of the words below shortly before it.
_GROUPED_ID = re.compile(r"(?<![\w.])(?:\d{3}[ -]\d{3}[ -]\d{4}|\d{3}[ -]\d{4}[ -]\d{3,4})(?!\w|\.\d|[ -]\d)")
_GROUPED_NINE = re.compile(r"(?i)\b(meeting|zoom|join|dial|webinar|room|id)\b([^\n.]{0,40}?)(?<![\w.])\d{3}[ -]\d{3}[ -]\d{3}(?!\w|\.\d|[ -]\d)")
# "The passcode is the same as last week: 424242". The value comes after a later colon.
_PASSCODE_LATER = re.compile(
    rf"(?i){_WORD}((?:(?!\[removed\])[^.\n]){{0,80}}?[:=]\s*[\"']?)"
    r"((?=[^\s,;:!?]*\d)[^\s\"')\]]{3,}[^\s.,;:!?\"')\]]|(?!\[)[^\s\"')\]]{2,}[^\s.,;:!?\"')\]](?=[\"']?\s*(?:$|[.,;!?)\]]|\b(?:and|but|or|so|then|if|for|in case|to|as)\b)))",
    re.M,
)
# A plain run of 9 to 11 digits, but only shortly after a word that says what it is. A bare
# "123456789 samples" in a research discussion is left alone.
_PLAIN_ID = re.compile(r"(?i)\b(meeting|zoom|join|dial|webinar|room|id)\b([^\n.]{0,40}?)(?<![\w.])\d{9,11}(?!\w|\.\d)")
_SCHEME = re.compile(r"(?i)\b[a-z][a-z0-9+.\-]{0,30}:/+")
_ODD_SPACE = re.compile(r"[\u00a0\u2000-\u200a\u202f\u205f\u3000]")
# Zero-width spaces and text-direction marks. The joiners that Persian, Hindi and emoji need (U+200C, U+200D) stay.
_INVISIBLE = re.compile(r"[\u200b\u200e\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]")


def unwrap_links(text: str) -> str:
    """Replace each Outlook Safe Links wrapper with the address it points to."""

    def target(match: re.Match) -> str:
        query = urllib.parse.urlparse(html.unescape(match.group(0))).query
        real = urllib.parse.parse_qs(query).get("url", [""])[0]
        return real or match.group(0)

    return SAFELINK.sub(target, text)


def _mask(match: re.Match, *, needs_digit: bool) -> str:
    word, joiner, quote, value = match.groups()
    if "[" in (quote, value[:1]) and _ALREADY.fullmatch(value):
        return match.group(0)  # already redacted
    if needs_digit and not (len(value) >= 4 and any(ch.isdigit() for ch in value)):
        return match.group(0)  # "password policy": not a passcode
    said = bool(_SAYS_ABOUT.search(joiner.rstrip("*_`~ ")))
    if not quote and value.lower() in (_NOT_A_VALUE if said else _NOT_A_LABEL_VALUE):
        return match.group(0)  # "the password is on the wiki", "Password: none needed"
    plain_word = value.isalpha() and (value.islower() or value.istitle())
    if said and not quote and plain_word and not _CLAUSE_END.match(match.string, match.end()):
        return match.group(0)  # "the password is rotated every 90 days": the start of a remark, not a value
    return f"{word}{joiner}[removed" if quote == "[" else f"{word}{joiner}{quote}[removed]"  # never "[[removed]]", a wikilink


def redact(text: str) -> str:
    """Remove meeting join links, passcodes and meeting IDs. Running it twice changes nothing more.

    This is pattern matching. It covers the forms Zoom and Outlook produce and the common ways
    people say them. It cannot catch every possible wording.
    """
    if not text:
        return text
    text = _INVISIBLE.sub("", _ODD_SPACE.sub(" ", text))  # so that odd spacing cannot hide a pattern
    text = unwrap_links(text)
    for pattern in (ZOOM_URL, _WRAPPED_ZOOM, _BARE_ZOOM, OTHER_JOIN):
        text = pattern.sub("[join link removed]", text)
    text = _PWD_PARAM.sub("pwd=[removed]", text)
    text = _DIAL.sub("[dial-in removed]", text)
    text = _PASSCODE_LATER.sub(lambda m: m.group(0) if m.group(3).lower() in _NOT_A_LABEL_VALUE else f"{m.group(1)}{m.group(2)}[removed]", text)
    text = _PASSCODE_NEXT.sub(lambda m: _mask(m, needs_digit=True), text)
    text = _PASSCODE_STATED.sub(lambda m: _mask(m, needs_digit=False), text)
    text = _MEETING_ID.sub(lambda m: f"{m.group(1)} [removed]", text)
    text = _GROUPED_ID.sub("[number removed]", text)
    text = _GROUPED_NINE.sub(lambda m: f"{m.group(1)}{m.group(2)}[number removed]", text)
    text = _PLAIN_ID.sub(lambda m: f"{m.group(1)}{m.group(2)}[number removed]", text)
    return text


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def inert(text: str, *, table_cell: bool = False) -> str:
    """One safe line of text for a note: redacted, with nothing Obsidian or its plugins would run or follow."""
    text = redact(str(text))
    text = _CONTROL.sub(" ", text).replace("\n", " ")
    text = text.replace("`", "'")  # no inline code, so no Dataview expressions
    text = text.replace("<", "‹").replace(">", "›")  # no HTML and no Templater commands
    before = None
    while before != text:  # repeat until nothing is left: "https:https:////x" survives a single pass
        before = text
        text = _SCHEME.sub("", text)  # no "scheme://", so Obsidian will not auto-link it
    text = text.replace("::", ": :")  # no Dataview inline field
    text = text.replace("\\", "\\\\")  # a backslash already in the text must not cancel the escapes added next
    text = text.replace("$", "\\$")  # no math, so no \href inside it
    text = re.sub(r"#(?=[^\s#])", r"\\#", text)  # no tags
    if table_cell:
        text = text.replace("|", "/")
    text = re.sub(r"\s+", " ", text).strip()
    text = redact(text)  # again: removing characters above can bring a link or passcode back together
    text = text.replace("[", "(").replace("]", ")")  # no wikilinks, embeds or markdown links
    text = re.sub(r"%{2,}", "%", text)  # last, so nothing can rebuild a znote marker or an Obsidian comment
    if text.startswith(("#", ">", "-", "*", "+", "=")):
        text = "\\" + text  # not a heading, quote or list marker
    return text


def inert_block_line(text: str) -> str:
    """One line for the fenced transcript block. Kept as said, minus links and passcodes.

    A code fence stops Markdown, but Templater replaces `<% ... %>` anywhere in a file, so that
    pair is broken up as well.
    """
    text = redact(str(text))
    text = _CONTROL.sub(" ", text).replace("\n", " ")
    text = re.sub(r"~{3,}", "~", text)  # cannot close the fence
    text = re.sub(r"%(?=%)", "% ", text)  # cannot form a marker or an Obsidian comment
    text = text.replace("<%", "< %").replace("%>", "% >")  # cannot form a Templater command
    return re.sub(r"\s+", " ", text).strip()


def excerpt(text: str, limit: int = 110) -> str:
    """A short quote from a transcript line."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(",;:") + " ..."


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def printable(text: str) -> str:
    """Text as it is safe to print: control characters (which can drive a terminal) become "?"."""
    return "".join(ch if ch.isprintable() else "?" for ch in text)


def shell_word(text: str) -> str:
    """One argument for a command the user may copy and run: quoted, so the shell reads nothing into it."""
    if text.isprintable():
        return shlex.quote(text)

    def spell(ch: str) -> str:
        code = ord(ch)
        if ch.isprintable() and ch not in "\\'":
            return ch
        if 0xDC80 <= code <= 0xDCFF:  # a byte of the file name that is not valid text
            return f"\\x{code - 0xDC00:02x}"
        return f"\\x{code:02x}" if code < 0x80 else f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}"

    # A name with a line break or another control character, spelled the way bash and zsh read it back.
    return "$'" + "".join(spell(ch) for ch in text) + "'"


def atomic_write(path: Path, text: str, mode: int | None = None) -> None:
    """Write a file so a crash leaves either the old version or the new one, never half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".znote-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is None:  # mkstemp makes private files. Give notes the usual permissions.
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


_BAD_FILENAME = re.compile(r'[\\/:*?"<>|#^\[\]\x00-\x1f]')


def safe_filename(name: str, limit: int = 120) -> str:
    """A file name that works in Obsidian links and on every filesystem he syncs to."""
    name = _BAD_FILENAME.sub(" ", redact(name))
    name = re.sub(r"\s+", " ", name).strip(" .")[:limit]
    while len(name.encode("utf-8")) > 180:  # file systems count bytes (255 at most), and emoji take four each
        name = name[:-1]
    return name.rstrip(" .") or "Untitled"
