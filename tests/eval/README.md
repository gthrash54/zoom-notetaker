# Evaluation transcripts

Five made-up research meetings, written by an independent reviewer to probe znote's weak spots,
together with what the local model (gemma3:4b through Ollama) answered for each on 2026-11-30.
No real person, lab, paper or result appears here. The user is "Jamie". "Jaime" is someone else,
on purpose.

- `a_lab_meeting.txt`, `b_journal_club.vtt`, `c_one_on_one.txt` (no speaker names, as local speech
  to text gives it), `d_committee.vtt`, `e_hard_lab_meeting.txt` (messy on purpose)
- `<letter>.answer.json`: the model's raw answer, before znote checked it
- `ground_truth.json`: what a careful reader would take from each meeting, written before the
  model was run

`tests/test_eval_replay.py` runs znote's checks over the saved answers, so no model is needed.
It pins down what the checks must catch and what they must not throw away. It does not measure
the model. The measured numbers are in the main README.
