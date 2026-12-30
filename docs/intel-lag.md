# Intel Mac lag: measured over a 10-minute meeting, with the voices

Dec 27, 2026. Ask a7: "On the user's intel chip app the translation was 60 seconds behind." Earlier work
(docs/intel-latency.md) added the model step-down and the skip-ahead; the lag had not been measured since.
Engine line: ec0d593 plus one fix (below).

## Answer

With French and English voices on, as the Intel build runs a Russian meeting, on a 4-core CPU held to 3 cores:

- **Before the fix the lag did not grow without end, but it sat far above 10 s**: lines recognised about 15 s
  behind and heard about 20 s behind for the whole meeting, 17 of 114 lines skipped.
- **Why:** the voices. Each Piper voice ran on its own pool of threads, one per core, busy-waiting between
  steps (6.0 s of CPU per spoken line against 3.4 s on one thread). Two voices and speech recognition fought for
  the same cores, and recognition on `base` needed 0.8 s per second of speech instead of 0.24.
- **Fix:** where recognition runs on the CPU, each voice gets one thread (`PIPER_CPU_THREADS` in
  `app/tts/engines.py`). Apple Silicon and PCs with an NVIDIA GPU are unchanged.
- **After the fix, minutes 2 to 10: recognised 3.6 to 5.9 s behind (worst line 8.6 s), heard 7 to 10.6 s behind
  (worst line 13.7 s)**, no lines skipped.
- **Still above 10 s:** minute 1 of every launch (about 19 s recognised, 22 s heard, 3 lines skipped, while the
  engine is on `small` and has not stepped down yet), and the worst heard lines after that (11 to 14 s). No
  small change found for those; see "Left as it is".

The 60 s the tester saw (build 0.2.x, before the step-down and skip-ahead) does not come back in any run.

## How it was measured

`uv run --extra linux python scripts/bench_cpu_lag.py samples/dubrovsky_01.mp3 --minutes 10`

- Plays the recording at real-time pace into the engine's own `Pipeline`: `FileSource` → `Chunker` (Silero VAD) →
  the recognition queue with its skip-ahead → faster-whisper, int8, with the per-line language detection and the
  step-down → one `Channel` per translation language with the real Piper voice, mixer and MP3 stream, built the
  way `app/main.py` builds them. Settings as `mac/build.sh` writes them for Intel: multilingual `small`, French
  on; a Russian speaker also gets English.
- **The translator is a stand-in** (no key, no cost): it waits 1.5 s and answers canned French or English text as
  long as the line. Real translation time is not in these numbers.
- "Recognised" = from the speaker finishing a line to its text being ready (the `lag` of the hub's health
  reports). "Heard" = to the moment its voice starts playing, the slower of the two languages. A listener also
  waits for the line itself to be spoken (3 to 10 s long) before either clock starts.
- Audio: Pushkin, "Дубровский", chapter 1, a Russian LibriVox reading (public domain), from 0:30, 10 minutes,
  114 lines. The script downloads it (8 MB, checksum checked) into `samples/`, and missing voices into
  `models/piper/`; git ignores both. A reading has fewer pauses than a sermon, so it is the harder case.
- Machine: the Beelink (Intel N95, 4 cores, no GPU), run held to **3 cores**. An Intel Mac uses 4.
- `--piper-threads 0` runs the voices as before the fix; `--no-voices` runs speech recognition alone.
- **The box was shared.** Other jobs (browser tests) pushed its load average to between 4 and 12 during these
  runs; each run prints the load at its end. Every run started when the load was under 1.5. The numbers are
  therefore pessimistic and uneven, and the before run had it worse than the after run (see the table).

## Numbers

Seconds behind per minute: median (worst line). 10-minute runs, voices on.

| Minute | Before: recognised | Before: heard | After: recognised | After: heard |
|---|---|---|---|---|
| 1 | 15.8 (21.5), 4 skipped | 19.9 (24.6) | 11.8 (18.7), 3 skipped | 16.9 (21.6) |
| 2 | 11.9 (14.5) | 17.3 (18.4) | 3.7 (6.0) | 7.9 (11.2) |
| 3 | 14.7 (17.8) | 19.6 (21.6) | 3.6 (4.9) | 7.0 (9.5) |
| 4 | 17.1 (17.7) | 21.1 (22.7) | 3.7 (4.7) | 9.2 (10.9) |
| 5 | 12.8 (15.7) | 18.4 (20.5) | 3.6 (4.3) | 8.9 (11.0) |
| 6 | 15.4 (17.4) | 19.4 (22.1) | 3.9 (4.6) | 7.0 (12.1) |
| 7 | 15.8 (18.9) | 20.9 (22.3) | 4.2 (7.0) | 9.3 (13.7) |
| 8 | 14.3 (15.5) | 19.3 (20.5) | 3.6 (4.3) | 7.6 (8.6) |
| 9 | 14.6 (18.4) | 19.3 (22.1) | 5.9 (8.6) | 10.6 (13.2) |
| 10 | 15.5 (17.5) | 20.9 (21.9) | 5.3 (6.6) | 10.3 (12.2) |
| Lines skipped / heard, of 114 | 17 / 97 | | 3 / 111 | |
| Recognition speed on `base` | 0.79 s per second of speech | | 0.41 | |
| Box load at the end | 9.7 | | 4.7 | |

The before run met more load from other jobs than the after run, so the gap between the two columns is larger
than the fix alone. Three other measurements bound it:

- **An independent before run** (the checker's, same recording and settings, 10 min): after minute 1, recognised
  median 10.6 s, worst 19.3 s; French heard median 16.1 s, worst 22.7 s; 11 of 114 lines skipped. On a quiet box
  for 4 minutes: recognised 6.2 (11.1), French heard 10.1 (17.2), speed 0.58.
- **A 4-minute pair, back to back,** minutes 2 and 3 (before other jobs hit the second run): before, recognised
  median 8.1 and 6.0 s, heard 13.3 and 10.1 s; after, recognised 5.2 and 3.6 s, heard 10.7 and 7.6 s.
- **Piper alone,** one French line of about 8 s: 6.0 s of CPU on onnxruntime's default threads, 3.4 s on one
  thread, 4.1 s on two. On a quiet box one thread takes about a second longer per line by the clock.

Speech recognition alone (`--no-voices`, first round, quieter box): minute 1 up to 16.6 s, then median 2.8 to
6.3 s, worst 9.5 s, speed 0.24. That is the floor the voices take recognition away from.

A run with two threads per voice was swamped by other jobs (load 11.8) and says nothing; one thread is what was
measured to work.

## What the Intel build does when it falls behind

1. **Steps down** `small` → `base` when recognition needs more than 0.8 s per second of speech, or lines wait more
   than 4 s (median) for their turn, judged over the last 8 lines after at least 6 (`app/stt.py`). Here: within
   the first minute. It is remembered: the next launch starts on `base` (see "Remembered step-down").
2. **Skips ahead**: a line said more than 12 s ago is skipped when newer speech is waiting (`app/pipeline.py`,
   `backlog.stt_behind_s`). That is what holds the before column near 15 to 20 s instead of letting it grow.
3. **Voices**: the voice speeds up to 1.3×, the translator is asked to condense, and a clip that would start more
   than 25 s late is not played (its caption is still shown) (`app/backlog.py`).
4. The operator sees a warning for the first two; the health report carries the model, the skips and the lag.

## Left as it is

- **The slow first minute** of a first launch: it takes 6 measured lines to judge. Later launches start on the
  remembered model (see "Remembered step-down"), until 30 days or a new app version give `small` another try.
- **Heard lines at 11 to 14 s.** Heard = recognised (about 4 s) + translation (1.5 s stand-in) + the voice
  being made (3 to 4 s on one thread on this CPU) + waiting for the line before it to finish playing. Nothing
  small was found that brings the worst lines under 10 s on this box.

## What only a real Intel Mac can show

- Its actual speed, on 4 cores instead of 3, without other jobs on the machine. It may be faster than the N95
  (stays on `small`) or slower (a 2-core Mac may be slow even for `base`).
- Real translation time (Claude, over the church's network) instead of the 1.5 s stand-in.
- A browser, Zoom or OBS on the same Mac, and a real room: microphone, pauses, music.
- Heat: a laptop that slows down after 30 to 60 minutes.

The hub's health lines from a Sunday on the Riga Intel Mac (model, `skipped_behind`, `lag_max`) are the place to
read these; the journal keeps about 6 days.

## The real Intel Mac: three Sundays in Riga

Added Dec 27, 2026. The Riga Intel Mac (i5-8279U, 4 cores / 8 threads, app build 24, Russian → English, one Piper
voice) sends a health report every 30 s. Build 24 has the step-down and the skip-ahead, not the one-thread voices.

| Sunday | Windows | Lag now, median | Worst lag per window: median | p90 | max | Windows over 20 s |
|---|---|---|---|---|---|---|
| Nov 22 | 233 | 5.0 s | 8.9 s | 16.6 s | 76.7 s | 11 |
| Nov 29 | 78 | 6.2 s | 12.0 s | 20.3 s | 28.5 s | 8 |
| Dec 6 | 129 | 5.4 s | 9.9 s | 19.1 s | 35.5 s | 10 |

On Nov 22 recognition skipped 24 of 983 lines and translation skipped 49 of 920. Every launch started on `small`,
measured 1.2 to 1.8 s of work per second of speech, and stepped down to `base` within the first two minutes.

"Worst lag" (`lag_max`) is the largest of: a line's text ready after it was said (lines that end with **no text**
count too), the oldest line still waiting, and the last caption's delay. So a window over 20 s is not always a
caption a listener got 20 s late: the last caption of such a window was over 20 s late in 1 of the 29.

### What the 29 windows over 20 s have in common

| | The 29 windows over 20 s | The other 411 |
|---|---|---|
| Model | `base` in 28, `small` in 1 | `base` in 407 |
| Work per second of speech (`asr_rtf`), median | 1.05 | 0.45 |
| CPU of the engine (`cpu_pct`, 400 = 4 cores), median | 381 | 237 |
| Speech the microphone heard / speech recognised, per window, median | 17.2 s / 8.7 s | 21.4 s / 18.4 s |
| Lines skipped to catch up | 45 (in 21 of the windows) | 29 |
| Windows with a line that ended with no text | 26 of 29 | 132 of 411 |
| Translations skipped / failed | 2 / 0 | 75 / 0 |
| Voice clips made per window / dropped / failed | 2.3 / 1 / 0 | 3.8 / 0 / 0 |

- **Minute of the meeting:** 4 in the first 2 minutes, 3 in minutes 2 to 10, 3 in 10 to 20, 1 in 20 to 30, **13 in
  30 to 45** (on all three Sundays), 3 in 45 to 60, 2 after 60. Not a slow drift upward (heat).
- **Translation is not it:** no translation failed on any Sunday, and the skipped ones sit in the fast windows.
- **Lines with no text are it.** A line ends with no text when Whisper returns nothing or its text is thrown away
  as noise or repetition (200 of 1,914 lines). On `base` after minute 2: of the 261 windows without such a line, 2
  went over 20 s (worst lag: median 7 s); of the 147 with one, 23 did (median 13 to 16 s). 70 of the 74 skipped
  lines fall in a window with such a line in it or in the one before.
- **The voice does not show:** more voice clips in a window do not mean more slow windows (after minute 2: 12 of
  114 windows with 0 to 2 clips, 10 of 130 with 3 or 4, 3 of 164 with 5 or more). In 5 of the 29 no clip was made
  at all while the engine used over 300 % CPU.

### The split

- **(a) The start on `small`: 2 windows** (Nov 22 minute 1, 23.1 s; Dec 6 minute 1, 31.7 s, 5 lines skipped). The
  five windows on `small` had a worst lag of 12.0 to 31.7 s. Removed by remembering the step-down (below).
- **(b) The voice threads: none that the reports can show.** `cpu_pct` is the whole engine, not the voice's share,
  and see "The voice does not show". Whether one thread per voice helps this Mac shows in a run with that build
  as a lower `asr_rtf` in ordinary windows (now 0.32 to 0.47 on `base`).
- **(c) Anything else: 27 windows.**
  - **26: recognition itself was slow** (median `asr_rtf` 0.87, against 0.45 in the windows under 20 s). 25 of them have a line that ended
    with no text; the 26th (Nov 29, minute 30.6, 2 lines skipped) has none, the window before it had one. Likely
    cause, not measured in Riga: retries of lines Whisper is unsure of. The fix for that is below.
  - **1: the 76.7 s** (Nov 22, minute 62). It follows a 23-minute hole in the reports (there are two such holes
    in that meeting); in the window before it 3 lines were waiting while the engine used 56 % CPU. So the
    recogniser was not slow, it was not running. The reports cannot say why (the Mac asleep, the microphone or
    the network gone). **A real run needs to show:** the engine log of the minutes around such a hole.

### Remembered step-down (a)

A CPU machine that stepped down saves it (`stt.stepped` in the overrides file: model, when, the measured work per
second of speech, app version). The next launch starts on that model. `small` gets another try after 30 days or in
a new version of the app. Apple Silicon and NVIDIA are untouched (`app/stt.py`, `_remembered_step`).

Minute 1 in the benchmark, the same command run twice with `--state FILE` (the first run is a first launch, the
second starts on what the first one saved), 3 minutes, voices on. The box was busy with other jobs (load 8.6 and
10.5 on 4 cores), so both runs are slower than the tables above; the second had it worse:

`uv run --extra linux python scripts/bench_cpu_lag.py samples/dubrovsky_01.mp3 --minutes 3 --state "$TMPDIR/state.json"`

| Minute 1 (11 lines) | First launch (starts on `small`) | Next launch (starts on `base`, remembered) |
|---|---|---|
| Recognised, median (worst line) | 22.3 s (26.1 s) | 12.6 s (20.9 s) |
| Lines skipped to catch up | 7 | 3 |
| Lines heard | 2 | 8 |
| Heard, median (worst line) | 22.1 s (23.8 s) | 17.8 s (24.5 s) |

Minutes 2 and 3 of the two runs are both on `base` and differ only by the load on the box (recognised median 14.3
and 11.0 s against 16.9 and 18.3 s).

### A line Whisper is unsure of cost 3 to 5 times the work (c)

When a line comes out unlikely or repetitive (noise, voices over each other, a far voice), faster-whisper tries it
again at a higher temperature, up to twice, and by default with **5 candidates** each time. On a CPU that is up to
11 passes for one line, during which the next lines wait. Many of these lines end with no text, which is the mark
the Riga windows carry. Measured on `base`, 3 cores, 120 s of each kind of sound made from the benchmark's reading
(the box busy, load 7 to 8; work = seconds of work per second of speech):

`uv run --extra linux python scripts/bench_stt_retries.py samples/dubrovsky_01.mp3 --seconds 120 --candidates 5 1 0`

| Sound | Lines retried | Before (5 candidates): work, slowest line, lines with text | After (1 candidate) | No retries at all |
|---|---|---|---|---|
| Clean reading | 0 of 23 | 0.56, 4.1 s, 23 | 0.66, 4.8 s, 23 | 0.43, 3.2 s, 23 |
| Reading in noise as loud | 22 of 22 | 1.18, 12.3 s, 21 | 0.79, 8.1 s, 22 | 0.58, 5.3 s, 21 |
| Two voices at once | 6 of 15 | 0.83, 15.9 s, 14 | 0.42, 5.0 s, 15 | 0.33, 3.7 s, 14 |
| Three voices at once | 15 of 15 | 2.78, 66.1 s, 13 | 0.78, 15.7 s, 14 | 0.42, 5.6 s, 12 |
| Far voices under noise | 10 of 14 | 1.98, 37.4 s, 0 | 0.79, 14.3 s, 0 | 0.51, 7.1 s, 0 |

- **Fix:** where recognition runs on the CPU, a retry has one candidate (`FW_CPU_BEST_OF` in `app/stt.py`). The
  retries themselves stay: without them lines are lost (12 of 15 lines with text against 14, and in a shorter run
  5 of 8 against 8). With one candidate no fewer lines or words came out than with five. An NVIDIA GPU keeps 5;
  Apple Silicon does not use this code.
- **A 2-minute meeting of the reading in noise,** voices on, started on `base`
  (`bench_stt_retries.py ... --wav DIR`, then `bench_cpu_lag.py DIR/reading-in-noise-as-loud.wav --start 0
  --minutes 2 --state FILE --retry-candidates 5`, and again without the last option), load 7 to 8:

| | Before (5 candidates) | After (1 candidate) |
|---|---|---|
| Lines skipped to catch up, of 21 | 11 | 4 |
| Lines heard | 4 | 14 |
| Recognised, median per minute (worst line) | 20.6 and 21.8 s (27.5 s) | 14.9 and 17.9 s (20.7 s) |
| Work per second of speech at the end | 1.75 | 0.79 |

- **What is measured and what is not.** Measured in Riga: slow windows carry a line with no text, with 2 to 5 times
  the usual work per second of speech. Measured here: unsure lines cost that much because of the retries, and one
  candidate removes most of it. Not measured: that Riga's lines were retried. The reports count lines with no
  text, not retries, and what was in the room in minutes 30 to 45 (singing, several people, a far voice) is not
  in them. **A real run with this build needs to show:** fewer windows over 20 s among the windows that have a
  line with no text (now 23 of 147), and their `asr_rtf` nearer the 0.32 to 0.47 of the others.

## A meeting started while speech recognition loads

Added Dec 30, 2026. A meeting started right after launch lost its first lines ("speech recognition 21s behind:
skipping to newer speech"): the skip-ahead counted the time the model took to load as being behind. A line begun
before recognition was ready, also the one being said at that moment, is now recognised, captioned and voiced however
late it is, up to `MAX_HELD_S` (240 s, `app/channel.py`): the limit lines waiting for a voice already have, past which
a line would be shown but not heard. Its wait doesn't count towards the step-down. Every line begun after that follows
the 12 s rule as before.

Real app on the Beelink (Intel N95, 4 cores), English read aloud for 150 s, French and Spanish with their voices and
the real translator, meeting started as soon as the app answered. "Late" = at the line's turn to be recognised.

| | `small`, before | `small`, after | `base` + 20 s of load, before | `base` + 20 s of load, after |
|---|---|---|---|---|
| Model loaded in | 26.2 s | 35.6 s | 20 + 3.5 s | 20 + 3.1 s |
| Line 1 late: loading + queue | 20.8 + 0 s, skipped | 29.5 + 0 s, heard | 19.0 + 0 s, skipped | 19.8 + 0 s, heard |
| Lines begun while loading, heard in both languages | 1 of 4 | 5 of 5 | 1 of 4 | 4 of 4 |
| Lines after those, skipped by recognition | 7 of 14 | 12 of 13 | 2 of 14 | 0 of 14 |
| Most a later line was late | 27 s | 120 s | 15 s | 2 s |
| Under 5 s late from | never for long | never | 125 s | 37 s |
| Box load, median | 11.3 | 12.3 | 12.4 | 3.0 |

One run per column, and the load differs between them (other jobs), so only the first three rows are the change alone.

**The cost on a computer that can't keep up:** it recognises the held lines first, and what is said meanwhile is then
skipped in one go. In the `small` run (1.8 s of work per second of speech at the step-down, more before it) the five
held lines took over two minutes, and the next 12 lines (about 105 s of speech) were skipped: the first line after
them was the last of the talk. On `base` a busier run (load 9.2) skipped 2 lines,
about 18 s. The gap is roughly the length of the held
lines times the work per second of speech, less 12 s (worked out, not measured), and the held lines are the loading
time plus up to one line (10 s).

### The voice of the lines after them

The held lines' sound still has to play, so the lines said next wait behind it: their captions are on time, their
voice is about as late as the last held line. At the normal limit (25 s, `backlog.drop_above_s`) they were captioned
but silent. They now get that lateness on top of the limit, shrinking by 0.2 s per second (`held_late_s`,
`app/channel.py`) and gone at once when the held sound has played out or a line would start within 15 s. A line that
is late with nothing left to play is late because recognition is slow, and has the normal limit.

Measured with `tiny` (keeps up on this box) and 40 s of extra load; captions of the lines after loading 3 to 9 s late:

| Said | Before: French / Spanish heard | After: French / Spanish heard | After: voice late, French / Spanish |
|---|---|---|---|
| While loading (6 lines) | 2 / 2 | 6 / 6 | 38 to 43 s / 40 to 50 s |
| Then, up to 152 s (12 lines) | 12 / 10 | 12 / 12 | 42 falling to 27 s / 46 to 49 s |
| 153 to 175 s (5 lines) | 4 / 2 | 5 / 2 | 28 to 33 s / 43 to 49 s |
| 176 to 326 s (19 lines) | not run | 19 / 14 | 27 falling to 13, then up to 21 s / 43 falling to 18 s |
| 327 to 400 s (9 lines) | not run | 8 / 7 | 14 to 20 s / 11 to 19 s |

French was under 25 s late from 194 s on. The Spanish sound is longer than the English even at 1.3x, so it can't
catch up by speaking faster: it stays about 48 s late until the shrinking limit reaches it, then loses a line now and
then (8 between 153 and 326 s, captions shown) and is back under 20 s from 321 s. That voice is lost on purpose: with
a slower shrink fewer lines go silent and the delay lasts longer. A Spanish voice also loses lines without any load
to wait for (2 of the 12 before).
