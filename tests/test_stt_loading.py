"""A meeting started while speech recognition loads: its first lines are recognised and heard, not skipped as late."""
import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np

from app import channel, pipeline
from app.broadcast.mixer import Mixer
from app.channel import Channel
from app.config import BacklogCfg, Settings
from app.metrics import ChunkRecord, LangResult
from app.pipeline import Pipeline
from app.stt import SttResult

LIMIT = 0.3      # stands in for the 12 s of backlog.stt_behind_s


class Stt:
    ready, stepped_down = False, ""

    def __init__(self, engine, load_s, work_s):
        self.engine, self.load_s, self.work_s = engine, load_s, work_s
        self.heard, self.waits = [], []

    def load(self):
        time.sleep(self.load_s)
        self.ready = True

    def note_wait(self, s):
        self.waits.append(s)


async def _meeting(monkeypatch, engine="faster-whisper", load_s=0.0, work_s=0.0, early=0, across=0, late=0,
                   bound=None):
    """`early` lines said at once, then recognition loads; `across` lines begun before it is ready and finished after,
    then `late` lines said just after."""
    if bound is not None:
        monkeypatch.setattr(pipeline, "MAX_HELD_S", bound)
    p = Pipeline.__new__(Pipeline)
    p.settings = Settings(backlog=BacklogCfg(stt_behind_s=LIMIT))
    p.stt = stt = Stt(engine, load_s, work_s)
    p.records, p.channels, p.speech_taps, p.metrics, p._seq = {}, {}, [], None, 0
    p.meeting_id, p.source, p.last_error, p._stepped_announced = "m", "en", "", ""
    p.stt_loading, p.stt_skipped, p._stt_ready_at, p._behind_logged = False, 0, 0.0, -1e9
    p.loop, p.chunk_q, p.stt_ready = asyncio.get_running_loop(), asyncio.Queue(), asyncio.Event()
    p.stt_exec = ThreadPoolExecutor(1)
    p.operator = SimpleNamespace(publish=lambda m: None)
    p.on_new_speaker = None

    def recognise(audio, prev):
        time.sleep(work_s)
        stt.heard.append(audio)
        return SttResult(text="words", ms=1.0, language="en")
    p._recognise = recognise
    done = []
    p._finalize = lambda rec: done.append(rec)

    def say(n, began=0.0):
        t = time.monotonic()
        p.chunk_q.put_nowait(SimpleNamespace(start_s=0, duration=1, voiced_s=1.0, reason="x", t_speech_start=began or t,
                                             t_speech_end=t, t_cut=t, audio=n, meeting=""))
    task = asyncio.create_task(p._stt_stage())
    for n in range(early):
        say(n)
    await p.load_stt()
    for n in range(early, early + across):
        say(n, p._stt_ready_at - 0.01)
    for n in range(early + across, early + across + late):
        say(n)
    while len(done) < early + across + late:
        await asyncio.sleep(0.01)
    task.cancel()
    return p, stt, done


async def test_lines_said_while_recognition_loads_are_all_recognised_in_order(monkeypatch):
    p, stt, _ = await _meeting(monkeypatch, load_s=LIMIT * 3, early=5)
    assert stt.heard == [0, 1, 2, 3, 4] and p.stt_skipped == 0


async def test_their_wait_is_not_taken_for_a_slow_computer(monkeypatch):
    """Else a computer that keeps up would step down to the smaller model, and remember it."""
    _, stt, _ = await _meeting(monkeypatch, load_s=LIMIT * 3, work_s=0.05, early=5)
    assert stt.waits == [0.0] * 5


async def test_slow_recognition_still_skips_to_newer_speech(monkeypatch):
    p, stt, done = await _meeting(monkeypatch, work_s=LIMIT * 0.7, late=6)
    assert stt.heard == [0, 1, 5] and p.stt_skipped == 3      # the newest is always heard
    assert [r.note.startswith("behind") for r in done] == [False, False, True, True, True, False]


async def test_lines_said_after_loading_follow_the_normal_limit(monkeypatch):
    p, stt, _ = await _meeting(monkeypatch, load_s=LIMIT * 2, work_s=LIMIT * 0.7, early=3, late=3)
    assert stt.heard == [0, 1, 2, 5] and p.stt_skipped == 2


async def test_the_line_being_said_when_loading_ends_is_recognised(monkeypatch):
    p, stt, _ = await _meeting(monkeypatch, load_s=LIMIT * 2, work_s=LIMIT * 0.7, early=3, across=1, late=2)
    assert stt.heard == [0, 1, 2, 3, 5] and p.stt_skipped == 1
    assert stt.waits[:4] == [0.0] * 4


async def test_held_lines_have_an_upper_bound(monkeypatch):
    p, stt, _ = await _meeting(monkeypatch, load_s=LIMIT * 3, early=4, bound=LIMIT * 2)
    assert stt.heard == [3] and p.stt_skipped == 3


async def test_apple_silicon_never_skips_and_holds_nothing(monkeypatch):
    p, stt, done = await _meeting(monkeypatch, engine="mlx", load_s=LIMIT * 3, early=4)
    assert stt.heard == [0, 1, 2, 3] and not any(p.stt_held(r) for r in done)


def _voicing(monkeypatch, pcm):
    """A channel (1 s limit on being late) whose voice was ready long before recognition, and a line said into it."""
    monkeypatch.setattr(channel, "encode_clip", lambda *a: b"")
    ready_at = time.monotonic()
    p = SimpleNamespace(settings=Settings(backlog=BacklogCfg(drop_above_s=1, speedup_full_s=0.8)), records={},
                        lang_done=lambda r: None, publish_rec=lambda r: None, _stt_ready_at=ready_at,
                        stt=SimpleNamespace(engine="faster-whisper"))
    p.stt_held = lambda line: Pipeline.stt_held(p, line)

    async def synth(text, speed):
        return pcm.copy(), 0.0
    tts = SimpleNamespace(engine=object(), ready_at=ready_at - 100, synth=synth)
    ch = Channel(p, SimpleNamespace(code="uk"), None, tts, Mixer(16000), None,
                 SimpleNamespace(publish=lambda *a, **k: None))
    ch.avg_tts_s = 0.0

    async def voiced(said_at, began=0.0):
        rec = ChunkRecord(seq=1, audio_start_s=0, audio_dur_s=1, voiced_s=1, cut_reason="x",
                          t_speech_start=began or said_at, t_speech_end=said_at, t_cut=said_at, en="Amen.")
        rec.out = {"uk": LangResult(text="Амінь.")}
        await ch._tts_one(rec)
        return rec.out["uk"].status != "dropped"
    return p, ch, voiced, ready_at


async def test_held_lines_are_voiced_late_and_later_ones_are_not(monkeypatch):
    p, ch, voiced, ready_at = _voicing(monkeypatch, np.ones(10, np.int16))
    assert await voiced(ready_at - 30)
    assert not await voiced(ready_at - channel.MAX_HELD_S - 5)
    p._stt_ready_at = ready_at - 31        # it was being said when recognition got ready
    assert await voiced(ready_at - 30, began=ready_at - 35)
    ch.mixer.clear()                       # all heard
    p._stt_ready_at = ready_at - 60        # recognition was ready before this line was said: it is just late
    assert not await voiced(ready_at - 30)


async def test_lines_after_the_held_ones_are_voiced_while_their_sound_plays(monkeypatch):
    p, ch, voiced, ready_at = _voicing(monkeypatch, np.full(6400, 8000, np.int16))   # 0.4 s of sound each
    for _ in range(6):
        assert await voiced(ready_at - 3)
    assert ch.mixer.backlog_s > 2.3                 # over the normal limit of 1 s
    for _ in range(3):                              # recognised at once, but their turn comes after the held ones
        assert await voiced(time.monotonic())
    assert len(ch.mixer.queue) == 9                 # and nothing was pushed out
    assert all(time.monotonic() - c.meta["t_ref"] < 1 for c in list(ch.mixer.queue)[6:])
    ch.held_at -= 60                                # still that far behind a minute later: the extra time has run out
    assert not await voiced(time.monotonic())
