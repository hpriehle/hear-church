"""What does a line cost that Whisper is unsure of, on a CPU? (docs/intel-lag.md, "The real Intel Mac")

Makes hard audio out of the Russian reading bench_cpu_lag.py uses (noise over it, two or three parts of it over each
other), cuts each into lines with the engine's own Chunker, and times faster-whisper `base` on every line, for
each number of retry candidates given (5 = before the fix, 1 = the fix, 0 = no retries at all):

  uv run --extra linux python scripts/bench_stt_retries.py samples/dubrovsky_01.mp3 --candidates 5 1 0

--wav DIR also writes each kind as a WAV file, to play through bench_cpu_lag.py (with --start 0).
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import wave
from pathlib import Path


def pink(n: int, rng):
    """Pink noise (room noise has more low than high), n samples, RMS 1."""
    import numpy as np

    w = np.fft.rfft(rng.standard_normal(n))
    f = np.arange(len(w))
    f[0] = 1
    x = np.fft.irfft(w / np.sqrt(f), n)
    return (x / np.sqrt(np.mean(x ** 2))).astype(np.float32)


def kinds(path: Path, seconds: int) -> dict:
    import av
    import numpy as np

    from app.chunker import SR

    def part(start: int):
        out, need = [], (start + seconds) * SR
        resampler = av.AudioResampler(format="flt", layout="mono", rate=SR)
        for frame in av.open(str(path)).decode(audio=0):
            out += [g.to_ndarray()[0] for g in resampler.resample(frame)]
            if sum(len(x) for x in out) > need:
                break
        return np.concatenate(out)[start * SR:need].astype(np.float32)

    a, b, c = part(30), part(400), part(700)
    level, rng = float(np.sqrt(np.mean(a ** 2))), np.random.default_rng(1)
    return {"clean reading": a,
            "reading in noise as loud": a + pink(len(a), rng) * level,
            "two voices at once": a + b,
            "three voices at once": a + b + c,
            "far voices under noise": (a + b + c) * 0.3 + pink(len(a), rng) * level * 0.5}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("audio", type=Path)
    ap.add_argument("--seconds", type=int, default=60, help="of each kind")
    ap.add_argument("--candidates", type=int, nargs="+", default=[5, 1], help="per retry; 0 = no retries")
    ap.add_argument("--model", default="base")
    ap.add_argument("--threads", type=int, default=3)
    ap.add_argument("--wav", type=Path, help="folder to write each kind to as a WAV file")
    a = ap.parse_args()
    os.environ["OMP_NUM_THREADS"] = str(a.threads)
    if hasattr(os, "sched_setaffinity"):
        os.sched_setaffinity(0, sorted(os.sched_getaffinity(0))[:a.threads])
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import numpy as np

    from app import stt
    from app.chunker import FRAME, SR, Chunker
    from app.config import SttCfg, VadCfg

    def lines(audio) -> list:
        ch = Chunker(VadCfg())
        return [c for i in range(len(audio) // FRAME) for c in ch.feed(audio[i * FRAME:(i + 1) * FRAME], i * FRAME / SR)
                ] + ch.flush()

    sounds = kinds(a.audio, a.seconds)
    for name, audio in sounds.items() if a.wav else []:
        a.wav.mkdir(parents=True, exist_ok=True)
        with wave.open(str(a.wav / (name.replace(" ", "-") + ".wav")), "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
    t = stt.Transcriber(SttCfg(engine="faster-whisper", faster_whisper_model=a.model, language="ru"))
    t.load()
    t._measure = lambda *_: None    # stay on --model
    real, retried = t._fw_model.transcribe, []

    def counted(audio, **kw):
        if not stt.FW_CPU_BEST_OF:
            kw["temperature"] = [0.0]
        segs, info = real(audio, **kw)
        segs = list(segs)
        retried.append(any(s.temperature for s in segs))
        return iter(segs), info

    t._fw_model.transcribe = counted
    cut = {name: lines(audio) for name, audio in sounds.items()}
    clean = {w for c in cut["clean reading"] for w in re.findall(r"\w+", t.transcribe(c.audio, "", "ru").text.lower())}
    print(f"{a.model}, {a.threads} cores, {a.seconds} s of each kind. work = seconds of work per second of speech")
    for n in a.candidates:
        stt.FW_CPU_BEST_OF = n
        print(f"\n{'no retries' if not n else f'{n} candidate(s) per retry'}"
              f"\n{'':26} lines  retried  with text   work  slowest line  words (in the clean text)")
        for name, chunks in cut.items():
            retried.clear()
            res = [t.transcribe(c.audio, "", "ru") for c in chunks]
            words = [w for r in res if not r.dropped_reason for w in re.findall(r"\w+", r.text.lower())]
            speech = sum(c.duration for c in chunks)
            print(f"{name:26} {len(chunks):>5}  {sum(retried):>7}  {sum(not r.dropped_reason for r in res):>9}  "
                  f"{sum(r.ms for r in res) / 1000 / speech:>5.2f}  {max(r.ms for r in res) / 1000:>10.1f} s  "
                  f"{len(words)} ({sum(w in clean for w in words)})")
    if hasattr(os, "getloadavg"):
        print("\nload average at the end (1, 5, 15 min): %.1f %.1f %.1f on %d cores" % (*os.getloadavg(), os.cpu_count()))


if __name__ == "__main__":
    main()
