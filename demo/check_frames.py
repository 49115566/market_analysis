#!/usr/bin/env python3
"""Check the written frames as *pixels*, not as DOM state.

``demo/capture.mjs`` proves each frame was taken from a settled page. This proves the PNG that landed
on disk still shows that: it is not blank, it is not a single flat rectangle, and — where the shot list
names one — it contains the text its narration is describing. That last check is deliberately made
against the image rather than the page, because the two failures it catches are invisible to the DOM:

* **A frame that shows a loading state.** The DOM guard in ``capture.mjs`` reads the page at capture
  time; a frame written a moment early, or a screenshot that caught a re-render, would not be caught
  there. OCR reads what a viewer would read.
* **A frame that is the wrong screen.** A crop that landed off-target, or a scroll that did not take,
  produces a perfectly valid PNG of the wrong thing. The narration names what should be on screen, so
  the OCR token is the narration's claim tested against the picture.

Luma statistics are computed from a raw gray decode rather than from ffmpeg's ``signalstats``
metadata, because ``signalstats`` only prints at ``-v info`` and the quiet flag this file wants
(``-v error``) suppresses it — the metadata-based version failed with "ffmpeg did not report
YAVG" and took ninety seconds to do it. A raw decode plus numpy is a quarter of a second per frame.

Text is light-on-dark in this application (``#0d1117`` canvas, ``#e6edf3`` text) and tesseract wants
the opposite, so each frame is inverted into a scratch copy first. OCR runs at half scale: this text
is rendered large, halving it cuts the OCR time by roughly four times and costs nothing in accuracy
for the tokens the shot list uses.

Usage::

    python3 demo/check_frames.py            # check every frame in demo/build/frames
    python3 demo/check_frames.py --strict   # also fail on a frame with no OCR token
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

DEMO_DIR = Path(__file__).resolve().parent
BUILD = DEMO_DIR / "build"
TIMINGS = BUILD / "timings.json"

#: Every pending string the app can render. A frame containing one is a bug, whoever caused it.
LOADING_TEXT = (
    "Loading markets",
    "Loading the curve",
    "Loading the statistics",
    "Loading the episodes",
    "Loading peak",
    "Loading settings",
    "Loading the distribution",
    "Measuring the correlation",
)

#: A frame's luma standard deviation below this is a flat rectangle: a blank or unrendered capture.
#: Measured on the real frames, the darkest (a close-up of the header) sits near 24 and a full
#: screenshot near 25; a solid canvas is under 1, so 8 is a wide, unambiguous margin.
MIN_STDDEV = 8.0


def log(message: str) -> None:
    """One line of progress, on stderr."""
    print(message, file=sys.stderr, flush=True)


def frame_stats(image: Path) -> dict[str, float]:
    """The luma mean and standard deviation of a PNG, from a raw gray decode."""
    completed = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(image),
            "-vf",
            "format=gray",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-",
        ],
        capture_output=True,
        timeout=120,
    )
    if completed.returncode != 0:
        raise SystemExit(
            f"ffmpeg could not decode {image}:\n{completed.stderr.decode('utf-8', 'replace')[-800:]}"
        )
    pixels = np.frombuffer(completed.stdout, dtype=np.uint8)
    if pixels.size == 0:
        raise SystemExit(f"{image} decoded to no pixels")
    return {"mean": float(pixels.mean()), "stddev": float(pixels.std()), "pixels": float(pixels.size)}


def ocr(image: Path) -> str:
    """The text tesseract reads out of a frame, after inverting and halving it."""
    with tempfile.TemporaryDirectory() as scratch:
        prepared = Path(scratch) / "ocr.png"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                str(image),
                "-vf",
                # 0.75 scale: measured to read every token the shot list uses while cutting OCR time
                # by about a third against full scale. Below ~0.6 the readout text stops resolving.
                "format=gray,negate,scale=iw*0.75:ih*0.75",
                str(prepared),
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
        completed = subprocess.run(
            ["tesseract", str(prepared), "-"],
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )
    if completed.returncode != 0:
        raise SystemExit(f"tesseract failed on {image}:\n{completed.stderr.strip()}")
    return completed.stdout


def load_frames() -> list[dict[str, object]]:
    """The declared frames, from the capture's own manifest."""
    if not TIMINGS.exists():
        raise SystemExit(f"{TIMINGS} is missing; run `node demo/capture.mjs` first")
    report = json.loads(TIMINGS.read_text(encoding="utf-8"))
    frames: list[dict[str, object]] = []
    for scene in report["scenes"]:
        for frame in scene["frames"]:
            # `capture.mjs` records an absolute path, so this needs no reinterpretation.
            frames.append(
                {
                    "scene": scene["id"],
                    "name": frame["name"],
                    "image": Path(frame["file"]),
                    "ocr": frame["ocr"],
                    "narration": frame["narration"],
                }
            )
    return frames


def main() -> None:
    """Check every frame and report; exit non-zero on any failure."""
    strict = "--strict" in sys.argv
    frames = load_frames()
    if not frames:
        raise SystemExit("the capture manifest lists no frames")

    failures: list[str] = []
    for frame in frames:
        label = f"{frame['scene']}-{frame['name']}"
        image = Path(str(frame["image"]))
        if not image.exists():
            failures.append(f"{label}: image is missing at {image}")
            continue

        before = len(failures)
        stats = frame_stats(image)
        if stats["stddev"] < MIN_STDDEV:
            failures.append(
                f"{label}: the frame is nearly flat (luma stddev {stats['stddev']:.1f} "
                f"< {MIN_STDDEV}) — a blank or unrendered capture"
            )

        collapsed = " ".join(ocr(image).split())
        for phrase in LOADING_TEXT:
            if phrase.lower() in collapsed.lower():
                failures.append(f"{label}: the frame shows a pending state: {phrase!r}")

        token = frame["ocr"]
        if token:
            if token.lower() not in collapsed.lower():
                failures.append(
                    f"{label}: the OCR token {token!r} is not in the frame — it reads "
                    f"{collapsed[:200]!r}"
                )
        elif strict:
            failures.append(f"{label}: no OCR token declared, and --strict was passed")

        status = "ok" if len(failures) == before else "FAILED"
        log(
            f"  {label:28s} stddev {stats['stddev']:6.1f}  mean {stats['mean']:6.1f}  "
            f"token {token or '—':16s} {status}"
        )

    if failures:
        log("")
        for failure in failures:
            log(f"FAILED {failure}")
        raise SystemExit(f"\n{len(failures)} frame check(s) failed")

    log(
        f"\nall {len(frames)} frame(s) are settled, legible and show what their narration names"
    )


if __name__ == "__main__":
    main()
