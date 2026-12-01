"""Every wording that came up in review, in one place.

KEEP holds ordinary sentences that redaction must not change. GONE holds lines with a passcode,
a meeting ID or a join link, each with a piece of the secret that must not survive. A change to
the patterns in znote/text.py is checked against all of them at once.
"""

from __future__ import annotations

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
 ("link https://example.com/r?u=https%3A%2F%2Fuab.zoom.us%2Fj%2F912%3Fpwd%3DAbC123%2Bz", "AbC123"), ("see pwd%3DAbC123%2Bz here", "2Bz"),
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
