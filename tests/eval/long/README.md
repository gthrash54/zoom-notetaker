# A long evaluation meeting

One made-up lab meeting of 52 minutes (553 lines, six speakers), written by an independent
reviewer to measure what happens when znote has to read a meeting in several parts. No real
person, lab, paper or result appears in it. The person running znote is "Jamie Chen", and
"Jaime Ortega" is someone else, on purpose.

- `meeting.vtt`: the meeting, as a Zoom cloud transcript
- `ground_truth.json`: what a careful reader takes from it, written before the model was run
- `answers.json`: what the local model (gemma3:4b) answered for each of the seven parts, on
  2026-12-01, with the line range it was given

`tests/test_long_meeting.py` replays those answers through znote's checks. Measured by hand on
the first run, before the fixes these tests hold: 74% of shown items right, 53% of what
mattered found.
