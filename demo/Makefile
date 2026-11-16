# The demo's own entry points, in the house style: one target per step, and `make demo` runs them
# all in order.
#
# **This Makefile is the demo's whole interface.** Every command below is spelled once here, so a
# reader who wants to know how the video was made has one file to read rather than a paragraph of
# prose that can drift out of date. The steps are deliberately separate rather than one long recipe:
# re-running `capture` after a UI change must not re-synthesize four minutes of narration, and
# re-running `video` after a wording tweak must not re-drive the browser.
#
# **Every path is anchored at `REPO`, not at `CURDIR`, and that is load-bearing.** The documented
# spelling is `make -C demo <target>`, which makes `CURDIR` the demo directory — so a bare
# `--directory backend` would look for `demo/backend`, and `$(CURDIR)/data/demo.db` would put the
# database in `demo/data/`. Measured with `make -C demo -n load` before this was written: both
# resolved into `demo/`, and the server would have been pointed at a database nothing filled.
#
# The port and the database path also follow `e2e-serve`'s rules, because both were learned the hard
# way there:
#
#   * **One absolute database path, spelled once.** `uv run --directory …` resolves a relative `--db`
#     against the backend package, while the server resolves a relative `DB_PATH` against the
#     repository root (`config.py`'s `_env_path`). Two halves of one run reading two different
#     databases is a recording of an empty app — which `capture.mjs`'s pre-flight also refuses.
#   * **The port is a single variable**, because two checkouts can share a machine and the port is
#     the one resource they would fight over. 4511 is deliberately not 8000 (`make run`) or 4399
#     (`make e2e`).
#
# There is no skip guard here: the demo is an operator artefact, not a tier, so a missing
# prerequisite fails with an actionable sentence rather than reporting a skip as a pass.

# The repository root, whatever directory make was invoked from.
REPO := $(abspath $(CURDIR)/..)
DEMO := $(REPO)/demo

DEMO_PORT ?= 4511
DEMO_DB := $(REPO)/data/demo.db

UV := uv
UV_RUN := $(UV) run --directory $(REPO)/backend --locked

# The interpreter that already has numpy: the backend's venv, which `make setup` created.
PY := $(REPO)/backend/.venv/bin/python

.PHONY: demo db serve load unload capture verify-screens check-frames narrate music video verify probe publish clean help

# Everything, in dependency order. A server must already be running (`load` in another shell, which
# is also how a human would do it — `serve` does not terminate).
demo: capture check-frames narrate video verify publish
	@echo ""
	@echo "the demo is at docs/media/demo/visual-demo.mp4"

# A fresh scratch database, filled from the committed bundle with no HTTP client constructed.
# Deleted with its `-wal`/`-shm` siblings: SQLite recreates them, and a leftover WAL from a killed
# run would be read as part of the new database.
db:
	rm -f $(DEMO_DB) $(DEMO_DB)-wal $(DEMO_DB)-shm
	$(UV_RUN) python -m app.ingest.cli refresh --offline --db $(DEMO_DB)

# Serve the built bundle over that database, offline, in the foreground: the spelling a person runs
# in their own terminal.
serve: db
	DB_PATH=$(DEMO_DB) OFFLINE=1 PORT=$(DEMO_PORT) $(UV_RUN) uvicorn app.main:app --host 127.0.0.1 --port $(DEMO_PORT)

# The same server in the background, for a scripted run. It waits for `/api/health` to answer, so a
# target after it cannot start against a socket nothing is listening on.
load:
	@test -f $(DEMO_DB) || { echo "no $(DEMO_DB): run 'make -C demo db' first" >&2; exit 2; }
	@echo "serving on http://127.0.0.1:$(DEMO_PORT) over $(DEMO_DB)"
	@DB_PATH=$(DEMO_DB) OFFLINE=1 PORT=$(DEMO_PORT) $(UV_RUN) uvicorn app.main:app --host 127.0.0.1 --port $(DEMO_PORT) >/dev/null 2>&1 & \
	  echo $$! > $(DEMO)/.server.pid
	@for i in $$(seq 1 60); do \
	  if curl -fsS "http://127.0.0.1:$(DEMO_PORT)/api/health" >/dev/null 2>&1; then exit 0; fi; \
	  sleep 1; \
	done; \
	echo "the demo server never answered on $(DEMO_PORT)" >&2; exit 1

unload:
	@if [ -f $(DEMO)/.server.pid ]; then kill $$(cat $(DEMO)/.server.pid) 2>/dev/null || true; rm -f $(DEMO)/.server.pid; fi

# Drive the real UI and write the frames. Needs a server on `DEMO_PORT` (`make -C demo load`).
capture:
	DEMO_PORT=$(DEMO_PORT) node $(DEMO)/capture.mjs

# Re-derive every scene's facts without writing a frame. This is what a reviewer runs after changing
# a screen: it fails when the demo's claims and the app have parted ways.
verify-screens:
	DEMO_PORT=$(DEMO_PORT) node $(DEMO)/capture.mjs --check

# The pixel-level checks: no pending-state text, nothing blank, and every declared OCR token present.
check-frames:
	$(PY) $(DEMO)/check_frames.py

# One WAV per frame plus the timing manifest. The voice model is gitignored; `narrate.py` names the
# curl command that fetches it when it is missing.
narrate:
	$(PY) $(DEMO)/narrate.py

# The music bed alone, for anyone who wants to hear it without a video.
music:
	$(PY) $(DEMO)/music.py --seconds 180 --out $(DEMO)/build/audio/music-preview.wav

# Clips, narration, bed, mux, verify. Consumes only `build/frames` and `build/audio`.
video:
	$(PY) $(DEMO)/assemble.py

# The ffprobe assertions alone, against an existing build.
probe:
	$(PY) $(DEMO)/assemble.py --probe

# Verify the *finished* file: that each segment shows the screen its narration names, that the voice
# sits on its cue, and that the mix is at a sane level. This is the check that catches a wrong clip
# order or a drifted mix, which no frame-count assertion can.
verify:
	$(PY) $(DEMO)/verify_video.py

# Copy the verified artefacts into the committed documentation tree, downscaling the 4K stills to
# 1080p. `publish` depends on `verify`, so nothing reaches `docs/media/demo/` unpublished and unchecked.
publish: verify
	mkdir -p $(REPO)/docs/media/demo/stills
	cp $(DEMO)/build/visual-demo.mp4 $(REPO)/docs/media/demo/visual-demo.mp4
	@for f in $(DEMO)/build/frames/*.png; do \
	  name=$$(basename $$f .png); \
	  ffmpeg -v error -y -i "$$f" -vf "scale=1920:1080:flags=lanczos" \
	    "$(REPO)/docs/media/demo/stills/$$name.png"; \
	done
	@echo "published $$(ls $(REPO)/docs/media/demo/stills | wc -l) still(s) and the video"

clean:
	rm -rf $(DEMO)/build $(DEMO)/.server.pid

# What this file offers, because a Makefile with fourteen targets needs a front door.
help:
	@echo "make -C demo db             fill data/demo.db from the committed bundle"
	@echo "make -C demo load           serve it on 127.0.0.1:$(DEMO_PORT), in the background"
	@echo "make -C demo capture        drive the UI, assert every scene, write the frames"
	@echo "make -C demo verify-screens re-derive the facts only; writes no frame"
	@echo "make -C demo check-frames   OCR every frame for pending text and blankness"
	@echo "make -C demo narrate        one WAV per frame + build/audio/segments.json"
	@echo "make -C demo video          clips, mix, mux, container assertions"
	@echo "make -C demo verify         the finished file: picture, offset, loudness"
	@echo "make -C demo publish        copy the verified video and 1080p stills into docs/"
	@echo "make -C demo demo           all of the above, in order"
	@echo "make -C demo unload         stop the background server"
