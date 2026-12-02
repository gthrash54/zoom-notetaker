# What Zoom allows, and what znote does with it

Read from Zoom's own pages on 2026-11-30, and checked a second time against the page source the same day. Text in quotation marks is Zoom's wording. Nothing here was tested in a live meeting, so treat every route as "documented", not "proven", until you try it once with a host. Zoom renames things often: "local recording" is now "computer recording", and "AI Companion" is now "Zoom AI". Some Zoom pages still use the old names.

Support articles are cited by number. `KB0085675` means
`https://support.zoom.com/hc/en/article?id=zm_kb&sysparm_article=KB0085675`.

## Short version

| Route | Free? | Works when you are absent? | Used by znote |
|---|---|---|---|
| Meeting SDK bot that joins for you | Not supported for bots or notetakers (Zoom's usage policy) | n/a | No |
| Realtime Media Streams (RTMS) | No. Needs a Developer Pack with credits | No, unless the host authorizes the app with their own account | No |
| You record to your computer, host permitting | Yes | No | Yes |
| You save the meeting transcript, host permitting | Yes | No | Yes |
| Host sends you a transcript, recording or summary | Yes for you | Yes | Yes, through the inbox |
| Host's Zoom AI summary, shared automatically with invitees | Yes for you | Unclear in Zoom's docs. Test it once | Yes, through the inbox |
| znote records this computer's audio while you attend (`znote record`) | Yes | No | Yes, for series you mark, or every call with `every_call` |

## Recording this computer's audio

This is not a Zoom integration. While your own Zoom app has a call open during a followed meeting you marked, znote records what plays on the speaker or headset Zoom uses and, unless `microphone = false`, the microphone Zoom uses (the system's default devices when it cannot tell which ones Zoom uses), with ffmpeg through PipeWire or PulseAudio. Nothing joins the meeting and Zoom's recording permission does not apply, so nobody sees a recording notice. You tell the group. It starts only while your own Zoom app has both a playback and a recording stream open (how Zoom opens and pauses these streams has not been checked in a real call), stops about 30 seconds after those streams close or pause (at once after the scheduled end, or in a call that is no followed meeting, and there also when all of Zoom's streams are new, which it takes for another call. It notices stream changes within about a second through PipeWire's stream events, and checks every 10 seconds), starts a new file at once when Zoom moves to other devices (a headset. After the scheduled end, only when the stream numbers show the same call), and cannot tell which meeting the call is during its scheduled time. See "When you attend, without Zoom's recording" in the README.

## Routes znote does not use

### Meeting SDK

Under the heading "Meeting SDK usage policy", Zoom's Linux Meeting SDK page says: "The Meeting SDK is designed for human use cases and does not support bots or AI notetakers. To build an AI notetaker application or access realtime media, use Zoom RTMS (Real-time media streams)."

Zoom's developer blog adds: "Beginning March 2, 2026, apps joining meetings outside their account must be authorized." A bot that joins as you would also show up as a participant, which is the opposite of what a missed meeting calls for.

Sources: <https://developers.zoom.us/docs/meeting-sdk/linux/>, <https://developers.zoom.us/blog/transition-to-obf-token-meetingsdk-apps/>

### Realtime Media Streams (RTMS)

RTMS is Zoom's supported way to get live audio and transcripts into an app. It fails two of this project's rules.

**It is not free.** "To use RTMS, you'll need credits on your account." The getting-started page lists "An active Zoom Developer Pack subscription with sufficient credits." The troubleshooting page says "All paid plans require an active Zoom Developer Pack subscription to use RTMS." and "RTMS is not available on Basic accounts." A free trial exists (the page names "Free trial: 5 concurrent streams" and the error cause "Expired Developer Pack trial"), so it ends. The pricing page is interactive and its plain text shows no price. On Zoom's developer forum, staff list pay-as-you-go and credit plans.

**You cannot start it for a meeting you are not in.** To start a stream through the REST API, "The participant is an invitee to the meeting." and "The participant has already joined the meeting. The host or designated alternate host must be present." The host is asked each time, unless they chose to always allow it in their meetings. The changelog entry dated Jan 22, 2026 ("Apps can now start RTMS for a host before they join a meeting") removes the need for the host to be present, in meetings that allow joining before the host. But the app then needs "a meeting host's OAuth access token", which means the host signs in to your app with their own Zoom account. "Alternative hosts still require in-meeting presence to start RTMS."

**Another account's meeting.** Zoom documents this case. An account admin can let an app start in "Externally hosted meetings" that the account's users attend, the user must be on the invitation list, and the outside host is still asked. You must be in the meeting, so this does not help when you are absent. To be installed by a host on another account, an app must also pass Zoom's Marketplace review.

The admin switches involved are "Share realtime meeting content with apps" and the list "Apps that access content in meetings", where each app is set to "Always ask" or "Always allow".

Sources: <https://developers.zoom.us/docs/rtms/>, <https://developers.zoom.us/docs/rtms/meetings/getting-started/>, <https://developers.zoom.us/docs/rtms/meetings/work-with-streams/>, <https://developers.zoom.us/docs/rtms/troubleshooting/>, <https://developers.zoom.us/docs/rtms/meetings/ux-host-admin-tools-ctrls/>, <https://developers.zoom.us/changelog/rtms/january-18-2026/>, <https://zoom.us/pricing/developer>

### Other things checked

- **A Zoom API that lists what was shared with you.** Not found. "List all recordings" lists a user's own cloud recordings. Nothing in the Meetings or Chat API reference mentions recordings, transcripts or summaries shared with the caller.
- **Zoom's MCP server.** It can read "meetings you hosted or that the host shared with you", but it needs "a licensed user" on a paid Zoom plan, so it is not a zero-cost route for everyone. If your institution gives you a licensed seat, it could one day fill the inbox automatically. znote does not use it.
- **Zoom "My Notes".** It transcribes a meeting you joined, not one you missed, and its requirements list Windows and macOS, not Linux.
- **Recording the meeting some other way.** Unless you turn on the optional recorder, znote does not capture system audio. It never captures the screen. Zoom's own recording "will always notify meeting participants that a meeting is being recorded" (KB0068228). A side recording would not, and recording laws and your institution's rules apply to you whatever tool you use.

## Routes znote uses

### 1. You attend and record to your computer

- The host allows it in the meeting: Participants, then "More" next to your name, then "Allow Record" (KB0076922). You then choose More, Record, "Record to this computer". If nothing was arranged, "Request to record to this computer" asks the host on the spot (KB0062674).
- Files go to `~/Documents/Zoom` on Linux (KB0063423). The video is "named video[random number].mp4 by default" and the audio "audio[random number].m4a" (KB0064394).
- Zoom converts the recording after the meeting ends. Unconverted recordings show up as `double_click_to_convert_01.zoom` files (KB0061761). znote waits for those to disappear and until no file in the folder has changed for two minutes.
- Zoom does not document the name of the per-meeting folder. On the author's Linux machine it is `YYYY-MM-DD HH.MM.SS <meeting name>`, and znote reads the start time from that. If Zoom changes the pattern, znote finds nothing and the meeting shows as waiting. It does not guess. You can still hand the folder over with `znote assign`.

### 2. You attend and save the transcript

Since late May 2026 Zoom's "Meeting transcript" feature replaces saved captions (KB0085668, KB0085675).

- "Transcripts are not enabled by default–a host or admin must explicitly turn them on."
- Saving depends on two host settings: participants must be allowed to view the transcript during the meeting, and "Allow saving of transcripts to computer by" must include you. Its choices run from the host only to "all meeting participants". If you are outside the host's organization, only that last choice includes you.
- Transcription has to be running. The host can start it, set it to start for all meetings, or you click "Request transcription" and the host gets a prompt.
- You: More, then Transcript, then "Save transcript" at the bottom of the panel. "The .TXT file will be saved to your device", in the same `Documents/Zoom` folder (KB0085682).
- Zoom does not document the file's name, whether it lands in a per-meeting folder, or its text format. The older "saved captions" went into the meeting's own folder, whose name carries the start time, and znote files those by that time. Its parser accepts the common shapes (`[Name] 10:02:31`, `10:02:31 Name: words`, `Name: words`, plain lines). This is untested with a real file.
- A transcript lying loose in the recording folder usually has no start time in its name. znote then does not file it by itself. If it was saved during a followed meeting that still has no note, or up to six hours after one ended, `znote status` names that meeting and prints the command to confirm it (when two meetings fit, one command for each). (A name with a date and a time in it, such as `2026-12-03 15.01 transcript.txt`, is matched by that time.)
- znote makes a meeting's note from its transcript after the meeting's scheduled end (from a file you assign by hand, sooner). If you saved it more than once by then, the last save counts, also when Zoom gave it a new name in the same folder (a `.vtt` is read before any other file. Among the others, a name with "caption" or "transcript" in it comes first. Among equals, the one saved last). Saves loose in the Zoom folder with a date and a time in their names are matched one by one by that time: when two fit one meeting, its note uses the first by name, and `znote status` offers the other to assign. A save after that is read again when the transcript znote would pick now is larger than the one the note was made from, also when it has a new name. Other transcript files of that meeting do not count, and while the meeting's summary is still pending, the transcript it first saved is kept. The earlier file stays where it is.

### 3. The host sends you something after the meeting

Any of these works when you were absent. Save what you get into the meeting's folder in the znote inbox.

- **A written summary, shared by hand.** In the Zoom web portal the host opens Summaries and uses "Share: Send the summary through email." (KB0058013). One click per meeting for the host, and it does not depend on whether you attended.
- **The meeting transcript as a file.** With "Meeting transcript" on, the host can download each transcript "as a VTT file" from their Recording and Transcripts page, and "These transcripts cannot be shared directly through Zoom", so the host sends you the file (KB0085675). No cloud recording is needed. A full transcript gives znote much more than a summary.
- **A cloud recording.** Cloud recordings "are only available to the host of the session" until shared (KB0058550). The host opens the recording, chooses "Share", adds you under "Share with specific people", and turns on "Viewers can download" and "Viewers can see transcript" (KB0067567). Zoom's docs do not say a viewer can download the transcript file. If you can only download the video, znote transcribes its audio locally. With "Create audio transcript" on, "the transcript is saved as a separate VTT file with the cloud recording" (KB0065911).
- **The summary in the meeting's chat.** If the host's account keeps meeting chats, the summary is also "posted to the meeting's dedicated group chat in Chat" (KB0058013). Invitees in the host's organization can open that chat. Copy the text into a .txt file in the meeting's inbox folder, with a name that does not contain the word "chat" (znote skips files named like Zoom's saved chat). A name with "summary" or "recap" in it as a word of its own (meeting-summary.txt, meeting recap.txt) is read as a written summary. Any other name (meeting-notes.txt, also zoomsummary.txt) is read as a transcript, which comes before audio. Whether an invitee who did not attend sees it is not stated.

Files downloaded from a cloud recording are usually named like `GMT20261203-150130_Recording.transcript.vtt`. Zoom does not document this pattern. Forum users report it. znote reads the UTC start time from such names. A name with a local date and time (`2026-12-03 15.01 sync.vtt`) is matched by time too. A file in the inbox whose name has only a date, or none, is not filed by itself: save it into the meeting's own inbox folder, or use the command `znote status` prints for it (the entry is shown for 14 days).

### 4. The host's Zoom AI summary, shared automatically

- Host setting, under Settings, Zoom AI, Meeting: "Meeting summary with AI", with "Auto-start when meeting starts" and "Automatically share summary with". The host's choices are "Only me (meeting host)", "Only meeting host, co-hosts, and alternative hosts", "Only meeting host and meeting invitees in our organization" and "All meeting invitees including those outside of our organization" (KB0057960).
- "Meeting summaries are sent through email" and can also be read in the Zoom web portal under Profile, Summaries, "Shared with me" (KB0058013).
- The catch for a missed meeting: Zoom's docs do not say that an invitee who did not attend gets the summary. They say "Participants must be signed in to their Zoom account during the meeting to receive the summary automatically". Test this once before you count on it. If it does not reach you, the host can share each summary by hand (route 3).
- The email may hold only a link that "requires authentication before viewing". Then open the link and save the summary text itself into the meeting's inbox folder. A saved `.eml` holds only what the email holds. An email with the summary in it can be saved as `.eml`. On its own, its text is what the summary is made from. Saved next to a transcript or a recording, the summary is made from that, and the email is only shown with the source text. If that transcript or recording turns out to have no words in it, the email is used instead. It goes into the note's source section only if `transcript_in_note = true`. The summary itself can repeat a short email whole.

## What to ask the organizer, once per series

Two kinds of settings are involved. Scheduling options (automatic recording, alternative hosts, "Automatically start Zoom AI") are saved on the series and cover every occurrence, because "each occurrence uses the same meeting ID and settings" (KB0064248). For automatic recording Zoom says a change in general settings "will not apply to existing meetings", so the host edits the series itself and chooses "all meetings in this series" (KB0067954). The other asks are settings on the host's own account and apply to the meetings that host runs. Zoom does not say whether they reach meetings that were already scheduled.

Every one of these depends on the host's plan and on what their account admin has locked.

**For meetings you attend, pick one:**

1. **A transcript you can save.** In the host's Zoom web settings: Meeting, In Meeting (Advanced), "Meeting transcript" on. Then allow participants to view transcripts during the meeting, set "Allow saving of transcripts to computer by" to a choice that includes you, and set transcripts to be generated for all meetings. Zoom lists Pro, Business and Enterprise accounts for this feature.
2. **Permission to record.** In the host's settings: Recording, "Record to computer files", then under "Who can request host permission to record?" tick "Internal meeting participants" and "Auto approve their permission requests" (KB0063640). If you are on a different Zoom account than the host, the host needs "External meeting participants" instead. You still click Record in each meeting.

**For meetings you miss, pick one:**

1. **The host sends the transcript file or shares the summary after each meeting** (route 3). Nothing to set up, one action per meeting.
2. **Cloud recording with a transcript.** On the series: Options, "Automatically record meeting", "In the cloud". In the host's settings: "Create audio transcript" on. After each meeting the host shares the recording with you, with "Viewers can download" and "Viewers can see transcript" on. The host must be a licensed user on a paid account.
3. **Zoom AI summary by email.** On the series: "Automatically start Zoom AI", "Automatically start meeting summary" (KB0060700). In the host's settings: "Automatically share summary with" set to a choice that includes you, with the email notification on. You must be on the original invitation. See the catch in route 4.
4. **Alternative host.** The host adds you as an alternative host of the series and ticks "Meeting cloud recording" and "Meeting summary" (KB0067027). Zoom says an alternative host can "manage" these, but not where you would find them, so test it. Both of you must be licensed users on the same Zoom account, it covers the whole series, and it also lets you start the meeting in the host's place.
