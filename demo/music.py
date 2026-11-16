#!/usr/bin/env python3
"""Synthesize the demo's music bed, so the video has no licensed asset in it at all.

**Why synthesize rather than download.** A background track is the one part of a demo video that can
silently acquire a licence obligation: a "royalty-free" track is still a licence, with terms that can
change, and a track pulled from the network would make the build depend on something that might be
gone later. Generating the bed from ``numpy`` — already a backend dependency — makes the music a
build artefact of this repository: nothing to attribute, nothing to re-licence, and reproducible
from the same command on any machine.

The piece is deliberately plain: a slow four-chord loop (a minor 9th pad), a soft sine arpeggio an
octave above, a gentle low-pass, and a slow amplitude LFO. It sits far enough under the narration to
be felt rather than heard — the mix in ``assemble.py`` ducks it another few dB under speech with a
side-chain compressor, so the bed only breathes in the gaps.

Usage::

    uv run --directory backend --locked python demo/music.py --seconds 180 --out demo/build/audio/music.wav
"""

from __future__ import annotations

import argparse
import wave
from pathlib import Path

import numpy as np

#: The loop: four chords, each a root plus the intervals above it, in semitones from A2.
#: Am9 — F maj9 — C maj9 — G6/9. Chosen for a slow, unresolved, documentary feel.
CHORDS: tuple[tuple[int, ...], ...] = (
    (0, 7, 12, 15, 19),  # A  E  A  C  E   (Am, add 9)
    (-4, 3, 8, 12, 15),  # F  C  F  A  C   (F, add 9)
    (3, 10, 15, 19, 22),  # C  G  C  E  G   (C, add 9)
    (-2, 5, 10, 14, 17),  # G  D  G  B  D   (G, add 9)
)

#: A2, in Hz — the reference the semitone offsets are measured from.
ROOT_HZ = 110.0


def semitone_hz(root: float, steps: int) -> float:
    """The frequency ``steps`` semitones above ``root``, in equal temperament."""
    return root * (2.0 ** (steps / 12.0))


def envelope(count: int, rate: int, attack: float, release: float) -> np.ndarray:
    """A raised-cosine attack and release over ``count`` samples, flat in between.

    A hard start on a pad clicks; an attack of a few hundred milliseconds is what makes the bed
    sound like it fades in rather than switches on.
    """
    env = np.ones(count, dtype=np.float64)
    a = min(int(attack * rate), count // 2)
    r = min(int(release * rate), count // 2)
    if a > 0:
        env[:a] = 0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, a))
    if r > 0:
        env[-r:] = 0.5 + 0.5 * np.cos(np.linspace(0.0, np.pi, r))
    return env


def one_pool(chord: tuple[int, ...], seconds: float, rate: int) -> np.ndarray:
    """One chord, as a sum of detuned sine partials with a slow chorus."""
    count = int(seconds * rate)
    t = np.arange(count, dtype=np.float64) / rate
    out = np.zeros(count, dtype=np.float64)
    for index, interval in enumerate(chord):
        freq = semitone_hz(ROOT_HZ, interval)
        # Two detuned copies per note: the beat between them is the chorus, and it is what stops a
        # stack of pure sines sounding like a test tone.
        detune = 1.0 + 0.0009 * (1 if index % 2 == 0 else -1)
        out += np.sin(2 * np.pi * freq * t)
        out += 0.7 * np.sin(2 * np.pi * freq * detune * t + 0.4 * index)
    out /= len(chord) * 1.7
    return out * envelope(count, rate, attack=1.6, release=1.6)


def arpeggio(chord: tuple[int, ...], seconds: float, rate: int) -> np.ndarray:
    """A sparse sine arpeggio an octave above, so the bed has some movement."""
    count = int(seconds * rate)
    out = np.zeros(count, dtype=np.float64)
    step = seconds / 6.0
    for index in range(6):
        interval = chord[index % len(chord)] + 12
        start = int(index * step * rate)
        length = int(step * 1.9 * rate)
        if start + length > count:
            length = count - start
        if length <= 0:
            continue
        t = np.arange(length, dtype=np.float64) / rate
        tone = np.sin(2 * np.pi * semitone_hz(ROOT_HZ, interval) * t)
        tone *= envelope(length, rate, attack=0.25, release=step * 1.4)
        out[start : start + length] += 0.16 * tone
    return out


def lowpass(signal: np.ndarray, rate: int, cutoff: float) -> np.ndarray:
    """A smooth low-pass, applied in the frequency domain.

    **Not a sample-by-sample IIR loop**, which is the obvious way to write it and the wrong one here:
    ``for index in range(signal.size)`` over three minutes of 44.1 kHz audio is eight million
    Python-level iterations — minutes of wall clock for a filter. An FFT over the same buffer is
    milliseconds, and a raised-cosine roll-off around the cutoff is both smoother and easier to read
    than a difference equation. The bed is a bed; it does not need a recursive filter's phase
    response.
    """
    count = signal.size
    if count == 0:
        return signal
    spectrum = np.fft.rfft(signal)
    freqs = np.fft.rfftfreq(count, d=1.0 / rate)
    # Full gain below the cutoff, rolling to nothing an octave above it.
    gain = np.ones_like(freqs)
    if cutoff < rate / 2:
        roll = 0.5 * (1.0 + np.cos(np.pi * np.clip((freqs - cutoff) / cutoff, 0.0, 1.0)))
        gain = np.where(freqs <= cutoff, 1.0, roll)
    return np.fft.irfft(spectrum * gain, n=count)


def build(seconds: float, rate: int) -> np.ndarray:
    """The whole bed: chords laid end to end with a crossfade, the arpeggio over it, then shaped."""
    chord_s = 8.0
    pool_count = int(np.ceil(seconds / chord_s)) + 1
    xfade = 2.0
    pool = np.zeros(pool_count * int(chord_s * rate) + int(xfade * rate), dtype=np.float64)
    step = int(chord_s * rate)
    for index in range(pool_count):
        chord = CHORDS[index % len(CHORDS)]
        piece = one_pool(chord, chord_s + xfade, rate)
        start = index * step
        pool[start : start + piece.size] += piece
    pool /= max(1.0, np.max(np.abs(pool)))

    arp = np.zeros_like(pool)
    for index in range(pool_count):
        chord = CHORDS[index % len(CHORDS)]
        piece = arpeggio(chord, chord_s, rate)
        start = index * step
        arp[start : start + piece.size] += piece

    mix = pool + arp
    # Filter, then fade the first and last few seconds so the track can join and leave cleanly.
    mix = lowpass(mix, rate, cutoff=1800.0)
    mix *= envelope(mix.size, rate, attack=2.5, release=3.0)

    # A slow tremolo, so the bed is not a static wash under speech.
    t = np.arange(mix.size, dtype=np.float64) / rate
    mix *= 0.88 + 0.12 * np.sin(2 * np.pi * 0.055 * t)

    wanted = int(seconds * rate)
    if mix.size < wanted:
        mix = np.pad(mix, (0, wanted - mix.size))
    mix = mix[:wanted]
    peak = float(np.max(np.abs(mix))) or 1.0
    return 0.62 * mix / peak


def write_wav(path: Path, mono: np.ndarray, rate: int) -> None:
    """Write 16-bit mono PCM, which is what ``ffmpeg`` reads without a resample step."""
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(mono, -1.0, 1.0)
    as_int = (pcm * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(as_int.tobytes())


def main() -> None:
    """Parse the arguments, build the bed, write it, and prove it wrote something real."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, required=True, help="length of the bed, in seconds")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).resolve().parent / "build" / "audio" / "music.wav",
        help="where to write the WAV",
    )
    parser.add_argument("--rate", type=int, default=44100, help="sample rate, default 44100")
    args = parser.parse_args()

    if args.seconds <= 0:
        raise SystemExit("--seconds must be positive")

    mono = build(args.seconds, args.rate)
    write_wav(args.out, mono, args.rate)

    with wave.open(str(args.out), "rb") as handle:
        frames = handle.getnframes()
        rate = handle.getframerate()
    if frames == 0:
        raise SystemExit(f"{args.out} has no frames")
    rms = float(np.sqrt(np.mean(mono**2)))
    if rms < 1e-4:
        raise SystemExit(f"{args.out} is silent (rms {rms:.2e})")
    print(
        f"wrote {args.out} — {frames / rate:.2f} s at {rate} Hz, "
        f"peak {float(np.max(np.abs(mono))):.3f}, rms {rms:.4f}",
        file=__import__("sys").stderr,
    )


if __name__ == "__main__":
    main()
