# Intel Mac lag: measured over a 10-minute meeting

Dec 27, 2026. Ask a7: "On the user's intel chip app the translation was 60 seconds behind." Earlier work
(docs/intel-latency.md) added the model step-down and the skip-ahead; the lag had not been measured since.
This is that measurement. Engine line: ec0d593. **No app code changed: the lag is bounded.**

## Answer

On a 4-core CPU the lag does **not** grow over a meeting. Speech recognition alone:

- **Minute 1: up to about 16.5 s behind**, one line skipped. Every launch starts on the `small` model; a CPU too
  slow for it is noticed after 6 measured lines and the engine switches to `base`.
- **Minutes 2 to 10: typically 3 to 6 s behind (per-minute median 2.8 to 6.3 s), worst single line 9.5 s**, no lines skipped. Flat, not
  rising.

The 60 s the tester saw (build 0.2.x, before the step-down and skip-ahead) does not come back.

## How it was measured

`uv run --extra linux python scripts/bench_cpu_lag.py samples/dubrovsky_01.mp3 --minutes 10`

- Plays the recording at real-time pace into the engine's own `Pipeline`: `FileSource` → `Chunker` (Silero VAD) →
  the recognition queue with its skip-ahead → faster-whisper, int8, with the per-line language detection and the
  step-down. Settings as `mac/build.sh` writes them for Intel: multilingual `small`, config defaults.
- "Seconds behind" = from the speaker finishing a line to its text being ready (the `lag` of the hub's health
  reports). A listener also waits for the line itself to be spoken (3 to 10 s long) before that clock starts.
- Audio: Pushkin, "Дубровский", chapter 1, a Russian LibriVox reading (public domain), from 0:30, 10 minutes,
  114 lines. The script downloads it (8 MB, checksum checked) into `samples/`, which git ignores. A reading has
  fewer pauses than a sermon, so it is the harder case.
- Machine: the Beelink (Intel N95, 4 cores, no GPU), run held to **3 cores** (another job shares the box; load
  average 2 to 3.6 during the runs). An Intel Mac uses 4 threads, so this is the pessimistic side.
- **Translation was not called** (no key, no cost): no translation language is on. The "+translation" column only
  adds a fixed 1.5 s stub per line. Voice synthesis did not run either.

## Numbers

Seconds behind, worst line per minute (median in brackets). Runs 1 and 2 are the Intel build as shipped.

| Minute | Run 1 | Run 2 | Control: forced to stay on `small` |
|---|---|---|---|
| 1 | 16.4 (11.9), 1 skipped | 16.6 (11.2), 1 skipped | 19.3 (14.3), 2 skipped |
| 2 | 6.1 (3.9) | 2.9 (2.8) | 19.0 (15.2), 2 skipped |
| 3 | 4.2 (3.3) | 3.1 (2.8) | 18.2 (17.2), 5 skipped |
| 4 | 6.3 (4.4) | 4.6 (2.8) | 19.1 (17.6), 3 skipped |
| 5 | 3.4 (2.9) | 3.1 (2.8) | 18.6 (16.7), 3 skipped |
| 6 | 4.7 (3.2) | 3.3 (2.8) | 19.2 (16.7), 7 skipped |
| 7 | 9.4 (6.3) | 4.8 (2.9) | 19.9 (17.6), 5 skipped |
| 8 | 5.9 (4.7) | 3.1 (2.8) | 18.5 (16.3), 4 skipped |
| 9 | 9.5 (4.5) | 3.2 (2.8) | 19.9 (18.2), 4 skipped |
| 10 | 8.2 (3.0) | 3.0 (2.8) | 19.5 (15.0), 3 skipped |
| Lines skipped | 1 of 114 | 1 of 114 | 38 of 114 |
| Model | `small` → `base` in minute 1 (0.87 s of work per second of speech) | same (0.86) | `small` |
| Speed on the final model | 0.24 | 0.23 | not measured in this run (`small`: 0.86 to 0.87 in runs 1 and 2) |

Run 1 had more load from the other job (its spikes in minutes 7 and 9); run 2 was quieter. With the 1.5 s stub,
captions with translation are 4.4 to 11 s behind after minute 1.

## What the Intel build does when it falls behind

1. **Steps down** `small` → `base` when recognition needs more than 0.8 s per second of speech, or lines wait more
   than 4 s (median) for their turn, judged over the last 8 lines after at least 6 (`app/stt.py`). Here: within
   the first minute. It lasts until the app is quit; the next launch starts on `small` again.
2. **Skips ahead**: a line said more than 12 s ago is skipped when newer speech is waiting (`app/pipeline.py`,
   `backlog.stt_behind_s`). That is what caps the control run at about 20 s instead of letting it grow, at the
   price of a third of the lines. With `base` loaded it was needed once, in minute 1.
3. The operator sees a warning for both; the health report carries the model, the skips and the lag.

The control column is also what a Mac looks like that cannot step down (`base` not downloaded and offline): flat
at 15 to 20 s, lines missing, never 60 s.

## Left as it is (a decision, not a bug)

The slow first minute repeats at every launch, because the step-down is not remembered. Remembering it (start on
`base` on a Mac that stepped down last time) would remove the 16 s start. That is new behaviour, so it was not
built here.

## What only a real Intel Mac can show

- Its actual speed. The N95 on 3 cores needs 0.87 with `small`; an Intel Mac may be faster (stays on `small`,
  more accurate) or slower (a 2-core Mac may be slow even for `base`, then it is the control column).
- The in-between Mac: fast enough that neither limit trips (speed under 0.8, median wait under 4 s) yet with bursts
  of 10 to 15 s. This box is too slow to land there.
- The whole app together: voice synthesis (Piper) runs on the same CPU and competes with recognition, as do a
  browser, Zoom or OBS. Not in this benchmark.
- Real translation time (Claude, over the church's network) and a real room: microphone, pauses, music.
- Heat: a laptop that slows down after 30 to 60 minutes. Ten minutes on a desktop box does not show it.

The hub's health lines from a Sunday on the Riga Intel Mac (model, `skipped_behind`, `lag_max`) are the place to
read these; the journal keeps about 6 days.
