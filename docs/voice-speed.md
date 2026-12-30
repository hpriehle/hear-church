# How long each voice takes to make a line

Dec 30, 2026. The rule to meet: on a computer without a fast graphics chip, making a line takes less time than the
line lasts (below 1.0 here). Base 89eecb2. **No app code was changed**: nothing tried kept the same voice and helped.

## Answer

- **The ten other Piper voices are fine**: 0.2 to 0.5 of the line's length, 0.71 at worst (Chinese, on a very busy box).
- **Ukrainian (`uk_UA-tetiana-high`) cannot keep up on this CPU**: 2.1 to 2.2 alone, 2.2 to 3.4 with two cores busy.
  It is the voice, not the busy box. Only a lighter voice helps (last section).
- **Wolof on Windows (SpeechT5)** keeps up, with little to spare: 0.62 to 0.67, and 0.73 to 0.84 with two cores busy.
  A separate run on a busier box gave about 1.2.
- **Wolof on this Linux box (MMS)** does not once other cores are busy: about 3. The paid apps never use this voice.

## Numbers

Seconds to make the line / seconds it lasts: median of 3, with the 1-minute load average in brackets. Lines of about
1.5, 5 and 11 s. The last column is CPU seconds per second of sound (normal line, first run).

| Voice | Alone: short | normal | long | Two cores busy: short | normal | long | CPU |
|---|---|---|---|---|---|---|---|
| French `fr_FR-siwis-medium` | 0.20 (1.6) | 0.22 (1.6) | 0.21 (1.8) | 0.26 (3.0) | 0.25 (3.1) | 0.24 (4.8) | 0.22 |
| Spanish `es_MX-ald-medium` | 0.22 (9.0) | 0.26 (8.5) | 0.26 (7.4) | 0.25 (8.1) | 0.26 (7.7) | 0.40 (8.0) | 0.25 |
| Russian `ru_RU-denis-medium` | 0.22 (7.0) | 0.26 (7.0) | 0.24 (6.5) | 0.31 (7.7) | 0.29 (7.5) | 0.28 (7.3) | 0.25 |
| Portuguese `pt_BR-cadu-medium` | 0.32 (7.6) | 0.32 (7.2) | 0.32 (6.7) | 0.28 (7.0) | 0.30 (6.9) | 0.37 (6.6) | 0.27 |
| **Ukrainian `uk_UA-tetiana-high`** | **2.08** (5.5) | **2.12** (4.9) | **2.23** (5.2) | **3.42** (8.7) | **2.56** (7.1) | **2.23** (5.8) | 1.95 |
| Persian `fa_IR-amir-medium` | 0.23 (5.2) | 0.27 (5.4) | 0.27 (6.8) | 0.29 (6.2) | 0.27 (5.9) | 0.70 (9.9) | 0.26 |
| Nepali `ne_NP-chitwan-medium` | 0.26 (7.2) | 0.26 (7.6) | 0.28 (6.8) | 0.35 (11.9) | 0.39 (13.1) | 0.39 (14.0) | 0.25 |
| Vietnamese `vi_VN-vais1000-medium` | 0.28 (7.0) | 0.27 (7.0) | 0.29 (6.6) | 0.43 (14.8) | 0.43 (14.8) | 0.48 (16.5) | 0.25 |
| Chinese `zh_CN-chaowen-medium` | 0.26 (6.6) | 0.42 (6.6) | 0.50 (6.7) | 0.38 (17.8) | 0.71 (17.0) | 0.52 (16.0) | 0.70 |
| English `en_US-mike-medium` | 0.24 (6.4) | 0.24 (6.0) | 0.23 (5.6) | 0.27 (15.3) | 0.27 (14.3) | 0.28 (13.4) | 0.24 |
| Latvian `lv_LV-aivars-medium` | 0.29 (5.6) | 0.29 (5.5) | 0.22 (5.2) | 0.26 (12.2) | 0.35 (11.7) | 0.26 (11.1) | 0.26 |
| Wolof, Windows (SpeechT5 ONNX, `male`) | 0.65 (4.4) | 0.67 (4.1) | 0.62 (4.7) | 0.84 (9.7) | 0.82 (9.0) | 0.73 (7.5) | 1.15 |
| Wolof, Linux (MMS) | 0.80 (2.7) | 1.92 (6.2) | 1.76 (9.4) | 3.44 (5.2) | 3.09 (6.6) | 3.17 (8.2) | 4.01 |

- **The box was not quiet enough for a true "alone" run.** Both runs started below 15% CPU, but other jobs came back:
  only French was measured quiet. The CPU column depends less on the load. MMS on a quieter moment (load 3): 0.90.
- Not measured: the Wolof voice of the Apple Silicon Mac (SpeechT5 on torch), voices that are not a language's default,
  and any real Intel Mac or Windows PC. This is an Intel N95 (4 small cores); many Intel Macs are faster per core.
- The Windows Wolof voice was exported here with `scripts/models/export_speecht5_onnx.py --int8`, not downloaded.

Measure again (voices in `$HEARCHURCH_HOME/models/piper`; add `HEARCHURCH_WOLOF_VOICE=onnx` for the Windows Wolof voice):

    uv run --extra linux --extra wolof python tests/bench_voice_speed.py            # alone
    uv run --extra linux --extra wolof python tests/bench_voice_speed.py --busy 2   # two other cores busy

## Why the slow ones are slow

**Ukrainian: the model is ten times bigger work.** It needs 26.5 billion multiply-adds per second of sound, French
2.6. It already runs at 13.6 billion a second on one core; a plain matrix product on the same core reaches 14.5. So
there is no waste to remove: it needs about 1.8 cores for as long as it speaks. 93% of the time is convolutions.
What was tried with the same voice:

- More threads, not busy-waiting, with speech recognition (`base`) running (median of 10 chunks, load 4 to 11):

  | Voice threads | Recognition, s per s of speech | Voice |
  |---|---|---|
  | no voice | 0.27 | |
  | 1 (now) | 0.42 | 2.01 |
  | 2 | 0.57 | 1.30 |
  | 3 | 0.70 | 1.17 |
  | 4 | 0.62 | 1.25 |

  Never below 1, and recognition gets slower: refused.
- The same weights laid out for onnxruntime's faster 2-D convolutions: about 12% less CPU, the same sound. Too little,
  and it means shipping a changed model file.

**Wolof MMS: heavy, and its 4 threads busy-wait.** About 1.4 CPU seconds per second of sound on one thread, 2.9 on
four, 6.3 on four with two cores busy. Two threads instead of four look twice as fast when the voice runs by itself
(1.77 against 3.56, two cores busy). With recognition running too, that gain is gone:

| | Recognition, 4 threads (now) | 2 threads | Voice, 4 threads (now) | 2 threads |
|---|---|---|---|---|
| Load 4 to 6 (16 chunks each) | 0.52 | 0.52 | 0.90 | 1.06 |
| Two more cores busy, load 11 to 13 (15 and 14 chunks) | 1.17 | 1.18 | 2.70 | 4.32 |

So it stays at 4. Threads that sleep instead of busy-waiting (`OMP_WAIT_POLICY=PASSIVE`) gave 1.7 to 3.6 against 4.0
to 5.3 on a very busy box, but 1.22 against 1.06 otherwise. That was not tried with recognition running.

**Wolof SpeechT5 (Windows): two heavy steps one after the other.** The decoder (one small step at a time) takes about
0.3 and the vocoder 0.4 of the length. Five ways to split the threads gave 0.69 to 0.80 alone and 0.88 to 1.18 with
two cores busy, less than the spread between lines (worst 1.09 to 1.65): no clear winner over the current split.

**Chinese: a second model.** Finding the pronunciation takes 0.2 of the length before the voice starts. One thread, or
two without busy-waiting, was not reliably faster. Measured again at load 5.6 with two cores busy: 0.45.

## The choice for Ukrainian (open: Harrison picks by listening)

Until he does, Ukrainian stays slower than speech on a computer without a fast graphics chip, and lines get skipped:
in the checker's meeting on this box with French and Ukrainian on, 1 of 18 Ukrainian lines was heard, 12 of 18 French.
Seconds to make a long line / seconds it lasts, two cores busy (load 5), all three measured in turn:

| Option | Make / length | Download | Licence of the recordings | Same text to hear |
|---|---|---|---|---|
| Keep `uk_UA-tetiana-high` | 2.43 | 114 MB | Apache-2.0 (docs/licence-check.md) | https://uplink.clntacq.com/s/V45ZSlT4719nesRQhCllVQ |
| `uk_UA-ukrainian_tts-medium`, its speaker "tetiana" | 0.26 (0.37 in the checker's run) | 77 MB | CC0 | https://uplink.clntacq.com/s/203QOxI0hEsb_xlRcpa2EQ |
| `uk_UA-lada-medium`, another woman | 0.26 (0.30 and 0.33 in the checker's runs) | 63 MB | Apache-2.0 | https://uplink.clntacq.com/s/s9IsbfhK-r0g1fb-0RxSlQ |

The two lighter ones would sound different. A switch is its own task and also has to settle: every computer, or only
those without a fast graphics chip; and what happens to churches that already have the current voice. ukrainian_tts holds three
speakers: without "tetiana" = 2 in `PIPER_SPEAKERS` it speaks as speaker 0, "lada". The other
Ukrainian voice offered today, `uk_UA-oleksa-high`, has the same size and quality level as tetiana-high, so it is
probably as slow (not measured).
