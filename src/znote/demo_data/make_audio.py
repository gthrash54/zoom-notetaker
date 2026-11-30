"""Build the short synthetic two-voice meeting clip used by the znote demo. Nothing here is a real meeting.

Needs `piper-tts`, the two voice files named below and ffmpeg. znote itself uses none of them.
Both voices are labeled public domain in their Piper model cards and were trained from scratch:
  en_US-norman-medium    LibriVox recordings (public domain)
  en_US-ljspeech-medium  The LJ Speech Dataset (public domain)

    python -m piper.download_voices en_US-norman-medium en_US-ljspeech-medium
    python make_audio.py
    ffmpeg -f lavfi -i anullsrc=r=22050:cl=mono -t 0.7 -c:a pcm_s16le gap.wav
    ffmpeg -f concat -safe 0 -i list.txt -c:a pcm_s16le meeting.wav
    ffmpeg -i meeting.wav -ac 1 -c:a aac -b:a 48k one-on-one-audio.m4a
"""
import wave
from pathlib import Path

from piper import PiperVoice

ADVISOR, TRAINEE = "en_US-norman-medium.onnx", "en_US-ljspeech-medium.onnx"
LINES = [
    (ADVISOR, "Thanks for staying on. Let's keep this short. First, the retreat poster."),
    (TRAINEE, "The draft is done. I still need the final figure from Marcus."),
    (ADVISOR, "Okay. Jamie, please send me the poster draft by Thursday so I can review it."),
    (TRAINEE, "Will do. I will send it Thursday morning."),
    (ADVISOR, "On your analysis, the effect looks real, but I would add a control with shuffled labels before you write it up."),
    (ADVISOR, "We also decided to submit the abstract to the spring symposium. The deadline is January fifteenth."),
    (TRAINEE, "Got it. Should we include the pilot data, or wait for the full data set?"),
    (ADVISOR, "I am not sure yet. Let's leave that open until we see the numbers next week."),
    (ADVISOR, "One more thing. I will email the administrator about the travel funding."),
    (TRAINEE, "Thank you. That is everything from me."),
]
voices = {name: PiperVoice.load(name) for name in (ADVISOR, TRAINEE)}
parts = []
for i, (voice, text) in enumerate(LINES):
    part = Path(f"line{i:02d}.wav")
    with wave.open(str(part), "wb") as out:
        voices[voice].synthesize_wav(text, out)
    parts.append(part)
Path("list.txt").write_text("".join(f"file '{part}'\nfile 'gap.wav'\n" for part in parts))
