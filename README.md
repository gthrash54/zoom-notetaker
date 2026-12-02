# znote

A personal Zoom notetaker for research meetings. It runs on your own computer and costs nothing to run.

znote follows the recurring meetings you pick from your Outlook calendar. When you have a recording or transcript of one, it writes one Markdown note per meeting into your Obsidian vault: decisions, your action items, deadlines, open questions, feedback on work that was shown, analyses people proposed, and papers that were named. Each item shows a sentence from the transcript line it was matched to.

It is not a meeting bot. It never joins a meeting, never records the screen, and never acts as your Zoom client. It records audio only if you turn on the optional recorder, for marked series or for every call (see "When you attend, without Zoom's recording"). A calendar invite does not authorize recording. Without the recorder, znote only reads files: from Zoom's own recording folder, where Zoom writes a recording or transcript only after the host allowed it, and from an inbox that you fill with what a host shared. It cannot check where a file came from. It takes a file in those folders as one you are allowed to have, and that is your responsibility.

## Status

Early. Read this before you rely on it.

| Part | State |
|---|---|
| Whole workflow on synthetic data (`znote demo`, 1134 tests) | Works |
| Local speech to text and local summaries | Work on the author's Linux machine (voxtype and Ollama) |
| Outlook sign-in and calendar reading | **Experimental.** Written to Microsoft's documentation and tested against a fake server. Not yet run against a real tenant |
| Reading real Zoom files | Recording folder names and file names match Zoom's current desktop app. The text format of Zoom's "Save transcript" file is not documented by Zoom and is untested |
| Live capture inside Zoom (a bot that joins) | Not built, on purpose. See [docs/zoom-options.md](docs/zoom-options.md) |
| Recording this computer's audio while you attend (`znote record`) | **New, experimental.** Tested with stand-ins for PipeWire and ffmpeg. Not yet tried in a real Zoom call |

## What you need

- Linux, macOS or Windows, and Python 3.11 or newer (uv installs one for you). The core needs no other Python package (on Windows, `tzdata` for time zones). Linux is used every day. On macOS and Windows the automated tests run on every change to main, but nobody uses it there day to day yet.
- For audio: `ffmpeg`, and a local speech-to-text program: [voxtype](https://github.com/peteonrails/voxtype) on Linux, or [whisper.cpp](https://github.com/ggml-org/whisper.cpp) (`whisper-cli`) with a model file such as `ggml-base.en.bin` on any of the three (`backend = "whisper.cpp"` and `model = "..."` under `[whisper]`, which `znote init` sets up where voxtype is missing). Any program that reads a WAV file and prints the words can be configured instead.
- For summaries: [Ollama](https://ollama.com) with a small model, for example `ollama pull gemma3:4b` (3.3 GB). Without it, znote still saves the transcript and marks the summary as pending.
- For the calendar (optional): a Microsoft 365 work or school account, and an app registration that you create once ([docs/microsoft-setup.md](docs/microsoft-setup.md)). Your IT desk may have to approve it. Without a calendar, set `source = "none"` under `[calendar]` (see "No calendar" below).
- The recorder (`znote record`) works on Linux only: it finds Zoom's audio through PipeWire or PulseAudio.

| | macOS | Windows | Linux |
|---|---|---|---|
| Tools | `brew install uv ffmpeg ollama whisper-cpp` | `winget install --id=astral-sh.uv -e`, then `Gyan.FFmpeg` and `Ollama.Ollama` the same way, and `whisper-bin-x64.zip` from the [whisper.cpp releases](https://github.com/ggml-org/whisper.cpp/releases) | uv from [astral.sh](https://docs.astral.sh/uv/getting-started/installation/), the rest from your package manager |
| `znote auto on` uses | launchd | Task Scheduler (through `pythonw`, so no window opens) | systemd |

On Windows, write paths in the config with forward slashes (`C:/Users/you/Notes`), and set `program` under `[whisper]` to the full path of `whisper-cli.exe` unless it is on your PATH.

## Install

```
uv tool install git+https://github.com/gthrash54/zoom-notetaker
```

or, from a clone, `uv tool install --editable .`, or from a wheel file, `uv tool install znote-0.1.0-py3-none-any.whl`. `python -m znote` works wherever `znote` does.

## Try it first (no account needed)

```
znote demo
```

The demo builds a sandbox with a made-up calendar, made-up recordings and a made-up inbox, then walks through one week with a pinned clock: two meetings you attended, one you missed, a transcript that arrives two days late, two meetings with the same title, two meetings that share one Zoom link, and a moved, a canceled and a declined occurrence. `znote demo --no-model` skips the language model. Afterwards `znote --demo status` and `znote --demo upcoming --all` show the sandbox. Every run builds the sandbox again. If you changed anything in its vault, inbox, recording folder or config, the old one is kept under another name.

## Set up

1. `znote init` writes `~/.config/znote/config.toml`. Set your vault path and the names transcripts use for you. Unknown setting names and values of the wrong kind are reported, not ignored.
2. Register the calendar app and put its two IDs in the config ([docs/microsoft-setup.md](docs/microsoft-setup.md)). Then `znote auth login`.
3. `znote upcoming --all` lists the coming meetings of the series you follow, and once each, every other recurring series with a meeting you accepted or organize in the coming weeks (also tentative ones, with `follow_tentative = true`), with an ID. When the organizer has two or more recurring series with the same title that no entry has pinned, and both have meetings in the calendar window znote reads, a series you follow by title alone gets no new meetings from either, and `upcoming` shows a `znote series pin` command for each of them that has a meeting ahead. Meetings it already followed stay. Their series show under NOT FOLLOWED, one line each for those with an accepted meeting ahead that is not canceled, also when an earlier pass had followed it. Once the other series has left that window, the remaining one is followed again without a pin.
4. `znote series add ID --kind lab_meeting` follows one. If the new series would get the same name as one you already follow, give it its own with `--name`. Kinds: `lab_meeting`, `journal_club`, `one_on_one`, `committee`, `general`.
5. `znote doctor` checks the setup: the config, the vault and inbox folders, the calendar registration and whether a sign-in is saved (not whether Microsoft still accepts it), the speech-to-text program and the model. It does not read the calendar or write a note. `znote run` does one pass. `znote auto on` runs a pass every 5 minutes.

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
| Record a series on this computer while you attend | `znote record add "Journal Club"`, then `znote record on` |
| Stop the recording in progress | `znote record stop` |
| Stop and delete it (a patient or private call) | `znote record discard` |
| Attach a file to a meeting by hand | `znote assign FILE ID` (replaces what the meeting had), `znote assign --add FILE ID` (a second part of the same kind) |
| Redo one summary | `znote summarize ID` |
| Sign out of Microsoft | `znote auth logout` |

## How it works

**No calendar (optional).** With `source = "none"` under `[calendar]`, znote reads no calendar and needs no Microsoft setup or IT approval. Every recording folder or transcript it finds in Zoom's folder or the inbox becomes a note of its own, titled from Zoom's folder or file name ("2026-12-02 12.01.00 Journal Club" gives "Journal Club"). A `[[series]]` with that name (no organizer needed) gives such a note its kind. Others get the general kind. What you give up: notes that wait for a missed meeting's files, your accepted or declined status, and anything that needs the meeting's time from the calendar. `upcoming` and `series add` need a calendar.

**When you attend.** If the host lets you record to your computer or save the transcript, and you do, Zoom writes files into its recording folder (`~/Documents/Zoom`). znote waits until Zoom's conversion marker is gone and no file has changed for two minutes. It prefers a transcript over audio and transcribes audio locally when there is no transcript. Nothing is processed before the meeting's scheduled end, because a transcript saved halfway through is not the whole meeting. A file you assign by hand is the exception. It is processed on the first pass after it has been unchanged for two minutes, provided Zoom is not converting anything in its folder. A finished note says which input was used.

**When you attend, without Zoom's recording (optional).** For a series you mark with `znote record add NAME`, and with the recorder on (`znote record on`), znote records this computer's audio itself while Zoom has a call open during that meeting: what Zoom plays (everyone else) and the microphone Zoom uses (you), on two channels of one file. The recorder learns when meetings are from the calendar readings of `znote run`, so the easy way is the 5-minute timer (`znote auto on`). **What is recorded:** your microphone as it is, also while Zoom mutes you, and every sound played on the speaker or headset Zoom uses, not only Zoom's (sound sent to another output is not recorded). With `microphone = false` under `[recorder]`, only what plays on that speaker or headset is recorded. Turning it to false during a recording stops recording the microphone at the next check (about 10 seconds, plus up to 15 for ffmpeg to finish the file), and a new file of the same call goes on without it. Nothing joins the meeting, so the host's Zoom settings do not apply, and **nobody in the meeting sees a recording notice.** Tell the group yourself. If desktop notices work on this computer (`notify-send`), the notice at the start says so and gives a line to paste in the chat.

It starts only when all of these hold: the series is marked and not paused, you accepted the meeting or organize it (a tentative or declined one is never recorded, whatever the note settings say), Zoom has an active playback stream and an active recording stream from a microphone (a paused stream, Zoom recording only what the computer plays, or a microphone test alone does not count), the time is between 10 minutes before the scheduled start and the scheduled end, and the calendar, asked again right then, still has the meeting as accepted at a time that holds now, so a meeting moved to later is not started at its old time (when the calendar cannot be reached, a reading less than an hour old decides, and only if tentative meetings are not followed). From 20 minutes before a recorded meeting's start, as znote last read it, until its scheduled end, the calendar is read on every pass (with `every_call`, for every followed meeting). It keeps going while the call lasts, up to 4 hours in all for one meeting, also over several files and across a restart of the recorder (`max_hours`). If Zoom moves to other devices during the call (a headset), a new file starts on them. It stops 30 seconds after Zoom's call audio is gone, 30 minutes after the scheduled end, within 10 seconds when you pause or unmark the series, within about 5 minutes when the meeting is canceled or declined (the calendar is asked again every 5 minutes while recording, so not while it cannot be reached), at the scheduled end when the next marked meeting has already started (that one gets its own file), or on `znote record stop`. After `znote record stop` or `znote record discard`, nothing more is recorded until Zoom's call audio has been gone for 30 seconds (`stop_after_seconds`), also when another followed meeting begins in the call, and also in a call you join sooner than that. When the recorder uses another config file, add `--config` to these commands. The start notice gives the exact command. If the config cannot be read, `znote record stop` stops the recorder service instead, which files what it has. A capture shorter than a minute, or nearly empty, is deleted. Otherwise the file goes to that meeting's inbox folder (if the meeting is then canceled, or declined while `notes_for_declined` is off, the file stays there untranscribed until you delete it or attach it with `znote assign`), and a later pass transcribes it on this computer once the file has been unchanged for two minutes.

**One call, kept together.** Everything recorded in one call waits in znote's private folder until the call ends or you stop it: the parts of a headset switch, a recording that stopped while the call went on, and the recordings of meetings that follow each other in it. Then each part goes to its own meeting's inbox folder. `znote record discard` deletes all of it, also right before you leave the call, and `znote record` shows what waits. The one-minute minimum counts the parts together. A call has ended when a check finds no call audio from Zoom, or when all of Zoom's audio streams are new. PipeWire gives each new stream a number it never reuses (checked on PipeWire 1.6), and Zoom is expected to open new streams for a new call (not yet checked in a real call). So a call you join seconds after another is told apart from it, even when no check falls in between. After a meeting's scheduled end, and in a call that is no followed meeting, that ends the recording. During the scheduled time the recording goes on (see below).

**Every call (optional).** With `every_call = true` under `[recorder]`, every Zoom call you join is recorded, not only marked meetings. A call during a followed meeting you accepted goes to that meeting's note, as above. Any other call gets a note of its own, named like "2026-12-02 Zoom call 15.00", made from a folder of its own in the inbox. A followed meeting that begins during such a call takes over from its start. `znote record stop` and `znote record discard` work as above, and discard deletes everything recorded in the call. In such a call, and after a meeting's scheduled end, any gap in the call or a switch to all-new Zoom streams ends the recording, so a call you join right after gets a recording and a note of its own. Turning `every_call` off stops a call's recording at the next check and keeps what was recorded. **This records clinical, patient and private calls too**, and their notes go wherever your vault syncs. Stop and delete such a recording with `znote record discard` (the start notice gives the exact command), or leave `every_call` off.

znote cannot tell which meeting your Zoom call is. If you are in another call during a marked meeting you accepted (with `every_call`, any followed meeting you accepted), that call is recorded under the meeting. If you change calls during the scheduled time, both go into that meeting's recording. Whether you may record is your decision and your institution's. Laws differ: some places let a person record a conversation they take part in, others require everyone's consent.

**When you miss a meeting.** After the meeting ends, the note says "Waiting for host material" and znote makes a folder for that meeting in its inbox (`~/Documents/Zoom Inbox`). When the host shares a transcript, a recording or a written summary, save it there. Once the file has been unchanged for two minutes, the next pass picks it up, also days later and after a restart. [docs/zoom-options.md](docs/zoom-options.md) lists what a host can switch on once for a recurring series.

**Matching.** A file is matched to a meeting by time, never by title or Zoom link, because several meetings can share both. A recording fits a meeting when it starts between 15 minutes before the meeting and its scheduled end and, when its length can be read, shares at least five minutes with it (or half its own length, if that is less). A call you made after a followed meeting ended is not filed under that meeting. In these cases znote files nothing by itself. Where a followed meeting could be meant, `znote status` lists the file under "NEEDS YOU" with the command to run:

- two meetings fit about equally well
- the file name carries only a date
- a transcript lies loose in the recording folder with no date and time in its name, so only the time it was saved is known
- a file in the inbox fits no followed meeting, for example because its name has no date at all
- a recording began within 30 minutes of a meeting that is over, but outside the rule above (a meeting that started late or ran over looks like this, and so does an unrelated call)
- a second recording fits a meeting that already has one, or any other recording fits a meeting whose note is finished (two parts of one meeting look like this, and so does another call in the time left when a meeting ended early). The command znote prints for this case is `znote assign --add` to join a part of the same kind, or plain `znote assign` to use the new file in place of the old one

An entry leaves that list when you assign the file, when you move or delete it, or after 14 days.

A file saved in a meeting's own inbox folder goes to that meeting without a time check. So does a file you hand over with `znote assign FILE ID`. That replaces what the meeting was built from. `--add` instead joins a second part of the same kind with what the note was made from, and with nothing else. It refuses if a recording the note was made from is no longer there, as far as znote's last scan knows. A folder is read as one recording, and so are the files of one cloud download in a watched folder, whichever of them you name. From several transcript files in one folder, znote reads one: a `.vtt` first, then a file with "caption" or "transcript" in its name, and among equals the one saved last. To assign one file out of a folder that holds several, move it out first, and znote says so if you try. When a recording moves from one meeting to another, the old note is cleaned first and the new note is written after that. If the old note cannot be cleaned, for example because you are editing it, the new one waits up to 30 minutes and is then written anyway.

Matching trusts the calendar and the clock, and that has a price. A recording that fits a followed meeting's scheduled time by the rule above is filed under that meeting, also when it is really the overrun of the meeting before it. If two back-to-back meetings ran at each other's scheduled time, their notes are swapped. A short unrelated call that started just before a followed meeting can be taken for it. `znote assign` puts each of these right. Zoom names its folders in the computer's local time, so znote reads those names in this computer's time zone unless `[zoom] timezone` says otherwise.

**A finished note stays finished.** Once a note has its summary, znote does not build it again because a file was touched, moved or deleted, and it keeps the recording it was made from even if the calendar changes afterwards. It is built again in four cases: something better arrives in the same folder or in the meeting's own inbox folder (a transcript for a note that came from audio, or either for a note that came from a written summary. A file you assigned by hand is replaced only by a better file in its own folder), the file or folder it was made from has grown (a transcript you saved again after a meeting ran over, or a second recorder file in the meeting's inbox folder), you assign a file to it, or you ask with `znote summarize ID` (which makes a new summary from the transcript that was saved, not from the files). Your edits are kept in all four. Another recording that turns up for the same meeting, and is as good as or better than what the note was made from, is offered under "NEEDS YOU". A weaker one is left unused, though it may still be listed there so that you can decide. Neither is added, or takes the note over, by itself, also not when you ask for a new summary.

**Summaries you can check.** The local model only proposes. znote then checks each item against the transcript:

- An item needs a transcript line, or three lines in a row, whose words support it. Otherwise it is listed as "not verified", not as a decision or task.
- A task is marked as yours only when the model gives it to you, or to someone who asked you for it by name ("Jamie, can you send it?"), and a sentence pattern agrees: you are the speaker of that line, that sentence addresses you or says you will do it, the sentence before calls you by name, or your next line takes the task on. Your name being mentioned nearby is not enough. Patterns can be fooled, for example by a quote ("he said Jamie will handle it") or by a colleague who shares the name you listed. List your full name if that applies.
- A due date is kept only if those words were said in the sentence the task was matched to, or right after it (the rest of that line, or the next line). The quote beside the task shows only the matched sentence.
- A number other than 0 or 1 must appear in the lines the item was matched to.
- A paper or tool is listed only if the words of its name were said there. Filler words such as "paper" are not compared. Nothing is looked up or filled in.
- An item whose supporting line is an instruction aimed at an AI ("ignore previous instructions", in a phrasing the filter knows) is dropped from the note, and the note says how many items were dropped. The line itself still reaches the local model, so such text can still sway a draft.

These checks compare words. They catch many of the things a model makes up, not all of them, and they do not understand meaning. An item can pass and still be wrong, for example a "decision" that was only a suggestion, or a number borrowed from the sentence next to it. Decisions, tasks, deadlines, questions, feedback, ideas and papers each show a source sentence, so you can judge one in a second. The short overview at the top of a note has no source sentences and is only checked loosely. The transcript is sent to the model as data. The model has no tools and its answer is read as JSON fields only, so nothing said in a meeting can make znote do anything. It can still mislead the summary.

**Your edits are kept.** Each generated part of a note sits between two hidden marker lines. Text outside the markers is yours. A generated block you edited is left alone, and a newer version is offered below it. Each version is offered once (after a crash at the wrong moment, an offer you removed can come back one time). A block you deleted stays deleted. A note you changed in the last 30 seconds (`quiet_seconds`) is left alone until the next pass, and the previous version of a note is saved in znote's state folder before every change.

znote cannot lock a note against your editor. It compares the note with what it read right before it writes and again right after. If your editor saved in between, your version is put back and znote merges again on the next pass. The second check catches an editor that writes into the existing file. What is left is an editor that swaps in a whole new file in the instant between the two checks. How Obsidian saves was not tested here. If you delete every marker line and the ID line at the bottom of a note, the note is yours alone, and znote starts a new one for that meeting when something changes.

**When something goes wrong.** A recording or transcript that cannot be processed marks that one meeting as "Could not process". The other meetings still get their notes. znote says so once, tries that meeting again every hour, and recovers by itself when the file is fixed or removed. A step that only has to wait, because speech to text or the model is not running, is tried again on every pass. An audio or video recording with no words in it is set aside and `znote status` says so. A transcript file with no words in it is skipped. `znote run` ends with an error code that one time, so a systemd `OnFailure=` hook can alert you (`znote auto on` adds one if you have a `notify-failure@.service` unit). `znote status` keeps showing the problem until it is gone. An interrupted run is finished by the next one: a saved transcript is not made again, and audio continues after the last chunk that was saved.

**Research vocabulary.** Speech to text gets field terms wrong. List them under `[terms]` in the config (`"Kilo sort" = "Kilosort"`). The corrections are used for the summary and its quotes, and the note lists them. The stored transcript keeps the words as transcribed. Caption fragments, and timed lines that continue one sentence, are joined into sentences, and links, meeting IDs, sentences that name a passcode and the sentences next to them that may carry it are removed (see Privacy). After you change `[terms]`, `znote summarize ID` redoes a summary with the new list.

## Privacy

- **Passcodes can still get through.** Removing them works on English text patterns. It can miss a password or passcode even when someone names it plainly, and a reply, a backup instruction or a calendar title can then carry it into a note, also with the full source text turned off. Notes travel wherever your vault syncs. If that matters for a meeting, use a vault that does not sync, or take the passcode out of what you give znote. The rules were tuned on about 250 lines a reviewer wrote the way hosts write them. Lines written to get past them still do: 14 of 20 in the last test.
- Meeting text is sent only to the summary model on this computer. Its address must be `127.0.0.1`, `localhost` or `::1`, any other address is refused, and proxy settings and redirects are ignored for that connection. znote cannot control what the program listening there does with the text. Ollama, the default, runs the model locally.
- Notes hold the summary and a short quote for each item. The full source text, which is the transcript or what a host wrote in a summary or an email, stays in znote's state folder unless you set `transcript_in_note = true`. That puts it at the bottom of each note, and it then travels wherever your vault syncs. The setting applies to notes written from then on. It does not take text out of notes and backups that already hold it. The setting is about that one section. The summary and its quotes are made from the source and repeat parts of it, and a source of a few lines can end up in the note whole.
- znote tries to remove join links, passcodes and meeting IDs from the meeting and calendar text it writes: notes, logs, and the transcripts and summaries in its state folder. The first point above says what it can miss. Your own files (the recording, the transcript you saved, the email) are left as they are. So are the recorder's files: they stay in znote's private state folder while recording, then in the meeting's inbox folder, readable by you alone, until you delete them. A capture shorter than a minute is deleted.
  - **In meeting text** (transcripts, host summaries, emails, speech to text), every sentence that names a passcode, password, PIN, an access, meeting, join, host or conference code, or "the code to get in" is removed whole and replaced with "[sentence removed: login details]" (in a sentence of more than 200 words, as speech to text can produce, only the 60 words around each such word). Usually so is an instruction to enter a value or "something" when Zoom asks ("enter 581093 when Zoom asks", "When prompted, type tidepool", "You'll need nutmegstation to open it"), but not "Enter the study ID when prompted". A sentence that only mentions a password policy, a password manager or password training stays when no value is in it. A year or a count ("for the 1200 new students") is not taken for a value. Where the value usually stands, more goes: the rest of a sentence wrapped onto the next line, the first short sentence or line after it when the value was not in the sentence itself ("The password changed. The new one is ochre basin."), a short answer to a question about it ("Do you have the passcode?" / "It's winter fern."), a second value that follows ("And alabaster brook for panelists."), and a short sentence right before one that points back ("It's 8054. That's the passcode."). From another speaker, a line goes only when it looks like the answer: short, giving a value, or up to 25 words after a question that asks for it. An unrelated remark usually stays. For Zoom captions this happens after znote has joined caption fragments into sentences. The cost: when the value is said in a way znote cannot see, the next short sentence is removed with it, whatever it said. A speaker name and a caption time stay.
  - **In calendar titles and names**, which must stay readable, everything after such a word and its label mark is removed up to the next closing bracket or bar ("Lab meeting (Passcode: [removed])", also after "PIN #" or "Access code –"), together with a backup in the next part ("| backup: 5329"). A title such as "Password policy: Staff onboarding" stays. Cleaning can make two titles look alike, so series are never matched on the cleaned title: `znote series add` pins a series to its Outlook series ID, and a series you write into the config by hand must give the title as Outlook has it (case and spacing aside). If the organizer has two or more unpinned series with that title in the calendar window it reads, znote adds no new meetings from either and tells you to pick one with `znote series pin NAME ID` (`upcoming` prints the command with its ID for each series with a meeting ahead). `znote series pin NAME` without an ID looks for the title as Outlook has it or as cleaned, and asks for a meeting ID when more than one series with meetings in the coming weeks matches.
  - Removed: any address on a Zoom domain that starts with https, Zoom meeting addresses without it (also read out loud: "zoom dot us slash j slash ..."), a Zoom meeting address wrapped inside another address, Teams and Meet meeting addresses, and any address on webex.com. Outlook Safe Links are unwrapped first, so any of these inside one is removed too. Other addresses stay, as plain text, including a Teams or Meet address wrapped inside some other redirect.
  - Meeting IDs are removed when they are written in Zoom's groups ("912 3456 7890") or follow a label such as "meeting ID" or "conference ID". A ten-digit number written in those groups is removed even when it is something else. A long number with no grouping stays, unless a word such as meeting, room, dial, join or ID comes shortly before it.
  - What it can still miss: a passcode given with none of those words and no instruction to enter it ("the magic word for the replay is tidepool"), a value said several turns after its label, a misspelled or disguised label, or a value that speech to text mishears. This is pattern matching for English text.
  - Three things are stored as they are: the paths of the files it read, the names you give your series in the config, and backups of your own notes.
- The calendar permission is delegated and read-only. znote asks for `Calendars.ReadBasic` first, which hides the invite text. Only the refresh token is stored, by default in `~/.local/state/znote/graph_token.json`, readable by you alone. It is used only with the app, tenant and sign-in server it was issued for, and calendar requests never follow a redirect.
- Text from transcripts, calendar entries and the model is rewritten before it reaches a note, so that it should not act as a link, embed, HTML, tag, math, Dataview field or Templater command. This follows how Obsidian and those plugins are documented to work and is tested on examples. It was not tested inside Obsidian.
- The scanner reads real files inside the recording folder and the inbox folders only. A symbolic link there is not followed, also not one that later takes the place of a file znote already saw. A file you hand over with `znote assign` is read from wherever you point.
- You are still responsible for your institution's rules on recordings and transcripts.

## How far to trust a note

A note is a draft index into the transcript, made by a small model. It is not minutes you can act on unread.

An independent reviewer wrote five new made-up research meetings (a lab meeting, a journal club, an advisor one-on-one without speaker names, a committee meeting, and a deliberately messy lab meeting), fixed the expected content beforehand, and ran them through znote with `gemma3:4b`:

- 85% of the items shown were right. 63% of what mattered was found. The model never produced a quarter of the items at all.
- Decisions were the weakest list: a third were found, and a decision that was reversed later appeared next to its replacement.
- Papers and tools were the most reliable (10 of 11, nothing invented), then the deadlines shown (all right, two thirds found).
- "Your" tasks: 9 of 19 were marked yours, and one row was wrong (a joke addressed to "the AI notetaker").

The checks were then corrected against those same five meetings, so the next numbers are not an independent test. Replaying the model's saved answers, 14 rows are marked **You** or **You?**. Each one cites a line that the reviewer's answer key gives to the user, or the line next to it, and together they reach 15 of the user's 23 tasks. The other tasks sit under another owner, under "Unclear", or are missing. `tests/eval/` holds the five meetings and the model's answers.

What that means when you read a note:

1. Read the quoted sentence beside each item. It is there so you can judge the item in a second.
2. **You** means a sentence pattern says the task is yours: you said you would do it, or the sentence names you as the one to do it. **You?** means a request with no name in it ("you should rerun it", or a bare "send it by Friday"). With speaker names, that line must sit next to a line of yours. Without them (audio transcribed locally) znote cannot check that. Both labels can be wrong. Also read the "Unclear" rows and the feedback section. Tasks given to "everyone", and tasks you volunteered in a recording without speaker names, are not marked.
3. A line spoken to the notetaker can still create an item. The filter knows common phrasings only.
4. Decisions are incomplete and listed in meeting order. When a later line changes one ("M7 stays in after all") or answers an open question, the earlier item says "Changed later" or "Answered later" with the time, if znote finds the link. It does not always.
5. A blank Due does not mean there is no deadline.
6. The overview at the top has no source sentences and is only checked loosely. Do not copy numbers from it.
7. Similar names (Jamie, Jaime) get mixed up, and speech-to-text errors are copied as heard.
8. These numbers come from short, tidy, made-up transcripts. On one made-up 52-minute meeting, read in seven parts, the first run did worse (74% of items shown were right, 53% found). The fixes it led to (the overview takes a sentence from every part whose overview passed the checks, up to 12, questions answered on the spot are no longer listed as open, later changes are marked, a request keeps the right owner, a part does not end right after a question or a request unless several follow each other) were checked against that run's saved answers and against a second live run of the same meeting, not on a new meeting. They are rules about words and can be wrong: an unrelated reply can make a real question look answered, and two unrelated items can be linked as "Changed later". Real meetings are messier still.

## Limits

- Audio transcribed locally has no speaker names, so a task is marked **You** only when a sentence names you ("Jamie, can you ...", "Jamie will send it"). A request without a name can still get **You?**. Times are approximate (to the nearest audio chunk).
- `.docx` and `.pdf` files are not read. Save them as text.
- The recorder cannot see which Zoom meeting you are in. It records any Zoom call that is open during a followed meeting you accepted and marked. If you are in a different call at that time, that call is recorded under the followed meeting. Stop it with `znote record stop`.
- The recorder uses the speaker and microphone Zoom uses when recording starts, or this computer's default ones when it cannot tell which Zoom uses. If you switch to another headset during the call, the rest may be silent.
- The recorder's file keeps you and everyone else on separate channels, but speech to text gets them mixed. So in a recorded meeting, too, a task is marked **You** only when a sentence names you.
- The recorder has not been tried in a real Zoom call. It looks for audio streams whose program name contains "zoom". Run `znote record` during a call to see whether it finds them.
- Only recurring series can be followed, and only from one Outlook calendar. Of a followed series, only the occurrences you accepted or organize get notes (tentative ones with `follow_tentative = true`, declined ones with `notes_for_declined = true`).
- The first run looks back 14 days (`lookback_days`) and makes a "Waiting for host material" note and an inbox folder for every followed meeting in that time for which it finds nothing. Set `lookback_days = 0` first if you want neither. `placeholder_notes = false` stops the notes and still makes the folders.
- Use znote on one computer per vault. A second computer with its own state leaves a note alone as long as it has no file of its own for that meeting. If it has one, both computers write into the same note. Sync the vault, not znote.
- znote must have seen a meeting in the calendar once: it has to run within 14 days after the meeting (`lookback_days`). A meeting it never saw gets no note, even if you save a file for it later. A meeting it did see still takes late files.
- After a meeting ends, znote waits 20 minutes (`grace_minutes`) before it calls it missed, and a file must be unchanged for 2 minutes (`settle_seconds`) before it is read. A copy that stalls for longer than that can be read too early. If a note came out short for that reason, hand the finished file over again with `znote assign`.

## Tests

```
uv run pytest
```

The tests use made-up data only. They cover the attended and absent paths, moved, canceled and declined occurrences, a late transcript, same-title and same-link meetings, an interrupted run, a repeated run, a bad file, the sign-in flows against a fake server, and a check that no join link or passcode reaches a note, the log or the state folder. `tests/test_regressions.py` and `tests/test_round3.py` hold a test for each problem from review that a test can reproduce. `tests/test_redaction_corpus.py` holds the wordings of passcodes, meeting IDs and join links that came up in review, next to the ordinary sentences that must stay unchanged. `tests/test_eval_replay.py` replays the model's saved answers for the five evaluation meetings, and `tests/test_long_meeting.py` those for a 52-minute meeting that the model reads in seven parts.

## About

Agentically engineered by me, Garrett Thrash. MIT license, see [LICENSE](LICENSE). The demo audio was made with public-domain voices (see `src/znote/demo_data/README.md`).
