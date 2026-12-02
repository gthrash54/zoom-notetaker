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
from datetime import datetime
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
# The rest of a Zoom address read out loud, when "zoom dot us" was said in the caption line before:
# "slash j slash nine eight one four six two seven three five zero", "j slash 9814627350".
_SPOKEN_ZOOM_REST = re.compile(
    rf"(?i)(?:\bslash\s+|^\s*)(?:j|w|s|wc)\s+slash\s+(?:\d[\d\s,-]{{4,30}}\d|(?:{_DIGIT_WORD}[\s,-]+){{5,13}}{_DIGIT_WORD}\b)"
)
# Digits right after a removed join link go on with its meeting ID: caption cues merged into one
# line ("[join link removed] seven three five zero"). Two or more digit words, or three or more digits.
_LINK_THEN_DIGITS = re.compile(rf"(?i)\[join link removed\](?:(?:[\s,-]+{_DIGIT_WORD}\b){{2,}}|[\s,-]+\d(?:[\s,-]*\d){{2,}})")
OTHER_JOIN = re.compile(
    rf"(?:https?://|(?<![\w@/.]))(?:teams\.microsoft\.com/(?:l/meetup-join|meet)|teams\.live\.com/meet|meet\.google\.com|"
    rf"(?:[a-z0-9-]+\.)*webex\.com(?=[/\s\"'<>)\]?#]|:\d|[.,;:!](?:[\s)\]\"'>]|$)|$))/?{_URL_TAIL}",
    re.I,
)
# Zoom's "one tap mobile" dial strings: +13125550100,,91234567890#,,,,*424242#
# It needs ",," or a "#" with more digits after it. "30000*384" is arithmetic, and "line 10000#" is a footnote.
_DIAL = re.compile(r"(?<!\w)\+?\d{5,}(?=[\d*]*(?:,,|#[,#*]*\d))(?:[,#*]+\d*)+")
# ---- passcodes ---------------------------------------------------------------------------------
# One procedure, in _passcode_value below, decides what the value is. The pieces it uses:
_DIGIT_WORDS = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
_KEYWORD = re.compile(
    r"(?i:(?<![A-Za-z0-9])(?:pass\s?code|password|(?:access|entry|meeting|security|join|host|conference|participant|attendee|bridge)[\s-]+code)(?![A-Za-z0-9]))"
    r"|(?<![A-Za-z])PIN(?![A-Za-z])|(?i:(?<![A-Za-z])pin(?=\s*[:=#|\u2013\u2014-]))"
)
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
    "check least most case every each all any some more less one unchanged below above attached following enclosed ready included "
    "inside underneath beneath".split()
)
# After a label ("Passcode:") almost any word can be the value. Only these plainly are not.
_NOT_A_LABEL_VALUE = frozenset("none nothing na n/a tbd tba see ask check not no at".split())
_PWD_PARAM = re.compile(r"(?i)\bpwd(?:=|%3D)(?:[A-Za-z0-9._~+\-]|%[0-9A-Fa-f]{2})+")
# "the conference ID is eight five zero one six four seven two nine": an ID read out, after its label
_SPOKEN_MEETING_ID = re.compile(
    r"(?i)\b((?:meeting|conference|webinar|participant|attendee)\s*(?:id|number))\b\s*(?:is\b\s*[:\-]?|[:#=])?\s*"
    r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)(?:[\s,-]+(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)){4,}\b"
)
_MEETING_ID = re.compile(r"(?i)\b((?:meeting|conference|webinar|participant|attendee)\s*(?:id|number)|meeting\s*no\.?)\b\s*(?:is|:|#|=)?\s*\d[\d \-]{6,22}\d#?")  # Zoom has 9 to 11 digits, Teams up to 15
# A meeting ID written the way Zoom shows it, in groups: "912 3456 7890". Phone numbers match too.
# Ten or eleven digits (3-3-4, 3-4-4) are removed wherever they stand. Nine digits in threes ("130 160 185")
# are also three ordinary numbers in a row, so that form needs one of the words below shortly before it.
_GROUPED_ID = re.compile(r"(?<![\w.])(?:\d{3}[ -]\d{3}[ -]\d{4}|\d{3}[ -]\d{4}[ -]\d{3,4})(?!\w|\.\d|[ -]\d)")
_GROUPED_NINE = re.compile(r"(?i)\b(meeting|zoom|join|dial|webinar|room|id)\b([^\n.]{0,40}?)(?<![\w.])\d{3}[ -]\d{3}[ -]\d{3}(?!\w|\.\d|[ -]\d)")
# A plain run of 9 to 11 digits, but only shortly after a word that says what it is. A bare
# "123456789 samples" in a research discussion is left alone.
_PLAIN_ID = re.compile(r"(?i)\b(meeting|zoom|join|dial|webinar|room|id)\b([^\n.]{0,40}?)(?<![\w.])\d{9,11}(?!\w|\.\d)")
_SCHEME = re.compile(r"(?i)\b(?:[a-z][a-z0-9+.\-]{1,30}:/+|[a-z]://+)")  # not "C:/Users", a Windows drive. "a://" still goes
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
# password, PIN or access code is therefore removed whole, together with the neighbors where its
# value usually stands: the rest of a sentence broken across lines, a short line or sentence
# just after it that gives the value, or a short one just before that it points back to.
REMOVED_SENTENCE = "[sentence removed: login details]"
_CODE_WORDS = r"(?:access|entry|meeting|security|join|host|conference|participant|attendee|bridge)[\s-]+codes?"
_LOGIN_WORD = re.compile(
    rf"(?i:(?<![A-Za-z])(?:pass[\s-]?codes?|pass[\s-]?words?|pwd|{_CODE_WORDS}"
    r"|codes?\s+(?:to|for)\s+(?:get(?:ting)?\s+in(?:to)?|join(?:ing)?|enter(?:ing)?|log(?:ging)?\s?in|sign(?:ing)?\s+in))(?![A-Za-z]))"
    r"|(?<![A-Za-z])PINs?(?![A-Za-z])(?!\s*\d{1,2}(?!\d))|(?i:(?<![A-Za-z])pins?(?=\s*(?:[:=#|\u2013\u2014-]|code\b)))"  # not "PIN 6" on a connector drawing
    # "my pin number is 4421", not "the adapter uses pin number twelve for the trigger"
    r"|(?i:(?<![A-Za-z])pins?\s+number(?=\s*(?:is\s+|was\s+|[:=#]\s*)?(?:\d{4}|(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)(?:[\s,-]+(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)){3})))"
    r"|(?i:(?<![A-Za-z])pin(?=\s+(?:is|was|will\s+be)\s+(?:\d|zero|one|two|three|four|five|six|seven|eight|nine)))"  # "the pin is 6582", not "the pin is bent"
    r"|(?i:\b(?:new|meeting|phone|dial[\s-]?in|bridge|guest|host|attendee|participant|access|session|zoom|webinar|conference|caller)\s+pins?\b)"
    r"|(?i:\bpin\b(?=[^.!?\n]{0,40}\b(?:dial[\s-]?in|bridge|zoom|calls?|callers?|phone|webinar)\b))"
)
# A lowercase "pin" with none of that ("the pin changed") counts when a value follows: "It is 6348 for visitors".
_BARE_PIN = re.compile(r"(?i)\bpin\b")
_POINTS_BACK = re.compile(r"(?i)^\W*(?:that|this|which|it|those)(?:'s|\u2019s|\s+is|\s+was|\s+will\s+be|\s+are)?\b")  # "It's 8054. That's the passcode."
# A sentence that hands over a value: "Please enter 2836 if asked", "For those on the phone it is 5612".
_GIVES_VALUE = re.compile(
    r"(?i)\b(?:enter|use|type|try|input|put in|dial|it'?s|it\u2019s|it is|is|should be|(?:get|log|sign)\s+in\s+with|join\s+with|access\s+(?:it\s+)?with)\b"
)
# "enter 581093 when Zoom asks", "When Zoom asks, type 859276", "Zoom asked me to enter something to join":
# a login sentence without a login word. "Enter the study ID when prompted" is not one (see _enters_a_value).
_ENTRY_VERB = r"(?:enter|type|key in|input|paste|put in|use|try|dial)"
_ASKER = r"(?:zoom|it|the\s+\w+|they|your\s+\w+|you(?:'re| are)?)"
_ASK_VERB = r"(?:asks?|asked|prompts?|prompted|requests?|requested|comes\s+up|appears|pops\s+up|shows\s+up)"
_ZOOM_ASKS = (
    rf"(?:(?:when|if|once|whenever)\s+{_ASKER}\s+{_ASK_VERB}(?:\s+(?:you|for\s+(?:it|one|that|a\s+\w+)))?"
    r"|(?:when|if|once)\s+(?:prompted|asked)|at the prompt|to\s+(?:join|get\s+in|log\s?in|sign\s+in))"
)
_ENTERED_VALUE = re.compile(
    rf"(?i)\b{_ENTRY_VERB}\b(?P<what>[^.!?\n]{{0,60}}?)\b{_ZOOM_ASKS}\b"
    rf"|\b{_ZOOM_ASKS}\W+(?:just\s+|please\s+|simply\s+)?{_ENTRY_VERB}\b(?P<after>[^.!?\n]{{0,60}})"
    # "You'll need nutmegstation to open it", "I was able to join with 342876 last night"
    r"|\bneed(?:s|ed)?\s+(?P<need>\S+(?:\s+\S+)?)\s+to\s+(?:open|join|get\s+in|unlock|access|watch|view|play|log\s?in|sign\s+in)\b"
    r"|\b(?:join(?:ed|ing)?|get(?:ting)?\s+in|got\s+in|log(?:ged|ging)?\s+in|sign(?:ed|ing)?\s+in|open(?:ed)?\s+it|unlock(?:ed)?\s+it)"
    r"\s+with\s+(?P<with>\S+(?:\s+\S+)?)"
)
_VAGUE = re.compile(
    r"(?i)^\W*(?:something|it|this|that|these|those|one|the following|the (?:code|number|digits|word|one|value)"
    r"(?:\s+(?:below|above|(?:i|we)\s+sent|from\s+the\s+(?:email|invite|chat)))?|what\s+(?:i|we)\s+(?:sent|posted|wrote|said))\W*$"
)
_DETERMINER = re.compile(r"(?i)^\W*(?:the|your|a|an|my|our|their|his|her|its|this|that|each|every|any)\b")
_HEDGED_VALUE = re.compile(r"(?i)\b(?:it'?s|it\u2019s|it is|should be|i think it'?s|try|use)\s+[\"\u201c'\u2018]?[A-Za-z0-9]")
_GIVE_AT = re.compile(r"(?i)\b(?:enter|use|type|try|input|put in|dial|paste|key in|it'?s|it\u2019s|it is|is|should be|with)\s+")
# A count, not a value: "1200 new students", "4096 samples".
_COUNT = re.compile(
    r"\b\d[\d,]*\s+(?:[a-z]+\s+)?(?:students|attendees|participants|people|subjects|patients|trials|samples|cells|neurons|images|files|"
    r"rows|users|members|staff|employees|records|recordings|sessions|hours|minutes|seconds|days|weeks|months|years|dollars|bytes|"
    r"observations|channels|electrodes|contacts|epochs|words|pages)\b",
    re.I,
)
# "Do you have the passcode?" / "It's winter fern.": a question that asks for it, answered next.
_ASKS_FOR_IT = re.compile(r"\?\W*$")
_ANSWER_LIMIT = 12  # words. A longer reply is more than the answer.
# "Please type cedar finch when asked", "Enter four zero two six": the value of the login sentence before it.
_ENTERS = re.compile(r"(?i)\b(?:type|enter|input|put in|key in|dial|paste)\b")
_USE_WORD = re.compile(r"(?i)\b(?:use|try)\s+([A-Za-z][\w'-]*)")  # "use pine finch" hands a value over, "use the same template" does not
_SPELLED_DIGITS = re.compile(r"(?i)\b(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)(?:[\s,-]+(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)\b){2,}")
_SPEAKER_PREFIX = re.compile(r"^(\s*(?:<v[^>]*>)?\s*(?:\[[^\]\n]{1,60}\]\s*(?:\d{1,2}:\d{2}(?::\d{2})?\s*)?|[A-Z][\w .'\u2019-]{0,40}:\s+(?=\S))?)")
_LABEL_AT_END = re.compile(r"[:=][\s*_`~]*$")
_FINISHED = re.compile(r"[.!?][\"')\]\u201d\u2019*_]*\s*$")
_LONG = 200  # words. In a longer sentence (speech to text without stops), only the parts around the words go.


def _sentences_of(text: str) -> list[tuple[int, int]]:
    """(start, end) of each sentence in one line."""
    spans, start = [], 0
    for found in _SENTENCE_BREAK.finditer(text):
        spans.append((start, found.start() + 1))
        start = found.end()
    spans.append((start, len(text)))
    return [(a, b) for a, b in spans if text[a:b].strip()]


def _has_value(sentence: str) -> bool:
    """A number of 4 or more digits, or a token shaped like a credential."""
    if re.search(r"\d{4,}|\d(?:[\s-]\d){3,}", sentence) or _SPELLED_DIGITS.search(sentence):
        return True
    return any(_looks_like_a_secret(t.group(0)) for t in _TOKEN.finditer(sentence))


def _password_like(words: str) -> bool:
    """One or two bare words that could be a passcode: lowercase, camel case or with digits. Not "Python" or "the study ID"."""
    tokens = re.findall(r"[^\s.,;:!?\"']+", words)
    if not 0 < len(tokens) <= 2 or _DETERMINER.match(words) or not _could_hold_value(words):
        return False
    return all(t.islower() or re.search(r"[a-z][A-Z]|\d", t) for t in tokens)


def _enters_a_value(sentence: str, own: bool = False) -> bool:
    """True for an instruction to enter a value or "something" when Zoom asks, or a value needed to get in.

    "enter 581093 when Zoom asks", "When you're prompted, just paste CobaltParcel", "You'll need
    nutmegstation to open it", "I joined with 342876". Not "Enter the study ID when prompted",
    "You need Python to open it" or "We joined with 12 people". With `own`, only when the value
    itself is in the sentence ("enter something to join" does not count).
    """
    for found in _ENTERED_VALUE.finditer(sentence):
        if found.group("with") is not None:
            if _has_value(_COUNT.sub("", found.group("with"))):
                return True
            continue
        what = next(g for g in (found.group("what"), found.group("after"), found.group("need")) if g is not None)
        if _has_value(what) or _password_like(what) or (not own and _VAGUE.match(what)):
            return True
    return False


def _offers_value(sentence: str) -> bool:
    """True when a value follows a giving word closely: "Try four nine six one", "get in with 9816". Not "use the deck for all 1200"."""
    for found in _GIVE_AT.finditer(sentence):
        if _has_value(" ".join(sentence[found.end() :].split()[:4]).split(" for ")[0]):
            return True
    return False


def _looks_like_an_answer(reply: str) -> bool:
    """A value, "it's ...", "says ...", or a bare word or two: what an answer to "what's the passcode?" looks like."""
    named = (m.group(1).lower() for m in re.finditer(r"(?i)\b(?:is|was|are|were|says|said|reads)\s+[\"'\u201c\u2018]?([A-Za-z][\w'-]*)", reply))
    return _has_value(reply) or _starts_with_a_value(reply) or bool(_HEDGED_VALUE.search(reply)) or _password_like(reply) or any(
        w not in _COMMON and w not in _NOT_A_VALUE for w in named
    )


def _answers(reply: str) -> bool:
    """True for the reply to a question that asks for a login: short, or up to 25 words with a value or "it's ..." in it."""
    words = len(reply.split())
    if _short_reply(reply):
        return True
    if not 0 < words <= _ANSWER_REACH:
        return False
    named = (m.group(1).lower() for m in re.finditer(r"(?i)\b(?:is|was|are|were|says|said|reads)\s+[\"'\u201c\u2018]?([A-Za-z][\w'-]*)", reply))
    return _has_value(reply) or bool(_HEDGED_VALUE.search(reply)) or any(w not in _COMMON and w not in _NOT_A_VALUE for w in named)  # "... was kestrelcairn"


def _hands_over(sentence: str) -> bool:
    """True for the sentence that usually carries the value after a login sentence."""
    if _ENTERS.search(sentence) or _has_value(sentence) and _GIVES_VALUE.search(sentence):
        return True
    used = _USE_WORD.search(sentence)
    return bool(used) and used.group(1).lower() not in _COMMON and used.group(1).lower() not in _NOT_A_VALUE


def _continues(line: str) -> bool:
    """True for a line that goes on with the sentence before it: it starts with a small letter."""
    first = re.search(r"[A-Za-z0-9]", line)
    return bool(first) and line[first.start()].islower()


def _drop_login_sentence(sentence: str) -> str:
    words = list(re.finditer(r"\S+", sentence))
    anchors = [*_LOGIN_WORD.finditer(sentence), *_ENTERED_VALUE.finditer(sentence), *_BARE_PIN.finditer(sentence)]
    if len(words) <= _LONG or not anchors:
        return REMOVED_SENTENCE
    keep = [True] * len(words)
    for found in anchors:  # a window around every one of them
        key = sum(1 for w in words if w.start() < found.start())
        for position in range(max(0, key - 20), min(len(words), key + 41)):
            keep[position] = False
    parts, gap = [], False
    for word, kept in zip(words, keep, strict=True):
        if kept:
            parts.append(word.group(0))
            gap = False
        elif not gap:
            parts.append(REMOVED_SENTENCE)
            gap = True
    return " ".join(parts)


def _replace(text: str, spans: list[tuple[int, int]], drop: set[int], logins: frozenset[int] = frozenset(), marker: str = "[removed]") -> str:
    """Drop the sentences at `drop`. A login sentence gets REMOVED_SENTENCE, a neighbour that may carry its value `marker`."""
    parts, done = [], 0
    for i, (start, end) in enumerate(spans):
        if i in drop:
            sentence = text[start:end]
            login = i in logins or _LOGIN_WORD.search(sentence)
            parts += [text[done:start], _drop_login_sentence(sentence) if login else marker]
            done = end
    parts.append(text[done:])
    return "".join(parts)


# A Zoom address, a meeting ID label or a removed number at the end of a line, with none or part of the
# number after it: the rest of the number can start the speaker's next caption line.
_ID_STARTS = re.compile(
    rf"(?i)(?P<start>\[(?:join link|number) removed\]|\bslash\s+(?:j|w|s|wc)\s+slash|"
    rf"\b(?:meeting|conference|webinar|participant|attendee)\s*(?:id|number)\b(?:\s+is)?\s*[:#=]?)"
    rf"(?P<part>(?:[\s,-]*(?:\d+|{_DIGIT_WORD}\b))*)[\s,.-]*$"
)
_ID_GOES_ON = re.compile(rf"(?i)^\s*(?P<rest>(?:\d+|{_DIGIT_WORD}\b)(?:[\s,-]*(?:\d+|{_DIGIT_WORD}\b))*)")
_ID_DIGITS = 6  # at least this many digits in all: a Zoom meeting ID has 9 to 11


def _digit_count(text: str) -> int:
    return sum(len(t) if t.isdigit() else 1 for t in re.findall(rf"(?i)\d+|{_DIGIT_WORD}\b", text))


def _join_split_ids(rows: list[tuple[str | None, str]], texts: list[str]) -> None:
    """Remove a meeting ID that captions split over lines of one speaker: "zoom dot us slash j slash" / "eight five" / "one four ...".

    Each line is redacted on its own first, so the number's parts on the next lines would stay.
    The parts are counted together, over as many lines as hold nothing but digits.
    """
    for i in range(len(texts) - 1):
        if rows[i][0] is None:
            continue
        start = _ID_STARTS.search(texts[i])
        if not start:
            continue
        runs: list[tuple[int, re.Match]] = []  # the next lines that go on with the number
        j = i + 1
        while j < len(texts) and rows[j][0] == rows[i][0] and (goes_on := _ID_GOES_ON.match(texts[j])):
            runs.append((j, goes_on))
            if texts[j][goes_on.end("rest") :].strip(" .,"):
                break  # the line goes on with words: the number ends there
            j += 1
        if not runs:
            continue
        carried = start.group("start").lower() in ("[number removed]", "[join link removed]")  # the number goes on from what was just removed
        total = _digit_count(start.group("part")) + sum(_digit_count(goes_on.group("rest")) for _, goes_on in runs)
        whole = all(not texts[j][goes_on.end("rest") :].strip(" .,") for j, goes_on in runs)  # the next lines hold nothing but the digits
        if total < ((2 if whole else 3) if carried else _ID_DIGITS):
            continue
        if start.group("part").strip():
            texts[i] = texts[i][: start.start("part")].rstrip() + " [number removed]" + texts[i][start.end("part") :]
        for j, goes_on in runs:
            texts[j] = "[number removed]" + texts[j][goes_on.end("rest") :]


def scrub_rows(rows: list[tuple[str | None, str]]) -> list[str]:
    """New texts for a run of rows: (speaker, text) for each line of a transcript or a document.

    Rows next to each other belong together when they have the same speaker. A speaker of None
    (a blank line) belongs to nothing. redact() is applied first.
    """
    texts = [redact(text) for _, text in rows]
    _join_split_ids(rows, texts)
    out = list(texts)

    def together(a: int, b: int) -> bool:
        return 0 <= a < len(rows) and 0 <= b < len(rows) and rows[a][0] is not None and rows[a][0] == rows[b][0]

    for i, (speaker, _) in enumerate(rows):
        if speaker and _LOGIN_WORD.search(speaker):  # "Join Code: fern wren" read as a speaker and words
            texts[i] = out[i] = REMOVED_SENTENCE
    for i, text in enumerate(texts):
        if not (_LOGIN_WORD.search(text) or _BARE_PIN.search(text) or _ENTERED_VALUE.search(text)):
            continue
        spans = _sentences_of(text)
        nxt = next((j for j in range(i + 1, min(i + 3, len(rows))) if rows[j][0] is not None), None)  # the next line, past one blank line
        next_line = texts[nxt] if nxt is not None else ""

        hits = [k for k, (a, b) in enumerate(spans) if _names_a_login(text[a:b], _sentence_after(text, spans, k, next_line))]
        if not hits:
            continue
        drop = set(hits)
        for k in hits:
            sentence = text[spans[k][0] : spans[k][1]]
            if k > 0 and _POINTS_BACK.match(sentence) and len(text[spans[k - 1][0] : spans[k - 1][1]].split()) <= 10:
                drop.add(k - 1)  # "It's 8054. That's the passcode."
            nearby = text[spans[k + 1][0] : spans[k + 1][1]] if k + 1 < len(spans) else ""
            more = bool(_ADDS_ANOTHER.match(nearby))  # "Passcode: x. And y for panelists."
            long_hand = bool(nearby) and len(nearby.split()) <= 40 and _offers_value(nearby)  # "... please enter 6248."
            asked = _ASKS_FOR_IT.search(sentence) and _answers(nearby)
            if long_hand or asked or nearby and _short_reply(nearby) and (not _has_own_value(sentence) or _hands_over(nearby) or more):
                drop.add(k + 1)  # "The password changed. The new one is ochre basin."
                if k + 2 < len(spans) and _second_reply(text[spans[k + 2][0] : spans[k + 2][1]]):
                    drop.add(k + 2)
        out[i] = _replace(text, spans, drop, frozenset(hits))
        first, last = text[spans[min(hits)][0] : spans[min(hits)][1]], text[spans[max(hits)][0] : spans[max(hits)][1]]
        if min(hits) == 0 and together(i, i - 1):  # the line before, from the same speaker
            before = out[i - 1]
            prior = _sentences_of(before)
            wrapped = not _FINISHED.search(before) and _continues(text)  # "use mahoganydock for the" / "password on the link"
            if prior and (wrapped or _POINTS_BACK.match(first) and len(before[prior[-1][0] : prior[-1][1]].split()) <= 10):
                out[i - 1] = _replace(before, prior, {len(prior) - 1})
        if max(hits) != len(spans) - 1 or nxt is None:
            continue
        # The login sentence ends its line: the value is usually in the next line, whoever says it.
        ahead = _sentences_of(next_line)
        if not ahead:
            continue
        reply = next_line[ahead[0][0] : ahead[0][1]]
        same = rows[nxt][0] == rows[i][0] or not rows[nxt][0] or not rows[i][0]  # no speaker names: assume the same person
        wrapped = same and not _FINISHED.search(text) and _continues(next_line)  # "the passcode for tomorrow" / "is bluebird."
        asked = bool(_ASKS_FOR_IT.search(last))  # "Do you have the passcode?" / "It's winter fern."
        offered = _offers_value(reply) and len(reply.split()) <= 40  # "Noor: Try four nine six one when Zoom asks."
        later = next((j for j in range(nxt + 1, min(nxt + 3, len(rows))) if rows[j][0] is not None), None)
        later_spans = _sentences_of(texts[later]) if later is not None else []
        later_first = texts[later][later_spans[0][0] : later_spans[0][1]] if later_spans else ""
        # "Ash: Did they set a password?" / "Dev: I'm still waiting for the render." / "Marta: It's grottojune."
        skip_next = asked and not same and not _looks_like_an_answer(reply) and rows[later][0] != rows[i][0] and _looks_like_an_answer(later_first) if later is not None else False
        answer = (asked and not skip_next and _answers(reply)) or offered or _short_reply(reply) and (_starts_with_a_value(reply) or bool(_ADDS_ANOTHER.match(reply)))
        missing = not _has_own_value(last)  # the login sentence did not say the value itself, so it comes next
        took_next = bool((same and missing and _short_reply(reply)) or answer or wrapped or same and (_hands_over(reply) or _LABEL_AT_END.search(last)))
        if took_next:
            drop_next = {0}
            if len(ahead) > 1 and _second_reply(next_line[ahead[1][0] : ahead[1][1]]):
                drop_next.add(1)
            texts[nxt] = out[nxt] = "[removed]" if len(next_line.split()) <= 3 else _replace(next_line, ahead, drop_next)
        # "Maya: The session needs a new pin." / "Noor: I'll send it here." / "Noor: It's 7539 for attendees."
        for later in [j for j in range(nxt + 1, min(nxt + 3, len(rows))) if rows[j][0] is not None][:1]:
            then = _sentences_of(texts[later])
            first = texts[later][then[0][0] : then[0][1]] if then else ""
            # "Evan: Did anyone write down the passcode?" / "Hugo: (about something else)" / "Yara: The one that worked for me was rocksedge."
            late_answer = asked and not took_next and rows[later][0] != rows[i][0] and _answers(first)
            if then and (_starts_with_a_value(first) and _short_reply(first) or late_answer):
                texts[later] = out[later] = _replace(texts[later], then, {0})
    return out


def _sentence_after(text: str, spans: list[tuple[int, int]], k: int, next_line: str) -> str:
    """The sentence after sentence k of a line: in that line, or the first of the next line."""
    if k + 1 < len(spans):
        return text[spans[k + 1][0] : spans[k + 1][1]]
    ahead = _sentences_of(next_line)
    return next_line[ahead[0][0] : ahead[0][1]] if ahead else ""


_ADDS_ANOTHER = re.compile(r"(?i)^\W*(?:and|or|also|plus|backup|alternate(?:ly)?|alternatively|otherwise)\b")  # a second value follows
_ANSWER_REACH = 25  # words. "I think it's North Campus, but let me check the email I got from the host."
_REPLY_LIMIT = 12  # words. The first sentence after a login sentence goes when it is this short or shorter.
_IT_IS = re.compile(r"(?i)^\W*(?:it'?s|it\u2019s|it is|that'?s|that is|here|the (?:new )?(?:one|code|value) is)\b")


def _has_own_value(sentence: str) -> bool:
    """True when the login sentence says the value itself: then the next sentence need not carry it.

    "The passcode is 424242.", "The new passcode is chalk sparrow for the room.", "Join Code:
    fern wren": a number, a quoted value, or an uncommon word right after "is" or a colon.
    """
    if "[removed]" in sentence or _has_value(sentence) or re.search(r"[\"\u201c'\u2018][^\"\u201d'\u2019]{2,40}[\"\u201d'\u2019]", sentence):
        return True
    if _enters_a_value(sentence, own=True):
        return True  # "You'll need nutmegstation to open it."
    used = re.search(r"(?i)\b(?:use|type|enter|input|paste|key in|try)\s+([A-Za-z][\w'-]*)", sentence)
    if used and used.group(1).lower() not in _COMMON and used.group(1).lower() not in _NOT_A_VALUE:
        return True  # "use blue heron", "Use oak lane as the password"
    for found in _LOGIN_WORD.finditer(sentence):
        said = _SAYS.search(sentence, found.end(), found.end() + 40) or _LABEL_MARK.search(sentence, found.end(), found.end() + 40)
        word = re.match(r"[\s*_`~|]*([A-Za-z][\w'-]*)", sentence[said.end() :]) if said else None
        if word and word.group(1).lower() not in _COMMON and word.group(1).lower() not in _NOT_A_VALUE:
            return True
    return False


def _short_reply(sentence: str) -> bool:
    """True for the sentence right after a login sentence when it is short and could hold a value: that is where it is said."""
    return 0 < len(sentence.split()) <= _REPLY_LIMIT and _could_hold_value(sentence)


def _second_reply(sentence: str) -> bool:
    """True for a second short sentence that still carries a value ("It's 7539 for attendees")."""
    return _short_reply(sentence) and (_has_value(sentence) or bool(_IT_IS.match(sentence)) or bool(_ENTERS.search(sentence)))


# "The password policy was updated", "the password manager reminder popped up": the sentence is about something else.
# Places where a password is typed ("the password field", "the PIN prompt") are not on this list.
_ABOUT_A_TOPIC = re.compile(
    r"(?i)[*_`~]{0,3}[\s-](?:polic(?:y|ies)|managers?|requirements?|rules?|protect(?:ion|ed)|strength|length|complexity|hygiene|security|"
    r"standards?|training|audit|rotation|recovery|less|free|based|vault|generators?|sharing|reuse|leaks?|breach(?:es)?)\b"
)
_COMMON = frozenset(
    "a an and are as at be been but by can could did do does for from had has have he her him his i if in into is it its me my no not of on "
    "or our out so than that the their them then there these they this those to too up us was we were what when where which who why will "
    "with would you your yes okay ok sure thanks thank great good fine right well just now let lets let's start begin started move moving next "
    "agenda item items go going ahead talk discuss discussed later today tomorrow everyone all team see one meeting call slides update updates "
    "back again also first last more less soon minute minutes second seconds".split()
)


# What a connector pin can be: "the ground pin is bent". Not a passcode.
_CONDITION = frozenset(
    "bent broken loose missing shorted damaged corroded floating grounded connected disconnected high low open closed stuck cracked "
    "dirty clean worn snapped straight tight seated unseated live dead hot cold soldered unsoldered oxidized flaky intermittent "
    "gold plated copper brass steel nickel tin platinum iridium tungsten short long longer shorter thin thick bad fine misaligned "
    "aligned recessed flush exposed insulated bare positive negative reversed swapped bronze aluminum aluminium titanium stainless "
    "carbon plastic ceramic rubber glass epoxy nylon teflon kapton polyimide oxide coated uncoated painted covered hidden visible "
    "attached detached glued crimped welded mounted unmounted inside outside under over above below behind beside between near "
    "next against toward towards into onto underneath beneath within without".split()
)
_FILLER = frozenset("still now just actually probably really the a an again currently also usually".split())


def _could_hold_value(sentence: str) -> bool:
    """False for a sentence made only of common words ("Let's start."): no passcode can be in it."""
    if _has_value(sentence):
        return True
    return any(word.lower().strip("'\u2019") not in _COMMON for word in re.findall(r"[A-Za-z'\u2019]+", sentence))


def _starts_with_a_value(sentence: str) -> bool:
    """True for "It's 7405 for everyone", "Five six two nine for the callers", "8624.", "Just paste opal heath"."""
    head = sentence.strip()
    if _IT_IS.match(head) or re.match(r"(?i)^\W*(?:just\s+|please\s+)?(?:type|enter|input|paste|key in|dial)\b", head):
        return True
    if re.match(r"(?i)^\W*(?:just\s+|please\s+)?(?:use|try)\b", head) and _offers_value(head):
        return True  # "Try four nine six one", but not "Try the revised alignment script"
    first = re.match(r"\W*(\S+(?:\s+\S+)?)", head)  # the first two words: "8624.", "BlueFox42 for guests", not "We collected 1200"
    return bool(first) and (_has_value(first.group(1)) or bool(_SPELLED_DIGITS.match(head)))


def _names_a_login(sentence: str, following: str = "") -> bool:
    """True when the sentence names a passcode, password, PIN or code.

    Not when it only names something else that has the word ("the password policy was
    updated", "the password manager reminder popped up") and no value stands in it. A bare
    lowercase "pin" ("the pin changed") counts only when the next sentence starts with a value
    ("It is 6348 for visitors"), so that "the ground pin is bent" stays. An instruction to enter
    something when Zoom asks counts without any login word.
    """
    for found in _LOGIN_WORD.finditer(sentence):
        handed = _has_value(following) and _hands_over(following)  # "The host code expired. Use 7364 to start."
        plain = _COUNT.sub("", re.sub(r"\b(?:19|20)\d{2}\b", "", sentence))  # "scheduled for 2027", "with the 1200 new students"
        entered = _enters_a_value(sentence) or re.search(r"(?i)\b(?:type|enter|input|put in|key in|dial|paste)\s+(?:it|this|that|one|the\s+(?:code|number|one))\b", sentence)
        if not _ABOUT_A_TOPIC.match(sentence, found.end()) or _has_value(plain) or entered or handed:
            return True
    if _enters_a_value(sentence):
        return True  # "enter 581093 when Zoom asks": no login word, the instruction says it
    stated = re.search(r"(?i)\bpin\s+(?:is|was|will\s+be)\b((?:\W+[\w'-]+){1,4})", sentence)
    if stated:
        said = re.sub(r"<[^<>]{0,40}>", " ", stated.group(1))  # "The pin is <not HTML> fig meadow"
        words = [w for w in re.findall(r"[A-Za-z0-9][\w'-]*", said) if w.lower() not in _FILLER]
        if words and words[0].lower() not in _COMMON | _NOT_A_VALUE | _CONDITION:
            return True  # "the pin is fig meadow", not "the pin is bent toward the shield" or "the pin is loose again"
    return bool(_BARE_PIN.search(sentence)) and _starts_with_a_value(following) and _has_value(following) and _short_reply(following)


def scrub(text: str) -> str:
    """redact(), and then every sentence that names a passcode, password, PIN or access code goes whole.

    For meeting text that is not yet split into speakers: host summaries, emails, speech to
    text. Lines next to each other belong together unless a blank line or a different speaker
    label separates them, so a sentence wrapped over two lines is treated as one. A speaker
    label or caption time at the start of a line stays. Calendar titles use redact() alone, so
    that "Lab meeting (Passcode: 424242)" keeps a readable title.
    """
    if not text:
        return text
    lines = redact(text).split("\n")  # whole lines first: "Conference ID: 482 630 792" is a label, not a speaker
    prefixes, rows = [], []
    for line in lines:
        prefix = _SPEAKER_PREFIX.match(line).group(1)  # type: ignore[union-attr]
        if any(found.start() < len(prefix) for found in _LOGIN_WORD.finditer(line)):
            prefix = ""  # "Host passcode: 111111", "The pin number: 4421" are labels, not speakers
        name = re.sub(r"[\s:<>\[\]]+", " ", prefix).strip() if prefix else ""
        prefixes.append(prefix)
        rows.append((name if line.strip() else None, line[len(prefix) :]))
    bodies = scrub_rows(rows)
    return "\n".join(prefix + body for prefix, body in zip(prefixes, bodies, strict=True))


_TITLE_VALUE = re.compile(r"([:=#|\u2013\u2014]|\s-\s)\s*[^)\]|]+")


_TITLE_BACKUP = re.compile(r"\s*\|\s*(?:backup|alternate|alternative|alt\.?|fallback|second(?:ary)?|or)\b", re.I)


def _title_value_end(title: str, start: int) -> int:
    """Where a value in a title ends: at the next closing bracket or bar. The "]" of a "[removed]" mark does not count."""
    depth = 0
    for at in range(start, len(title)):
        if title[at] == "[":
            depth += 1
        elif title[at] == "]" and depth:
            depth -= 1
        elif title[at] in ")]|":
            return at
    return len(title)


def redact_title(title: str) -> str:
    """redact() for a calendar title: after a login word and its label mark, everything up to the next bracket goes.

    "Journal Club (Passcode: silver heath)" becomes "Journal Club (Passcode: [removed])". A title
    is short and has to stay readable, so whole sentences are not removed here.
    """
    title = redact(title)
    for found in reversed(list(_KEYWORD.finditer(title))):
        if _OTHER_NAME.match(title, found.end()):
            continue  # "Password policy: Faculty onboarding" is a title about something else
        value = _TITLE_VALUE.search(title, found.end())
        if not value or value.start() - found.end() > 30:
            continue
        start = value.start() + len(value.group(1))
        end = _title_value_end(title, start)
        while backup := _TITLE_BACKUP.match(title, end):  # "Passcode: 2671 | backup: 5329"
            end = _title_value_end(title, backup.end())
        if title[start:end].strip() != "[removed]":
            title = title[:start] + " [removed]" + title[end:]  # "2671; backup: 5329" all goes
    return title


def redact(text: str) -> str:
    """Remove meeting join links, passcodes and meeting IDs. Running it twice changes nothing more.

    This is pattern matching. It covers the forms Zoom and Outlook produce and the common ways
    people say them. It cannot catch every possible wording.
    """
    if not text:
        return text
    text = _INVISIBLE.sub("", _ODD_SPACE.sub(" ", text))  # so that odd spacing cannot hide a pattern
    text = unwrap_links(text)
    for pattern in (ZOOM_URL, _WRAPPED_ZOOM, _BARE_ZOOM, OTHER_JOIN, _SPOKEN_ZOOM, _SPOKEN_ZOOM_REST, _LINK_THEN_DIGITS):
        text = pattern.sub("[join link removed]", text)
    text = _PWD_PARAM.sub("pwd=[removed]", text)
    text = _DIAL.sub("[dial-in removed]", text)
    text = _redact_passcodes(text)
    text = _MEETING_ID.sub(lambda m: f"{m.group(1)} [removed]", text)
    text = _SPOKEN_MEETING_ID.sub(lambda m: f"{m.group(1)} [removed]", text)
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


_NO_PAD = re.compile(r"%-([a-zA-Z])")
_SPACE_PAD = {"e": "%d", "l": "%I", "k": "%H"}  # day, 12-hour and 24-hour, padded with a space


def strf(moment: datetime, pattern: str) -> str:
    """moment.strftime(pattern), where "%-d" (no leading zero) and "%e", "%l", "%k" (a space instead) work on every system.

    Windows' strftime has none of these, so those parts are filled in here first.
    """
    pattern = _NO_PAD.sub(lambda m: str(int(moment.strftime(f"%{m.group(1)}"))), pattern)
    pattern = re.sub(r"%([elk])", lambda m: f"{int(moment.strftime(_SPACE_PAD[m.group(1)])):>2}", pattern)
    return moment.strftime(pattern)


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
