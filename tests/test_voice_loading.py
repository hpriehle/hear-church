"""A meeting started while a voice loads: its lines wait for the voice, and a failed load is tried again."""
import asyncio
import importlib.util
import os
import subprocess
import sys
import textwrap
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from app import main
from app.config import ROOT, TtsCfg
from app.tts import engines
from app.tts.engines import TtsRunner

PCM = np.ones(10, np.int16)
CFG = TtsCfg(engine="piper", voice="uk_UA-tetiana-high", lang="uk")


def make_tts(monkeypatch, *results):
    """make_tts gives these in turn (the last one from then on): an exception is a load that fails."""
    calls = []

    def make(cfg, sr):
        calls.append(time.monotonic())
        r = results[min(len(calls), len(results)) - 1]
        r = r() if callable(r) else r
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(engines, "make_tts", make)
    return calls


def voice():
    return SimpleNamespace(name="fake", voice="v", synth=lambda text, speed: PCM)


async def test_lines_wait_for_a_voice_that_was_just_downloaded(monkeypatch):
    go = threading.Event()

    def slow():
        go.wait(5)
        return voice()
    make_tts(monkeypatch, RuntimeError("no Piper voice"), slow)
    tts = TtsRunner(CFG, 22050, lazy=True)
    await tts.load()                       # launch: the voice isn't there yet
    monkeypatch.setattr(main.S, "pipeline", SimpleNamespace(channels={"uk": SimpleNamespace(on=True, tts=tts)}),
                        raising=False)
    main._load_missing_voices()            # its download finished
    await asyncio.sleep(0.05)
    lines = [asyncio.create_task(tts.synth(f"line {i}")) for i in range(3)]
    await asyncio.sleep(0.05)
    assert not any(t.done() for t in lines)
    go.set()
    assert all(pcm is PCM for pcm, _ in await asyncio.gather(*lines))


async def test_failed_load_is_tried_again_by_the_next_line(monkeypatch):
    calls = make_tts(monkeypatch, ImportError("cannot import name"), voice())
    tts = TtsRunner(CFG, 22050, lazy=True)
    await tts.load()
    assert tts.error
    assert (await tts.synth("first line"))[0] is PCM
    assert not tts.error
    await tts.synth("second line")
    assert len(calls) == 2


async def test_missing_voice_gives_its_error_without_a_tight_loop(monkeypatch):
    calls = make_tts(monkeypatch, RuntimeError("no Piper voice"))
    tts = TtsRunner(CFG, 22050, lazy=True)
    await tts.load()
    for _ in range(20):
        with pytest.raises(RuntimeError, match="no Piper voice"):
            await tts.synth("a line")
    assert len(calls) == 2
    tts._retry_at = 0                      # the pause is over
    with pytest.raises(RuntimeError, match="no Piper voice"):
        await tts.synth("a line")
    assert len(calls) == 3
    assert 5 < tts._retry_at - time.monotonic() <= 10


async def test_loads_at_the_same_time_make_one_engine(monkeypatch):
    calls = make_tts(monkeypatch, voice())
    tts = TtsRunner(CFG, 22050, lazy=True)
    await asyncio.gather(tts.load(), tts.load())
    assert len(calls) == 1 and tts.ready.is_set()


def _import_race(tmp_path, package: str):
    """Chinese and Wolof (MMS) load at once in a new process; `package` stands in for transformers if given."""
    if package:
        (tmp_path / "torch.py").write_text("def set_num_threads(n): pass\n")
        (tmp_path / "transformers.py").write_text(package)
    (tmp_path / "race.py").write_text(textwrap.dedent("""
        import sys, threading, time
        from types import SimpleNamespace
        from app.config import TtsCfg
        from app.tts import engines
        import piper
        def piper_load(path, **kw):
            from transformers import BertTokenizer
            return SimpleNamespace()
        piper.PiperVoice.load = piper_load
        engines._on_disk = lambda v: True
        engines._share_cpu = lambda *a: None
        model = SimpleNamespace(config=SimpleNamespace(sampling_rate=16000))
        engines._MMS_LOADED.update(model=model, tokenizer=SimpleNamespace(get_vocab=dict))
        bad = []
        def load(engine, voice, lang):
            try:
                engines.make_tts(TtsCfg(engine=engine, voice=voice, lang=lang), 22050)
            except Exception as e:
                bad.append(f"{lang}: {e}")
        sys.platform = "linux"   # the MMS voice isn't offered in the Mac app
        ts = [threading.Thread(target=load, args=a) for a in
              (("piper", "zh_CN-chaowen-medium", "zh"), ("mms", "", "wo"))]
        ts[0].start()
        while "transformers" not in sys.modules:
            time.sleep(0.001)
        ts[1].start()
        [t.join() for t in ts]
        sys.exit("; ".join(bad) or 0)
        """))
    env = {**os.environ, "PYTHONPATH": f"{tmp_path}{os.pathsep}{ROOT}",
           "HEARCHURCH_WOLOF_VOICE": ""}
    return subprocess.run([sys.executable, str(tmp_path / "race.py")], env=env, cwd=tmp_path, capture_output=True,
                          text=True, timeout=100)


# As the real one: slow to import, and it puts another module in its place when it is done.
LAZY = """
import sys, time, types
time.sleep(0.5)
m = types.ModuleType(__name__)
m.__spec__ = __spec__
m.BertTokenizer = m.AutoTokenizer = m.VitsModel = object
sys.modules[__name__] = m
"""


@pytest.mark.skipif(sys.platform == "win32", reason="the torch Wolof voice isn't used on Windows")
@pytest.mark.parametrize("package", [LAZY, ""], ids=["stand-in", "transformers"])
def test_chinese_and_wolof_load_at_once(tmp_path, package):
    if not package and not (importlib.util.find_spec("transformers") and importlib.util.find_spec("torch")):
        pytest.skip("needs --extra wolof")
    r = _import_race(tmp_path, package)
    assert r.returncode == 0, r.stderr[-800:]
