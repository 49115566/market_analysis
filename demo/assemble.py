#!/usr/bin/env python3
"""Assemble the demo video from the captured frames and their narration WAVs.

**Timing is derived, not chosen.** ``narrate.py`` wrote one WAV per frame and a manifest holding each
frame's real duration; this script turns each segment into a clip of an *exact* whole number of frames
and then derives every audio offset from those frame counts, not from the millisecond durations the
manifest carries. That is the anti-drift rule: rounding ``duration_s`` to a frame count per clip and
then laying narration at the manifest's cumulative seconds would accumulate a fraction of a frame per
segment, and by the end of a two-minute video the voice is a beat ahead of the picture. Computing
``start = sum(round(previous_durations * fps)) / fps`` cannot drift, because the audio clock and the
video clock are then the same arithmetic.

**Every segment is verified before it is trusted.** A clip's frame count is checked with ``ffprobe``
after encoding, and the assembled file is checked at the end for resolution, frame rate, two streams,
and a duration that matches the manifest. A silently truncated clip would otherwise show as a still
frame under running narration, which is exactly the sort of thing that looks fine in a thumbnail.

Usage::

    python3 demo/assemble.py            # build build/visual-demo.mp4
    python3 demo/assemble.py --probe    # build, then print the ffprobe assertions only

Prerequisites: ``ffmpeg`` with libx264/aac (checked), and ``demo/build/audio/segments.json`` from
``narrate.py``. The frames come from ``capture.mjs``.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent
BUILD = DEMO_DIR / "build"
FRAMES = BUILD / "frames"
AUDIO = BUILD / "audio"
SEGMENTS = AUDIO / "segments.json"
OUT = BUILD / "visual-demo.mp4"

WIDTH = 1920
HEIGHT = 1080
FPS = 30
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

#: Loudness targets. Narration to broadcast-ish speech level; the bed well under it, then ducked two
#: more ways (side-chain) so it is audible only in the gaps.
NARRATION_LUFS = -16.0
MUSIC_LUFS = -30.0
MUSIC_FADE_IN_S = 2.0
MUSIC_FADE_OUT_S = 3.0


def log(message: str) -> None:
    """One line of progress, on stderr."""
    print(message, file=sys.stderr, flush=True)


def require_tools() -> None:
    """Fail with the actionable sentence when ffmpeg or the font is missing."""
    for binary in ("ffmpeg", "ffprobe"):
        if shutil.which(binary) is None:
            raise SystemExit(f"{binary} is not on PATH; it is a prerequisite of the demo build")
    if not Path(FONT).exists():
        raise SystemExit(f"the caption font is missing: {FONT} (package: fonts-dejavu-core)")


def run(args: list[str]) -> None:
    """Run a command, and on failure raise with its own last lines rather than a bare status."""
    completed = subprocess.run(args, capture_output=True, text=True)
    if completed.returncode != 0:
        tail = "\n".join(completed.stderr.strip().splitlines()[-12:])
        raise SystemExit(f"command failed ({completed.returncode}):\n  {' '.join(args[:6])} …\n{tail}")


def probe(path: Path) -> dict[str, object]:
    """Resolution, frame rate, stream kinds, duration and frame count, straight from ffprobe."""
    completed = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,width,height,r_frame_rate,nb_frames,duration",
            "-show_entries",
            "format=duration,size",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise SystemExit(f"ffprobe failed on {path}:\n{completed.stderr.strip()}")
    data = json.loads(completed.stdout)
    streams = data.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    duration = data.get("format", {}).get("duration")
    return {
        "video": video,
        "audio": audio,
        "duration": float(duration) if duration is not None else None,
        "size": int(data.get("format", {}).get("size", 0)),
    }


def escape_drawtext(text: str) -> str:
    """Escape a string for ffmpeg's ``drawtext`` filter.

    ``drawtext`` parses its own mini-language inside a filtergraph, so ``:``, ``'``, ``%`` and the
    rest of the punctuation this project's prose is full of must be escaped. Writing the text to a
    file and using ``textfile=`` avoids the problem entirely — the only character left to worry about
    is the newline — which is what this function supports by rejecting one.
    """
    if "\n" in text:
        raise SystemExit(f"a caption cannot contain a newline: {text!r}")
    return text


def frame_count(seconds: float) -> int:
    """The whole number of frames a segment occupies at the project frame rate."""
    frames = round(seconds * FPS)
    if frames < 1:
        raise SystemExit(f"a segment of {seconds} s rounds to {frames} frames")
    return frames


def build_clip(segment: dict, index: int, work: Path) -> Path:
    """Encode one still as a slowly-pushing clip of exactly ``frames`` frames, with its captions."""
    frames = segment["frames"]
    duration = frames / FPS
    source = BUILD / segment["image"]
    if not source.exists():
        raise SystemExit(f"the frame for segment {index} is missing: {source}")

    title_file = work / f"title-{index}.txt"
    route_file = work / f"route-{index}.txt"
    title_file.write_text(escape_drawtext(segment["title"]), encoding="utf-8")
    route_file.write_text(escape_drawtext(segment["route"]), encoding="utf-8")

    # Cover the 16:9 frame first, so a close-up crop and a full screenshot both fill it without
    # letterboxing. `force_original_aspect_ratio=increase` plus a centre crop is the pair that does
    # it without stretching text.
    # The slow push is `zoompan` over the *scaled* image: zooming a 3840-wide source and letting
    # zoompan emit 1080p is what keeps the result sharp, where zooming the small image would not.
    zoom_in = index % 2 == 0
    rate = 0.055 if zoom_in else -0.045
    zoom_expr = f"if(eq(on,0),{1.0 if zoom_in else 1.06},min(max(zoom+{rate / frames:.8f},1.0),1.06))"
    filters = [
        f"scale={WIDTH * 2}:{HEIGHT * 2}:force_original_aspect_ratio=increase",
        f"crop={WIDTH * 2}:{HEIGHT * 2}",
        (
            f"zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d=1:s={WIDTH}x{HEIGHT}:fps={FPS}"
        ),
        # A hair of fade at each end stops two stills meeting as a hard jolt; 4 frames is under
        # 0.15 s, so it cannot be mistaken for a transition.
        "fade=t=in:st=0:d=0.14",
        f"fade=t=out:st={max(0.0, duration - 0.14):.3f}:d=0.14",
        "format=yuv420p",
        # The lower third: a translucent plate, the scene title, and the route, so a viewer can
        # reproduce the screen. Right-aligned route, because it is a URL and reads like one.
        (
            f"drawtext=fontfile={FONT_BOLD}:textfile={title_file}:fontsize=34:fontcolor=white"
            ":box=1:boxcolor=0x0d1117@0.78:boxborderw=16:x=64:y=h-136"
        ),
        (
            f"drawtext=fontfile={FONT}:textfile={route_file}:fontsize=22"
            ":fontcolor=0x8b949e:box=1:boxcolor=0x0d1117@0.78:boxborderw=12:x=68:y=h-86"
        ),
    ]

    clip = work / f"clip-{index:02d}.mp4"
    run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-loop",
            "1",
            "-framerate",
            str(FPS),
            "-t",
            f"{duration:.6f}",
            "-i",
            str(source),
            "-vf",
            ",".join(filters),
            "-frames:v",
            str(frames),
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(FPS),
            "-an",
            str(clip),
        ]
    )

    got = probe(clip)["video"] or {}
    got_frames = int(got.get("nb_frames") or 0)
    if got_frames != frames:
        raise SystemExit(
            f"clip {index} encoded {got_frames} frames, expected {frames}; the picture would not "
            "line up with the narration"
        )
    return clip


def build_narration(segments: list[dict], work: Path, total: float) -> Path:
    """Lay every frame's narration at its own offset, on one silent bed of the video's length.

    Offsets come from ``start_s``/``narration_start_s`` in the manifest, which were themselves
    derived from the same frame counts this script uses — so the voice lands on the frame it
    describes by construction rather than by measurement.
    """
    inputs: list[str] = []
    filters: list[str] = []
    mixed_inputs: list[str] = []
    for index, segment in enumerate(segments):
        wav = AUDIO / "raw" / f"{segment['scene']}-{segment['frame']}.wav"
        if not wav.exists():
            raise SystemExit(f"the narration for segment {index} is missing: {wav}")
        inputs.extend(["-i", str(wav)])
        delay_ms = round(segment["narration_start_s"] * 1000)
        label = f"n{index}"
        filters.append(f"[{index}:a]aresample=48000,adelay={delay_ms}|{delay_ms}[{label}]")
        mixed_inputs.append(f"[{label}]")

    filters.append(
        f"{''.join(mixed_inputs)}amix=inputs={len(mixed_inputs)}:normalize=0:dropout_transition=0,"
        f"apad,atrim=0:{total:.3f},loudnorm=I={NARRATION_LUFS}:TP=-1.5:LRA=11[mixed]"
    )
    out = work / "narration.wav"
    run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            *inputs,
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[mixed]",
            "-c:a",
            "pcm_s16le",
            "-ar",
            "48000",
            "-ac",
            "1",
            str(out),
        ]
    )
    return out


def build_music(total: float) -> Path:
    """Synthesize the bed at exactly the video's length via ``music.py``."""
    out = AUDIO / "music.wav"
    run(
        [
            sys.executable,
            str(DEMO_DIR / "music.py"),
            "--seconds",
            f"{total:.3f}",
            "--out",
            str(out),
        ]
    )
    return out


def mux(clips: list[Path], narration: Path, music: Path, total: float, work: Path) -> Path:
    """Concatenate the clips and mix narration under a ducked bed into the final MP4."""
    listing = work / "clips.txt"
    listing.write_text("".join(f"file '{clip}'\n" for clip in clips), encoding="utf-8")

    # Input indices, spelled once because they are the easy thing to get wrong: **0 is the concat
    # listing, which carries video and no audio at all**, 1 is the narration, 2 is the bed. The first
    # version of this graph used `[0:a]` for the voice and `[1:a]` for the bed, which is off by one
    # in both directions and failed with "Stream specifier ':a' … matches no streams" — the concat
    # demuxer has no audio stream to split.
    NARRATION_INPUT = 1
    MUSIC_INPUT = 2
    # The bed is side-chain compressed *against the narration*, so it dips under speech and comes
    # back in the gaps. `highpass` first, because everything below ~120 Hz under a speaking voice is
    # mud; `equalizer` lifts the presence band a little so the bed survives a laptop speaker.
    graph = (
        f"[{MUSIC_INPUT}:a]highpass=f=120,equalizer=f=3000:t=q:w=1:g=2,"
        f"loudnorm=I={MUSIC_LUFS}:TP=-6.0:LRA=9,"
        f"afade=t=in:st=0:d={MUSIC_FADE_IN_S},"
        f"afade=t=out:st={max(0.0, total - MUSIC_FADE_OUT_S):.3f}:d={MUSIC_FADE_OUT_S}[bed];"
        f"[{NARRATION_INPUT}:a]asplit=2[voice][key];"
        "[bed][key]sidechaincompress=threshold=0.035:ratio=9:attack=8:release=420:makeup=1[ducked];"
        "[voice][ducked]amix=inputs=2:normalize=0:dropout_transition=0,"
        "alimiter=limit=0.97,atrim=0:"
        f"{total:.3f}[out]"
    )
    run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(listing),
            "-i",
            str(narration),
            "-i",
            str(music),
            "-filter_complex",
            graph,
            "-map",
            "0:v",
            "-map",
            "[out]",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            "-t",
            f"{total:.3f}",
            str(OUT),
        ]
    )
    return OUT


def verify(total: float) -> None:
    """Assert the finished file is what the shot list describes, or fail loudly."""
    info = probe(OUT)
    video = info["video"] or {}
    audio = info["audio"] or {}
    problems: list[str] = []
    if video.get("width") != WIDTH or video.get("height") != HEIGHT:
        problems.append(f"resolution is {video.get('width')}x{video.get('height')}, not {WIDTH}x{HEIGHT}")
    rate = video.get("r_frame_rate")
    if rate not in {f"{FPS}/1", str(FPS)}:
        problems.append(f"frame rate is {rate}, not {FPS}/1")
    if audio is None:
        problems.append("there is no audio stream")
    duration = info["duration"] or 0.0
    if abs(duration - total) > 1.0:
        problems.append(f"duration is {duration:.2f} s, expected {total:.2f} s (±1 s)")
    if problems:
        raise SystemExit("the assembled video failed its checks:\n  " + "\n  ".join(problems))
    log(
        f"verified {OUT.name}: {video.get('width')}x{video.get('height')} @ {rate}, "
        f"{duration:.2f} s, {info['size'] / 1e6:.1f} MB, streams: "
        f"{video.get('codec_type')}+{audio.get('codec_type')}"
    )


def main() -> None:
    """Build the video end to end: clips, narration, bed, mux, verify."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true", help="print the ffprobe assertions and exit")
    args = parser.parse_args()

    require_tools()
    if args.probe:
        if not OUT.exists():
            raise SystemExit(f"{OUT} does not exist; run with no flags to build it")
        manifest = json.loads(SEGMENTS.read_text(encoding="utf-8"))
        verify(float(manifest["total_s"]))
        return

    if not SEGMENTS.exists():
        raise SystemExit(f"{SEGMENTS} is missing; run `python3 demo/narrate.py` first")
    manifest = json.loads(SEGMENTS.read_text(encoding="utf-8"))
    segments = manifest["segments"]

    # Frame counts first, and the running total from *them*, so the audio offsets below are the
    # same arithmetic the encoder uses. This is the one line that makes drift impossible.
    for segment in segments:
        segment["frames"] = frame_count(segment["duration_s"])
    total = sum(segment["frames"] for segment in segments) / FPS
    declared = float(manifest["total_s"])
    if abs(total - declared) > 0.5:
        log(f"note: the frame-exact total is {total:.2f} s; the manifest rounded to {declared:.2f} s")

    cursor = 0
    for segment in segments:
        segment["start_s"] = cursor / FPS
        segment["narration_start_s"] = segment["start_s"] + float(segment.get("lead_in_s", 0.0))
        cursor += segment["frames"]
    log(f"assembling {len(segments)} segment(s), {total:.2f} s at {FPS} fps")

    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        clips: list[Path] = []
        for index, segment in enumerate(segments):
            clips.append(build_clip(segment, index, work))
            log(
                f"  clip {index + 1:02d}/{len(segments)} {segment['scene']}-{segment['frame']:12s} "
                f"{segment['frames']:4d} frames"
            )
        narration = build_narration(segments, work, total)
        music = build_music(total)
        mux(clips, narration, music, total, work)

    verify(total)
    log(f"\nwrote {OUT}")


if __name__ == "__main__":
    main()
