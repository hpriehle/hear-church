"""How far behind the speaker is CPU speech recognition (the Intel Mac path) over a meeting? (docs/intel-lag.md)

Plays a recording at real-time pace into the engine's own Pipeline: FileSource -> Chunker (Silero VAD) -> the
recognition queue with its skip-ahead -> faster-whisper with the model step-down -> a channel per translation
language: translator, Piper voice, mixer, MP3 stream. The Intel Mac build's settings: multilingual "small", int8,
French on (a Russian speaker also gets English), the config defaults. The voices are the real ones and share the
CPU with recognition. Only the translator is a stand-in: it waits --stub-s and returns canned text of the line's
length in the target language. No paid API is called.

  uv run --extra linux python scripts/bench_cpu_lag.py samples/dubrovsky_01.mp3 --minutes 10

With --state FILE the step-down is remembered in FILE as the app remembers it: run the same command twice to
compare a first launch with the next one.

Prints, per minute of the recording, how many seconds behind the speaker a line was recognised (its text ready:
the "lag" of the hub's meeting health reports) and HEARD (its voice starts playing, the slowest language). A
missing audio file is downloaded first (a Russian LibriVox reading, public domain, about 8 MB), and so are missing
voices (free, into models/piper); none of it is committed.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import statistics
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

AUDIO_URL = "https://archive.org/download/dubrovsky_1411_librivox/dubrovsky_01_pushkin_64kb.mp3"   # 17 min, Russian
AUDIO_SHA1 = "28f2377f65aa5e10e57f5fd472aeda7deeebc9d7"


def minute_rows(lines: list[dict], minutes: int) -> list[dict]:
    """Per minute of the recording: lines, lines skipped to catch up, the median/max seconds behind of the lines
    recognised, and the same for the lines heard. `lines`: {"at": seconds into the meeting the speaker finished it,
    "lag": seconds until its text was ready (None = skipped to catch up), "heard": seconds until its voice played
    (None = no voice: skipped, not speech, dropped as too late, or no translation languages)}."""
    rows = []
    for m in range(minutes):
        mine = [x for x in lines if m * 60 <= x["at"] < (m + 1) * 60 or (m == minutes - 1 and x["at"] >= minutes * 60)]
        lags = [x["lag"] for x in mine if x["lag"] is not None]
        heard = [x["heard"] for x in mine if x.get("heard") is not None]
        rows.append({"minute": m + 1, "lines": len(mine), "skipped": len(mine) - len(lags),
                     "median": statistics.median(lags) if lags else None, "max": max(lags) if lags else None,
                     "heard": len(heard), "heard_median": statistics.median(heard) if heard else None,
                     "heard_max": max(heard) if heard else None})
    return rows


def verdict(rows: list[dict], limit_s: float, key: str = "max") -> str:
    """Bounded: no minute's worst line is above the limit. Growing: the second half is worse than the first."""
    worst = [r[key] for r in rows if r.get(key) is not None]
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


# What the stand-in translator answers: plain sentences, cut to the length of the line it was given.
CANNED = {
    "fr": "Il y avait dans le village un homme que tout le monde connaissait, et chacun venait lui demander conseil "
          "quand les choses allaient mal. Il parlait peu, mais ce qu'il disait restait longtemps dans les mémoires. ",
    "en": "There was a man in the village whom everyone knew, and people came to him for advice whenever things "
          "went badly. He spoke little, but what he said stayed with them for a long time afterwards. ",
}


class StubTranslator:
    """Stands in for the paid translator: waits, then answers canned text as long as the line."""

    def __init__(self, code: str, wait_s: float):
        self.code, self.wait_s = code, wait_s

    async def start(self) -> None:
        pass

    def prepare_fallback(self) -> None:
        pass

    def reload(self, *_, **__) -> None:
        pass

    def usage(self):
        from app.translate.claude_session import Usage

        return Usage()

    async def translate(self, english: str, condense: bool = False, scripture: str = ""):
        from app.translate.router import TranslationResult

        await asyncio.sleep(self.wait_s)
        text = (CANNED[self.code] * (len(english) // len(CANNED[self.code]) + 1))[:max(20, len(english))]
        return TranslationResult(text.rsplit(" ", 1)[0] + ".", "stub", self.wait_s * 1000)


async def add_channels(p, settings, stub_s: float) -> None:
    """One channel per translation language, built the way app/main.py does, the translator swapped for the stub."""
    import httpx

    from app.broadcast.mixer import Mixer
    from app.broadcast.stream import Mp3Broadcaster
    from app.channel import Channel
    from app.config import tts_for
    from app.broadcast.hub import Hub
    from app.languages import LANGUAGES
    from app.packages import PIPER_VOICES, _piper_files
    from app.tts.engines import TtsRunner

    sr = settings.stream.sample_rate
    for code in settings.meeting.targets:
        tts_cfg = tts_for(settings, code)
        # The language's whole voice package, as the app installs it (tests expect all of it once any is there).
        for url, dest in [f for v in PIPER_VOICES[code][1] for f in _piper_files(v)]:
            if not dest.exists():
                print(f"downloading {url}", flush=True)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(httpx.get(url, follow_redirects=True, timeout=300).raise_for_status().content)
        b = Mp3Broadcaster(sr, settings.stream.bitrate_kbps, settings.stream.burst_s)
        m = Mixer(sr, on_frame=b.feed)
        m.volume = settings.tts.volume
        ch = Channel(p, LANGUAGES[code], StubTranslator(code, stub_s), TtsRunner(tts_cfg, sr, lazy=True), m, b,
                     Hub(f"listen-{code}", history=300, queue_size=400))
        p.add_channel(ch)
        m.start()
        await ch.tts.load()
        assert ch.tts.engine is not None, ch.tts.error


async def run(a) -> list[dict]:
    from app import config
    from app.config import MeetingCfg, Settings, SttCfg, load_settings
    from app.pipeline import Pipeline
    from app.stt import Transcriber

    # What mac/build.sh writes for Intel: faster-whisper with the multilingual "small" model, French on. A speaker
    # who isn't speaking English also gets English (meeting.auto_en).
    # The engine remembers a step-down in its overrides file: --state stands in for it (never this box's own).
    config.OVERRIDES_PATH = a.state or Path(tempfile.mkdtemp()) / "overrides.json"
    stepped = load_settings(config.OVERRIDES_PATH.with_name("no-config.toml")).stt.stepped
    settings = Settings(stt=SttCfg(engine="faster-whisper", faster_whisper_model=a.model, stepped=stepped),
                        meeting=MeetingCfg(speakers=[a.lang]), languages=["fr"])
    if a.no_voices:
        settings.meeting.targets = []
    if a.behind_s is not None:
        settings.backlog.stt_behind_s = a.behind_s
    if a.piper_threads is not None:
        from app.tts import engines

        engines.PIPER_CPU_THREADS = a.piper_threads
    if a.retry_candidates is not None:
        from app import stt as stt_mod

        stt_mod.FW_CPU_BEST_OF = a.retry_candidates
    stt = Transcriber(settings.stt)
    started_on = stt._fw_wanted()
    if a.no_step_down:
        stt._measure = lambda *_: None
    p = Pipeline(settings, {}, type("Operator", (), {"publish": lambda self, msg: None})(), stt)
    await add_channels(p, settings, a.stub_s)
    lines, minute_model = [], {}
    finalize = p._finalize

    def record(rec) -> None:
        behind = rec.note.startswith("behind")
        at = rec.t_speech_end - t0
        aired = [r.t_on_air - rec.t_speech_end for r in rec.out.values() if r.t_on_air]
        lines.append({"at": at, "lag": None if behind else rec.t_stt_done - rec.t_speech_end,
                      "heard": max(aired) if aired else None})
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
    voices = ", ".join(f"{c} ({ch.tts.cfg.voice})" for c, ch in p.channels.items()) or "none"
    print(f"\n{a.audio}: {a.minutes} min of '{a.lang}' speech at real-time pace, model {a.model}, "
          f"{a.threads} cores, skip-ahead {settings.backlog.stt_behind_s:.0f} s"
          f"{', step-down off' if a.no_step_down else ''}; voices: {voices}"
          f"{'' if a.piper_threads is None else f', {a.piper_threads} threads each (0 = default)'}")
    print("recognised = speaker finished the line -> its text ready; heard = -> its voice starts playing (slowest "
          "language)")
    print(f"translation: a {a.stub_s} s stand-in per line, no real translation was called\n")
    print("minute  lines  skipped  recognised median  max   heard  heard median  max   model")
    rows = minute_rows(lines, a.minutes)

    def s(v) -> str:
        return f"{v:.1f}" if v is not None else "-"

    for r in rows:
        print(f"{r['minute']:>6}  {r['lines']:>5}  {r['skipped']:>7}  {s(r['median']):>17}  {s(r['max']):>4}  "
              f"{r['heard']:>6}  {s(r['heard_median']):>12}  {s(r['heard_max']):>4}  "
              f" {minute_model.get(r['minute'] - 1, '')}")
    print(f"\nskipped to catch up: {p.stt_skipped} of {len(lines)} lines; heard: {sum(r['heard'] for r in rows)}; "
          f"speed at the end: {stt.rtf:.2f} s of work per second of speech; events: {'; '.join(stt.events) or 'none'}")
    if hasattr(os, "getloadavg"):   # other work on the box slows every number above
        print("load average at the end (1, 5, 15 min): %.1f %.1f %.1f on %d cores" % (*os.getloadavg(), os.cpu_count()))
    # A first launch starts on --model: the first minute is the time it takes to notice a slow CPU and step down.
    for what, key in [("recognised", "max")] + ([] if a.no_voices else [("heard", "heard_max")]):
        print(f"{what}, minute 1 (starts on {started_on}{", remembered" if started_on != a.model else ""}): " + verdict(rows[:1], a.limit, key))
        if a.minutes > 1:
            print(f"{what}, minutes 2-{a.minutes}: " + verdict(rows[1:], a.limit, key))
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
    ap.add_argument("--stub-s", type=float, default=1.5, help="the stand-in translator's time per line")
    ap.add_argument("--piper-threads", type=int, help="threads per voice (0 = onnxruntime's default, as before "
                                                      "the fix; default: the engine's PIPER_CPU_THREADS)")
    ap.add_argument("--retry-candidates", type=int, help="candidates when an unsure line is tried again (5 = as "
                                                         "before the fix; default: the engine's FW_CPU_BEST_OF)")
    ap.add_argument("--no-voices", action="store_true", help="speech recognition alone: no translation languages")
    ap.add_argument("--state", type=Path, help="file that remembers a step-down between runs: the first run with "
                                               "it is a first launch, the next one starts on the smaller model "
                                               "(default: none, every run is a first launch)")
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
