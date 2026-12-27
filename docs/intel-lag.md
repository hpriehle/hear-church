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
   the first minute. It lasts until the app is quit; the next launch starts on `small` again.
2. **Skips ahead**: a line said more than 12 s ago is skipped when newer speech is waiting (`app/pipeline.py`,
   `backlog.stt_behind_s`). That is what holds the before column near 15 to 20 s instead of letting it grow.
3. **Voices**: the voice speeds up to 1.3×, the translator is asked to condense, and a clip that would start more
   than 25 s late is not played (its caption is still shown) (`app/backlog.py`).
4. The operator sees a warning for the first two; the health report carries the model, the skips and the lag.

## Left as it is

- **The slow first minute** repeats at every launch, because the step-down is not remembered and it takes 6
  measured lines to judge. Remembering it (start on `base` on a Mac that stepped down last time) would remove it.
  That is new behaviour and trades accuracy for speed on that Mac for good, so it is a decision, not built here.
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
