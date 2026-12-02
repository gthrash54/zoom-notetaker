"""Every wording that came up in review, in one place.

KEEP holds ordinary sentences that redaction must not change. GONE holds lines with a passcode,
a meeting ID or a join link, each with a piece of the secret that must not survive. A change to
the patterns in znote/text.py is checked against all of them at once.
"""

from __future__ import annotations

import re

import pytest

from znote.text import redact

KEEP = [
 "The password for the REDCap server is on the lab wiki.", "Password protection is required for PHI.", "Our password manager was down yesterday.",
 "The cluster password is rotated every 90 days", "The password is case sensitive", "The password is updated by the core every semester",
 "The passcode requirement is annoying for guests", "Password: none needed, the folder is open", "Password policy: at least twelve characters",
 "The password is on the wiki: check the onboarding page.", "The password policy is described here: section 4 of the handbook.", "password policy says rotate",
 "The passcode is optional", "my passcodes are fine", "compass code: 5", "passcode is one of the things", "The password policy changed in 2024.",
 "The password is hard to remember", "The password is used for the portal", "ask me for the passcode.", "The comparison is at https://zoom.usability.gov/guide",
 "The password changed. Agenda: budget review", "We ran 30000*384 samples and 65536*2 bins.", "IRB protocol 300012345 was approved",
 "The password expires at 4:30 p.m.", "Password policy: minimum 12 characters.", "Password reset: contact the help desk.", "Password managers are recommended.",
 "The password is case-sensitive.", "Please store the password in your password manager.", "The password is optional for local accounts.",
 "We reset the password twice last week.", "We will discuss the password policy in 30 minutes.", "Your password must have 12 characters.",
 "Password requirements: at least 12 characters.", "Password manager: Bitwarden", "docs at https://example.org/help/zoom.us/meeting", "This file is password-protected.",
 "The portal is password-free now.", "Use a password manager, e.g. Bitwarden. It is free.",
 "The passcode is the same, etc. Room: Rm204.", "Password reset: contact the help desk.", "Use password-based login for now.",
 "The password went to the U.S. office.", "This app is password-optional.", "In 2024 the password changed twice.", "My PubMed password expired.",
 "The password for the 2FA portal changed at 10:30 a.m.", "We use H1N1 data, no password needed.", "The REDCap password expired. Use project R01NS1234 for the budget.",
 "Password requirements: at least 12 characters, one digit.",
 "Password change: contact IT first.", "The password is now case sensitive.", "Use your own password for the portal.", "Use the same password as last time.",
 "The password for the cluster that Ana set up is rotated every 90 days.", "We collected 1200 trials at 30mg with v2.10 of the pipeline, password unchanged.",
 "We ran 30 samples. Then the password changed.", "1. Discuss the password policy\n2. Budget review",
]

GONE = [
 ("The passcode is abc.", "abc"), ("passcode: 7", "7"), ('Passcode: "alpha.beta"', "beta"), ("Passcode: abc.def, see you there", "def"), ("Passcode: [removed-draft]", "draft"),
 ("The passcode is 'two words' today", "words"), ("**Passcode:** Synthetic73", "Synthetic73"), ("**Passcode**: 424242", "424242"), ("Passcode: **ab12cd**", "ab12cd"),
 ("_Passcode:_ hunter2", "hunter2"), ("| Passcode | 424242 |", "424242"), ("**Passcode** 424242", "424242"), ("The passcode is 424 242 today", "242"),
 ("the passcode is four two four, two four two", "two four"), ("the passcode is tiger", "tiger"), ("The passcode is 4 2 4 2 4 2", "2 4"),
 ("the passcode is tiger and the room is 5", "tiger"), ("The passcode is the same as last week: 424242", "424242"), ("Passcode: Secret", "Secret"),
 ("The passcode is the same as last week: bluebird", "bluebird"), ("the passcode is the same as last week: bluebird, if you need it", "bluebird"),
 ('The passcode is the same as last week: "bluebird"', "bluebird"), ("The passcode is unchanged: 424242, if you need it.", "424242"), ("Passcode: Optional", "Optional"),
 ("The passcode is unchanged: bluebird (all lowercase).", "bluebird"), ("The passcode is unchanged: bluebird — all lowercase", "bluebird"),
 ("The passcode for the 10 a.m. session: bluebird", "bluebird"), ("Passcode: 4242 3131.", "3131"), ("passcode 424242 is fine", "424242"),
 ("The passcode is BlueFox93 for today", "BlueFox93"), ("passcode for next week is tiger-lily. Bring snacks.", "tiger-lily"), ("Passcode: BlueFox93", "BlueFox93"),
 ("Passcode — 424242", "424242"), ("the passcode will be tiger.", "tiger"), ("Passcode: `x9!`", "x9"), ("passcode for today: Xy_9*@-z.", "Xy_9"),
 ("link https://example.com/r?u=https%3A%2F%2Fschool.zoom.us%2Fj%2F912%3Fpwd%3DAbC123%2Bz", "AbC123"), ("see pwd%3DAbC123%2Bz here", "2Bz"),
 ("Passcode-RedPine42", "RedPine42"), ("| Passcode for 10:30 a.m. | BlueFox42 |", "BlueFox42"), ("| **Passcode:** | BlueFox42 |", "BlueFox42"),
 ("Password: “Blue Fox 42” (include the spaces).", "Fox 42"), ("Password: O'Brien42", "Brien42"), ("Passcode for the 10:30 a.m. session: BlueFox42", "BlueFox42"),
 ("Password for the 10:30 meeting: bluebird", "bluebird"), ("The passcode is BlueFox42, valid until 4:30 p.m.", "BlueFox42"), ("Passcode:\nBlueFox42", "BlueFox42"),
 ("Passcode:424242", "424242"), ("Host passcode: 111111; Attendee passcode: 222222.", "222222"), ("Meeting password: tulip99", "tulip99"),
 ("https://example.com/r?u=https%3A%2F%2Fzoom.com.cn%2Fj%2F91234567890", "91234567890"), ("pwd=AbC+12~z", "12~z"),
 ("Passcode (case sensitive): BlueFox42", "BlueFox42"), ("The passcode has changed: BlueFox42", "BlueFox42"), ("Passcode for the 10:30 a.m. Journal Club: BlueFox42", "BlueFox42"),
 ("Passcode-BlueFox", "BlueFox"), ("Password: ‘O’Brien42’", "Brien42"), ("https://example.com/r?u=https%3A%2F%2Fzoom.us%3A443%2Fj%2F91234567890", "91234567890"),
 ("The passcode has changed: bluebird", "bluebird"), ("Passcode (new): tiger", "tiger"),
 ("Passcode for the U.S. Team: BlueFox42", "BlueFox42"),
 ("Passcode only for today: BlueFox42", "BlueFox42"), ("Passcode update: BlueFox42", "BlueFox42"), ("**Passcode for the 10:30 a.m. meeting:**\nBlueFox42", "BlueFox42"),
 ("Passcode for the follow-up session with the external collaborators:\nBlueFox42", "BlueFox42"), ("Passcode:\n- BlueFox42", "BlueFox42"),
 ("Use BlueFox42 as the passcode tomorrow.", "BlueFox42"), ("Password: \u2018O\u2019Neil-Smith42\u2019", "Smith42"), ("424242 is the passcode", "424242"),
 ("The passcode is BlueFox, all one word.", "BlueFox"), ("Passcode update for the lab: Xy_9*@-z", "Xy_9"),
 ("Passcode update: 8042", "8042"), ("Passcode update: 482-951", "951"), ("Passcode update: bluebird", "bluebird"), ("Passcode:\n  - 8042", "8042"),
 ("Passcode:\n1. BlueFox42", "BlueFox42"), ("The password is now Zk7!Qp9.", "Qp9"), ("The passcode for the upcoming session of our weekly lab meeting has changed to BlueFox42.", "BlueFox42"),
 ("BlueFox42 is what we settled on for the passcode.", "BlueFox42"), ("Use 8042 as the passcode tomorrow.", "8042"), ("Use Ab123 as the passcode tomorrow.", "Ab123"),
 ("Use BlueFox as the passcode tomorrow.", "BlueFox"), ("Use httpCat42 as the password tomorrow.", "httpCat42"), ("| Passcode update | 8042 |", "8042"),
 ("**Passcode for the 10:30 a.m. meeting:**\n    - 8042", "8042"), ("The passcode has been changed to tiger.", "tiger"), ("It's bluebird for the passcode.", "bluebird"), ("Passcode reset to: BlueFox42", "BlueFox42"), ("Passcode-bluefox", "bluefox"), ("Passcode-BLUEFOX", "BLUEFOX"),
 ("Passcode-Blue_Fox", "Blue_Fox"), ("Passcode (case sensitive):\nBlueFox42", "BlueFox42"), ("> Passcode:\n> BlueFox42", "BlueFox42"), ("**Passcode (case sensitive):**\nBlueFox42", "BlueFox42"),
]


@pytest.mark.parametrize("ordinary", KEEP)
def test_an_ordinary_sentence_is_left_as_it_is(ordinary: str) -> None:
    assert redact(ordinary) == ordinary


@pytest.mark.parametrize("dirty, secret", GONE)
def test_no_part_of_the_secret_survives(dirty: str, secret: str) -> None:
    clean = redact(dirty)
    assert secret not in clean
    assert redact(clean) == clean  # running it again changes nothing more


# ---- meeting text: whole sentences ---------------------------------------------------------
# Transcripts, emails and summaries go through scrub(): a sentence that names a passcode,
# password, PIN or access code is removed whole. FRESH holds 64 lines that a reviewer wrote
# for this purpose (invitations, recap emails, pasted chat, spoken lines), each with its secret.

from znote.text import REMOVED_SENTENCE, scrub  # noqa: E402

FRESH = [('Friday lab sync\nZoom passcode: 9376\nBring the draft slides.', '9376'),
 ('Meeting password\n= 7813', '7813'),
 ('Password (all lowercase): fircone', 'fircone'),
 ('Meeting passcode — qp71', 'qp71'),
 ('Passcode: 7419#', '7419#'),
 ("Zoom password: 'Juniper Hall'", 'Juniper Hall'),
 ('Passcode for guests: 460 813', '460 813'),
 ('Updated passcode (in case the Join button asks): 5706.', '5706'),
 ('Zoom Passcode → 8627', '8627'),
 ('Passcode\n7643\nAgenda: pipeline review.', '7643'),
 ('Zoom passcode / 3901', '3901'),
 ('Meeting Passcode\n    2. 4176', '4176'),
 ('| Zoom passcode | spruce |', 'spruce'),
 ('Passcode: larch / lowercase', 'larch'),
 ('Passcode: sapling (no capitals)', 'sapling'),
 ('For the 2:15 p.m. slot the password is 3307.', '3307'),
 ('A quick heads-up for Monday: the passcode was reset to 6185.', '6185'),
 ('For office hours tomorrow, please enter 5806 for the Zoom passcode.', '5806'),
 ("As promised, tomorrow's Zoom password: Cedar%Gate.", 'Cedar%Gate'),
 ('For anyone catching up, the webinar passcode is 4028.', '4028'),
 ('Quick correction: 1946 is the passcode for next week.', '1946'),
 ("Passcode for the follow-up is 3571, and I'll send the deck separately.", '3571'),
 ('The passcode stays 8941 for the makeup session.', '8941'),
 ('Use 6527 when Zoom asks for the passcode.', '6527'),
 ("I've put the replacement passcode (2074) below the calendar link.", '2074'),
 ('The updated passcode should be 5139 by the time you join.', '5139'),
 ('Password for the shared slide deck remains 9046.', '9046'),
 ('Please use G7-rp as our password on Friday.', 'G7-rp'),
 ('Passcode, if prompted: 6742.', '6742'),
 ('The lab-meeting passcode is posted here: Rowan&Maple.', 'Rowan&Maple'),
 ('The password has been updated to tidepool.', 'tidepool'),
 ('The password is marigold for the Thursday session.', 'marigold'),
 ('Nia 10:07 AM  passcode = 8126', '8126'),
 ('Erin: PASSCODE: `6258`', '6258'),
 ('Tom: 4279 <- zoom passcode for today', '4279'),
 ('Lin: zoom password is **reed**.', 'reed'),
 ("Priya: enter elm for the password and you're in", 'elm'),
 ("Mei: the passcode's 9104", '9104'),
 ('Dani: passcode → `3049`', '3049'),
 ('Lee: new zoom passcode: 🟢 6631', '6631'),
 ('Inez: try 7914 for our new passcode', '7914'),
 ('Sam: Password today = Hk9?Tp3', 'Hk9?Tp3'),
 ("Alex: it's birch for today's Zoom passcode", 'birch'),
 ('Kit: Password [new] 4718', '4718'),
 ('Bo: password: 8057; previous one: 3847', '3847'),
 ('Jules: Zoom passcode: * 5198', '5198'),
 ('Ren: click join, then type 2748 in the passcode field', '2748'),
 ('Ari: meeting passcode / B6t9', 'B6t9'),
 ('The passcode is now 2964, I just updated the invite.', '2964'),
 ('For those joining from home the passcode will be 3187.', '3187'),
 ('Okay, the new password is riverstone.', 'riverstone'),
 ('Our password for the demo is five nine three two.', 'five nine three two'),
 ("If you're asked for a passcode, enter 6072.", '6072'),
 ("If it asks you for the password, that's 1483.", '1483'),
 ('You want 8361 for the passcode when you open Zoom.', '8361'),
 ('The passcode ends up being 9308 for both groups.', '9308'),
 ("We'll use 3546 as today's meeting passcode.", '3546'),
 ('The password for the portal is Vq4!Nm8.', 'Vq4!Nm8'),
 ('The passcode is sky blue, two words.', 'sky blue'),
 ('For the poster call use cobalt as the password.', 'cobalt'),
 ("For the passcode, you'll need 7283 on the laptop.", '7283'),
 ('I changed the Zoom passcode to 4268.', '4268'),
 ("It's 8054. That's the passcode.", '8054'),
 ('They changed the code to get in to 9716.', '9716')]

PLAIN_RESEARCH = ['We reviewed the BRCA1 knockouts and the R01NS123456 budget.',
 'GCaMP6s imaging ran at 30 Hz on sample S12-0042.',
 'Use v2.10 of the pipeline with 500ms windows and 30mg doses.',
 'Room Rm204 is booked for the NRXN1 meeting at 10:30.',
 'The PINK1 line and the p53 controls are in freezer 3.',
 'Code review for the spike sorter is on Friday.']


@pytest.mark.parametrize("dirty, secret", [*FRESH, *GONE])
def test_no_secret_survives_in_meeting_text(dirty: str, secret: str) -> None:
    clean = scrub(dirty)
    assert secret not in clean
    assert scrub(clean) == clean


@pytest.mark.parametrize("ordinary", PLAIN_RESEARCH)
def test_meeting_text_without_those_words_is_left_as_it_is(ordinary: str) -> None:
    assert scrub(ordinary) == ordinary


def test_speaker_names_caption_times_and_the_rest_of_the_line_stay() -> None:
    vtt = "WEBVTT\n\n1\n00:00:01.000 --> 00:00:04.000\nDana Rivera: The passcode is 424242. Let's start.\n"
    assert scrub(vtt) == f"WEBVTT\n\n1\n00:00:01.000 --> 00:00:04.000\nDana Rivera: {REMOVED_SENTENCE} Let's start.\n"
    assert scrub("[Dana Rivera] 10:02:31\nThe passcode is BlueFox42.\n") == f"[Dana Rivera] 10:02:31\n{REMOVED_SENTENCE}\n"
    assert scrub("Passcode\n7643\nAgenda: pipeline review.") == f"{REMOVED_SENTENCE}\n[removed]\nAgenda: pipeline review."


# ---- meeting text as the pipeline reads it -------------------------------------------------
# A second set of 64 lines from a reviewer, each fed the way znote reads that kind of file: a
# saved email (plain or HTML), a pasted chat transcript, or Zoom captions (where a sentence can
# be split over several captions). PIPELINE_RESEARCH must come through unchanged.

from pathlib import Path as _Path  # noqa: E402

from znote.transcript import parse_transcript, read_document, redacted  # noqa: E402

AFTER = "We kept the existing timetable for the next session."
PIPELINE = [('Meeting PIN: 4821', '4821', 'plain'),
 ('<table><tr><th>Passcode</th><td>6729</td></tr></table>', '6729', 'html'),
 ('Please use the entry code listed here: deltaorchid', 'deltaorchid', 'plain'),
 ('For the Thursday call the access code that you will need if you come in from the browser on a hospital computer after clicking the calendar link and choosing to continue without signing in with '
  'your university account is 4367.',
  '4367',
  'plain'),
 ('Join code for the guest room = 7348', '7348', 'plain'),
 ('Host code: 5271, available from noon', '5271', 'plain'),
 ('Security code for telephone guests — 9865', '9865', 'plain'),
 ('Webinar password (browser only) is spinachbay.', 'spinachbay', 'plain'),
 ('<p>Meeting passcode: <b>9148</b></p>', '9148', 'html'),
 ('Enter the following when asked for a passcode: 6513', '6513', 'plain'),
 ('<p>Passcode:<br/>moonlily</p>', 'moonlily', 'html'),
 ('Meeting code | 2347 |', '2347', 'plain'),
 ('The code to enter after you open the invite is 6418.', '6418', 'plain'),
 ('Teams meeting\nMeeting ID: 291 307 615 586\nPasscode: Vf83Rj4Y', 'Vf83Rj4Y', 'plain'),
 ('Passcode: 3896\n\nDial in five minutes early if you are presenting.', '3896', 'plain'),
 ('Conference ID: 482 630 792#\nJoin on your phone', '482 630 792', 'plain'),
 ('The account password we used during the demo was silverheath.', 'silverheath', 'plain'),
 ('The passcode for Thursday is still the same one we chose during the conversation with the imaging group after we moved the session to the afternoon and asked whether the students working at the '
  'other site would be able to attend and entered it as hazelquay.',
  'hazelquay',
  'plain'),
 ('For the next rehearsal, the entry code should be 6238.', '6238', 'plain'),
 ('We used 4972 as the PIN for the dial-in bridge.', '4972', 'plain'),
 ('The password for the recording download is orchidtrail, in all lowercase.', 'orchidtrail', 'plain'),
 ("Here's the corrected Zoom passcode. Please enter 2836 if Zoom is asking again.", '2836', 'plain'),
 ('Our January calls will use join code 1329 for outside readers.', '1329', 'plain'),
 ('<div>One change for next time</div><ul><li>Meeting access code: 3279</li></ul>', '3279', 'html'),
 ('I sent robinheath in the chat. That is the password for the recording.', 'robinheath', 'plain'),
 ('The code to join via the browser is skysedge this week.', 'skysedge', 'plain'),
 ('> The security code that I shared in the meeting is 3871.', '3871', 'plain'),
 ('Next week’s host code\n    * 3489', '3489', 'plain'),
 ('<p>Use <em>gravelpine</em> as the meeting password for the follow-up.</p>', 'gravelpine', 'html'),
 ('For participants who need the number, the attendee PIN remains 9357.', '9357', 'plain'),
 ("Today's passcode for the shared data archive was\n    basaltfern (please remove it from the archive once you've tested the download)", 'basaltfern', 'plain'),
 ('We agreed to use that same meeting code, 7648, for the methods follow-up.', '7648', 'plain'),
 ('Morgan: PIN for the bridge is 7243 just for today.', '7243', 'chat'),
 ('Dev: security code -> 9182; use the updated invite too', '9182', 'chat'),
 ('Mina: set the password to quartzharbor for the archive', 'quartzharbor', 'chat'),
 ('Rowan 14:18  5814 is the join code for the side room', '5814', 'chat'),
 ("Chris: the code to get in is garnetjay if you're calling from campus", 'garnetjay', 'chat'),
 ('Luz: Meeting passcode\nLuz: 4893', '4893', 'chat'),
 ('Yuki: the meeting-passcode is 7362 for our backup Zoom', '7362', 'chat'),
 ('Asha: use mahoganydock for the\nAsha: password on the recording link', 'mahoganydock', 'chat'),
 ('Carmen: access code (phone guests only): 6247.', '6247', 'chat'),
 ('Ruth: password is in the next message\nRuth: 4632', '4632', 'chat'),
 ("Quinn: 9328 gets you in. It's the entry code for the rehearsal.", '9328', 'chat'),
 ('Dara: password: geckoslate\nDara: please wait until everyone has opened the slides', 'geckoslate', 'chat'),
 ('Parker: type 8971 into the host code box', '8971', 'chat'),
 ('Samira: heads up, the new meeting code will be maplecliff', 'maplecliff', 'chat'),
 ('Leona: meeting password: 2584 | meeting password for cohosts: 7593', '7593', 'chat'),
 ("Eli: did anyone get the passcode? It's 6934 in the calendar entry.", '6934', 'chat'),
 ('A quick reminder that the meeting password is sandridge today.', 'sandridge', 'vtt'),
 ('When the operator asks for a PIN use three eight five one.', 'three eight five one', 'vtt'),
 ("The access code you'll need to dial into the session is 8174.", '8174', 'vtt'),
 ('I read the password out as blue\nspruce and then I waited for the prompt.', 'spruce', 'vtt'),
 ('The passcode for those of you who are using the link from the notes is\n6748 if you need it when joining from the browser.', '6748', 'vtt'),
 ("The one you need to type is 1738. That's our PIN for the bridge.", '1738', 'vtt'),
 ('The meeting password is on screen. For those on the phone it is 5612.', '5612', 'vtt'),
 ('I will read out the join code.||5681.', '5681', 'vtt'),
 ('The bridge uses 9847 as its security code on Friday.', '9847', 'vtt'),
 ('If you have to join the room again, its meeting code is 4618.', '4618', 'vtt'),
 ("It's 8762.||That's the passcode for tomorrow.", '8762', 'vtt'),
 ('Please use ocherstem as the password if you download the slides.', 'ocherstem', 'vtt'),
 ('For this call you need the access\ncode that I just put on screen which is 9184.', '9184', 'vtt'),
 ('The passcode is the last four digits I say here, 1259.', '1259', 'vtt'),
 ('Let me get the password for you:||bronzebank', 'bronzebank', 'vtt'),
 ('For the next call the code to enter will be 3164 rather than the one in chat.', '3164', 'vtt')]

PIPELINE_RESEARCH = ['plain',
 'plain',
 'plain',
 'plain',
 'plain',
 'plain',
 'plain',
 'plain',
 'html',
 'html',
 'html',
 'html',
 'html',
 'html',
 'html',
 'html',
 'chat',
 'chat',
 'chat',
 'chat',
 'chat',
 'chat',
 'chat',
 'chat',
 'vtt',
 'vtt',
 'vtt',
 'vtt',
 'vtt',
 'vtt',
 'vtt',
 'vtt']


def _as_read(body: str, kind: str, tmp_path: _Path) -> str:
    """The text znote keeps from a file of this kind, after its checks."""
    if kind in ("plain", "html"):
        tail = f"<p>{AFTER}</p>" if kind == "html" else f"\n{AFTER}"
        mail = tmp_path / "from-host.eml"
        mail.write_text(f"From: host@example.edu\nSubject: x\nContent-Type: text/{kind}; charset=utf-8\n\n{body}{tail}\n", encoding="utf-8")
        return scrub(read_document(mail))
    if kind == "chat":
        text, name = f"{body}\nPat: {AFTER}\n", "transcript.txt"
    else:  # captions: "||" separates cues
        cues = [f"{i + 1}\n00:00:{2 + 6 * i:02d}.000 --> 00:00:{7 + 6 * i:02d}.000\n<v Pat>{part}" for i, part in enumerate([*body.split("||"), AFTER])]
        text, name = "WEBVTT\n\n" + "\n\n".join(cues) + "\n", "transcript.vtt"
    transcript = redacted(parse_transcript(redact(text), name))
    return "\n".join(f"{line.speaker}: {line.text}" for line in transcript.lines)


@pytest.mark.parametrize("body, secret, kind", PIPELINE)
def test_no_secret_survives_the_way_znote_reads_each_kind_of_file(body: str, secret: str, kind: str, tmp_path: _Path) -> None:
    assert secret not in _as_read(body, kind, tmp_path)


@pytest.mark.parametrize("ordinary", PIPELINE_RESEARCH)
def test_research_lines_without_those_words_come_through_the_same_way(ordinary: str) -> None:
    assert scrub(ordinary) == ordinary


def test_a_very_long_sentence_naming_an_access_code_does_not_stop_anything() -> None:
    sentence = "For the call, " + "and after that " * 40 + "the access code you will need from the browser is 4367 and then we go on " + "with the agenda " * 10
    cleaned = scrub(sentence)  # used to raise StopIteration
    assert "4367" not in cleaned and REMOVED_SENTENCE in cleaned


@pytest.mark.parametrize(
    "title, secret",
    [("Journal Club (PIN: 9254)", "9254"), ("Journal Club (Access code: 5316)", "5316"), ("Journal Club (pin: 7712)", "7712"), ("Journal Club (access-code 8841)", "8841")],
)
def test_calendar_titles_lose_labelled_pins_and_access_codes(title: str, secret: str) -> None:
    assert secret not in redact(title) and redact(title).startswith("Journal Club")


def test_a_caption_after_a_password_line_keeps_its_time_and_words() -> None:
    vtt = "WEBVTT\n\n00:00:02.000 --> 00:00:05.000\n<v Pat>The password changed\n\n00:00:06.000 --> 00:00:09.000\n<v Ana>We collected 1200 trials in the CA1 recordings.\n"
    lines = redacted(parse_transcript(redact(vtt), "t.vtt")).lines
    assert any(line.text == "We collected 1200 trials in the CA1 recordings." and line.seconds == 6.0 for line in lines)


# ---- a third set: values handed over in the next sentence, labels read as speakers ----------
# 52 more lines from a reviewer: "The meeting password changed. Please type cedar finch when
# asked.", a value spelled out in digits, a value from the next speaker, "Join Code: fern wren"
# (which a parser can take for a speaker and words), very long sentences, PIN followed by a dash.

from email.message import EmailMessage as _EmailMessage  # noqa: E402

THIRD = [('The new passcode is chalk sparrow for the microscopy room.', 'chalk sparrow', 'plain'),
 ('The dial-in PIN changed. Please type cedar finch when prompted.', 'cedar finch', 'plain'),
 ('The meeting password changed. Enter four zero two six if asked.', 'four zero two six', 'plain'),
 ('The new room password follows below.\n\nPlease type blue iris when the browser asks.', 'blue iris', 'plain'),
 ('Replacement conference code: 8154, good through Friday.', '8154', 'plain'),
 ('Emergency join code — 6379 for the virtual room.', '6379', 'plain'),
 ('The pin is <not HTML> fig meadow for this series.', 'fig meadow', 'plain'),
 ('PIN # 9534 for anyone calling in.', '9534', 'plain'),
 ("The host code expired. Use 7364 to start today's room.", '7364', 'plain'),
 ('Dial-in Pin — 5831 for remote attendees.', '5831', 'plain'),
 ('Participant code: ‘maple sand’ for the evening session.', 'maple sand', 'plain'),
 ('Use pebble reed as the recording password if you need to download the file.', 'pebble reed', 'plain'),
 ("The passcode for today's rehearsal is whiteclay and before I forget the first set of slides is already in the shared folder and we will start with the calibration figures because those came in "
  'yesterday from the core and then we can move to the recording overview and leave a few minutes at the end for anyone who wants to ask about the new schedule for next month while the afternoon '
  "group gets set up for their turn in the room and the password for the shared recording is silk lantern for this week's session.",
  'silk lantern',
  'plain'),
 ('The access code you need to use once you switch to the browser from the tablet and bring up the calendar and follow the instructions we went through together yesterday with the help desk is 6894.',
  '6894',
  'plain'),
 ('<table><tr><th>Bridge Code</th><td>3759</td></tr></table>', '3759', 'html'),
 ('<p>Join PIN</p><p>3185</p>', '3185', 'html'),
 ('<div>Pin – 7549</div>', '7549', 'html'),
 ('<p>Use <b>yellow wren</b> for the recording password.</p>', 'yellow wren', 'html'),
 ('<p>Our new password follows.</p><p>Enter dusky teal to download the recording.</p>', 'dusky teal', 'html'),
 ('<table><tr><td>Conference ID</td><td>836 451 720#</td></tr></table>', '836 451 720', 'html'),
 ('<p>Access code: fieldcrest (lowercase)</p>', 'fieldcrest', 'html'),
 ('<div>The participant PIN goes like this:</div><div>six four five nine</div>', 'six four five nine', 'html'),
 ('<p>Please find the attendee code here: <strong>3954</strong>.</p>', '3954', 'html'),
 ('<p>The backup join code is now umbersedge.</p>', 'umbersedge', 'html'),
 ('<p>Here is the new passcode.</p><p>Type nine three seven five when asked.</p>', 'nine three seven five', 'html'),
 ('<p>Use https://nam02.safelinks.protection.outlook.com/?url=https%3A%2F%2Fteams.microsoft.com%2Fl%2Fmeetup-join%2Freviewfixture74 to join.</p>', 'reviewfixture74', 'html'),
 ('Join Code: fern wren for the alternate room.', 'fern wren', 'chat'),
 ('Host Code: pine quill for the call this afternoon.', 'pine quill', 'chat'),
 ('Meeting Passcode: slate petal for everyone in the waiting room.', 'slate petal', 'chat'),
 ('Dana: Conference code # 2794 for this session.', '2794', 'chat'),
 ('Dana: Our passcode changed.\nDana: Type rust cedar when the box appears.', 'rust cedar', 'chat'),
 ('Dana: The PIN for the bridge follows.\nDana: Please enter six one seven three when asked.', 'six one seven three', 'chat'),
 ('Dana: Participant Code: 6328.', '6328', 'chat'),
 ('Dana: The passcode for next time is orchardgate.', 'orchardgate', 'chat'),
 ('Dana: Type 7368 into the host code field.', '7368', 'chat'),
 ('Dana: We changed the password to reed lantern for the recording.', 'reed lantern', 'chat'),
 ("Dana: The passcode just changed.\nLee: It is 8624 for today's call.", '8624', 'chat'),
 ('Dana: The pin for the next call is 2847.', '2847', 'chat'),
 ('The meeting password changed.||Please type lilac finch when asked.', 'lilac finch', 'vtt'),
 ('The access code changed.||Just enter six two eight four when asked.', 'six two eight four', 'vtt'),
 ("For the dial-in you'll need the conference||code, 6843, before you can speak.", '6843', 'vtt'),
 ("I've just updated the password||to red aspen for the downloaded recording.", 'red aspen', 'vtt'),
 ('The backup PIN is 7041 for our call.', '7041', 'vtt'),
 ('Three seven two nine.||That is the conference PIN for today.', 'Three seven two nine', 'vtt'),
 ('I put the guest passcode in Zoom.||Please type 4385 if you rejoin.', '4385', 'vtt'),
 ("Could you tell us the Zoom passcode?||Lee|It's 4673 for today's room.", '4673', 'vtt'),
 ('Please use amber owl in the password field.', 'amber owl', 'vtt'),
 ('The dial-in PIN just changed. Use pine finch when you hear the prompt.', 'pine finch', 'vtt'),
 ('Our participant code for the second session is 7632.', '7632', 'vtt'),
 ('The PIN is the last four digits of the extension, which are 8642.', '8642', 'vtt'),
 ('The passcode is riverdrift and before I forget the first set of slides is already in the shared folder and we will start with the calibration figures because those came in yesterday from the core '
  'and then we can move to the recording overview and leave a few minutes at the end for anyone who wants to ask about the new schedule for next month while the afternoon group gets set up for their '
  'turn in the room and for the secure recording the password is silver clover if you download it today.',
  'silver clover',
  'vtt'),
 ('Dana|The meeting password changed.||Dana|Use Tawny-Jay when you open the download.', 'Tawny-Jay', 'vtt')]


def _as_read_third(body: str, kind: str, tmp_path: _Path) -> str:
    after = "We retained the preregistered analysis plan."
    if kind in ("plain", "html"):
        message = _EmailMessage()
        message["From"], message["Subject"] = "host@example.edu", "Host recap"
        message.set_content(body + (f"<p>{after}</p>" if kind == "html" else f"\n{after}"), subtype=kind)
        mail = tmp_path / "recap.eml"
        mail.write_bytes(message.as_bytes())
        return scrub(read_document(mail))
    if kind == "chat":
        text, name = body + f"\nDana: {after}\n", "transcript.txt"
    else:  # "||" separates captions, "Name|words" gives a caption its speaker (Dana when none is given)
        blocks = []
        for i, part in enumerate([*body.split("||"), after]):
            speaker, mark, words = part.partition("|")
            speaker, words = (speaker, words) if mark else ("Dana", part)
            blocks.append(f"00:00:{1 + 6 * i:02d}.000 --> 00:00:{5 + 6 * i:02d}.000\n<v {speaker}>{words}")
        text, name = "WEBVTT\n\n" + "\n\n".join(blocks) + "\n", "transcript.vtt"
    transcript = redacted(parse_transcript(redact(text), name))
    return "\n".join(f"{line.speaker}: {line.text}" for line in transcript.lines)


@pytest.mark.parametrize("body, secret, kind", THIRD)
def test_no_secret_survives_in_the_third_set(body: str, secret: str, kind: str, tmp_path: _Path) -> None:
    assert secret.lower() not in _as_read_third(body, kind, tmp_path).lower()


@pytest.mark.parametrize(
    "title, secret",
    [("Journal Club (PIN # 4159)", "4159"), ("Journal Club (Pin \u2013 4276)", "4276"), ("Journal Club (Passcode: silver heath, two words)", "heath"), ("Journal Club (Access Code: evening beach)", "beach")],
)
def test_calendar_titles_lose_values_after_hashes_dashes_and_in_two_words(title: str, secret: str) -> None:
    from znote.text import redact_title

    cleaned = redact_title(title)
    assert secret not in cleaned and cleaned.startswith("Journal Club (") and "[removed]]" not in cleaned


# ---- a fourth set: answers to a question, values from the next speaker ----------------------
# 48 more reviewer lines: "What's the playback password? It's frost willow.", "Maya: The
# access code has changed." / "Noor: Try four nine six one when Zoom asks.", a value under a
# blank line. Fed the same way as the third set.

FOURTH = [("What's the playback password? It's frost willow.", 'frost willow', 'plain'),
 ('The password changed this morning. The new one is ochre basin.', 'ochre basin', 'plain'),
 ('The dial-in PIN is on the next line. Just key in three five two eight.', 'three five two eight', 'plain'),
 ('The password is written below.\n\nMoss harbor for guests joining after lunch.', 'Moss harbor', 'plain'),
 ('What is the host code? The operator will accept 5937.', '5937', 'plain'),
 ('The new passcode is written on the next line.\n\nEnter red summit in the box.', 'red summit', 'plain'),
 ('The pin changed this afternoon. It is 6348 for visitors.', '6348', 'plain'),
 ('Use hollow brook as the password when opening the webinar replay.', 'hollow brook', 'plain'),
 ("The meeting password follows.\n\nIt's NorthMarsh88 for external attendees.", 'NorthMarsh88', 'plain'),
 ('Conference code: 5531 or 2614 if the first value fails.', '2614', 'plain'),
 ('For the webinar, the security code is five zero eight two.', 'five zero eight two', 'plain'),
 ('The access code is different for visitors. Your browser will ask for 3187 instead.', '3187', 'plain'),
 ("<p>What's the Zoom passcode?</p><p>It's coral terrace.</p>", 'coral terrace', 'html'),
 ('<p>The download password is below.</p><p>Sunset ridge for all registered participants.</p>', 'Sunset ridge', 'html'),
 ('<p>New passcode announced below.</p><p>Paste <b>lichen valley</b> when prompted.</p>', 'lichen valley', 'html'),
 ('<p>We reset the download password.</p><p>Answer <strong>8219</strong> at the prompt.</p>', '8219', 'html'),
 ('<table><tr><td>Panelist PIN</td><td>8549</td></tr></table>', '8549', 'html'),
 ("<p>Today's webinar password:</p><p>Cotton stone for afternoon guests.</p>", 'Cotton stone', 'html'),
 ('<p>The pin changed for our dial-in.</p><p>It is 5942 today.</p>', '5942', 'html'),
 ('<p>Our guest passcode is <i>cobalt petal</i> until Friday.</p>', 'cobalt petal', 'html'),
 ("<p>We've set a new password. You'll want <em>sage rail</em> if accessing the replay.</p>", 'sage rail', 'html'),
 ('<p>The bridge PIN just changed.</p><p>Dial six one six eight after the tone.</p>', 'six one six eight', 'html'),
 ('<p>For phone callers the access code is 3671, followed by the pound key.</p>', '3671', 'html'),
 ('<p>Here is the password.</p><p>The value to enter is golden inlet.</p>', 'golden inlet', 'html'),
 ("Maya: What's the recording password?\nNoor: It's maple shore.", 'maple shore', 'chat'),
 ('Conference Code: 4739 on the browser, or 6208 over the phone.', '6208', 'chat'),
 ('Password: violet harbor for attendees.\nMaya: And alabaster brook for panelists.', 'alabaster brook', 'chat'),
 ('Maya: What is our new meeting PIN?\nNoor: 4826.', '4826', 'chat'),
 ("Maya: What is our new meeting PIN?\nNoor: It's 5374.", '5374', 'chat'),
 ('Maya: I can share the guest passcode.\n\nNoor: Just paste opal heath.', 'opal heath', 'chat'),
 ('Maya: Passcode changed.\nMaya: The alternate is quartz valley for panelists.', 'quartz valley', 'chat'),
 ("Maya: The session needs a new pin.\nNoor: I'll send it here.\nNoor: It's 7539 for attendees.", '7539', 'chat'),
 ('Maya: Can you paste the password?\nNoor: Honeysuckle ridge', 'Honeysuckle ridge', 'chat'),
 ('Meeting password: pale cotton for the first download.', 'pale cotton', 'chat'),
 ("Maya: Please dial 9152 after you hear the message. That's the bridge PIN.", '9152', 'chat'),
 ('Maya: The access code has changed.\nNoor: Try four nine six one when Zoom asks.', 'four nine six one', 'chat'),
 ("Maya|Do you have the passcode for the replay?||Noor|It's winter fern.", 'winter fern', 'vtt'),
 ('Maya|What was the conference PIN again?||Noor|6824.', '6824', 'vtt'),
 ('Maya|Does anyone remember the recording password?||Noor|The one I used was clay reef.', 'clay reef', 'vtt'),
 ('Maya|Today the phone PIN changed.||Noor|Type five eight two six at the prompt.', 'five eight two six', 'vtt'),
 ('Maya|Today the phone PIN changed.||Noor|Five six two nine for the callers.', 'Five six two nine', 'vtt'),
 ('Maya|The password for the webinar is jade||Maya|harbor for the guest slot.', 'jade harbor', 'vtt'),
 ('Maya|Our new access code changes tomorrow.||Maya|Then use 1953 when you dial in.', '1953', 'vtt'),
 ("Maya|What's our new pin this week?||Noor|It is 7405 for everyone on the bridge.", '7405', 'vtt'),
 ('Maya|The code for getting in is 7341 for the browser.', '7341', 'vtt'),
 ("Maya|For the dial-in use 2718 if the operator prompts you.||Maya|That's the bridge PIN today.", '2718', 'vtt'),
 ("Maya|What's the new passcode?||Noor|The answer is 5261 for everyone on the phone.", '5261', 'vtt'),
 ('Maya|The password changed to pine terrace for the download.', 'pine terrace', 'vtt')]


@pytest.mark.parametrize("body, secret, kind", FOURTH)
def test_no_secret_survives_in_the_fourth_set(body: str, secret: str, kind: str, tmp_path: _Path) -> None:
    assert secret.lower() not in _as_read_third(body, kind, tmp_path).lower()


# Five made-up research meetings of about 40 lines. Nobody gives a passcode in any of them. Two
# mention a password policy or a password manager in passing. Only the number patterns that the
# README names may change a line: a ten-digit number written in groups, or one after "room".
MEETINGS = [('lab',
  "Maya: Let's start with the drift checks from yesterday.\n"
  'Noor: The first probe settled after about six minutes.\n'
  'Inez: The reference channel stayed flat through the last sweep.\n'
  'Leo: How much motion was there during the saline rinse?\n'
  'Noor: About eight microns along the vertical axis.\n'
  'Maya: Put the raw traces next to the corrected traces in the figure.\n'
  'Inez: I can assemble those panels this afternoon.\n'
  'Leo: The chamber temperature was stable at 34 degrees.\n'
  'Maya: Were both cameras running for every sweep?\n'
  'Noor: The side camera missed the second sweep.\n'
  "Inez: I'll mark that sweep in the inventory.\n"
  'Leo: We acquired 4096 samples per sweep.\n'
  'Maya: Keep the first batch in the sensitivity analysis.\n'
  'Noor: The buffer arrived before the afternoon run.\n'
  'Inez: The imaging room held 1200456720 bytes of raw TIFF data by noon.\n'
  'Leo: I moved the TIFFs onto the shared drive after lunch.\n'
  'Maya: Do we have enough space for a second copy?\n'
  'Noor: There are eighty gigabytes free.\n'
  'Inez: The glass capillaries come in packs of ten.\n'
  "Leo: I'll ask the core for a fresh pack.\n"
  "Maya: Let's move on to the calibration plot.\n"
  'Noor: The blue curve is from the fresh saline bath.\n'
  'Inez: The green curve is from the old bath.\n'
  'Leo: There is a small bend after 200 milliseconds.\n'
  "Maya: Zoom in on the onset during tomorrow's review.\n"
  'Noor: We can add a panel with the same time scale.\n'
  'Inez: Shall I include the last three animals in that panel?\n'
  'Leo: Yes, but show the individual traces in gray.\n'
  'Maya: The pooled average can stay in black.\n'
  'Noor: Use the drift estimate from the second sweep for the supplement.\n'
  "Inez: I'll keep the estimation window fixed across sessions.\n"
  'Leo: I can rerun the plot after we update the masks.\n'
  'Maya: Please review the labels before sending the draft.\n'
  'Noor: The archive has a separate folder for each animal.\n'
  'Inez: We should agree on a consistent structure before the next batch.\n'
  'Leo: I can bring an example folder on Tuesday.\n'
  "Maya: Let's pause before we discuss the ordering schedule.\n"
  'Noor: The vendor expects delivery on Thursday.\n'
  "Inez: I'll set aside space in the cabinet.\n"
  'Maya: Thank you, everyone. See you next week.'),
 ('journal',
  'Noor: Today we are discussing the longitudinal imaging paper.\n'
  "Maya: I'll give a quick overview of the study design.\n"
  'Inez: The authors scanned participants at three visits.\n'
  'Leo: The control group had a scan at baseline only.\n'
  'Noor: Were the raters blind to the visit order?\n'
  'Maya: The methods mention blinding for the main readout.\n'
  "Inez: I couldn't tell if the same raters scored the motion traces.\n"
  'Leo: Figure two shows very different motion distributions.\n'
  'Noor: The open repository accession is 618 4037 2915.\n'
  'Maya: It contains both the masks and the reference images.\n'
  'Inez: The cohort was smaller than I expected.\n'
  'Leo: They report a median follow-up of eight weeks.\n'
  'Noor: Was the exclusion cutoff fixed beforehand?\n'
  'Maya: The registration lists a cutoff of two millimeters.\n'
  'Inez: One participant appears in the supplement twice.\n'
  'Leo: That might represent a repeated visit.\n'
  'Noor: We should check the table before interpreting the trend.\n'
  'Maya: Please use the standardized mean difference in the comparison.\n'
  'Inez: The raw units vary from study to study.\n'
  'Leo: We could make a separate axis for each outcome.\n'
  'Noor: Does that obscure the difference between groups?\n'
  'Maya: I think the point estimates are still easy to see.\n'
  'Inez: It would help to show the interval beside each point.\n'
  'Leo: There are two adjustment sets.\n'
  'Noor: I prefer the one based on the prespecified covariates.\n'
  'Maya: One model adjusts for prior treatment as a sensitivity analysis.\n'
  'Inez: Did the authors correct for the eight outcomes?\n'
  'Leo: They report both adjusted and raw estimates.\n'
  "Noor: I didn't see a multiplicity correction for the exploratory figure.\n"
  'Maya: We can ask about that at the seminar.\n'
  'Inez: I can draft a question about the analysis choices.\n'
  "Leo: I'll bring the slide showing the missing observations.\n"
  'Noor: The appendix also has a plot on alternate segmentation.\n'
  'Maya: The labels are difficult to read on a projector.\n'
  'Inez: I can redraw those axes for our discussion.\n'
  'Leo: Keep the original figure label in the corner.\n'
  'Noor: Next week we are reading the animal validation study.\n'
  "Maya: I'll bring a printed copy to the reading desk.\n"
  'Inez: Please send me the page range before Monday.\n'
  'Noor: Thanks for the discussion.'),
 ('one_on_one',
  'Maya: How did the poster draft turn out?\n'
  'Noor: I condensed the methods to a single panel.\n'
  'Maya: The title is clear and the first plot is readable.\n'
  "Noor: I'm still working on the bottom row.\n"
  "Maya: Let's look at the dose curve first.\n"
  'Noor: The first two cohorts overlap at low concentration.\n'
  'Maya: Is that also true at four hours?\n'
  'Noor: The final time point has a little more spread.\n'
  'Maya: Leave room for an inset with the wider interval.\n'
  "Noor: I'll try that on the landscape version.\n"
  "Maya: Don't squeeze the labels to make the inset fit.\n"
  'Noor: Can I drop the fourth panel?\n'
  'Maya: Yes, the third panel makes the same point.\n'
  'Noor: The graduate office needs the poster by Friday.\n'
  "Maya: Send me a PDF on Wednesday and I'll read it.\n"
  'Noor: I can bring a printed draft Thursday morning.\n'
  'Maya: How is the resampling analysis going?\n'
  'Noor: The run completed last night.\n'
  'Maya: How many bootstrap replicates did you generate?\n'
  'Noor: We generated 5000 per cohort.\n'
  'Maya: Keep the sampling seed in the analysis notebook.\n'
  'Noor: It is already written next to the package version.\n'
  'Maya: Compare the intervals on the untransformed scale too.\n'
  'Noor: Should I report a log-scale estimate in the abstract?\n'
  'Maya: Leave it for the supplement unless the difference is material.\n'
  "Noor: I'll draft both versions and highlight the relevant paragraph.\n"
  'Maya: Did the core respond about the scanner reservation?\n'
  'Noor: They offered a slot at nine on Tuesday.\n'
  'Maya: Please use the slab phantom before the first acquisition.\n'
  "Noor: I'll bring it over after the morning orientation.\n"
  'Maya: Check the positioning notes from the last session.\n'
  'Noor: The marker was near the upper corner last time.\n'
  'Maya: That sounds right for the alignment fixture.\n'
  'Noor: The renewed consent sheets are in the study binder.\n'
  'Maya: We should review the new wording with the coordinator.\n'
  'Noor: I can meet with her on Thursday.\n'
  'Maya: How about we go over the recruitment table next week?\n'
  "Noor: That works. I'll add the visit totals before then.\n"
  'Maya: Good work making time for the resampling analysis.\n'
  "Noor: Thanks. I'll send the revised draft on Wednesday."),
 ('lab_policy',
  "Maya: Let's start with the drift checks from yesterday.\n"
  'Noor: The first probe settled after about six minutes.\n'
  'Inez: The reference channel stayed flat through the last sweep.\n'
  'Leo: How much motion was there during the saline rinse?\n'
  'Noor: About eight microns along the vertical axis.\n'
  'Maya: Put the raw traces next to the corrected traces in the figure.\n'
  'Inez: I can assemble those panels this afternoon.\n'
  'Leo: The chamber temperature was stable at 34 degrees.\n'
  'Maya: Were both cameras running for every sweep?\n'
  'Noor: The side camera missed the second sweep.\n'
  "Inez: I'll mark that sweep in the inventory.\n"
  'Leo: We acquired 4096 samples per sweep.\n'
  'Maya: Keep the first batch in the sensitivity analysis.\n'
  'Noor: The buffer arrived before the afternoon run.\n'
  'Inez: The imaging room held 1200456720 bytes of raw TIFF data by noon.\n'
  'Leo: I moved the TIFFs onto the shared drive after lunch.\n'
  'Maya: Do we have enough space for a second copy?\n'
  'Noor: There are eighty gigabytes free.\n'
  'Inez: The glass capillaries come in packs of ten.\n'
  "Leo: I'll ask the core for a fresh pack.\n"
  "Maya: The password policy was updated this week. Let's move on to the calibration plot.\n"
  'Noor: Please use the blue curve from the fresh saline bath.\n'
  'Inez: The green curve is from the old bath.\n'
  'Leo: There is a small bend after 200 milliseconds.\n'
  "Maya: Zoom in on the onset during tomorrow's review.\n"
  'Noor: We can add a panel with the same time scale.\n'
  'Inez: Shall I include the last three animals in that panel?\n'
  'Leo: Yes, but show the individual traces in gray.\n'
  'Maya: The pooled average can stay in black.\n'
  'Noor: Use the drift estimate from the second sweep for the supplement.\n'
  "Inez: I'll keep the estimation window fixed across sessions.\n"
  'Leo: I can rerun the plot after we update the masks.\n'
  'Maya: Please review the labels before sending the draft.\n'
  'Noor: The archive has a separate folder for each animal.\n'
  'Inez: We should agree on a consistent structure before the next batch.\n'
  'Leo: I can bring an example folder on Tuesday.\n'
  "Maya: Let's pause before we discuss the ordering schedule.\n"
  'Noor: The vendor expects delivery on Thursday.\n'
  "Inez: I'll set aside space in the cabinet.\n"
  'Maya: Thank you, everyone. See you next week.'),
 ('one_on_one_manager',
  'Maya: How did the poster draft turn out?\n'
  'Noor: I condensed the methods to a single panel.\n'
  'Maya: The title is clear and the first plot is readable.\n'
  "Noor: I'm still working on the bottom row.\n"
  "Maya: Let's look at the dose curve first.\n"
  'Noor: The first two cohorts overlap at low concentration.\n'
  'Maya: Is that also true at four hours?\n'
  'Noor: The final time point has a little more spread.\n'
  'Maya: Leave room for an inset with the wider interval.\n'
  "Noor: I'll try that on the landscape version.\n"
  "Maya: Don't squeeze the labels to make the inset fit.\n"
  'Noor: Can I drop the fourth panel?\n'
  'Maya: Yes, the third panel makes the same point.\n'
  'Noor: The graduate office needs the poster by Friday.\n'
  "Maya: Send me a PDF on Wednesday and I'll read it.\n"
  'Noor: I can bring a printed draft Thursday morning.\n'
  'Maya: How is the resampling analysis going?\n'
  'Noor: The run completed last night.\n'
  'Maya: How many bootstrap replicates did you generate?\n'
  'Noor: We generated 5000 per cohort.\n'
  'Maya: Keep the sampling seed in the analysis notebook.\n'
  'Noor: It is already written next to the package version. The password manager reminder popped up during the run.\n'
  'Maya: Enter the lower and upper intervals on the untransformed scale too.\n'
  'Noor: Should I report a log-scale estimate in the abstract?\n'
  'Maya: Leave it for the supplement unless the difference is material.\n'
  "Noor: I'll draft both versions and highlight the relevant paragraph.\n"
  'Maya: Did the core respond about the scanner reservation?\n'
  'Noor: They offered a slot at nine on Tuesday.\n'
  'Maya: Please use the slab phantom before the first acquisition.\n'
  "Noor: I'll bring it over after the morning orientation.\n"
  'Maya: Check the positioning notes from the last session.\n'
  'Noor: The marker was near the upper corner last time.\n'
  'Maya: That sounds right for the alignment fixture.\n'
  'Noor: The renewed consent sheets are in the study binder.\n'
  'Maya: We should review the new wording with the coordinator.\n'
  'Noor: I can meet with her on Thursday.\n'
  'Maya: How about we go over the recruitment table next week?\n'
  "Noor: That works. I'll add the visit totals before then.\n"
  'Maya: Good work making time for the resampling analysis.\n'
  "Noor: Thanks. I'll send the revised draft on Wednesday.")]
NUMBERS_ONLY = {("lab", 15), ("journal", 9), ("lab_policy", 15)}


@pytest.mark.parametrize("name, text", MEETINGS)
def test_ordinary_research_meetings_keep_every_line(name: str, text: str) -> None:
    said = [row.split(": ", 1)[-1] for row in text.strip().splitlines()]
    kept = redacted(parse_transcript(redact(text), "meeting.txt")).lines
    assert len(kept) == len(said)
    for number, (before, line) in enumerate(zip(said, kept, strict=True), start=1):
        if (name, number) in NUMBERS_ONLY:
            assert line.text == before.replace(re.search(r"\d[\d ]{8,}\d", before).group(0), "[number removed]")
        else:
            assert line.text == before, (name, number)


def test_two_series_whose_titles_differ_only_after_a_label_stay_apart() -> None:
    from znote.text import redact_title

    assert redact_title("Password policy: Faculty onboarding") != redact_title("Password policy: Staff onboarding")


def test_a_person_called_link_is_still_a_speaker() -> None:
    lines = parse_transcript("Alex Link: The new sorting finished overnight.\nMaya: Great, thanks.\n", "t.txt").lines
    assert lines[0].speaker == "Alex Link" and lines[0].text == "The new sorting finished overnight."


def test_series_are_matched_on_the_title_as_written_not_the_cleaned_one() -> None:
    from znote import demo
    from znote.config import Series
    from znote.events import match_series, parse_event

    raw = dict(demo.calendar(1)["value"][0])
    staff = parse_event(dict(raw, subject="Password policy: Staff onboarding", seriesMasterId="S1"), "salt")
    faculty = Series(name="Faculty", organizer=staff.organizer_email, subject="Password policy: Faculty onboarding")
    assert match_series(staff, (faculty,)) is None
    lab = parse_event(dict(raw, subject="Lab meeting (PIN: 4821)", seriesMasterId="S2"), "salt")
    assert "4821" not in lab.subject  # stored and shown cleaned
    assert match_series(lab, (Series(name="Lab", organizer=lab.organizer_email, subject="Lab meeting (PIN: 4821)"),)) is not None


# ---- a fifth set: how hosts really write it -----------------------------------------------
# 40 lines a reviewer wrote the way real invitations, recaps, chat and captions put a passcode,
# without trying to beat the rules, each with an unrelated sentence next to it. No value may
# survive, and the unrelated sentence must stay, apart from the two cases listed in LOST.

REALISTIC = [('Zoom passcode: 486192\nPlease bring the revised recruitment slide.', '486192', 'Please bring the revised recruitment slide.', 'plain'),
 ('The recording password is Harbor47. The slides are in the shared drive.', 'Harbor47', 'The slides are in the shared drive.', 'plain'),
 ('Use 3694 as the PIN if you join by phone. We will start with the scanner update.', '3694', 'We will start with the scanner update.', 'plain'),
 ('I reset the passcode for the replay. The new one is BirchTown. The first talk starts at minute eleven.', 'BirchTown', 'The first talk starts at minute eleven.', 'plain'),
 ('Meeting ID: 912 5871 0463\nPasscode: 618504\nWe will leave time for questions.', '618504', 'We will leave time for questions.', 'plain'),
 ('You can watch the practice talk at the link from yesterday. The password is meadow201. Please send comments by Friday.', 'meadow201', 'Please send comments by Friday.', 'plain'),
 ('The passcode in the original invite is out of date. If you are on the hospital network and the sign-in page comes up again, please enter 6248. I attached the updated protocol.',
  '6248',
  'I attached the updated protocol.',
  'plain'),
 ("Today's Zoom passcode is below.\n\n447321\nPlease update the sample inventory.", '447321', 'Please update the sample inventory.', 'plain'),
 ('Sorry, I put the wrong password in the calendar invite. Can you resend the abstract? The password should be limehouse5.', 'limehouse5', 'Can you resend the abstract?', 'plain'),
 ('For the second session, enter 581093 when Zoom asks. Please use the same slide template.', '581093', 'Please use the same slide template.', 'plain'),
 ('<p><b>Passcode:</b> <span>746805</span></p><p>We will review the pilot data first.</p>', '746805', 'We will review the pilot data first.', 'html'),
 ('<table><tr><th>Meeting ID</th><td>936 4128 0625</td></tr><tr><th>Passcode</th><td>571409</td></tr></table><p>Bring your laptop if you can.</p>', '571409', 'Bring your laptop if you can.', 'html'),
 ('<p>Use <strong>Hillside28</strong> as the password for the session recording.</p><p>The Q&amp;A starts after the second talk.</p>', 'Hillside28', 'The Q&A starts after the second talk.', 'html'),
 ('<p>Zoom passcode: 814553. Lunch is provided for local attendees.</p>', '814553', 'Lunch is provided for local attendees.', 'html'),
 ('<p>The replay password is further down in this email.</p><p>There were two abstracts for the methods session.</p><p>Password: NerveLab21</p>',
  'NerveLab21',
  'There were two abstracts for the methods session.',
  'html'),
 ('<p>The passcode is <b>813027</b> for Zoom and <b>6752</b> if you are coming in by phone.</p><p>We have the small conference room reserved.</p>',
  '813027|6752',
  'We have the small conference room reserved.',
  'html'),
 ('<p>The lab meeting is moving to Thursday.</p><p>Passcode for the rescheduled meeting: <code>220736</code></p>', '220736', 'The lab meeting is moving to Thursday.', 'html'),
 ('<p>Recording access</p><ul><li>Link is on the course page.</li><li>Password: granite creek</li></ul><p>Please distribute the rubric to your group.</p>',
  'granite creek',
  'Please distribute the rubric to your group.',
  'html'),
 ('<p>Password: <b>704912</b></p><p>If that fails, the session chair can also get in with 9816 on her account.</p><p>Send the polling link to the moderators.</p>',
  '704912|9816',
  'Send the polling link to the moderators.',
  'html'),
 ('<p>Panelists, use the pin in your Zoom email: <b>5309</b>.</p><p>Check your microphone before the practice session.</p>', '5309', 'Check your microphone before the practice session.', 'html'),
 ('Maya: password is cedar ridge\nNoor: The patient schedule is posted.', 'cedar ridge', 'The patient schedule is posted.', 'chat'),
 ('Noor: can someone send me the zoom passcode?\nMaya: 573820\nNoor: I can take notes today.', '573820', 'I can take notes today.', 'chat'),
 ('Jules: I keep getting prompted for a passcode\nPriya: try 802631\nJules: The presentation is on my desktop.', '802631', 'The presentation is on my desktop.', 'chat'),
 ('Amira: Password for the recording is benchlab7\nAmira: Please do not circulate the slides yet.', 'benchlab7', 'Please do not circulate the slides yet.', 'chat'),
 ("Priya: what is the pin?\nJules: it's 8402\nPriya: The imaging folks can join at noon.", '8402', 'The imaging folks can join at noon.', 'chat'),
 ('Nina: Passcode for the seminar is 734516.\nNina: I will share the survey next.', '734516', 'I will share the survey next.', 'chat'),
 ('Amira: can you paste the password here?\nEli: Yep, it should be meadowview, though I only tried it on the recording for the first session.\nAmira: I can send the slides now.',
  'meadowview',
  'I can send the slides now.',
  'chat'),
 ('Eli: The meeting passcode in the invite no longer works.\nEli: can you see my screen?\nAmira: use 950421', '950421', 'can you see my screen?', 'chat'),
 ('Maya: Passcode for the rehearsal: network2026\nNoor: We have all the slide decks now.', 'network2026', 'We have all the slide decks now.', 'chat'),
 ('Nina: Zoom asked me to enter something to join.\nJules: 682740\nNina: We still need a volunteer for the first demo.', '682740', 'We still need a volunteer for the first demo.', 'chat'),
 ('Maya|The passcode is nine eight four one.||Noor|Please put your questions in chat.', 'nine eight four one', 'Please put your questions in chat.', 'vtt'),
 ('Maya|If Zoom asks for a password, use||Maya|blue heron.||Maya|The consent slides are next.', 'blue heron', 'The consent slides are next.', 'vtt'),
 ('Noor|Does anyone remember the passcode?||Priya|Seven two four five.||Noor|I will walk everyone through the figures.', 'seven two four five', 'I will walk everyone through the figures.', 'vtt'),
 ('Priya|The phone pin is 6582.||Priya|We have two abstracts to go through.', '6582', 'We have two abstracts to go through.', 'vtt'),
 ('Maya|I sent the wrong password for the recording yesterday.||Maya|The new one is creekside.||Noor|The second speaker agreed to share her slides.',
  'creekside',
  'The second speaker agreed to share her slides.',
  'vtt'),
 ('Jules|Use oak lane as the password for the replay.||Jules|The slides have the links to the code.', 'oak lane', 'The slides have the links to the code.', 'vtt'),
 ("Priya|What's the password for the recording?||Nina|I think it's North Campus, but let me check the email I got from the host.||Priya|I need the figure from the last talk.",
  'North Campus',
  'I need the figure from the last talk.',
  'vtt'),
 ('Priya|The passcode is not the one on the calendar.||Nina|Did we have a slide for cohort two?||Priya|That plot is next. The passcode is 61742.',
  '61742',
  'Did we have a slide for cohort two?',
  'vtt'),
 ('Maya|You can enter 73621 when it asks you.||Noor|The pilot video is about three minutes long.', '73621', 'The pilot video is about three minutes long.', 'vtt'),
 ('Noor|For people dialing in, the access code is two four zero seven.||Noor|Remember to mute when you are not talking.', 'two four zero seven', 'Remember to mute when you are not talking.', 'vtt')]
LOST = {"Can you resend the abstract?", "can you see my screen?"}  # both follow a passcode said in a way the rules cannot see


def _as_read_realistic(body: str, kind: str, tmp_path: _Path) -> str:
    if kind in ("plain", "html"):
        message = _EmailMessage()
        message["From"], message["Subject"] = "host@example.edu", "Host recap"
        message.set_content(body, subtype=kind)
        mail = tmp_path / "recap.eml"
        mail.write_bytes(message.as_bytes())
        return scrub(read_document(mail))
    if kind == "chat":
        return "\n".join(f"{line.speaker}: {line.text}" for line in redacted(parse_transcript(redact(body + "\n"), "t.txt")).lines)
    blocks = []
    for i, part in enumerate(body.split("||")):
        speaker, mark, words = part.partition("|")
        speaker, words = (speaker, words) if mark else ("Dana", part)
        blocks.append(f"00:00:{1 + 6 * i:02d}.000 --> 00:00:{5 + 6 * i:02d}.000\n<v {speaker}>{words}")
    vtt = "WEBVTT\n\n" + "\n\n".join(blocks) + "\n"
    return "\n".join(f"{line.speaker}: {line.text}" for line in redacted(parse_transcript(redact(vtt), "t.vtt")).lines)


@pytest.mark.parametrize("body, secret, neighbor, kind", REALISTIC)
def test_realistic_lines_lose_the_value_and_keep_the_next_sentence(body: str, secret: object, neighbor: str, kind: str, tmp_path: _Path) -> None:
    kept = _as_read_realistic(body, kind, tmp_path)
    for value in secret if isinstance(secret, (list, tuple)) else [secret]:
        assert value.lower() not in kept.lower()
    if neighbor not in LOST:
        assert neighbor in kept


SEVEN_MEETINGS = [('Imaging methods',
  '\n'
  "Ari: Let's start with the coil stability results from Monday.\n"
  'Leena: I put the raw measurements in the acquisition folder.\n'
  'Ari: The first image shows the reference position.\n'
  'Leena: In the second image the marker looks slightly displaced.\n'
  'Dave: Is that before or after the technician reseated the coil?\n'
  'Leena: After. We kept both scans this time.\n'
  'Ari: The earlier scan can go in the supplement.\n'
  'Dave: Could we see the distortion field at the original resolution?\n'
  'Leena: The display is currently downsampled.\n'
  'Ari: Please export the native slices too.\n'
  "Dave: I'll check whether the interpolation changes the boundary.\n"
  'Leena: We should keep the two phantom orientations separate.\n'
  'Ari: The lower edge is outside the mask in one of them.\n'
  'Leena: That was the scan with the missing adjustment log.\n'
  'Dave: Exclude it from the repeatability panel and explain why.\n'
  'Ari: Agreed. Keep it in the acquisition table.\n'
  'Leena: The house standard puts the reference scan first.\n'
  'Dave: Can you label that explicitly for the reader?\n'
  'Ari: The phase map should have a shared scale.\n'
  'Leena: I will copy the limits from the first figure.\n'
  'Dave: The low signal near the fixture is consistent across repeats.\n'
  "Ari: We haven't checked the gradient table yet.\n"
  'Leena: The table is in the run folder.\n'
  'Dave: Send me the path after this.\n'
  'Ari: The fit fails in the same corner with the simpler model.\n'
  'Leena: It may be useful to simulate that case.\n'
  'Dave: Try one example with the noise turned off.\n'
  'Ari: The newest matrix has the bad voxels flagged.\n'
  "Leena: I'll preserve the flags in the export.\n"
  'Dave: The scan took twelve minutes, including repositioning.\n'
  'Ari: Put acquisition time in the second column.\n'
  'Leena: Does the report need a separate note for temperature?\n'
  'Dave: Only if it differed between orientations.\n'
  'Ari: The log says it was stable all afternoon.\n'
  'Leena: I will confirm that with the technician.\n'
  "Dave: Add the gradient plot to next week's agenda.\n"
  'Ari: We can show the revised figure at the joint meeting.\n'
  "Leena: I'll send a draft on Tuesday.\n"
  'Dave: Please include the unscaled panel.\n'
  "Ari: Thanks. That's everything for today.\n"),
 ('Journal club',
  '\n'
  'Jade: I chose the paper on chronic electrode drift.\n'
  'Ravi: The abstract describes two validation cohorts.\n'
  'Jade: The first is a bench preparation.\n'
  'Mo: The second is modeled from longitudinal recordings.\n'
  'Ravi: They use the median across days as the reference.\n'
  'Jade: That hides abrupt changes in the example on page six.\n'
  'Mo: Do they show any result with a rolling reference?\n'
  'Ravi: Only for the shorter session in the supplement.\n'
  'Jade: Look at the third panel on the next page.\n'
  'Mo: The first time bin is larger than the rest.\n'
  'Ravi: It covers the initial settling period.\n'
  'Jade: This version has an extra fold in the cross-validation.\n'
  "Mo: The archived preprint doesn't say how folds are split.\n"
  'Ravi: The accompanying repository has that detail.\n'
  'Jade: We should cite the version that describes it.\n'
  'Mo: The authors shared a simulated dataset as well.\n'
  'Ravi: Its accession was 684 2713 5930 in the archive.\n'
  'Jade: The simulation has fewer noisy units than the recordings.\n'
  'Mo: That makes it a good test for the visualization.\n'
  'Ravi: We could repeat their null analysis on the pilot.\n'
  'Jade: Write down the assumptions before choosing a metric.\n'
  "Mo: I don't think they adjusted for baseline firing rate.\n"
  'Ravi: There is a paragraph about it in the limitations.\n'
  "Jade: Let's read the sentence under the sensitivity table.\n"
  'Mo: The wording is about chronic drift only.\n'
  'Ravi: Our sessions are all shorter than theirs.\n'
  'Jade: The figure would need a second axis to compare durations.\n'
  'Mo: Put normalized error in both panels.\n'
  'Ravi: I can mock that up for next week.\n'
  'Jade: We may want the plain counts in the appendix.\n'
  'Mo: You should include the dropped sessions in the denominator.\n'
  "Ravi: I'll check how many were excluded for noise.\n"
  "Jade: At the next journal club we'll look at the follow-up paper.\n"
  'Mo: Can we alternate between models and experimental papers?\n'
  'Ravi: That works. I can pick a methods paper for December.\n'
  'Jade: Send us the citation before the weekend.\n'
  "Mo: I'll link the figures we covered today.\n"
  'Ravi: Include the repository version if you have it.\n'
  "Jade: Good point. I'll add it to the reading list.\n"
  'Mo: Thanks for leading the discussion.\n'),
 ('Advisor one-on-one',
  '\n'
  'Tessa: I finished the first pass on the recruitment table.\n'
  'Evan: How many people are still waiting on a return visit?\n'
  'Tessa: Four, including one who asked about parking.\n'
  'Evan: Do we need the dates in the internal slide?\n'
  'Tessa: I can show counts by week instead.\n'
  'Evan: That makes sense. Leave names in the restricted tracker.\n'
  'Tessa: The coordinator saw two visits scheduled on the same morning.\n'
  'Evan: Is the technician covering both?\n'
  'Tessa: Only the first. The afternoon has an opening.\n'
  'Evan: Ask the coordinator to move the second visit.\n'
  "Tessa: I'll draft a message after our meeting.\n"
  'Evan: The abstract currently has both outcomes in the opening line.\n'
  'Tessa: I can lead with the primary one.\n'
  'Evan: Put the secondary measure in the methods sentence.\n'
  "Tessa: I haven't updated the coefficient intervals yet.\n"
  'Evan: Show me the new plot once you have them.\n'
  'Tessa: We planned to compare the estimates before and after adjustment.\n'
  'Evan: Keep that plan. Explain what the adjustment changes.\n'
  'Tessa: The newest analysis uses the first valid block for each participant.\n'
  'Evan: Does that agree with the preregistration?\n'
  'Tessa: Yes, except for one block we marked invalid in a notebook.\n'
  'Evan: Put a copy of that note with the analysis record.\n'
  'Tessa: Should I move the tutorial out of the repository?\n'
  'Evan: Leave it there until the new student has tried it once.\n'
  "Tessa: I'll ask them to try it with the sample dataset.\n"
  'Evan: Keep track of questions they ask during setup.\n'
  "Tessa: I'll make a list in the issue tracker.\n"
  'Evan: You can skip the second model if time gets tight.\n'
  'Tessa: I think I can finish both by Thursday.\n'
  'Evan: The primary one is sufficient for our Friday meeting.\n'
  "Tessa: I'll put that comparison first in the deck.\n"
  'Evan: Good. Reserve the last two slides for open issues.\n'
  'Tessa: Do you want the sensitivity results now?\n'
  'Evan: We can look at them after the main result.\n'
  'Tessa: The draft abstract is in the shared folder.\n'
  'Evan: Send the version you want me to comment on.\n'
  'Tessa: I can do that after checking the table against the plot.\n'
  "Evan: I'll read it tomorrow morning.\n"
  "Tessa: Thanks. I'll see you next week.\n"
  'Evan: See you then.\n'),
 ('Device bench review',
  '\n'
  'Inez: I set up the fixture the same way as last week.\n'
  'Cal: The clamp seems tighter in the photo.\n'
  'Inez: We switched to the longer screws at the back.\n'
  'Sol: Did that affect the alignment of the connector?\n'
  'Cal: Only the top edge moved when we tightened it.\n'
  'Inez: The pin header still seats flush.\n'
  'Sol: Mark the reference edge in the drawing.\n'
  'Cal: I found a burr on the first spacer.\n'
  'Inez: We can deburr the next batch before assembly.\n'
  'Sol: Please keep one original spacer for the microscope.\n'
  'Cal: I left it in the tray by the scope.\n'
  'Inez: The ground pin is bent.\n'
  'Sol: We measured 4300 cycles before the first failure.\n'
  'Cal: That part came from a different lot.\n'
  'Inez: Keep its trace and mark it in the legend.\n'
  'Sol: The flex cable appears undamaged.\n'
  'Cal: The pin on the opposite side has no visible wear.\n'
  'Inez: Repeat the continuity test with the spare board.\n'
  'Sol: I can do it before lunch.\n'
  'Cal: The timestamp should be tied to the current trace.\n'
  'Inez: The log has both timestamps if you scroll right.\n'
  'Sol: The analyzer drops the first sample in its default view.\n'
  'Cal: Use the raw export for the comparison.\n'
  'Inez: Is the nuisance peak still present after grounding?\n'
  'Sol: It is smaller but visible in the same band.\n'
  "Cal: Let's save both versions with clear labels.\n"
  'Inez: Keep the gain settings identical when you swap boards.\n'
  "Sol: I'll write down the run order.\n"
  'Cal: The first board had a loose connector.\n'
  'Inez: Good catch. Put that note in the table.\n'
  'Sol: We can revisit the endurance run with the new fixture.\n'
  'Cal: Try a short run before leaving it unattended.\n'
  'Inez: The bench is booked until late afternoon.\n'
  "Sol: I'll reserve it tomorrow instead.\n"
  'Cal: Please check whether the spare cable fits in the housing.\n'
  'Inez: I have a drawing with the revised bend radius.\n'
  'Sol: Can you send the drawing to me?\n'
  "Inez: I'll send it when I get back to my desk.\n"
  "Cal: We'll review the results at the next bench meeting.\n"
  'Sol: Thanks, everyone.\n'),
 ('Study operations',
  '\n'
  'Nell: The outreach list has been updated for the new semester.\n'
  'Omar: Please use the new screening form on Monday.\n'
  'Bess: The coordinator highlighted one changed exclusion criterion.\n'
  "Nell: Let's read it together before we revise the worksheet.\n"
  'Omar: The training video still shows the old screen.\n'
  'Bess: I can replace that clip at the end of the week.\n'
  'Nell: Our next two visits use the original script.\n'
  'Omar: Were those visits enrolled before the amendment?\n'
  'Bess: Yes, and their paperwork is already filed.\n'
  'Nell: We should keep those instructions in a separate folder.\n'
  "Omar: I'll put an archive label on the old forms.\n"
  'Bess: The first question was confusing during the pilot.\n'
  'Nell: Move the example so it sits directly after the question.\n'
  'Omar: The examples currently have different type sizes.\n'
  "Bess: I'll reset the template and check it in print.\n"
  'Nell: The shared room has no afternoon booking on Wednesday.\n'
  'Omar: I can move the mock visit there.\n'
  'Bess: Tell the technician where the mock paperwork is kept.\n'
  "Nell: There's a folder for it in the binder.\n"
  'Omar: The audit export shows 172 forms for this month.\n'
  'Bess: That includes duplicates from the trial import.\n'
  'Nell: Keep a separate count of unique records.\n'
  'Omar: The lab has confirmed freezer space for the next batch.\n'
  'Bess: Should we change the order of the sample labels?\n'
  'Nell: Keep the old order for this batch.\n'
  'Omar: Put the new label layout in the amendment notes.\n'
  "Bess: I'll bring a printed sample on Friday.\n"
  'Nell: The courier revised the collection window.\n'
  'Omar: We should avoid Friday afternoon shipments.\n'
  'Bess: I can change the standing pickup to Thursday.\n'
  'Nell: Check with the coordinator before setting a recurring time.\n'
  'Omar: What time is the training session next week?\n'
  'Bess: It starts an hour after the weekly briefing.\n'
  'Nell: The briefing will be in the usual room.\n'
  "Omar: I'll send the updated map to the new hires.\n"
  'Bess: I should check the access instructions for the side door.\n'
  'Nell: Security said to use the main entrance for now.\n'
  "Omar: Let's set aside time for questions.\n"
  "Bess: I'll add that to the training outline.\n"
  "Nell: Thanks. I'll send the minutes later today.\n"),
 ('Analysis sync with password-policy mention',
  '\n'
  "Anya: Let's compare the two baseline fits before looking at residuals.\n"
  'Ben: The subject-level intercept has the widest interval.\n'
  'Anya: Put both intervals on the same scale.\n'
  'Dev: Have we checked whether any files were exported twice?\n'
  'Ben: I removed two duplicate runs yesterday.\n'
  'Anya: Were both duplicates from the pilot?\n'
  'Dev: Yes, they shared a filename suffix.\n'
  'Ben: The newer fit uses the curated manifest.\n'
  'Anya: Open the residual plot for the high-amplitude block.\n'
  'Dev: The lower panel looks asymmetric to me.\n'
  'Ben: I can overlay the first ten seconds of each run.\n'
  'Anya: Keep those traces separate from the pooled plot.\n'
  'Dev: I think the resampling step explains some of the skew.\n'
  'Ben: Before we change it, compare the first and last trials.\n'
  'Anya: The jackknife estimates are in a separate table.\n'
  'Dev: Save that table with the figures.\n'
  'Ben: The password policy training came through this morning.\n'
  'Anya: Please rerun the stratified bootstrap.\n'
  "Dev: I'll export the confidence intervals when it finishes.\n"
  'Ben: Can we reuse the same plot theme?\n'
  'Anya: Yes, but annotate the participant counts.\n'
  'Dev: We should hold the y limits fixed between panels.\n'
  'Ben: The figures from last week used different axis limits.\n'
  'Anya: Add a note to the slide if we show them again.\n'
  'Dev: There is a negative trend in the longer runs.\n'
  'Ben: I would wait to interpret it until all blocks are back.\n'
  "Anya: That's fine. Include the raw plot in the supplement.\n"
  'Dev: I can label the discarded sensor traces in gray.\n'
  'Ben: Do we need labels on the valid traces too?\n'
  'Anya: Only the ones we cite in the text.\n'
  'Dev: I found the old analysis script in the scripts folder.\n'
  'Ben: The old thresholds should stay in the table for comparison.\n'
  'Anya: Put them in a second column.\n'
  'Dev: I will check the alignment with the trial index.\n'
  'Ben: We have a slot on Thursday to review the plots.\n'
  'Anya: Can you send the residual panel beforehand?\n'
  'Dev: Yes, by Wednesday afternoon.\n'
  "Ben: I'll update the agenda.\n"
  "Anya: Let's leave the last ten minutes for the draft.\n"
  'Dev: Sounds good.\n'),
 ('Data handoff with password-manager mention',
  '\n'
  'Mina: The raw files from the last visit are in the incoming folder.\n'
  'Jae: The manifest has the same number of files as the scanner.\n'
  'Mina: Check the timestamps against the acquisition sheet.\n'
  'Kim: The network copy finished before noon.\n'
  'Jae: The first dataset opens without an error.\n'
  'Mina: Do we have all the calibration frames?\n'
  'Kim: Yes, the technician put them in a separate folder.\n'
  "Jae: I'll move that folder next to the raw data.\n"
  'Mina: Use the date in the export name.\n'
  'Kim: The date in the header is in local time.\n'
  'Jae: Keep a copy of the original metadata.\n'
  "Mina: We'll document that in the handoff notes.\n"
  'Kim: What should I do with the two duplicate screenshots?\n'
  'Jae: Leave those out of the processed archive.\n'
  'Mina: Keep the screenshot showing the scratch location.\n'
  'Kim: I tagged it with the run index.\n'
  'Jae: The lab password manager migration is scheduled for 2027.\n'
  'Mina: The calibration report is in the shared folder.\n'
  "Kim: I'll ask the technician to sign it.\n"
  'Jae: The approval sheet has a spot for the second reviewer.\n'
  'Mina: I can be the second reviewer this time.\n'
  'Kim: The black marker looks faint in the photograph.\n'
  "Jae: Use the line drawing if the photo isn't clear.\n"
  'Mina: We should include both in the training deck.\n'
  'Kim: The median alignment error is smaller this session.\n'
  'Jae: Did you measure it with both readers?\n'
  'Mina: Only the first reader is done.\n'
  'Kim: I can have the second review by Tuesday.\n'
  'Jae: Put the results next to each other on the slide.\n'
  'Mina: Does anyone still need a copy of the new visit template?\n'
  'Kim: I have a copy in my onboarding folder.\n'
  "Jae: I'll send the update when we have the final version.\n"
  'Mina: The data dictionary should match the worksheet labels.\n'
  'Kim: There are three fields that still need descriptions.\n'
  'Jae: I can draft the first one after this.\n'
  'Mina: Please send me the updated worksheet by Friday.\n'
  'Kim: The next visit is already on the calendar.\n'
  'Jae: The technician is free that morning.\n'
  "Mina: Great. I'll confirm the room booking.\n"
  'Kim: Thanks. See you next week.\n')]


@pytest.mark.parametrize("name, text", SEVEN_MEETINGS)
def test_seven_more_research_meetings_keep_every_line(name: str, text: str) -> None:
    said = [row.split(": ", 1)[-1] for row in text.strip().splitlines()]
    kept = [line.text for line in redacted(parse_transcript(redact(text), "meeting.txt")).lines]
    changed = [(before, after) for before, after in zip(said, kept, strict=True) if before != after]
    allowed = [("Its accession was 684 2713 5930 in the archive.", "Its accession was [number removed] in the archive.")]  # a grouped ten-digit number
    assert changed == (allowed if name == "Journal club" else [])


@pytest.mark.parametrize("sentence", ["The ground pin is bent.", "The pin is loose again.", "Check pin 12 on the headstage connector.", "Solder the pin for the ground wire."])
def test_connector_pins_are_not_passcodes(sentence: str) -> None:
    assert scrub(sentence) == sentence


def test_series_written_by_hand_match_only_their_exact_title() -> None:
    from znote import demo
    from znote.config import Series
    from znote.events import match_series, parse_event

    raw = dict(demo.calendar(1)["value"][0])
    new = parse_event(dict(raw, subject="Microscopy orientation (PIN # 4821, new students)", seriesMasterId="N"), "salt")
    back = parse_event(dict(raw, subject="Microscopy orientation (PIN # 7614, returning students)", seriesMasterId="R"), "salt")
    assert new.subject == back.subject  # cleaned, they look alike
    first = Series(name="New", organizer=new.organizer_email, subject="Microscopy orientation (PIN # 4821, new students)")
    second = Series(name="Returning", organizer=new.organizer_email, subject="Microscopy orientation (PIN # 7614, returning students)")
    assert match_series(new, (first, second)) is first and match_series(back, (first, second)) is second
    assert match_series(back, (first,)) is None  # only one followed: the other is not filed under it
    copied = Series(name="Copied", organizer=new.organizer_email, subject=new.subject)  # the cleaned title, copied from `znote upcoming`
    assert match_series(new, (copied,)) is None and match_series(back, (copied,)) is None


@pytest.mark.parametrize("title", ["Journal Club (Passcode: 2671; backup: 5329)", "Journal Club (Passcode: 2671, backup 5329)"])
def test_a_backup_value_in_a_title_goes_too(title: str) -> None:
    from znote.text import redact_title

    assert "5329" not in redact_title(title) and redact_title(title) == "Journal Club (Passcode: [removed])"


# ---- a sixth set (round 20) ------------------------------------------------------------------
# 40 more lines the way hosts and attendees write them, five more research meetings. One line is
# a known miss: "I pinned the login earlier. It's orcawindow." ("login" is too common in research
# talk, cluster logins, to count as a login word).

SIXTH = [('Morning all, the access code for the rehearsal is 373862.\nI moved the microphone check to nine.', '373862', 'I moved the microphone check to nine.', 'plain'),
 ('In case the invite got buried, our webinar password is OrchardMaple.\nPlease send your slides to the faculty coordinator.',
  'OrchardMaple',
  'Please send your slides to the faculty coordinator.',
  'plain'),
 ("The old passcode in my first email won't work. The one for today is 758034.\nWe will stick to the published order.", '758034', 'We will stick to the published order.', 'plain'),
 ('Type willow ember if Zoom asks you.\nParking behind the library is free after five.', 'willow ember', 'Parking behind the library is free after five.', 'plain'),
 ("The recording is locked. You'll need nutmegstation to open it.\nThe Q and A starts about halfway through.", 'nutmegstation', 'The Q and A starts about halfway through.', 'plain'),
 ('Use 384739 at the prompt.\nThe clinical team will be on about ten minutes late.', '384739', 'The clinical team will be on about ten minutes late.', 'plain'),
 ('I reset the password after lunch.\nYou can get in with 257836 from now on.\nThere is a new slide on eligibility.', '257836', 'There is a new slide on eligibility.', 'plain'),
 ('For anyone who saved the first flyer, the join code is 869572. Or use 259175 from the panelist account.\nThe pilot link is in the agenda.',
  '869572|259175',
  'The pilot link is in the agenda.',
  'plain'),
 ("When you're prompted, just paste CobaltParcel.\nThere will be time for questions after the demo.", 'CobaltParcel', 'There will be time for questions after the demo.', 'plain'),
 ("An access code is required for the video. The slides don't need one. The code is StillwaterOak.\nI can send a high resolution version tomorrow.",
  'StillwaterOak',
  'I can send a high resolution version tomorrow.',
  'plain'),
 ('Please use PASS CODE 671839 for the make-up.\nWe can discuss the Friday schedule at the end.', '671839', 'We can discuss the Friday schedule at the end.', 'html'),
 ('Pin for dial-in attendees: 96387#.\nThe study coordinator is covering intake this week.', '96387', 'The study coordinator is covering intake this week.', 'html'),
 ("We'll be asked for a password to open the replay.\nI put <strong>gauzebasin</strong> on the replay page.\nThe slides are already in the shared drive.",
  'gauzebasin',
  'The slides are already in the shared drive.',
  'html'),
 ("Can someone send me the host code?\nLena: I have 68127 on the printed agenda if that's what you mean.\nStaff can claim their passes at the desk.",
  '68127',
  'Staff can claim their passes at the desk.',
  'html'),
 ('Password for the panel: <b>GraniteBox</b>.\nAnd shoalroad for the breakout.\nThe room is booked for the whole afternoon.',
  'GraniteBox|shoalroad',
  'The room is booked for the whole afternoon.',
  'html'),
 ('The password on the worksheet was wrong.\nThe corrected worksheet is attached.\nEnter daisy quarry when asked.\nThe lab tour is optional.', 'daisy quarry', 'The lab tour is optional.', 'html'),
 ('If the prompt comes up, try 84756.\nPlease use the revised slide with the new legend.', '84756', 'Please use the revised slide with the new legend.', 'html'),
 ("You'll need the PIN for anyone joining by telephone.\nNorthjet, all one word.\nI left room for introductions.", 'Northjet', 'I left room for introductions.', 'html'),
 ("If you're coming from the public link, use the meeting code <em>canyonlime</em>. The internal link is on our calendar.\nWe are reviewing the first draft only.",
  'canyonlime',
  'We are reviewing the first draft only.',
  'html'),
 ('I set a new replay password because the link got forwarded. Please type <strong>RookIsland</strong> to get in.\nLet me know about any dead links in the references.',
  'RookIsland',
  'Let me know about any dead links in the references.',
  'html'),
 ('Marta: passcode for this week is 286174\nAsh: The first slide is still loading on my side.', '286174', 'The first slide is still loading on my side.', 'chat'),
 ('Dev: what did they use for the password on the recording?\n'
  'Marta: I copied the one off the handout, which was aldercove, but it might only work for the first link.\n'
  "Dev: I'll note which figure is missing.",
  'aldercove',
  "I'll note which figure is missing.",
  'chat'),
 ("Iris: Enter 39287 when it prompts you.\nAsh: I'll give it a second to reconnect.", '39287', "I'll give it a second to reconnect.", 'chat'),
 ('Dev: the meeting code is mistgarden\nDev: The abstracts are in the second tab.', 'mistgarden', 'The abstracts are in the second tab.', 'chat'),
 ("Iris: Is there a PIN we should have?\nMarta: Should be 742689 or 317529 if you're on the alternate number.\nAsh: The external mic is much clearer.",
  '742689|317529',
  'The external mic is much clearer.',
  'chat'),
 ('Marta: try spring basin to join\nDev: I can take notes for the first half.', 'spring basin', 'I can take notes for the first half.', 'chat'),
 ("Ash: Did they set a password for the backup room?\nDev: I'm still waiting for the render to finish.\nMarta: It's grottojune, according to Helen.\nIris: The counter shows eleven people.",
  'grottojune',
  "I'm still waiting for the render to finish.",
  'chat'),
 ("Iris: I pinned the login earlier. It's orcawindow.\nMarta: The sound works now.", 'orcawindow', 'The sound works now.', 'chat'),
 ('Marta: if your phone asks, key in six seven two three nine\nAsh: The residents have a hard stop at noon.', 'six seven two three nine', 'The residents have a hard stop at noon.', 'chat'),
 ('Dev: Entry code for the Zoom room is flanktower.\nIris: Use the deck I sent to all 1600 students.\nAsh: We can pause after figure six.',
  'flanktower',
  'Use the deck I sent to all 1600 students.',
  'chat'),
 ("Yara|Anyone who's dialing in, the conference code is six nine two eight.\nHugo|We're missing the slide with the wash traces.",
  'six nine two eight',
  "We're missing the slide with the wash traces.",
  'vtt'),
 ("Nell|It's probably chalk harbor.\nNell|That's the passcode on the revised invite.\nYara|The histogram labels are still backwards.",
  'chalk harbor',
  'The histogram labels are still backwards.',
  'vtt'),
 ("Hugo|Hang on, what's the access code?\nNell|Mine says pineboard, but hang on while I check whether the email was for the right session.\nYara|The poster team can go first.",
  'pineboard',
  'The poster team can go first.',
  'vtt'),
 ('Yara|When the dialog asks, paste\nYara|583917.\nEvan|The interns are still choosing a speaker.', '583917', 'The interns are still choosing a speaker.', 'vtt'),
 ("Evan|If you enter salt cedar at the prompt it should open.\nNell|The article was in last month's newsletter.", 'salt cedar', "The article was in last month's newsletter.", 'vtt'),
 ('Nell|The pin is honey loam today.\nYara|Shall we take the measurement in the dark?', 'honey loam', 'Shall we take the measurement in the dark?', 'vtt'),
 ('Evan|Did anyone write down the passcode?\n'
  'Hugo|The new standing agenda has the calibration section and the list of who brings the replacement sensor on Friday afternoon.\n'
  'Yara|The one that worked for me was rocksedge.\n'
  'Nell|The analysis will finish in the morning.',
  'rocksedge',
  'The new standing agenda has the calibration section and the list of who brings the replacement sensor on Friday afternoon.',
  'vtt'),
 ("Hugo|Use 614653 for the replay password.\nHugo|If that doesn't take, back out and enter 761842.\nEvan|I owe you the recruitment numbers.",
  '614653|761842',
  'I owe you the recruitment numbers.',
  'vtt'),
 ('Evan|Joining from a phone is possible.\nEvan|Put in 93581 if it asks for one.\nNell|We only have the projector until four.', '93581', 'We only have the projector until four.', 'vtt'),
 ('Yara|I was able to join with 342876 last night.\nEvan|The committee might go a little over today.', '342876', 'The committee might go a little over today.', 'vtt')]
KNOWN_MISS = {"orcawindow"}


def _as_read_sixth(body: str, kind: str, tmp_path: _Path) -> str:
    if kind == "vtt":
        blocks = []
        for i, part in enumerate(body.split("\n")):
            speaker, _, words = part.partition("|")
            blocks.append(f"00:00:{1 + 6 * i:02d}.000 --> 00:00:{5 + 6 * i:02d}.000\n<v {speaker}>{words}")
        vtt = "WEBVTT\n\n" + "\n\n".join(blocks) + "\n"
        return "\n".join(f"{line.speaker}: {line.text}" for line in redacted(parse_transcript(redact(vtt), "t.vtt")).lines)
    return _as_read_realistic(body, kind, tmp_path)


@pytest.mark.parametrize("body, secret, neighbor, kind", SIXTH)
def test_sixth_set_loses_the_value_and_keeps_the_next_sentence(body: str, secret: str, neighbor: str, kind: str, tmp_path: _Path) -> None:
    kept = _as_read_sixth(body, kind, tmp_path)
    for value in secret.split("|"):
        if value not in KNOWN_MISS:
            assert value.lower() not in kept.lower()
    assert neighbor in kept


FIVE_MORE_MEETINGS = [('Retinal motion assay',
  'The saline is at room temperature.\n'
  'We gave the tissue five minutes to settle.\n'
  'I lowered the lamp before turning the stage.\n'
  'The first file is from the left eye.\n'
  'Can we show the raw spikes first?\n'
  'There is a big artifact at the shutter edge.\n'
  'The second trial looks cleaner.\n'
  'I think that one was taken with the short objective.\n'
  'The background is brighter in the center of the image.\n'
  "Let's use the same field for the direction sweep.\n"
  'The animal log already has the sample identifier.\n'
  'Each sweep has the same blank interval.\n'
  'The photodiode leads are on the spare cart.\n'
  'Could you pass me the timing sheet?\n'
  'The microscope clock was a minute ahead.\n'
  'We can align everything with the shutter pulses.\n'
  'Mark the trials where the animal moved.\n'
  'The exclusion list is in the manifest.\n'
  'I will redraw the left panel tonight.\n'
  'Do we want the arrows in degrees?\n'
  'Use the units from the protocol.\n'
  'We should decide how to show repeated directions.\n'
  'Twelve sweeps fit cleanly on one page.\n'
  'This cell starts responding before its neighbor.\n'
  'I see a weak response in the null direction.\n'
  'The noise band is wider in the late sweep.\n'
  "Let's hold the intensity fixed next time.\n"
  'Who is using the scope on Monday?\n'
  'I can ask the imaging core.\n'
  'We have two clean preparations in reserve.\n'
  'Keep the control trace beside the moving bar.\n'
  'The contour does not cross the axis.\n'
  'That could be a difference in background.\n'
  "Let's check the blank runs before we speculate.\n"
  'I will label the file as preliminary.\n'
  'Leave room to add the late recovery trial.\n'
  'We decided to repeat the vertical sweep.\n'
  'The cage card needs the new date.\n'
  "I'll put the timing sheet in the binder.\n"
  'The next assay starts after lunch.'),
 ('Software access and imaging archive',
  'The handoff went smoothly yesterday.\n'
  'Rosa has editing access to the archive.\n'
  'We can make the storage report monthly.\n'
  'No identifying fields came through in the export.\n'
  'The server audit is due in February.\n'
  'Ask the core office for the revised form.\n'
  'We moved the orientation session to Thursday.\n'
  'Our password training is for 1600 students.\n'
  'The next topic is the microscopy archive.\n'
  'Exposure times are already in the manifest.\n'
  "Don't copy the temporary storage paths.\n"
  'We decided to keep each dataset in its own folder.\n'
  'Where should we put the calibration frames?\n'
  'Keep them beside the flatfield reference.\n'
  'I can send the template after lunch.\n'
  'The old spreadsheet had a duplication problem.\n'
  'We checked both candidate copies.\n'
  'The copy with the later stamp has the matched labels.\n'
  'Alex will send the checksum log.\n'
  'The external drive is still in the cabinet.\n'
  'We should leave enough storage for repeat scans.\n'
  'The radiology group will take the spare room.\n'
  'Can someone get an estimate from facilities?\n'
  "We'll need the width of the cart.\n"
  'The printer has the old building name.\n'
  'The labels should use the short project title.\n'
  'Store the frozen aliquots on the bottom shelf.\n'
  'The lower drawer was empty on Tuesday.\n'
  'No one has booked the incubator for Friday.\n'
  'The mouse imaging notes are in the second folder.\n'
  "We'll handle access requests after the seminar.\n"
  'The test accounts can be deleted this month.\n'
  'Michelle can review the retention dates.\n'
  'The approval email reached the whole group.\n'
  "I haven't heard back about the backup schedule.\n"
  'The reduced images are plenty for the workshop.\n'
  'Could you send a single representative series?\n'
  "Let's review the manifest with the trainees.\n"
  'The dashboard will exclude the test subjects.\n'
  "I'll write up both changes."),
 ('Headstage fabrication standup',
  'The ribbon cable is longer than specified.\n'
  'A revised drawing came from the shop.\n'
  'The connector body clears the enclosure.\n'
  'We can shorten the standoffs after the fit check.\n'
  'The top screw still rubs the bracket.\n'
  'The epoxy can cure on the lower shelf.\n'
  'Is the strain relief part of this revision?\n'
  'We should treat it as a separate fixture.\n'
  'The connector pin is bronze under the plating.\n'
  'The contact resistance looks stable across repeats.\n'
  'The second meter is in the other room.\n'
  'A clean rag is enough for the board edge.\n'
  'The old jig had an uneven base.\n'
  "Let's use the thicker spacer this time.\n"
  'The profile came in under the height limit.\n'
  'I will label the parts before we order more.\n'
  'Can we test both cable positions?\n'
  'The load cell is due next week.\n'
  'We can still do the pull test by hand.\n'
  'Keep the load graphs together.\n'
  'Four specimens survived all the cycles.\n'
  'The set with a longer lead is harder to mount.\n'
  'Leave slack near the bend.\n'
  'We decided to keep the narrower tube.\n'
  'The thin sheet warped after curing.\n'
  'That corner will need one more support.\n'
  'The adhesive is the same lot as last month.\n'
  'I can bring the tensile coupon in tomorrow.\n'
  'Where did we leave the small Allen key?\n'
  'Search the red tray by the vise.\n'
  'The serial plate is on the outside.\n'
  'No power was attached during the test.\n'
  'The weight is close to the drawing.\n'
  'Please also save the uncut photo.\n'
  'We can compare the fills after lunch.\n'
  'The shop closed early yesterday.\n'
  "I'll add the bending test to the work order.\n"
  'We still need a photo of the assembled tip.\n'
  'Use the white mat under the fixture.\n'
  'The next order can wait until Friday.'),
 ('Movement study screening',
  'We are still recruiting morning volunteers.\n'
  'The entry form is different for returning participants.\n'
  'Start with the range of motion screen.\n'
  'The therapist wants a shorter warmup.\n'
  'Try the slow movement block first.\n'
  'Neither respondent could complete the survey.\n'
  'The new survey has a larger typeface.\n'
  'Can we move the stop cue earlier?\n'
  'We should run it once with the technician.\n'
  'The tapping task takes four minutes.\n'
  'The waiting area is on the same floor.\n'
  'I will add the bus directions to the invitation.\n'
  'The first participant cancelled yesterday.\n'
  'We can use the time for practice.\n'
  'The gait mat is already marked.\n'
  'Keep the chair on the same side.\n'
  'The short blocks look more stable.\n'
  'Two subjects missed the middle cue.\n'
  "We don't know if they heard the tone.\n"
  'Put the tone check in the script.\n'
  'Ask whether the headphones feel comfortable.\n'
  'The study flyer does not list parking.\n'
  'That information can go in the reminder.\n'
  'We should avoid testing in the hallway.\n'
  'Elena can reserve the quiet room.\n'
  'Give the practice trial a visible heading.\n'
  'Can we get a printed copy by Thursday?\n'
  'The data collection form has a free text field.\n'
  'Remove that field from the export view.\n'
  'The screener can enter comments in the secure folder.\n'
  'The staff agreed to extend the lunch break.\n'
  'The extension leaves room for setup.\n'
  'I will move the third visit to Monday.\n'
  "Let's make sure the coordinator can attend.\n"
  'The visual cue is too small on the tablet.\n'
  'Bump up the contrast for the next run.\n'
  'The morning group takes the later bus.\n'
  'The battery charger is under the desk.\n'
  'Save the change to the training checklist.\n'
  'We are ready for the next practice visit.'),
 ('Poster uncertainty panels',
  'The error bars overlap for the long condition.\n'
  'The grey curve has the highest variance.\n'
  'Can you show the models on separate axes?\n'
  'The legend covers the final measurement.\n'
  'Move it to the empty corner of the panel.\n'
  'The dashed trace is the shuffled control.\n'
  'The same seed was used for both runs.\n'
  'We should rerun that test with more seeds.\n'
  'I saved the figure before changing the font.\n'
  'There is an extra tick at the left edge.\n'
  'The point estimates are in the table.\n'
  'We can include the interval around each estimate.\n'
  'Where did the normalization step change?\n'
  'The updated script starts after the filtering block.\n'
  'Check the first run with the newer baseline.\n'
  'We decided to use paired plots for repeats.\n'
  'Keep the grouping the same as the table.\n'
  'The confidence band is hard to see there.\n'
  'Add an outline when you export it.\n'
  'The blue curve includes the practice session.\n'
  'That session should be removed.\n'
  "I'll regenerate the plot from the new manifest.\n"
  'The caption can mention that choice.\n'
  'We will present the raw measurements first.\n'
  'There is still room for a small methods panel.\n'
  'The poster needs a brief limitations paragraph.\n'
  'We did not sample at the highest exposure.\n'
  'Could that explain the plateau?\n'
  "We can say the experiment didn't reach that range.\n"
  'The conference allows a single page supplement.\n'
  'The figure numbers have shifted since last week.\n'
  'Match the main captions to the current panels.\n'
  'Use one footnote for the two control groups.\n'
  'I will label the missing trial in the table.\n'
  'I think the abstract mentions the old time point.\n'
  'Reread the final sentence before we submit.\n'
  'Antonia can proof the figure references tomorrow.\n'
  'Leave the images in the original format.\n'
  'The lab printer has enough paper.\n'
  "We'll do the last check on Friday.")]


@pytest.mark.parametrize("name, text", FIVE_MORE_MEETINGS)
def test_five_more_research_meetings_keep_every_line(name: str, text: str) -> None:
    said = [row.split(": ", 1)[-1] for row in text.strip().splitlines()]
    kept = [line.text for line in redacted(parse_transcript(redact(text), "meeting.txt")).lines]
    assert [(a, b) for a, b in zip(said, kept, strict=True) if a != b] == []


@pytest.mark.parametrize(
    "said, gone",
    [
        ("If you're on the phone the conference ID is eight five zero one six four seven two nine.", "eight five zero one six"),
        ("Meeting number: nine one two, three four five, six seven eight.", "nine one two"),
        ("The code to get into Zoom today is two nines and then five zero.", "two nines"),
    ],
)
def test_spoken_meeting_ids_and_codes_after_their_label_go(said: str, gone: str) -> None:
    assert gone not in scrub(said)


@pytest.mark.parametrize("said", ["The meeting number is one two three.", "We ran one two three four five trials.", "Conference rooms one and two are booked."])
def test_short_or_unlabeled_spoken_numbers_stay(said: str) -> None:
    assert scrub(said) == said


@pytest.mark.parametrize(
    "said, gone",
    [
        ("For the phone, the conference ID is: eight five zero one six four seven two nine.", "eight five zero one"),
        ("My pin number is 4421 for the bridge.", "4421"),
        ("The pin number: 4421", "4421"),
    ],
)
def test_round_22_ids_and_pin_numbers_go(said: str, gone: str) -> None:
    assert gone not in scrub(said)


@pytest.mark.parametrize("said", ["The adapter uses pin number twelve for the trigger.", "Check pin number 3 on the headstage."])
def test_connector_pin_numbers_stay(said: str) -> None:
    assert scrub(said) == said


@pytest.mark.parametrize("said", ["The connector drawing labels the sync input PIN 6.", "PINs 3 and 4 are swapped on the adapter."])
def test_connector_pins_in_capitals_stay(said: str) -> None:
    assert scrub(said) == said


def test_a_pin_in_capitals_with_a_real_value_still_goes() -> None:
    assert "4421" not in scrub("The PIN 4421 is for the bridge.") and "4421" not in scrub("PIN: 4421")
