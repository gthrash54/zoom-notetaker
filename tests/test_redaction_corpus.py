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
