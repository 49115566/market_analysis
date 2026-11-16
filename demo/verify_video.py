#!/usr/bin/env python3
"""Verify the *finished* video, not the pieces it was built from.

`capture.mjs` checks the frames before they are written, and `assemble.py` checks each clip's frame
count as it encodes it. Neither of those can tell you that the file a reader will actually open shows
the right screen while its narration talks about it. This script closes that loop, and it exists
because the two failure modes worth fearing here are exactly the ones that survive every upstream
check:

* **A still that does not match its voice.** Segment *i* should show frame *i*. A concatenation that
  dropped or reordered a clip, or a clip that encoded as a frozen last frame, would pass every
  frame-count assertion and still be wrong. So: seek into the encoded MP4 at the midpoint of each
  segment, OCR that frame, and require the segment's own token to be there.
* **Narration that drifts off its picture.** The mix lays each WAV at `narration_start_s`. If an
  offset were wrong, the voice would describe the previous screen. So: decode the final audio and
  measure where speech actually begins in each segment, then compare against the manifest.

Everything here reads only `demo/build/visual-demo.mp4` and `demo/build/audio/segments.json`, so it
verifies the artefact rather than the intent.

Usage::

    python3 demo/verify_video.py            # all checks
    python3 demo/verify_video.py --quiet    # failures only
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

DEMO_DIR = Path(__file__).resolve().parent
BUILD = DEMO_DIR / "build"
VIDEO = BUILD / "visual-demo.mp4"
SEGMENTS = BUILD / "audio" / "segments.json"

WIDTH = 1920
HEIGHT = 1080
FPS = 30

#: How close a measured speech onset must be to the manifest's `narration_start_s`.
#: 250 ms is a fifth of a second: tighter than any human would notice, loose enough that the
#: 10 ms envelope analysis below is not fighting its own resolution.
ONSET_TOLERANCE_S = 0.25

#: How well a segment's own narration envelope must correlate with the mix at its cue, before that
#: mix is accepted as *this* segment's audio. A correct placement scores far above this (measured:
#: 0.8–0.99); matching a segment against a neighbouring sentence's audio scores well below it.
MIN_CORRELATION = 0.45

#: Speech must be this much louder than the music-only window before it. The bed is mixed ~14 LUFS
#: under the voice, so this is a wide margin rather than a tuned one.
MIN_ONSET_DB = 4.0

#: Integrated loudness of the finished mix. The narration is normalised to -16 LUFS and the bed sits
#: well under it, so the programme should land in this band; outside it, one of the two halves is
#: missing or at the wrong level.
LOUDNESS_BAND = (-22.0, -13.0)


def log(message: str) -> None:
    """One line of progress, on stderr."""
    print(message, file=sys.stderr, flush=True)


def ffmpeg(args: list[str], *, binary: bool = False) -> bytes | str:
    """Run ffmpeg/ffprobe, raising with its own last lines on failure."""
    completed = subprocess.run(args, capture_output=True, timeout=600)
    if completed.returncode != 0:
        tail = completed.stderr.decode("utf-8", "replace").strip().splitlines()[-8:]
        raise SystemExit(f"command failed: {' '.join(args[:5])} …\n" + "\n".join(tail))
    return completed.stdout if binary else completed.stdout.decode("utf-8", "replace")


def probe() -> dict:
    """The container and stream facts, straight from ffprobe."""
    raw = ffmpeg(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height,r_frame_rate,nb_frames,duration,"
            "sample_rate,channels",
            "-show_entries",
            "format=duration,size",
            "-of",
            "json",
            str(VIDEO),
        ]
    )
    data = json.loads(str(raw))
    streams = data.get("streams", [])
    return {
        "video": next((s for s in streams if s.get("codec_type") == "video"), None),
        "audio": next((s for s in streams if s.get("codec_type") == "audio"), None),
        "duration": float(data.get("format", {}).get("duration", 0.0)),
        "size": int(data.get("format", {}).get("size", 0)),
    }


def ocr_frame(at_seconds: float, scratch: Path) -> str:
    """The text visible at one moment of the finished video."""
    frame = scratch / "frame.png"
    ffmpeg(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-ss",
            f"{at_seconds:.3f}",
            "-i",
            str(VIDEO),
            "-frames:v",
            "1",
            str(frame),
        ],
        binary=True,
    )
    prepared = scratch / "ocr.png"
    ffmpeg(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(frame),
            "-vf",
            # The encoded frame is 1080p — half the source's 2160 — so OCR runs at native size here
            # rather than the 0.75 the frame checker uses on the 4K stills.
            "format=gray,negate",
            str(prepared),
        ],
        binary=True,
    )
    completed = subprocess.run(
        ["tesseract", str(prepared), "-"], capture_output=True, text=True, timeout=180
    )
    if completed.returncode != 0:
        raise SystemExit(f"tesseract failed: {completed.stderr.strip()}")
    return " ".join(completed.stdout.split())


def decode_audio(rate: int = 8000) -> np.ndarray:
    """The final mix as mono float32, at a rate low enough to make alignment analysis cheap.

    8 kHz keeps everything that matters for speech energy and turns a four-minute file into a
    single megabyte of floats.
    """
    return decode_any(VIDEO, rate)


def decode_any(path: Path, rate: int = 8000) -> np.ndarray:
    """Any audio file as mono float32 at `rate`."""
    raw = ffmpeg(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(rate),
            "-f",
            "f32le",
            "-",
        ],
        binary=True,
    )
    samples = np.frombuffer(raw, dtype=np.float32)
    if samples.size == 0:
        raise SystemExit(f"{path} decoded to no audio samples")
    return samples


def envelope(samples: np.ndarray, rate: int, frame_s: float = 0.01) -> np.ndarray:
    """Frame RMS, as a 100 Hz envelope.

    Alignment is measured on the envelope rather than on the waveform because the mix has been
    loudness-normalised, compressed and limited: the samples are not the WAV's samples any more, but
    the shape of "where the speech is" survives all three.
    """
    step = max(1, int(rate * frame_s))
    usable = (samples.size // step) * step
    if usable == 0:
        raise SystemExit("audio is shorter than one analysis frame")
    frames = samples[:usable].reshape(-1, step).astype(np.float64)
    return np.sqrt(np.mean(frames**2, axis=1))


def measure_offset(
    final_env: np.ndarray,
    segment_env: np.ndarray,
    expected_s: float,
    frame_s: float,
    search_s: float = 1.5,
) -> dict:
    """Where a segment's speech actually sits, by envelope cross-correlation.

    **This measures rather than estimates.** The earlier version of this check looked for the first
    loud window and compared it to the cue, which reported a constant +0.3 s "error" on nine of
    sixteen segments — a bias of the *detector* (a sentence's first phoneme is quiet, so the crossing
    came a few hundred milliseconds in), not a drift in the audio. Correlating the segment's own
    envelope against the finished mix finds the lag that actually minimises the difference, which is
    the quantity of interest.

    Returns the best lag in seconds and the normalised correlation there. A true alignment scores
    near 1; a segment matched to its neighbour's audio scores far lower.
    """
    if segment_env.size == 0:
        raise SystemExit("a segment has an empty envelope")
    search_frames = int(search_s / frame_s)
    centre = int(expected_s / frame_s)
    first = max(0, centre - search_frames)
    last = min(final_env.size, centre + search_frames + segment_env.size)
    if last - first < segment_env.size:
        raise SystemExit(
            f"the mix ends before the segment at {expected_s:.2f} s could be located"
        )

    window = final_env[first:last].astype(np.float64)
    template = segment_env.astype(np.float64)
    # Both sides are mean-removed, so the correlation is about shape rather than about level: the
    # mix's compression changes the second without touching the first.
    window = window - window.mean()
    template = template - template.mean()
    denominator = np.linalg.norm(template)
    if denominator == 0:
        raise SystemExit("a segment's envelope is constant, so it cannot be located")

    scores: list[float] = []
    for offset in range(max(0, window.size - template.size + 1)):
        chunk = window[offset : offset + template.size]
        norm = float(np.linalg.norm(chunk))
        scores.append(0.0 if norm == 0 else float(np.dot(chunk, template) / (norm * denominator)))
    if not scores:
        raise SystemExit(f"the segment at {expected_s:.2f} s does not fit in the mix")
    best = int(np.argmax(scores))
    lag_s = (first + best - centre) * frame_s
    return {
        "lag_s": round(lag_s, 3),
        "score": round(scores[best], 3),
        "runner_up": round(max(scores[:best] + scores[best + 1 :], default=0.0), 3),
    }


def token_present(text: str, token: str, max_edits: int = 1) -> bool:
    """Whether `token` appears in `text`, allowing OCR's own noise.

    An exact `in` test is too strict for a frame that has been resized from a 4K capture to 1080p and
    re-encoded: tesseract reads the correct heading "Market Analysis" as "Market Anallysis", and
    failing that as "the frame is wrong" would make this check report a defect where the defect is in
    the reader. One edit of slack per word keeps the check meaningful — a frame showing a *different*
    screen does not accidentally produce the token — without turning OCR quality into a build failure.
    """
    needle = token.lower()
    haystack = text.lower()
    if needle in haystack:
        return True
    if max_edits == 0 or len(needle) < 4:
        return False
    for word in haystack.split():
        stripped = word.strip(".,;:()[]{}'\"—-")
        if abs(len(stripped) - len(needle)) > max_edits:
            continue
        if edit_distance(stripped, needle) <= max_edits:
            return True
    return False


def edit_distance(left: str, right: str) -> int:
    """Levenshtein distance, two rows at a time — the strings here are single words."""
    previous = list(range(len(right) + 1))
    for i, char_left in enumerate(left, start=1):
        current = [i]
        for j, char_right in enumerate(right, start=1):
            current.append(
                min(
                    previous[j] + 1,
                    current[j - 1] + 1,
                    previous[j - 1] + (char_left != char_right),
                )
            )
        previous = current
    return previous[-1]


def integrated_loudness() -> float:
    """The finished programme's integrated loudness, from ffmpeg's own EBU R128 measurement."""
    output = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "info",
            "-i",
            str(VIDEO),
            "-vn",
            "-af",
            "loudnorm=print_format=summary",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    for line in output.stderr.splitlines():
        if "Input Integrated" in line:
            # "Input Integrated:    -16.2 LUFS"
            token = line.split(":", 1)[1].strip().split()[0]
            return float(token)
    raise SystemExit("ffmpeg did not report an integrated loudness")


def main() -> None:
    """Run every check and report; exit non-zero on any failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quiet", action="store_true", help="print failures only")
    args = parser.parse_args()

    def say(message: str) -> None:
        if not args.quiet:
            log(message)

    if not VIDEO.exists():
        raise SystemExit(f"{VIDEO} does not exist; run `python3 demo/assemble.py` first")
    if not SEGMENTS.exists():
        raise SystemExit(f"{SEGMENTS} is missing; run `python3 demo/narrate.py` first")

    manifest = json.loads(SEGMENTS.read_text(encoding="utf-8"))
    segments = manifest["segments"]
    problems: list[str] = []

    # --- 1. The container is what the shot list says it is -------------------------------------
    info = probe()
    video = info["video"] or {}
    audio = info["audio"] or {}
    expected_frames = sum(
        round(segment["duration_s"] * FPS) for segment in segments
    )
    say(f"container: {video.get('codec_name')} {video.get('width')}x{video.get('height')} "
        f"@ {video.get('r_frame_rate')}, {info['duration']:.2f} s, {info['size'] / 1e6:.1f} MB")
    if (video.get("width"), video.get("height")) != (WIDTH, HEIGHT):
        problems.append(
            f"resolution is {video.get('width')}x{video.get('height')}, expected {WIDTH}x{HEIGHT}"
        )
    if video.get("r_frame_rate") != f"{FPS}/1":
        problems.append(f"frame rate is {video.get('r_frame_rate')}, expected {FPS}/1")
    if audio is None or audio.get("codec_type") != "audio":
        problems.append("the file has no audio stream")
    else:
        say(f"audio: {audio.get('codec_name')} {audio.get('sample_rate')} Hz "
            f"{audio.get('channels')} ch")
    encoded_frames = int(video.get("nb_frames") or 0)
    if encoded_frames != expected_frames:
        problems.append(f"the video holds {encoded_frames} frames, expected {expected_frames}")
    else:
        say(f"frame count: {encoded_frames} — exactly the sum of the 16 segments")
    if abs(info["duration"] - float(manifest["total_s"])) > 0.5:
        problems.append(
            f"duration is {info['duration']:.2f} s, the manifest says {manifest['total_s']:.2f} s"
        )

    # --- 2. Every segment shows the screen its narration describes ------------------------------
    rate = 8000
    frame_s = 0.01
    final_env = envelope(decode_audio(rate), rate, frame_s)
    say(f"\nper-segment checks ({len(segments)} segments):")
    with tempfile.TemporaryDirectory() as scratch_dir:
        scratch = Path(scratch_dir)
        for index, segment in enumerate(segments):
            label = f"{segment['scene']}-{segment['frame']}"
            midpoint = float(segment["start_s"]) + float(segment["duration_s"]) / 2.0

            text = ocr_frame(midpoint, scratch)
            token = segment["ocr"]
            picture_ok = token_present(text, token)
            if not picture_ok:
                problems.append(
                    f"{label}: the frame at {midpoint:.1f} s does not contain {token!r}; "
                    f"it reads {text[:160]!r}"
                )

            # The segment's own WAV is the template: find where that envelope sits in the mix.
            wav = BUILD / segment["wav"]
            segment_env = envelope(decode_any(wav, rate), rate, frame_s)
            placed = measure_offset(
                final_env, segment_env, float(segment["narration_start_s"]), frame_s
            )
            # Two independent facts, and both matter. `lag_s` is *where* the voice is; `score` is
            # *whether that voice is this segment's at all* — a segment matched against its
            # neighbour's audio could still land near its cue while being the wrong sentence.
            timing_ok = abs(placed["lag_s"]) <= ONSET_TOLERANCE_S
            if not timing_ok:
                problems.append(
                    f"{label}: speech sits {placed['lag_s']:+.2f} s from its cue "
                    f"(tolerance ±{ONSET_TOLERANCE_S} s)"
                )
            if placed["score"] < MIN_CORRELATION:
                problems.append(
                    f"{label}: this segment's narration does not match the audio at its cue "
                    f"(correlation {placed['score']:.2f} < {MIN_CORRELATION}; "
                    f"next best {placed['runner_up']:.2f})"
                )
            say(
                f"  {label:26s} @{midpoint:6.1f}s  picture {'ok' if picture_ok else 'WRONG':5s}"
                f"  offset {placed['lag_s']:+5.2f} s  match {placed['score']:.2f}"
                f" (next {placed['runner_up']:.2f})"
                f"  {'ok' if picture_ok and timing_ok and placed['score'] >= MIN_CORRELATION else 'FAILED'}"
            )

    # --- 3. The programme is at a sane level ---------------------------------------------------
    loudness = integrated_loudness()
    say(f"\nintegrated loudness: {loudness:.1f} LUFS")
    if not (LOUDNESS_BAND[0] <= loudness <= LOUDNESS_BAND[1]):
        problems.append(
            f"integrated loudness is {loudness:.1f} LUFS, outside {LOUDNESS_BAND[0]}…"
            f"{LOUDNESS_BAND[1]} — narration or bed is missing or mis-levelled"
        )

    if problems:
        log("")
        for problem in problems:
            log(f"FAILED {problem}")
        raise SystemExit(f"\n{len(problems)} video check(s) failed")
    say(
        f"\nverified {VIDEO.name}: every segment shows what its narration names, speech begins "
        f"within {ONSET_TOLERANCE_S * 1000:.0f} ms of its cue, and the mix is at {loudness:.1f} LUFS"
    )


if __name__ == "__main__":
    main()
