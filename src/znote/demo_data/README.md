# Demo data

Everything in this folder is made up for the demo and the tests. No real meeting, lab, person,
paper, link or passcode appears here. "Jamie" stands in for the person running znote, so the
demo can show how tasks are assigned.

`one-on-one-audio.m4a` is synthetic speech, made by `make_audio.py` with Piper and two of its
voices: `en_US-norman-medium` (trained from scratch on LibriVox recordings) and
`en_US-ljspeech-medium` (trained from scratch on the LJ Speech Dataset). Both voices and both
datasets are labeled public domain in the Piper model cards (read 2026-11-30 at
huggingface.co/rhasspy/piper-voices). The script needs `piper-tts`, the two voice files and
ffmpeg, none of which znote itself uses.

Speech to text gets two phrases of this clip slightly wrong. That is left in on purpose: real
recordings do the same.
