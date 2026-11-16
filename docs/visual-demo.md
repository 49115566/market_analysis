# The visual demo

A recorded, narrated walkthrough of the running application — the real browser UI, driven by
Playwright over the committed offline bundle, with a voice-over and a music bed assembled by
`ffmpeg`. It lives at **`docs/media/demo/visual-demo.mp4`**, and the stills it was cut from are in
`docs/media/demo/stills/`.

This document is the record of that recording: what it shows, how it was made, how to rebuild it,
and — in the house style — **what it does not prove**.

---

## What this is, and what it is for

The repository already proves things with tables: `docs/offline-verification.md` walks every screen
and asserts a fact about each, and `docs/phase-10-verification.md` records the acceptance pass. Both
are careful to say what they do *not* prove. A video is different in kind — it is the one artefact
that shows a reader what the app **looks like** — so it is designed the same way: **every scene
asserts one on-screen fact that a script can re-derive**, and a frame is only written once those
assertions hold. The recording is evidence, not decoration.

Two properties follow from that, and they are the reason the demo is built the way it is:

- **It runs offline, against the committed bundle.** No API keys, no network at capture time, and
  the same result on any machine that has the tools. `make -C demo demo` is reproducible.
- **It is re-checkable.** `make -C demo verify-screens` re-drives every scene and re-derives its
  facts without writing a frame. A stale recording becomes a *failing command* rather than a slow
  embarrassment.

## The run this recording was made from

| | |
| --- | --- |
| Command | `make -C demo demo` (see [Rebuilding it](#rebuilding-it)) |
| Base commit | `a0695d5` |
| Database | `data/demo.db`, filled by `make -C demo db` — 21 series, 21 ok |
| Server | `uvicorn` on `127.0.0.1:4511`, `OFFLINE=1` |
| Bundle | `backend/app/data/reference/`, `as_of 2026-11-11` |
| Browser | Chromium 1194 (`@playwright/test` 1.56.1), viewport 1920×1080 @ 2× |
| Scenes / frames | 11 page loads, 16 stills |
| Stills | 3840×2160 at capture (2×), committed at 1920×1080 — 6.2 MB |
| Capture time | 127 s for all 16 frames, at a load average of 3.8 |
| Video | 1920×1080, 30 fps, **252.9 s** (4:13), H.264 + AAC 48 kHz stereo, 15.4 MB |
| Narration | 232 s of speech across 16 segments |
| Voice | `piper` 1.8.0, `en_US-amy-medium`, 22 050 Hz mono |
| Music | synthesized by `demo/music.py` (numpy) — no licensed asset |
| Loudness | −16.0 LUFS integrated, measured on the finished file |

The exact capture timings, load average, per-frame SHA-256 hashes and each frame's scroll record are
in `demo/build/timings.json` after a run; that file is a build artefact, not a committed one.

## The shot list

Every frame carries its **own** sentence of narration. That is the single most important design
decision in the demo, and it is what makes the audio alignment structural: frame *i* is on screen
for exactly as long as its own sentence takes to say, so there is no edit decision to get wrong and
no "does the voice match the picture" question to answer afterwards. Measured on the finished file,
the voice sits **+0.00 to +0.03 s** from each cue.

| # | Frame | Route | What is on screen | The fact asserted before capture |
| --- | --- | --- | --- | --- |
| 1 | `overview-shell` | `/` → `/markets/sp500/overview` | header, rail, chart, footer | `h1` is "Market Analysis"; 21 rail links; footer carries the not-advice sentence |
| 2 | `overview-readout` | same | `What is drawn`, under the chart | `Points drawn` equals the manifest's `sp500.rows` (24 833) |
| 3 | `freshness-panel` | same, header crop | the freshness panel, close up | `Data as of <date>` renders, and the Offline badge is present |
| 4 | `rail-groups` | same | seven asset-class groups | ≥ 7 groups; one health grade per row |
| 5 | `rail-yield` | same, rail crop | the rate row and its refusal | `No buy pace: a yield is not a price` appears exactly once |
| 6 | `window-before` | same | the chart over the full history | `Points drawn` = 24 833; chart has a drawn line |
| 7 | `window-after` | same | the same chart, narrowed | URL gains `start=2010-01-01`; `Points drawn` **strictly falls** |
| 8 | `peaks-episodes` | `…/peaks` | the episode table beside the shaded chart | the 1929–1932 episode is in the visible table; depth matches the API |
| 9 | `statistics-full` | `…/statistics` | all eighteen rows | 18 rows; `cagr` is a percentage; **no** unmeasurable row |
| 10 | `statistics-windowed` | same | the same table, narrowed | ≥ 1 row reads `not measurable on this history` |
| 11 | `backtest-result` | `…/backtest` | the in-sample heading over the result | heading "This result is in-sample" + a drawn backtest curve |
| 12 | `compare-overlay` | `/compare?markets=sp500,gold` | overlay, key, correlation matrix | `sp500:gold` cell is a coefficient; payload, matrix and key share one order |
| 13 | `data-quality-record` | `…/data-quality` | the stored record + flags | source, first and last facts are not the em-dash |
| 14 | `glossary-entry` | `/glossary#…` | the entry the popover pointed at | the hash landed, the entry exists, and focus is **on** it |
| 15 | `settings-read-only` | `/settings` | a read-only section | the section names its owning file (`backend/app/config.py`) |
| 16 | `settings-thresholds` | same | the 21 rule thresholds | 21 `tr[data-threshold]` rows, each with its source |

The committed copies are in `docs/media/demo/stills/`, and the video is
`docs/media/demo/visual-demo.mp4`.

### Scene 9 and 10: why the window narrows

The first draft of the narration said Statistics shows an em-dash "where the history cannot support
a measure". Capture proved that false: **over the full stored history every one of the eighteen
statistics is measurable**, so the frame showed eighteen values and no dash. Rather than soften the
sentence, the scene now shows both states — the honest full history, then the same table narrowed to
ten months where measures genuinely become unmeasurable. The narration names what the pixels show in
each frame, in that order.

That correction is the demo's design principle in miniature: **the picture decides what the voice may
say**, not the other way round.

### What the demo deliberately does not do

- **It does not click Refresh.** The plan for this demo assumed a click would produce a refusal
  offline. It does not: `OFFLINE=1` makes a refresh **re-read the bundle**, and every series within
  the 24-hour TTL is reported `skipped`. What a run reports therefore depends on *when the database
  was filled* — a recording must not depend on that. The Offline badge in scene 3 states the same
  fact, from the server, without mutating anything.
- **It does not show data arriving.** A demo of a data-fetching app would normally show a fetch. This
  one is offline by design, so it shows what is stored and says so. Faking "live" data would be the
  one dishonest thing a demo of *this* app could do.
- **It does not navigate by clicking through a session**, except where a scene is *about* a click
  (the window control, the backtest run, the glossary popover). Every other scene loads its own URL,
  so it stands alone and can be re-checked independently.

## How the frames are guaranteed to be finished

The failure this demo was built to avoid is a frame that *looks* captured but shows a screen that had
not finished loading. It is the characteristic failure of scripted screen recordings, and it is
invisible in a thumbnail. Five independent guards run at capture time, and two more run afterwards — on
the pixels, and on the finished file:

1. **Content waits, never clocks.** Each scene polls for the specific fact it is about and compares it
   against the server's own answer — the bundle manifest, `/api/markets/…/series`, `…/episodes`. A
   wait for `Points drawn` cannot be satisfied by "Loading the curve…", because that is not a number.
2. **The API burst must drain.** `apiQuiet()` counts in-flight `/api/` requests and waits for zero
   for 500 ms, reusing the helper `frontend/e2e/` already needed: the rail fires one sparkline
   request per market and the browser opens six connections, so an interaction made mid-burst is
   queued behind 21 full-history analyses.
3. **No pending state anywhere on the page.** The rendered text is read and compared against the
   app's own loading strings, so a scene about one table cannot be captured with a *second* region of
   the same page still saying "Loading the episodes…".
4. **A drawn chart must contain a drawn line.** The SVG must hold a `<path>` long enough to be a
   series, not just axes and gridlines — the subtlest form of "not actually displaying results".
5. **Frames within a scene must differ.** The first version of the driver took a before/after pair
   *after* both actions had run, and the two PNGs were byte-identical. That is now a hard failure: a
   scene cannot capture two frames with the same SHA-256.
6. **`demo/check_frames.py` reads the written PNGs.** It inverts each frame (this app is light text on
   a dark canvas, and OCR wants the opposite), runs tesseract, and fails if the frame is blank, if it
   contains any loading sentence, or if the OCR token its narration names is missing. **This is a
   claim about pixels, not about the DOM** — the one check the five capture-time guards structurally
   cannot make.
7. **`demo/verify_video.py` re-checks the finished MP4.** It seeks into the encoded file at each
   segment's midpoint, OCRs that frame, and requires the segment's own token; then it correlates each
   segment's narration envelope against the final mix and requires it to sit within 250 ms of its cue.

### What the guards actually caught

They were not ceremonial. In the order they fired:

- Guard 5 stopped a **byte-identical before/after pair**: the first driver took both frames after
  both of the scene's actions had run. The fix was to call `shot()` at the point in the action list
  where each frame is true, which is now the documented contract.
- Guard 6 stopped four frames whose pixels did not match their narration: a Peaks shot that framed
  the *peak* table while the voice described the *episode* table; a glossary shot that framed the
  *first* entry rather than the focused one; a rail shot that asked for `scroll: {y: 620}` on a list
  that does not scroll; and a Settings shot whose page title had scrolled out of frame.
- The scroll work turned up a second, deeper bug: `Shell.tsx` gives `main` `overflowY: 'auto'`, so on
  most screens the document is one viewport tall and **`window.scrollTo` moved nothing at all**. The
  driver now finds the nearest scrollable ancestor, and records where each frame ended up
  (`scrollable: false` in `timings.json` is the signal that an instruction could not take effect).
- Guard 7 caught two things in the verification step: that tesseract reads the correct heading
  "Market Analysis" as "**Anallysis**" (fixed with one edit of slack per word — an exact `in` test
  made OCR quality a build failure), and that the first onset detector had a **systematic +0.3 s
  bias** on nine of sixteen segments. That bias was in the *detector* (a sentence's first phoneme is
  quiet, so a loudness crossing fires late), not in the audio; correlating each segment's own
  envelope against the mix replaced the estimate with a measurement, and the offsets came out at
  **+0.00 to +0.03 s**. That distinction — a measurement that says the thing is right versus an
  estimate whose bias looks like a defect — is the reason the check reports a correlation score as
  well as an offset.

## Rebuilding it

Prerequisites beyond the README's (all checked for, each with an actionable message):

- `ffmpeg` and `ffprobe` with `libx264`, `aac`, and the `drawtext`/`zoompan`/`sidechaincompress`
  filters.
- `tesseract` for the frame and video checks.
- The piper voice weights, once: **`demo/voices/`** is gitignored (63 MB), and `narrate.py` prints the
  exact `curl` command that fetches them when they are absent.

```sh
make setup && make build          # the repo's own prerequisites
make -C demo db                   # fill data/demo.db from the committed bundle

make -C demo load                 # serve on 127.0.0.1:4511, in the background
make -C demo capture              # drive the UI, assert every scene, write the frames
make -C demo check-frames         # OCR every frame: no pending text, nothing blank
make -C demo narrate              # one WAV per frame + build/audio/segments.json
make -C demo video                # clips, mix, mux, ffprobe assertions
make -C demo verify               # the finished file: picture, offset and loudness per segment
make -C demo publish              # copy the video and 1080p stills into docs/media/demo
make -C demo unload               # stop the server
```

`make -C demo demo` runs `capture check-frames narrate video verify publish` in order, and `publish`
depends on `verify`, so nothing reaches `docs/media/demo/` that has not passed the finished-file
checks. The steps are separate on purpose: re-running `capture` after a UI change must not
re-synthesize two minutes of narration, and re-running `video` after a wording tweak must not re-drive
the browser.

To check that a recording still describes the app — after changing a screen, or before trusting a
committed video — run:

```sh
make -C demo load
make -C demo verify-screens       # re-derive every scene's facts; writes no frame
```

## How the audio is aligned

Narration is synthesized **one WAV per frame**, so the audio *is* the timeline:

- `narrate.py` measures each WAV's real duration by reading its frame count, never by estimating from
  a word count, and writes `build/audio/segments.json`.
- `assemble.py` converts each segment to a **whole number of frames** at 30 fps and derives every
  audio offset as `sum(round(duration × fps)) / fps`. The audio clock and the video clock are then
  the same arithmetic, so no fraction of a frame can accumulate across sixteen segments. Rounding the
  millisecond durations and then laying narration at their cumulative seconds is exactly the drift
  this avoids.
- Each encoded clip's frame count is checked with `ffprobe` before it is trusted; a clip that came out
  short would otherwise show as a still image under running narration. The finished file's total
  frame count (7 587) is checked against the sum of the segments, which is why a dropped clip cannot
  pass as a shorter video.
- `verify_video.py` then re-measures the finished file: it decodes the mix, takes each segment's own
  narration WAV as a template, and cross-correlates their 100 Hz envelopes to find where that speech
  actually sits. Measured on the committed video, every segment lands within **0.03 s** of its cue
  (and at a correlation of 0.95–0.97, so it is that segment's voice and not its neighbour's).

The music bed is synthesized by `demo/music.py` from numpy — a slow pad, an arpeggio and a gentle
low-pass — so the video contains **no licensed asset at all**: nothing to attribute, nothing that can
be re-licensed underneath it, and reproducible on any machine with the repository's own dependencies.
It is mixed roughly 14 LUFS under the narration and side-chain compressed against it, so it is felt
in the gaps rather than heard under the voice.

## What this does not prove

- **It is not a test suite.** The demo asserts sixteen facts about sixteen frames. `make test` — the
  Vitest, Playwright and pytest tiers — is what proves the app. The demo is a *demonstration* that
  happens to be scripted and checked; a green demo with a red suite means the demo is out of date.
- **It is a claim about one commit.** Every still ages: a reworded heading, a new tab, a changed
  count. `make -C demo verify-screens` is what turns that into a failing command; the date and HEAD
  above say which version the committed video describes.
- **It proves nothing about freshness against a real clock.** The panel's `N of 21 series are behind`
  is the ingest layer's verdict against *today*, and the narration deliberately does not quantify it.
  The same trap `docs/offline-verification.md` names applies here.
- **It says nothing about the API contract.** The demo drives the UI; the twenty-three routes are
  proven by `backend/tests/`.
- **The voice is synthetic.** `en_US-amy-medium` comes from the MIT-licensed `rhasspy/piper-voices`
  repository (whose model card points at `mimic3-voices` for the training data's own terms). It is a
  documentation convenience, not a statement about the app.
- **A video cannot be read with a screen reader.** Every fact the narration speaks is also in the
  shot table above, in text, which is why the table is part of this document rather than a
  transcription of it.

## Attribution

- Narration: `piper` (MIT) with the `en_US-amy-medium` voice from `rhasspy/piper-voices` (MIT
  repository; see its model card for the training data's terms).
- Music: synthesized by `demo/music.py` from this repository's own numpy dependency. No third-party
  audio.
- Everything on screen: the application, driven against the committed offline bundle.
