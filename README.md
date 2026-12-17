# FTC Livestream Analyzer — video OCR MVP

## What this version does
- Accepts an archived YouTube livestream URL.
- Downloads a video stream (no audio extraction or transcription).
- Uses FFmpeg to capture one frame every 10 seconds by default; 5, 15, and 30 seconds are configurable.
- Runs Tesseract OCR on every captured frame. Detects matching red and blue alliance panels at the **top or bottom** of the picture, then reads exactly four ordered team slots instead of guessing numbers from the whole frame.
- Attempts to recognize match-number labels and event team numbers from OCR text.
- Votes on each alliance/team slot across consecutive frames belonging to the same observed match. An optional FIRST hybrid schedule filters OCR candidates and can confirm or correct the four official teams when the match has corroborating OCR evidence; uncertain results remain unresolved.
- Groups consecutive frames that show the same match number into **observed scoreboard windows**.
- Saves frame images and OCR results locally and provides CSV/JSON exports.

**Important:** This is an OCR prototype, not yet a verified match-boundary detector. A scoreboard can show the next match before play begins or continue showing a match after play ends. The reported first/last observations are not exact match start/end times. We will add match-state/clock transition detection after validating OCR against a real event stream.

## System requirements (Ubuntu)
```bash
sudo apt update
sudo apt install -y ffmpeg tesseract-ocr python3-venv python3-full
```

## Setup
Use the Python version available on your system. A virtual environment prevents Ubuntu's externally-managed Python restriction:
```bash
cd ~/workspace/ftc-livestream-analyzer
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` with your FIRST API username and authorization key, or enter them in the app sidebar. Do not commit or share `.env`.

FIRST API credentials: https://ftc-events.firstinspires.org/services/API/register

## Run
```bash
cd ~/workspace/ftc-livestream-analyzer
source .venv/bin/activate
streamlit run app.py
```
Open http://localhost:8501

## Workflow
1. Paste the archived YouTube URL and click **Inspect YouTube video**.
2. Enter the season, FIRST event code, and tournament level (`qual` or `playoff`).
3. Set frame interval to 10 seconds (default).
4. Click **Download video + capture frames**.
5. Review the frame previews to make sure the scoreboard is visible.
6. Click **Run OCR on captured frames**.
7. Review OCR text, match-number candidates, team-number candidates, and observed match windows. Export CSV/JSON as needed.

## Local data
- `data/videos/`: downloaded video files
- `data/frames/<video_id>/`: extracted JPEG frames
- `data/ocr/`: OCR results in JSON and CSV

These files can become large, especially the downloaded video and frame directory. Delete a video's folder under `data/` when you no longer need it.

## Notes and limitations
- Whisper/faster-whisper and PyAV are not dependencies in this video-first version.
- Install `tesseract-ocr` with apt; the Python `pytesseract` package is only a wrapper.
- YouTube may not offer the requested resolution as a single-file stream. yt-dlp selects the best available compatible format.
- Color panel detection expects the broadcast to use recognizable red and blue horizontal alliance panels. Different broadcasters may use different colors and team-number column positions. The four slots are fixed, but their content is not invented when OCR or schedule validation is inconclusive.
- A 10-second sample interval gives roughly 15 frames during a 2:30 match, but match boundaries can fall between samples. We will refine actual start/end timestamps after validating scoreboard state/clock detection.
- FIRST API data is generally available after an event concludes and syncs. The app uses HTTP Basic authentication and FIRST asks applications displaying API data to link to its API information page.
- Use only videos you are authorized to access. YouTube availability and download restrictions can vary.

## Testing team-number detection

```bash
python -m unittest discover -s tests -v
```

The tests create synthetic top/bottom scoreboards and exercise four-team OCR, per-slot temporal voting, and optional FIRST schedule verification. The additional original Athens Qualifier screenshot can be tested locally by placing it at `tests/frame_00000129.jpg` (not committed).

## Quick test mode

Run `streamlit run app.py` as usual. Select Quick test (default: first five minutes), Custom range, or Full video. Enter a start and duration in minutes, then click **Download selected video**, **Capture frames**, and **Run OCR on captured frames** independently. For fast iteration choose a two-second interval and a segment containing actual matches. Downloads are cached by video ID, requested resolution and range; frames and OCR exports also include the interval. Segment timestamps are offset to the original livestream. Actual cut precision depends on the source and FFmpeg. Existing full-video caches from older versions are not automatically reused. Download cancellation, pause/resume and automatic crop calibration are not implemented in this PR.

## Championship finals across division streams

Window V4 recognizes explicit `Finals Match N` / `Finals N` / `Final Match N`
labels in live and archived OCR. OCR 7 and cached frames/checkpoints are unchanged.
The displayed final number remains an internal `finals` phase until verified;
the publication RPC stores it as an official `playoff` match with FIRST's
`matchNumber` and `series`, under the event's actual parent. The originating
recording and completed queue job remain attached to the source division.

- Event hierarchy comes from FIRST's season event directory (`divisionCode`).
  The RPC independently checks the same-season `parent_event_code` in Supabase.
- Finals must have countdown evidence and an unambiguous completed FIRST
  playoff result whose explicit finals label, official match identity and four
  teams match. Finals 2 and 3 may be games 2 and 3 of series 1; the displayed
  number can match either official identity component, but the raw pair must
  be unique and is preserved unchanged.
  A missing/ambiguous result or API failure stays in review; never infer the
  winners or create a third game merely because a series might need one.
- Queue publication sends only verified or OCR-validated windows to the RPC.
  Remaining verification review/suspected-invalid rows are retained in the
  report and the job is marked partially published; retrying the completed job
  can publish corrected windows without redoing OCR. If the database preview
  rejects rows, all occurrences of those identities are deferred and the
  independent subset receives a fresh dry run before any write. A review or
  inconsistent count in the second dry run blocks the write; no SQL safety
  checks are bypassed. Full preview, deferred rows and subset preview are
  retained as separate queue artifacts.
- Either division stream can contain some or all finals. No requirement to
  find every final in a single recording. The database reuses official match
  identities and allows other recordings, with existing occurrence deduplication.
- Live captures record finals immediately. Automatic publication requires FIRST
  results; if they're not yet posted the audit shows a failure/review and
  archived batch verification can recover the occurrence. Ordinary live/playoff
  behavior is unchanged.

### Deployment and recovery

1. In a DEV database with the existing publication RPC/tables, review and apply
   `sql/championship_finals_publication.sql`. It replaces the existing service-role
   RPC, retains its signature and uses the existing table constraints. No data
   migration is required. Do **not** deploy against production until a DEV dry run
   and publication test pass. Old clients remain compatible; old RPCs reject
   finals rather than incorrectly publishing them.
2. Run the Python tests: `python -m unittest discover -s tests -v`.
   A reduced 91-frame fixture from Woodie Day 2 tests the actual three finals
   without storing local paths, frames or unrelated OCR text.
3. For the SQL integration test, use a **new, empty disposable PostgreSQL
   database**, not DEV/production. Run in order:
   `tests/sql/finals_fixture.sql`, `sql/championship_finals_publication.sql`,
   `tests/sql/finals_assertions.sql`. The fixture creates dummy tables/roles.
4. With FIRST credentials configured on the worker, smoke-test the actual
   parent playoff payload for season 2026 / `USMISECMP`. Confirm the returned
   `description`, `matchNumber`, `series` and teams before deploying. The
   regression uses the official public match-page identities as a fixture,
   not an authenticated API response.
5. On the original worker, select completed job #124 and the saved attempt;
   choose **Rebuild match windows from saved OCR (no download or OCR)**.
   This writes a separate versioned windows export, leaves the original files
   intact, and retains the original queue provenance. Alternatively, use
   Match Windows Viewer > Rebuild from OCR with the saved `results.json`.
   Verify against FIRST, resolve any outstanding review (e.g. Qualification 60
   has an independent team OCR mismatch), then preview and publish.

### Roster-assisted OCR truncation verification

Verify existing saved match windows again; no download or OCR rerun is needed.
Version 5 window rebuilds additionally retain red/blue alliance votes. Both
manual UI verification and automatic archived queue publication use the same
rules for qualification, division playoff and explicit championship finals:

- Only a single missing leading or trailing digit (at least three observed
  digits) is eligible; at least one team must already match exactly. Up to
  three distinct boundary-digit corrections are allowed when every check passes.
  Zero exact teams always requires review.
- Each of the four observed teams must have at least three votes and appear in
  at least two-thirds of the window's frames. A conflicting event participant
  with at least two votes in one-quarter of frames blocks correction.
- The full paginated FIRST event roster must be available, the short number
  must not be a participating team, and the completion must be unique across
  that roster, match the expected team, and be one-to-one. Parent finals also
  check all child division rosters. When both official stations and window
  alliance votes exist, the alliance must agree too.
- All four corrected teams must agree with the unique official match. No
  timestamps, gameplay flags, original votes, or match labels are changed.
  Missing results/rosters and ambiguous or unrelated errors stay in review.
  Archived playoffs now require an official result; ordinary live detection
  and publication are unchanged.
- The JSON report records `truncation_correction`, original OCR teams, each
  substitution and vote count; re-verification recomputes from that evidence.
  The UI displays this audit separately. Three-of-four arbitrary team
  substitutions are manual-review suggestions, not bulk high-confidence edits.

Regression: `tests/fixtures/nw_marie_truncation.json` uses the saved job #133
v4 window evidence and FIRST's public event roster and playoff labels (API
numbering simulated, not authenticated). Eleven qualifications and four
playoffs recover safely, with 34 accepted windows and five review windows.
Duplicate occurrences are still suppressed. Both parent finals remain verified. No SQL migration
is required for this analyzer change.

### Ignore confirmed duplicate recordings

Verification keeps the strongest accepted recording for the same video, phase,
match, roster and start time (within 15 seconds, matching the publication RPC).
An already FIRST-verified recording also resolves redundant nearby OCR
observations with a conflicting team set or a wrong match number when the
same occurrence is established. Timerless exact-team fragments contained in
the verified observation window are ignored as well. A genuinely different
start, a different video, a different phase, and ambiguous or manually
corrected review rows are not silently discarded.

Duplicates are retained in the downloadable report with the canonical row
number and original status/reason; they are hidden from the actionable review
table by default, never submitted for publication, and do not keep a queue
job in partial-review status. The UI provides a separate collapsed duplicate
audit. Previously published occurrences remain idempotent through the
existing database preview/skip mechanism. No database migration is needed.
