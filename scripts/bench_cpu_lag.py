"""How far behind the speaker is CPU speech recognition (the Intel Mac path) over a meeting? (docs/intel-lag.md)

Plays a recording at real-time pace into the engine's own Pipeline: FileSource -> Chunker (Silero VAD) -> the
recognition queue with its skip-ahead -> faster-whisper with the model step-down. The Intel Mac build's settings:
multilingual "small", int8, the config defaults. No translation languages are on, so nothing is translated or
spoken and no paid API is called; the "+translation" column only adds a fixed stub delay per line.

  uv run --extra linux python scripts/bench_cpu_lag.py samples/dubrovsky_01.mp3 --minutes 10

Prints, per minute of the recording, how many seconds captions were behind: from the moment the speaker finished a
line to the moment its text was ready (the "lag" of the hub's meeting health reports). A missing audio file is
downloaded first: a Russian LibriVox reading (public domain), about 8 MB, never committed.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import statistics
import sys
import time
import urllib.request
from pathlib import Path

AUDIO_URL = "https://archive.org/download/dubrovsky_1411_librivox/dubrovsky_01_pushkin_64kb.mp3"   # 17 min, Russian
AUDIO_SHA1 = "28f2377f65aa5e10e57f5fd472aeda7deeebc9d7"


def minute_rows(lines: list[dict], minutes: int) -> list[dict]:
    """Per minute of the recording: lines heard, lines skipped to catch up, and the median/max seconds behind of the
    lines recognised. `lines`: {"at": seconds into the meeting the speaker finished it, "lag": seconds until its
    text was ready (None = skipped to catch up)}."""
    rows = []
    for m in range(minutes):
        mine = [x for x in lines if m * 60 <= x["at"] < (m + 1) * 60 or (m == minutes - 1 and x["at"] >= minutes * 60)]
        lags = [x["lag"] for x in mine if x["lag"] is not None]
        rows.append({"minute": m + 1, "lines": len(mine), "skipped": len(mine) - len(lags),
                     "median": statistics.median(lags) if lags else None, "max": max(lags) if lags else None})
    return rows


def verdict(rows: list[dict], limit_s: float) -> str:
    """Bounded: no minute's worst line is above the limit. Growing: the second half is worse than the first."""
    worst = [r["max"] for r in rows if r["max"] is not None]
    if not worst:
        return "NO SPEECH RECOGNISED"
    half = len(worst) // 2
    grows = half > 0 and max(worst[half:]) > max(worst[:half]) + 2 and max(worst[half:]) > limit_s
    return ("GROWS" if grows else "ABOVE LIMIT" if max(worst) > limit_s else "BOUNDED") + \
        f": worst line {max(worst):.1f} s behind (limit {limit_s:.0f} s)"


def fetch(path: Path) -> None:
    print(f"downloading {AUDIO_URL} -> {path}", flush=True)
    data = urllib.request.urlopen(AUDIO_URL, timeout=120).read()
    assert hashlib.sha1(data).hexdigest() == AUDIO_SHA1, "the downloaded recording is not the expected file"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


async def run(a) -> list[dict]:
    from app.config import MeetingCfg, Settings, SttCfg
    from app.pipeline import Pipeline
    from app.stt import Transcriber

    # What mac/build.sh writes for Intel: faster-whisper with the multilingual "small" model.
    settings = Settings(stt=SttCfg(engine="faster-whisper", faster_whisper_model=a.model),
                        meeting=MeetingCfg(speakers=[a.lang], targets=[a.lang], auto_en=False))
    if a.behind_s is not None:
        settings.backlog.stt_behind_s = a.behind_s
    stt = Transcriber(settings.stt)
    if a.no_step_down:
        stt._measure = lambda *_: None
    p = Pipeline(settings, {}, type("Operator", (), {"publish": lambda self, msg: None})(), stt)
    lines, minute_model = [], {}
    finalize = p._finalize

    def record(rec) -> None:
        behind = rec.note.startswith("behind")
        at = rec.t_speech_end - t0
        lines.append({"at": at, "lag": None if behind else rec.t_stt_done - rec.t_speech_end})
        minute_model[min(int(at // 60), a.minutes - 1)] = stt.model_name
        finalize(rec)

    p._finalize = record
    p.start_tasks()
    await p.load_stt()
    assert stt.ready, p.last_error
    t0 = time.monotonic()
    p.start("file", file=a.audio, start_s=a.start, max_s=a.minutes * 60)
    while p.running:
        await asyncio.sleep(0.5)
    print(f"\n{a.audio}: {a.minutes} min of '{a.lang}' speech at real-time pace, model {a.model}, "
          f"{a.threads} threads, skip-ahead {settings.backlog.stt_behind_s:.0f} s"
          f"{', step-down off' if a.no_step_down else ''}")
    print("seconds behind = speaker finished the line -> its text ready (speech recognition alone)")
    print(f"+translation = the same plus a {a.stub_s} s stub per line (no real translation was called)\n")
    print("minute  lines  skipped  behind median  behind max  +translation max  model")
    rows = minute_rows(lines, a.minutes)
    for r in rows:
        med, mx = (f"{r[k]:.1f} s" if r[k] is not None else "-" for k in ("median", "max"))
        tr = f"{r['max'] + a.stub_s:.1f} s" if r["max"] is not None else "-"
        print(f"{r['minute']:>6}  {r['lines']:>5}  {r['skipped']:>7}  {med:>13}  {mx:>10}  {tr:>16}  "
              f"{minute_model.get(r['minute'] - 1, '')}")
    print(f"\nskipped to catch up: {p.stt_skipped} of {len(lines)} lines; speed at the end: {stt.rtf:.2f} s of work "
          f"per second of speech; events: {'; '.join(stt.events) or 'none'}")
    # Every launch starts on --model: the first minute is the time it takes to notice a slow CPU and step down.
    print(f"minute 1 (starts on {a.model}): " + verdict(rows[:1], a.limit))
    if a.minutes > 1:
        print(f"minutes 2-{a.minutes}: " + verdict(rows[1:], a.limit))
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("audio", type=Path)
    ap.add_argument("--minutes", type=int, default=10)
    ap.add_argument("--start", type=float, default=30.0, help="seconds into the file (past the LibriVox notice)")
    ap.add_argument("--lang", default="ru", help="the speaker's language")
    ap.add_argument("--model", default="small", help="faster-whisper model the meeting starts on (Intel build: small)")
    ap.add_argument("--threads", type=int, default=3, help="CPU cores the run may use")
    ap.add_argument("--behind-s", type=float, help="override backlog.stt_behind_s (0 = no skip-ahead)")
    ap.add_argument("--no-step-down", action="store_true", help="stay on --model (the behaviour before the step-down)")
    ap.add_argument("--stub-s", type=float, default=1.5, help="stub translation time per line")
    ap.add_argument("--limit", type=float, default=10.0, help="seconds behind that still counts as bounded")
    a = ap.parse_args()
    # Before anything loads: the recogniser's thread pool reads this, and the whole run stays on that many cores.
    os.environ["OMP_NUM_THREADS"] = str(a.threads)
    if hasattr(os, "sched_setaffinity"):
        os.sched_setaffinity(0, sorted(os.sched_getaffinity(0))[:a.threads])
    if not a.audio.exists():
        fetch(a.audio)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    asyncio.run(run(a))


if __name__ == "__main__":
    main()
