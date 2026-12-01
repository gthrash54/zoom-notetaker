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

_ZOOM_HOSTS = r"(?:[a-z0-9-]+\.)*(?:zoom\.us|zoomgov\.com|zoom\.com|zoom\.com\.cn)(?![a-z0-9-]|\.[a-z0-9])"  # not "zoom.usability.gov"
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
    rf"(?i)\bhttps?://[^\s\"'<>\])]*(?:(?<=[.@_=])|(?<=//)|(?<=%2F)|(?<=%2E)|(?<=%40)|(?<=%3D))zoom(?:gov)?(?:\.|%2E)(?:us|com)(?:(?:\.|%2E)cn)?(?:(?::|%3A)\d{{2,5}})?(?:/|%2F)(?:j|w|s|wc|my|rec|meeting|launch|join)(?![a-z0-9-]){_URL_TAIL}"
)
# A Zoom link written without "https://", such as zoom.us/my/someone.
_BARE_ZOOM = re.compile(rf"(?i)(?<![\w@/.]){_ZOOM_HOSTS}/(?:j|w|s|wc|my)/{_URL_TAIL}")
# A Zoom address read out loud: "zoom dot us slash j slash 9 3 4 5 5 1 2 0 8 7".
_DIGIT_WORD = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
_SPOKEN_ZOOM = re.compile(
    rf"(?i)\b(?:[a-z0-9-]+\s+dot\s+)?zoom\s+dot\s+(?:us|com)(?:\s+slash\s+(?:(?:j|w|s|wc)\s+slash\s+"
    rf"(?:\d[\d\s,-]{{6,30}}\d|(?:{_DIGIT_WORD}[\s,-]+){{7,13}}{_DIGIT_WORD})|my\s+slash\s+[\w.-]+))?"
)
OTHER_JOIN = re.compile(
    rf"(?:https?://|(?<![\w@/.]))(?:teams\.microsoft\.com/(?:l/meetup-join|meet)|teams\.live\.com/meet|meet\.google\.com|"
    rf"(?:[a-z0-9-]+\.)*webex\.com)/{_URL_TAIL}",
    re.I,
)
# Zoom's "one tap mobile" dial strings: +13125550100,,91234567890#,,,,*424242#
# It needs ",," or a "#" with more digits after it. "30000*384" is arithmetic, and "line 10000#" is a footnote.
_DIAL = re.compile(r"(?<!\w)\+?\d{5,}(?=[\d*]*(?:,,|#[,#*]*\d))(?:[,#*]+\d*)+")
# ---- passcodes ---------------------------------------------------------------------------------
# One procedure, in _passcode_value below, decides what the value is. The pieces it uses:
_DIGIT_WORDS = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
_KEYWORD = re.compile(r"(?i)(?<![A-Za-z0-9])(?:pass\s?code|password)(?![A-Za-z0-9])")
# ". Agenda" ends the sentence. "a.m. session" does not, and neither does "10:30 a.m. Journal Club".
_SENTENCE_BREAK = re.compile(r"(?<![aApP]\.[mM])(?<![eEiI]\.[gGeE])(?<!\b[DM]r)(?<!\bMs)(?<!Prof)(?<!\bvs)(?<!\.[A-Z])(?<!\n\d)(?<!\n\d\d)(?<!^\d)[.!?][\"')\]]?\s+(?=[A-Z\"'(\[*_])")
# Passcode: x, Passcode = x, | Passcode | x |, Passcode - x. The colon inside a clock time ("10:30") is not one.
_LABEL_MARK = re.compile(r"(?<!\d):|:(?!\d)|[=|\u2014\u2013]|\s-\s")
# "Password policy:", "password managers are", "password reset:": the word is part of another name, and what follows is not its value.
_OTHER_NAME = re.compile(
    r"(?i)[*_`~]{0,3}[\s-](?:polic(?:y|ies)|managers?|resets?(?!\s+to\b)|protect(?:ion|ed)|requirements?|rules?|fields?|prompts?|hints?|expir(?:y|ation)|rotation|"
    r"strength|length|complexity|recovery|vault|files?|database|sharing|hygiene|security|standards?|generator|checker|attempts?|box|page|screen|form|dialog|"
    r"problems?|issues?|fatigue|spraying|cracking|hash(?:es|ing)?|lists?|storage|sync|store|safe|book|sheet|spreadsheet|training|audit|"
    r"authentication|logins?|entry|less|free|etiquette|habits?|reuse|leak|leaks|breach|breaches|based|related|enabled|locked|style|type|types)\b"
)
_QUOTES = {'"': '"', "'": "'", "\u201c": "\u201d", "\u2018": "\u2019"}
_SAYS = re.compile(  # the longer form first, so that "has been changed to" is not read as "has been"
    r"(?i)\b(?:(?:(?:has been|have been|has|have|was|were|is|are|will be|got)\s+)?(?:changed|set|reset|updated|switched|moved)\s+to"
    r"|(?:is|was|are|will be|has been|have been)(?:\s+(?:now|still|also|just|again|currently))?)\b\s*:?"
)
_NEXT_WORD = re.compile(r"[*_`~]{0,3}(?:\s+|-)[*_`~]{0,3}")  # "passcode 424242", "Passcode-RedPine42"
# spaces, Markdown emphasis marks, the bar of a table cell, the ">" of a quoted reply, a list bullet at the start of a line
_BEFORE_VALUE = re.compile(r"(?:(?<=\n)[ \t]*(?:[-+*\u2022]|\d{1,2}[.)])(?=\s)|[\s*_`~|>])*")
_DIGIT_GROUPS = re.compile(r"\d{1,5}(?:[ -]\d{1,5}){1,7}(?!\w)")  # "424 242", "4 2 4 2 4 2"
_DIGIT_WORD_RUN = re.compile(rf"(?i){_DIGIT_WORDS}(?:[ ,-]+{_DIGIT_WORDS}){{2,}}(?![a-z])")  # "four two four, two four two"
_ONE_WORD = re.compile(r"[^\s\"|]*[^\s.,;:!?\"')\]|]")  # to the next space. Dots and apostrophes inside stay, the sentence's last mark does not.
_ENDS_HERE = r"[\"'*_`~]*\s*(?:$|[.,;:!?)\](\u2014\u2013|/-]|\b(?:and|but|or|so|then|if|in case"
_AFTER_A_MARK = re.compile(_ENDS_HERE + r"|for|to|as)\b)", re.I)  # "...: bluebird, if you need it", "...: bluebird (all lowercase)"
_AFTER_A_REMARK = re.compile(_ENDS_HERE + r")\b)", re.I)  # "the passcode is tiger.", "is tiger and ..."
_DONE = frozenset({"removed", "number removed", "join link removed", "dial-in removed", "sentence removed: login details"})
_TOKEN = re.compile(r"[^\s\"'()\[\]|,]+")
_ORDINARY_SHAPE = re.compile(
    r"(?i)v?\d+(?:\.\d+)+[a-z]?|\d+(?:\.\d+)?(?:ms|s|h|min|mg|g|kg|ml|ul|\u00b5l|mm|cm|um|\u00b5m|nm|hz|khz|mhz|mv|uv|\u00b5v|ma|ua|%|x|k|m|gb|mb|tb)"
)  # 2.10.1, v2.10, 500ms, 30mg, 4.5kHz, 10x
_CLOCK = re.compile(r"\d{1,2}[:.]\d{2}(?:[ap]\.?m\.?)?|\d{1,2}[ap]\.?m\.?", re.I)


def _looks_like_a_secret(token: str, before: bool = False) -> bool:
    """True for a token shaped like a passcode: letters mixed with digits, BlueFox-style capitals, symbols, or 6+ digits.

    Plain words, short numbers, years, times and prices are not. Before the word "passcode" the
    bar is higher (`before`): a value usually follows its label, and names such as "PubMed" or
    "H1N1" often come first ("my PubMed password").
    """
    token = token.strip(".*_`~-").rstrip("!?:;")
    if len(token) < 4 or _CLOCK.fullmatch(token) or _ORDINARY_SHAPE.fullmatch(token) or token.lower() in _DONE:
        return False
    if "://" in token or token.lower().startswith("www."):
        return False  # an address: dealt with by the link patterns
    letters = sum(ch.isalpha() for ch in token)
    digits = sum(ch.isdigit() for ch in token)
    if digits and not letters:
        return digits >= 6 and token.isdigit()  # 424242, not 2024 or 30
    if digits and letters:
        return len(token) >= (6 if before else 5)  # BlueFox42, ab12cd, but not "2FA" or "H1N1"
    if before:
        return False
    if any(not ch.isalnum() for ch in token):
        return bool(re.search(r"[A-Za-z][^A-Za-z0-9\s.'-][A-Za-z0-9]", token))  # Xy_z*@q, but not "e-mail" or "O'Brien"
    return bool(re.search(r"[a-z][A-Z]", token)) and len(token) >= 6  # BlueFox, but not "iOS"
# After "the passcode is": words that say something about the passcode and are not the passcode.
_NOT_A_VALUE = frozenset(
    "a an the on in at for to of with by from as not no yes required optional needed necessary down up wrong right correct incorrect different "
    "same set shared sent posted there here available missing expired invalid valid still also only now being going protected stored kept "
    "written listed that this it what where which how why changed reset working broken empty blank unknown known fine ok okay good bad weak "
    "strong too very so just always never usually probably really your my our their his her its something anything everything back enabled "
    "disabled off pinned saved hidden visible public private secret safe unsafe long short new old none nothing na n/a tbd tba see ask "
    "check least most case every each all any some more less one unchanged".split()
)
# After a label ("Passcode:") almost any word can be the value. Only these plainly are not.
_NOT_A_LABEL_VALUE = frozenset("none nothing na n/a tbd tba see ask check not no at".split())
_PWD_PARAM = re.compile(r"(?i)\bpwd(?:=|%3D)(?:[A-Za-z0-9._~+\-]|%[0-9A-Fa-f]{2})+")
_MEETING_ID = re.compile(r"(?i)\b(meeting\s*id)\b\s*(?:is|:|#|=)?\s*\d[\d \-]{7,22}\d")  # Zoom has 9 to 11 digits, Teams up to 15
# A meeting ID written the way Zoom shows it, in groups: "912 3456 7890". Phone numbers match too.
# Ten or eleven digits (3-3-4, 3-4-4) are removed wherever they stand. Nine digits in threes ("130 160 185")
# are also three ordinary numbers in a row, so that form needs one of the words below shortly before it.
_GROUPED_ID = re.compile(r"(?<![\w.])(?:\d{3}[ -]\d{3}[ -]\d{4}|\d{3}[ -]\d{4}[ -]\d{3,4})(?!\w|\.\d|[ -]\d)")
_GROUPED_NINE = re.compile(r"(?i)\b(meeting|zoom|join|dial|webinar|room|id)\b([^\n.]{0,40}?)(?<![\w.])\d{3}[ -]\d{3}[ -]\d{3}(?!\w|\.\d|[ -]\d)")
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


def _read_value(text: str, at: int) -> tuple[int, int, str, bool] | None:
    """The value that starts at or after `at`: (start, end, its words, whether it is quoted or bracketed)."""
    at = _BEFORE_VALUE.match(text, at).end()  # type: ignore[union-attr]
    if at >= len(text):
        return None
    opener = text[at]
    if opener in _QUOTES:
        close = text.find(_QUOTES[opener], at + 1)
        while 0 < close < len(text) - 1 and text[close + 1].isalnum():  # an apostrophe inside the value, not its end
            close = text.find(_QUOTES[opener], close + 1)
        if 1 < close - at <= 61:
            return at + 1, close, text[at + 1 : close], True  # the quotes stay
    if opener == "[":
        close = text.find("]", at + 1)
        if 1 < close - at <= 61:
            return at, close + 1, text[at + 1 : close], True  # replaced whole, so there is never "[[removed]]" (a wikilink)
    for pattern in (_DIGIT_GROUPS, _DIGIT_WORD_RUN, _ONE_WORD):
        found = pattern.match(text, at)
        if found:
            return found.start(), found.end(), found.group(0), False
    return None


def _passcode_value(text: str, after: int) -> tuple[int, int] | None:
    """Where the passcode stands after the word "passcode" or "password" that ends at `after`. None when there is none.

    In this order:
      1. "passcode 424242": the next word, if it holds a digit.
      2. after a label mark (a colon, an equals sign, a table bar, a dash). Directly after the
         label ("Passcode: x", "Passcode for today: x") any word counts. After a remark ("the
         passcode is the same as last week: x") it must be quoted, hold a digit, or be one word
         that ends its clause.
      3. after "is", "was", "are", "will be": a quoted value, one that holds digits or symbols,
         or one plain word that ends its clause ("is tiger."), but not the start of a remark
         ("is rotated every 90 days") and not a word that describes ("is optional").
    """
    line_end = text.find("\n", after)
    line_end = len(text) if line_end < 0 else line_end
    if re.fullmatch(r"(?:[^\n:=]|(?<=\d):(?=\d)){0,80}[:=][*_`~\s]*", text[after:line_end]):  # "Passcode:" or "Passcode (case sensitive):" ends its line: the value is on the next one
        following = text.find("\n", line_end + 1)
        line_end = len(text) if following < 0 else following
    limit = min(line_end, after + 200)
    stop = _SENTENCE_BREAK.search(text, after, limit)
    clause = text[: stop.start() + 1 if stop else limit]  # nothing below looks past the keyword's own clause

    def settled(value: tuple[int, int, str, bool]) -> bool:
        return value[2].strip("[]").lower() in _DONE  # already removed by an earlier run

    spaced = _NEXT_WORD.match(clause, after)
    if spaced:
        value = _read_value(clause, spaced.end())
        if value and settled(value):
            return None
        if value and len(value[2]) >= 4 and any(ch.isdigit() for ch in value[2]):
            return value[0], value[1]
        if value and "-" in spaced.group(0) and not _OTHER_NAME.match(clause, after) and value[2].lower() not in _NOT_A_VALUE:
            return value[0], value[1]  # "Passcode-BlueFox", "Passcode-bluefox", but not "password-protected" or "password-optional"

    if _OTHER_NAME.match(clause, after):
        # "Password policy: minimum 12 characters", "Password manager: Bitwarden": about something else.
        # Unless what follows the label is shaped like a secret ("Passcode update: BlueFox42").
        for mark in _LABEL_MARK.finditer(clause, after, min(len(clause), after + 60)):
            value = _read_value(clause, mark.end())
            if value and not settled(value) and (value[3] or _looks_like_a_secret(value[2])):
                return value[0], value[1]
        return None
    marks = list(_LABEL_MARK.finditer(clause, after))
    comma = clause.find(",", after)
    says_end = min(marks[0].start() if marks else len(clause), comma if comma >= 0 else len(clause), after + 90)
    says = _SAYS.search(clause, after, max(says_end, after))
    for mark in marks:
        if mark.start() - after > 90:
            break
        value = _read_value(clause, mark.end())
        if value is None:
            continue
        if settled(value):
            return None
        word = value[2]
        if value[3] or any(ch.isdigit() for ch in word):
            return value[0], value[1]
        if word.lower() in _NOT_A_LABEL_VALUE:
            continue
        if _looks_like_a_secret(word) or _AFTER_A_MARK.match(clause, value[1]):
            return value[0], value[1]  # "Passcode: tiger", "...: bluebird, if you need it", but not "Password change: contact IT first"
    if says:
        value = _read_value(clause, says.end())
        if value is None or settled(value):
            return None
        word = value[2]
        parts = word.split("-")  # "tiger-lily" and "case-sensitive" are plain words too
        plain = all(part.isalpha() for part in parts) and (word.islower() or word.istitle())
        if value[3] or not plain:
            return value[0], value[1]
        if word.lower() not in _NOT_A_VALUE and parts[0].lower() not in _NOT_A_VALUE and _AFTER_A_REMARK.match(clause, value[1]):
            return value[0], value[1]
    return None


def _redact_passcodes(text: str) -> str:
    out: list[str] = []
    done = 0
    for key in _KEYWORD.finditer(text):
        if key.start() < done:
            continue
        span = _passcode_value(text, key.end())
        if span:
            out += [text[done : span[0]], "[removed]"]
            done = span[1]
    out.append(text[done:])
    return _secrets_near_the_word("".join(out))


_USE_AS = re.compile(
    r"(?i)\b(use|enter|type|try|it'?s|it\s+is)\s+[\"'\u2018\u201c]?([^\s\"'\u2019\u201d]{3,40}?)[\"'\u2019\u201d]?\s+(?:as|for|is)\s+"
    r"(?:the|our|your|a|this\s+week'?s|today'?s)?\s*(?:meeting\s+|zoom\s+|new\s+)?(?:pass\s?code|password)$"
)


def _secrets_near_the_word(text: str) -> str:
    """A second check that does not depend on wording: near "passcode" or "password", a token shaped like a secret goes.

    It looks up to 6 tokens before the word and 10 after, inside the same line. It catches what
    the procedure above cannot read ("Use BlueFox42 as the passcode", "Passcode update for the
    U.S. Team: BlueFox42"), and leaves plain words, short numbers, years and times alone.
    """
    hits: list[tuple[int, int]] = []
    for key in _KEYWORD.finditer(text):
        start = text.rfind("\n", 0, key.start()) + 1
        for found in _SENTENCE_BREAK.finditer(text, start, key.start()):
            start = found.end()  # only the keyword's own sentence
        end = text.find("\n", key.end())
        end = len(text) if end < 0 else end
        stop = _SENTENCE_BREAK.search(text, key.end(), end)
        end = stop.start() + 1 if stop else end
        before = list(_TOKEN.finditer(text, start, key.start()))[-10:]
        after = list(_TOKEN.finditer(text, key.end(), end))[:16]
        if end < len(text) and text[end : end + 1] == "\n" and not any(_looks_like_a_secret(m.group(0)) for m in after):
            following = text.find("\n", end + 1)  # the label ends its line: the value may start the next one
            after += list(_TOKEN.finditer(text, end + 1, len(text) if following < 0 else following))[:2] if text[key.end() : end].rstrip(" *_`~").endswith((":", "=")) else []
        hits += [(m.start(), m.end()) for m in before if _looks_like_a_secret(m.group(0), before=True)]
        hits += [(m.start(), m.end()) for m in after if _looks_like_a_secret(m.group(0))]
        used = _USE_AS.search(text[start : key.end()])  # "Use 8042 as the passcode": a value of any shape
        if used and used.group(2).lower() not in _NOT_A_VALUE:
            hits.append((start + used.start(2), start + used.end(2)))
    for start, end in sorted(set(hits), reverse=True):
        token = text[start:end]
        core = token.strip(".*_`~-").rstrip("!?:;")
        lead = token.index(core) if core else 0
        text = text[: start + lead] + "[removed]" + text[start + lead + len(core) :]
    return text


# ---- whole sentences ---------------------------------------------------------------------------
# Finding the passcode inside a sentence can never be complete: there are too many ways to say
# it. In meeting text (transcripts, emails, summaries) a sentence that names a passcode,
# password, PIN or access code is therefore removed whole. If its label ends the line, the short
# line after it goes too, because that is where the value is.
REMOVED_SENTENCE = "[sentence removed: login details]"
_LOGIN_WORD = re.compile(
    r"(?i:(?<![A-Za-z])(?:pass\s?codes?|pass\s?words?|pwd|(?:access|entry|meeting|security|join|host)\s+codes?"
    r"|codes?\s+to\s+(?:get\s+in|join|enter|log\s?in|sign\s+in))(?![A-Za-z]))|(?<![A-Za-z])PINs?(?![A-Za-z])"
)
_POINTS_BACK = re.compile(r"(?i)^\W*(?:that|this|which|it|those)(?:'s|\s+is|\s+was|\s+will\s+be|\s+are)?\b")  # "It's 8054. That's the passcode."
_SPEAKER_PREFIX = re.compile(r"^(\s*(?:<v[^>]*>)?\s*(?:\[[^\]\n]{1,60}\]\s*(?:\d{1,2}:\d{2}(?::\d{2})?\s*)?|[A-Z][\w .'\u2019-]{0,40}:\s+(?=\S))?)")
_LABEL_AT_END = re.compile(r"[:=][\s*_`~]*$")
_LONG = 40  # words. In a sentence longer than this, only the part around the word goes.


def _sentences_of(text: str) -> list[tuple[int, int]]:
    """(start, end) of each sentence in one line."""
    spans, start = [], 0
    for found in _SENTENCE_BREAK.finditer(text):
        spans.append((start, found.start() + 1))
        start = found.end()
    spans.append((start, len(text)))
    return [(a, b) for a, b in spans if text[a:b].strip()]


def _drop_login_sentence(sentence: str) -> str:
    words = list(re.finditer(r"\S+", sentence))
    if len(words) <= _LONG:
        return REMOVED_SENTENCE
    key = next(i for i, w in enumerate(words) if _LOGIN_WORD.search(w.group(0)))
    first, last = max(0, key - 8), min(len(words) - 1, key + 16)
    return sentence[: words[first].start()] + REMOVED_SENTENCE + sentence[words[last].end() :]


def scrub(text: str) -> str:
    """redact(), and then every sentence that names a passcode, password, PIN or access code goes whole.

    For meeting text: transcripts, host summaries and emails, speech to text. A speaker label
    or a caption time at the start of a line stays. Calendar titles use redact() alone, so that
    "Lab meeting (Passcode: 424242)" keeps its title.
    """
    if not text:
        return text
    lines = redact(text).split("\n")
    out: list[str] = []
    drop_next = False
    for line in lines:
        if drop_next and line.strip():
            drop_next = False
            if len(line.split()) <= 8:  # the value under a label that ended the line before
                lead = re.match(r"\s*(?:>\s*)?(?:[-+*\u2022]\s+|\d{1,2}[.)]\s+)?", line).group(0)  # type: ignore[union-attr]
                out.append(lead + "[removed]")
                continue
        prefix = _SPEAKER_PREFIX.match(line).group(1)  # type: ignore[union-attr]
        if _LOGIN_WORD.search(prefix):
            prefix = ""  # "Host passcode: 111111" is a label, not a speaker
        body = line[len(prefix) :]
        if not _LOGIN_WORD.search(body):
            out.append(line)
            continue
        spans = _sentences_of(body)
        drop = {i for i, (a, b) in enumerate(spans) if _LOGIN_WORD.search(body[a:b])}
        for i in sorted(drop):  # "It's 8054. That's the passcode.": the value is in the short sentence before
            if i > 0 and i - 1 not in drop and _POINTS_BACK.match(body[spans[i][0] : spans[i][1]]) and len(body[spans[i - 1][0] : spans[i - 1][1]].split()) <= 10:
                drop.add(i - 1)
        parts, done = [], 0
        for i, (start, end) in enumerate(spans):
            if i in drop:
                sentence = body[start:end]
                parts += [body[done:start], _drop_login_sentence(sentence) if _LOGIN_WORD.search(sentence) else "[removed]"]
                done = end
        parts.append(body[done:])
        out.append(prefix + "".join(parts))
        last = body[spans[max(drop)][0] : spans[max(drop)][1]]
        # A label that ends its line ("Passcode:", "Meeting password") has its value on the next line.
        drop_next = bool(_LABEL_AT_END.search(last)) or (max(drop) == len(spans) - 1 and len(body.split()) <= 5)
    return "\n".join(out)


def redact(text: str) -> str:
    """Remove meeting join links, passcodes and meeting IDs. Running it twice changes nothing more.

    This is pattern matching. It covers the forms Zoom and Outlook produce and the common ways
    people say them. It cannot catch every possible wording.
    """
    if not text:
        return text
    text = _INVISIBLE.sub("", _ODD_SPACE.sub(" ", text))  # so that odd spacing cannot hide a pattern
    text = unwrap_links(text)
    for pattern in (ZOOM_URL, _WRAPPED_ZOOM, _BARE_ZOOM, OTHER_JOIN, _SPOKEN_ZOOM):
        text = pattern.sub("[join link removed]", text)
    text = _PWD_PARAM.sub("pwd=[removed]", text)
    text = _DIAL.sub("[dial-in removed]", text)
    text = _redact_passcodes(text)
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
