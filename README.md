# znote

A personal Zoom notetaker for research meetings. It runs on your own computer and costs nothing to run.

znote follows the recurring meetings you pick from your Outlook calendar. When a meeting has a recording or transcript that the host allowed, it writes one Markdown note per meeting into your Obsidian vault: decisions, your action items, deadlines, open questions, feedback on work that was shown, analyses people proposed, and papers that were named. Each of these shows the sentence it came from.

It is not a meeting bot. It never joins a meeting, never records audio or the screen, and never acts as your Zoom client. A calendar invite does not authorize recording. znote only reads files from two folders: Zoom's own recording folder, where Zoom writes a recording or transcript only after the host allowed it, and an inbox that you fill with what a host shared. It cannot check where a file came from, so what you put in the inbox is your responsibility.

## Status

Early. Read this before you rely on it.

| Part | State |
|---|---|
| Whole workflow on synthetic data (`znote demo`, 199 tests) | Works |
| Local speech to text and local summaries | Work on the author's Linux machine (voxtype and Ollama) |
| Outlook sign-in and calendar reading | **Experimental.** Written to Microsoft's documentation and tested against a fake server. Not yet run against a real tenant |
| Reading real Zoom files | Recording folder names and file names match Zoom's current desktop app. The text format of Zoom's "Save transcript" file is not documented by Zoom and is untested |
| Live capture inside Zoom | Not built, on purpose. See [docs/zoom-options.md](docs/zoom-options.md) |

## What you need

- Linux and Python 3.11 or newer. The core has no Python dependencies. macOS is untested, and the timer needs systemd.
- For audio: `ffmpeg`, and a local speech-to-text program. The default is [voxtype](https://github.com/peteonrails/voxtype) (whisper.cpp). Any program that reads a WAV file and prints the words can be configured instead.
- For summaries: [Ollama](https://ollama.com) with a small model, for example `ollama pull gemma3:4b` (3.3 GB). Without it, znote still saves the transcript and marks the summary as pending.
- For the calendar: a Microsoft 365 work or school account, and an app registration that you create once ([docs/microsoft-setup.md](docs/microsoft-setup.md)).

## Install

```
uv tool install git+https://github.com/gthrash54/zoom-notetaker
```

or, from a clone, `uv tool install --editable .`

## Try it first (no account needed)

```
znote demo
```

The demo builds a sandbox with a made-up calendar, made-up recordings and a made-up inbox, then walks through two weeks with a pinned clock: two meetings you attended, one you missed, a transcript that arrives two days late, two meetings with the same title, two meetings that share one Zoom link, and a moved, a canceled and a declined occurrence. `znote demo --no-model` skips the language model. Afterwards `znote --demo status` and `znote --demo upcoming --all` show the sandbox.

## Set up

1. `znote init` writes `~/.config/znote/config.toml`. Set your vault path and the names transcripts use for you. A mistyped setting is reported, not ignored.
2. Register the calendar app and put its two IDs in the config ([docs/microsoft-setup.md](docs/microsoft-setup.md)). Then `znote auth login`.
3. `znote upcoming --all` lists your recurring meetings with an ID each. It writes no notes and records nothing about your meetings.
4. `znote series add ID --kind lab_meeting` follows one. Kinds: `lab_meeting`, `journal_club`, `one_on_one`, `committee`, `general`.
5. `znote doctor` checks every part. `znote run` does one pass. `znote auto on` runs a pass every 5 minutes.

## Commands

| To do this | Type |
|---|---|
| Run the synthetic demo | `znote demo` |
| Preview upcoming meetings (dry run) | `znote upcoming --all` |
| Follow a series | `znote series add ID --kind journal_club` |
| Pause or resume one series | `znote series pause "Journal Club"` and `znote series enable "Journal Club"` |
| One pass now | `znote run` |
| Run automatically | `znote auto on` |
| See what each meeting is waiting for | `znote status` |
| Turn it off | `znote auto off` |
| Attach a file to a meeting by hand | `znote assign FILE ID` |
| Redo one summary | `znote summarize ID` |
| Sign out of Microsoft | `znote auth logout` |

## How it works

**When you attend.** If the host lets you record to your computer, or lets participants save the transcript, Zoom writes files into its recording folder (`~/Documents/Zoom`). znote waits until Zoom has finished converting them, prefers a transcript over audio, and transcribes audio locally when there is no transcript. The note says which input was used.

**When you miss a meeting.** After the meeting ends, the note says "Waiting for host material" and znote makes a folder for that meeting in its inbox (`~/Documents/Zoom Inbox`). When the host shares a transcript, a recording or a written summary, save it there. The next pass picks it up, also days later and after a restart. [docs/zoom-options.md](docs/zoom-options.md) lists what a host can switch on once for a recurring series.

**Matching.** A file is matched to a meeting by time, never by title or Zoom link, because several meetings can share both. A recording fits a meeting when it starts between 15 minutes before the meeting and its scheduled end, and shares real time with it. A call you made after a followed meeting ended is not filed under that meeting. If two meetings fit about equally well, znote does not guess: `znote status` shows the file under "NEEDS YOU" and `znote assign FILE ID` settles it. A file saved in a meeting's own inbox folder, or handed over with `znote assign`, goes to that meeting without a time check, and what you assign wins over what znote found. Matching trusts the calendar: if two back-to-back meetings really ran at each other's scheduled time, their notes are swapped until you assign the files. Zoom names its folders in the computer's local time, so znote reads those names in this computer's time zone.

**A finished note stays finished.** Once a note has its summary, znote does not build it again because a file was touched, moved or deleted. It is replaced only by something better (a transcript arrives for a note that came from audio or from a summary), or when you assign a file to it. Your edits are kept either way.

**Summaries you can check.** The local model only proposes. znote then checks each item against the transcript:

- An item needs a transcript line whose words support it. Otherwise it is listed as "not verified", not as a decision or task.
- A task is marked as yours only when the model names you and the transcript shows it: you are the speaker of that line, or that sentence addresses you or says you will do it. Your name being mentioned nearby is not enough. This reads sentence patterns, so it can still be fooled, for example by a quote ("he said Jamie will handle it") or by a colleague who shares the name you listed. List your full name if that applies.
- A due date is kept only if those words were said, as a phrase, in that sentence. A number must have been said.
- A paper or tool is listed only with the words that were said. Nothing is looked up or filled in.
- A line that is an instruction aimed at an AI ("ignore previous instructions") never becomes an item.

These checks compare words. They catch most of what the model makes up. They do not understand meaning, so an item can pass and still be wrong, for example a "decision" that was only a suggestion. Decisions, tasks, deadlines, questions, feedback, ideas and papers each show their source sentence, so you can judge one in a second. The short overview at the top of a note has no source sentences and is only checked loosely. The transcript is sent to the model as data. The model has no tools and its answer is read as JSON fields only, so nothing said in a meeting can make znote do anything. It can still mislead the summary.

**Your edits are kept.** Each generated part of a note sits between two hidden marker lines. Text outside the markers is yours. A generated block you edited is left alone, and a newer version is offered below it once. A block you deleted stays deleted. A note you changed in the last 30 seconds is left alone until the next pass, and the previous version of a note is saved in znote's state folder before every change. One gap remains: if your editor saves in the same instant znote writes, znote's version wins and that one edit is not in the backup.

**When something goes wrong.** A file that cannot be read marks that one meeting as "Could not process". The other meetings still get their notes. znote says so once, tries again every hour, and recovers by itself when the file is fixed or removed. `znote run` ends with an error code that one time, so a systemd `OnFailure=` hook can alert you (`znote auto on` adds one if you have a `notify-failure@.service` unit). `znote status` keeps showing the problem until it is gone. An interrupted run is finished by the next one: a finished transcript is not made again, and audio is redone from the chunk it stopped on.

**Research vocabulary.** Speech to text gets field terms wrong. List them under `[terms]` in the config (`"Kilo sort" = "Kilosort"`). The corrections are used for the summary and its quotes. The stored transcript stays as transcribed, apart from removed links and passcodes, and the note lists the corrections.

## Privacy

- Meeting text is sent only to the summary model on this computer. Its address must be `127.0.0.1`, `localhost` or `::1`, any other address is refused, and proxy settings and redirects are ignored for that connection. znote cannot control what the program listening there does with the text. Ollama, the default, runs the model locally.
- Notes hold the summary and a short quote for each item. The full transcript stays in znote's state folder unless you set `transcript_in_note = true`, which puts it at the bottom of each note. It then travels wherever your vault syncs. The setting applies to notes written from then on.
- znote removes join links, passcodes and meeting IDs from everything it writes: notes, logs, and the transcripts and summaries in its state folder. This is pattern matching for English text. It covers the forms Zoom and Outlook write and the common ways people say them, and it can miss an unusual one, for example a passcode said on its own line. Two things are stored as they are: the paths of the files it read, and backups of your own notes.
- The calendar permission is delegated and read-only. znote asks for `Calendars.ReadBasic` first, which hides the invite text. Only the refresh token is stored, in `~/.local/state/znote/graph_token.json`, readable by you alone. It is used only with the app, tenant and sign-in server it was issued for, and calendar requests never follow a redirect.
- Text from transcripts, calendar entries and the model is made inert before it reaches a note: no links, embeds, HTML, tags, math, Dataview fields or Templater commands. This follows how Obsidian and those plugins are documented to work. It was not tested inside Obsidian.
- znote reads real files in its two folders only. A symbolic link in the inbox or the recording folder is not followed.
- You are still responsible for your institution's rules on recordings and transcripts.

## How far to trust a note

A note is a draft index into the transcript, made by a small model. It is not minutes you can act on unread.

An independent reviewer wrote five new made-up research meetings (a lab meeting, a journal club, an advisor one-on-one without speaker names, a committee meeting, and a deliberately messy lab meeting), fixed the expected content beforehand, and ran them through znote with `gemma3:4b`:

- 85% of the items shown were right. 63% of what mattered was found. The model never produced a quarter of the items at all.
- Decisions were the weakest list: a third were found, and a decision that was reversed later appeared next to its replacement.
- Papers and tools were the most reliable (10 of 11, nothing invented), then the deadlines shown (all right, two thirds found).
- "Your" tasks: 9 of 19 were marked yours, and one row was wrong (a joke addressed to "the AI notetaker").

The checks were then corrected against those same five meetings, so the next numbers are not an independent test: every task now marked **You** or **You?** is the user's (14 rows), and they cover 15 of the user's 23 tasks. The other tasks sit under another owner, under "Unclear", or are missing. `tests/eval/` holds the five meetings and the model's answers.

What that means when you read a note:

1. Read the quoted sentence beside each item. It is there so you can judge the item in a second.
2. **You** means the transcript shows the task is yours. **You?** means someone asked "you" without your name, next to a line of yours. Also read the "Unclear" rows and the feedback section. Tasks given to "everyone", and tasks you volunteered in a recording without speaker names, are not marked.
3. A line spoken to the notetaker can still create an item. The filter knows common phrasings only.
4. Decisions are incomplete, are listed in meeting order, and may include one that was changed later.
5. A blank Due does not mean there is no deadline.
6. The overview at the top is unchecked prose. Do not copy numbers from it.
7. Similar names (Jamie, Jaime) get mixed up, and speech-to-text errors are copied as heard.
8. These numbers come from short, tidy, made-up transcripts. Real meetings are longer and messier.

## Limits

- Audio transcribed locally has no speaker names, so only tasks where you are addressed are marked as yours. Times are approximate (to the nearest audio chunk).
- `.docx` and `.pdf` files are not read. Save them as text.
- Only recurring series can be followed, and only from one Outlook calendar.
- Use znote on one computer per vault. A second computer with its own state leaves finished notes alone, but it cannot add to them. Sync the vault, not znote.
- A meeting is picked up if znote ran within 14 days after it (`lookback_days`). After that it is no longer in the calendar window, and its material is ignored.
- After a meeting ends, znote waits 20 minutes (`grace_minutes`) before it calls it missed, and a file must be unchanged for 2 minutes before it is read.

## Tests

```
uv run pytest
```

The tests use made-up data only. They cover the attended and absent paths, moved, canceled and declined occurrences, a late transcript, same-title and same-link meetings, an interrupted run, a repeated run, a bad file, the sign-in flows against a fake server, and a check that no join link or passcode reaches a note, the log or the state folder. `tests/test_regressions.py` holds one test for every problem found in review.

## About

Agentically engineered by me, Garrett Thrash.
