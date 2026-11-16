#!/usr/bin/env python3
"""Render each frame's narration to a WAV, and write the timing manifest the video is built from.

**The timing model, and why it is one sentence per frame.** Every frame in ``scenes.json`` carries its
own ``narration``, and this script turns each into exactly one WAV. The video is then assembled from
those WAVs, so frame *i* is on screen for the length of WAV *i* plus a fixed lead-in and tail. There
is no edit decision to get wrong and no "does the audio line up" question to answer afterwards: the
audio *is* the timeline, and alignment is a property of the construction rather than a thing checked
afterwards. That is the whole reason narration is per-frame rather than per-scene.

The one thing that has to be true for that to work is that each WAV measures its own real duration
rather than an estimate, so the duration comes from reading the written file's frames — not from a
word count or a characters-per-second guess.

Usage::

    uv run --directory backend --locked python demo/narrate.py

Piper is invoked through ``uvx`` (``uvx --from piper-tts piper``) rather than added to
``backend/pyproject.toml``: the demo is a documentation artefact, and putting a TTS engine in the
application's locked dependency set would make every ``make setup`` pay for it. That is plan Q3's
answer, and the reason the voice model lives in a gitignored directory: 63 MB of ONNX weights do not
belong in a repository whose data bundle is 2.4 MB. The *script* is committed, so re-synthesis is
always possible; the audio is committed too, so the video can be rebuilt with no network.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import wave
from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent
SCENES = DEMO_DIR / "scenes.json"
BUILD = DEMO_DIR / "build"
AUDIO = BUILD / "audio"
RAW = AUDIO / "raw"

#: The voice, and where its weights are expected. The model card is `rhasspy/piper-voices`
#: (MIT-licensed repository); see `docs/visual-demo.md`'s attribution note.
VOICE = "en_US-amy-medium"
VOICE_DIR = DEMO_DIR / "voices"
MODEL = VOICE_DIR / f"{VOICE}.onnx"
VOICE_URL = (
    "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium"
)

#: How long the narration is preceded and followed by, in each frame's segment. The lead-in gives the
#: viewer a beat to see the screen before the voice starts; the tail stops one sentence landing on
#: top of the next frame's.
LEAD_IN_S = 0.70
TAIL_S = 0.60

#: A floor, so a short sentence does not produce a frame that flickers past. The shot list is written
#: so this is never the binding constraint; it exists so a trimmed script cannot produce a 2 s shot.
MIN_FRAME_S = 6.0


def log(message: str) -> None:
    """One line of progress, on stderr so a caller can pipe stdout."""
    print(message, file=sys.stderr, flush=True)


def require_tools() -> None:
    """Fail with the actionable sentence if piper or the voice weights are missing."""
    if not MODEL.exists():
        raise SystemExit(
            f"the voice model is missing: {MODEL}\n"
            f"  fetch it with:\n"
            f"    mkdir -p {VOICE_DIR} && for f in {VOICE}.onnx {VOICE}.onnx.json; do\n"
            f"      curl -sSL -o {VOICE_DIR}/$f {VOICE_URL}/$f\n"
            f"    done"
        )
    if shutil.which("uvx") is None:
        raise SystemExit("uvx is not on PATH; it ships with uv, which the README lists as a prerequisite")


def synth(text: str, out: Path) -> None:
    """Render one sentence to ``out`` with piper, reading the text from stdin.

    ``--sentence-silence 0.25`` is piper's own default for a pause between sentences; it is spelled
    here because a one-sentence frame is all sentence and the pause is what keeps two consecutive
    frames' voices from running together.
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        [
            "uvx",
            "--from",
            "piper-tts",
            "piper",
            "--model",
            str(MODEL),
            "--output_file",
            str(out),
            "--sentence-silence",
            "0.25",
        ],
        input=text.encode("utf-8"),
        capture_output=True,
    )
    if completed.returncode != 0:
        raise SystemExit(
            "piper failed:\n"
            f"  stdout: {completed.stdout.decode('utf-8', 'replace').strip()}\n"
            f"  stderr: {completed.stderr.decode('utf-8', 'replace').strip()}"
        )


def wav_seconds(path: Path) -> float:
    """The exact duration of a WAV, from its own frame count — never estimated."""
    with wave.open(str(path), "rb") as handle:
        frames = handle.getnframes()
        rate = handle.getframerate()
    if rate <= 0:
        raise SystemExit(f"{path} reports a sample rate of {rate}")
    return frames / rate


def main() -> None:
    """Synthesize every frame's narration and write ``build/audio/segments.json``."""
    require_tools()
    spec = json.loads(SCENES.read_text(encoding="utf-8"))
    RAW.mkdir(parents=True, exist_ok=True)

    segments: list[dict[str, object]] = []
    cursor = 0.0
    for scene in spec["scenes"]:
        for frame in scene["frames"]:
            name = f"{scene['id']}-{frame['name']}"
            wav = RAW / f"{name}.wav"
            text = frame["narration"].strip()
            if not text:
                raise SystemExit(f"{name} has no narration; every frame needs a sentence")
            if not wav.exists() or wav.stat().st_mtime < SCENES.stat().st_mtime:
                log(f"  synthesizing {name} ({len(text.split())} words)")
                synth(text, wav)
            narration_s = wav_seconds(wav)
            duration_s = max(narration_s + LEAD_IN_S + TAIL_S, MIN_FRAME_S)
            segments.append(
                {
                    "scene": scene["id"],
                    "frame": frame["name"],
                    "title": scene["title"],
                    "route": scene["route"],
                    "narration": text,
                    "reveals": frame["reveals"],
                    "ocr": frame["ocr"],
                    "image": f"frames/{name}.png",
                    "wav": f"audio/raw/{name}.wav",
                    "narration_s": round(narration_s, 3),
                    "duration_s": round(duration_s, 3),
                    "start_s": round(cursor, 3),
                    "narration_start_s": round(cursor + LEAD_IN_S, 3),
                    "lead_in_s": LEAD_IN_S,
                    "tail_s": TAIL_S,
                }
            )
            cursor += duration_s
            log(f"  {name:28s} narration {narration_s:6.2f} s  segment {duration_s:6.2f} s")

    manifest = {
        "voice": VOICE,
        "lead_in_s": LEAD_IN_S,
        "tail_s": TAIL_S,
        "min_frame_s": MIN_FRAME_S,
        "total_s": round(cursor, 3),
        "segments": segments,
    }
    AUDIO.mkdir(parents=True, exist_ok=True)
    (AUDIO / "segments.json").write_text(f"{json.dumps(manifest, indent=1)}\n", encoding="utf-8")
    log(
        f"\nwrote {len(segments)} narration segment(s), {cursor:.1f} s total, "
        f"to {AUDIO / 'segments.json'}"
    )


if __name__ == "__main__":
    main()
