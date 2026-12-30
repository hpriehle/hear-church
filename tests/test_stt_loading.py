"""A meeting started while speech recognition loads: its first lines are recognised and heard, not skipped as late."""
import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np
import pytest

from app import channel, pipeline
from app.broadcast.mixer import Mixer
from app.channel import Channel
from app.config import BacklogCfg, Settings, SttCfg, VadCfg
from app.metrics import ChunkRecord, LangResult
from app.pipeline import Pipeline
from app.stt import HELD_SHORT_S, HELD_STEP_S, RTF_WINDOW, SttResult, Transcriber, _encode_once

LIMIT = 0.3      # stands in for the 12 s of backlog.stt_behind_s


class Stt:
    ready, stepped_down = False, ""

    def __init__(self, engine, load_s, work_s):
        self.engine, self.load_s, self.work_s = engine, load_s, work_s
        self.heard, self.waits, self.held = [], [], []

    def load(self):
        time.sleep(self.load_s)
        self.ready = True

    def note_wait(self, s, held=False):
        self.waits.append(s)
        self.held.append(held)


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
    assert stt.held == [True, True, True, False]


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


def _small(monkeypatch, on_disk=True):
    t = Transcriber(SttCfg(engine="faster-whisper", faster_whisper_model="small", language="ru"))
    fetched = []
    monkeypatch.setattr(t, "_on_disk", lambda name: on_disk)
    monkeypatch.setattr(t, "_fetch", fetched.append)
    return t, fetched


def _held(t, audio_s, work_s, unsure=False):
    t.note_wait(0.0, held=True)
    t._unsure = unsure
    t._measure(audio_s, work_s)


def test_two_slow_held_lines_step_down(monkeypatch):
    from app.stt import STEP_DOWN_RTF
    assert HELD_STEP_S == STEP_DOWN_RTF * VadCfg().target_max_s
    t, _ = _small(monkeypatch)
    _held(t, 2.8, 6.4)                       # what a 2-core run measured (docs/intel-lag.md)
    assert t._fw_wanted() == "small"
    _held(t, 7.4, 8.6)
    assert t._fw_wanted() == "base" and "too slow" in t.stepped_down


def test_a_slow_warm_up_counts_as_the_first_slow_line(monkeypatch):
    for warm_up_s, model in ((HELD_SHORT_S + 1, "base"), (HELD_SHORT_S - 1, "small")):
        t, _ = _small(monkeypatch)
        clock = [0.0]
        monkeypatch.setattr("app.stt.time.monotonic", lambda: clock[0])
        monkeypatch.setattr(t, "_fw_load", lambda name, local_only: object())
        monkeypatch.setattr(t, "_transcribe_raw", lambda *a: clock.__setitem__(0, clock[0] + warm_up_s))
        t.load()
        assert t._fw_wanted() == "small"
        _held(t, 7.0, 9.0)
        assert t._fw_wanted() == model


def test_one_slow_held_line_on_a_computer_that_keeps_up_changes_and_saves_nothing(monkeypatch):
    saved = []
    monkeypatch.setattr("app.stt.save_override", lambda *a: saved.append(a))
    for slow_at in range(3):                 # whichever of the held lines it is
        t, _ = _small(monkeypatch)
        for n in range(3):
            _held(t, 7.0, 8.5 if n == slow_at else 2.8)
        for _ in range(12):
            t.note_wait(0.0)
            t._measure(7.0, 2.8)
        assert t._fw_wanted() == "small" and not t.stepped_down and not t.events and not saved


@pytest.fixture
def launch(monkeypatch):
    """launch() is the next start of the app on this computer: it reads what the last one saved."""
    from app import config
    monkeypatch.setattr("app.stt._CUDA", False)

    def start():
        stepped = config.load_settings(config.OVERRIDES_PATH.with_name("no-config.toml")).stt.stepped
        t, _ = _small(monkeypatch)
        return Transcriber(t.cfg.model_copy(update={"stepped": stepped}))
    monkeypatch.setattr(Transcriber, "_on_disk", staticmethod(lambda name: True))
    return start


def _busy_start(t):
    """The early step-down: two slow held lines."""
    _held(t, 7.0, 9.0)
    _held(t, 7.0, 9.0)
    assert t._fw_wanted() == "base"


def test_a_computer_only_busy_at_the_start_gets_small_back_at_the_next_launch(launch):
    t = launch()
    _busy_start(t)
    for _ in range(RTF_WINDOW - 1):
        t._measure(7.0, 0.7)
    assert launch()._fw_wanted() == "base"   # not shown yet over a full window
    t._measure(7.0, 0.7)
    assert launch()._fw_wanted() == "small"
    for _ in range(20):
        t._measure(7.0, 0.7)
    assert t._fw_wanted() == "base"          # never back in the middle of a meeting


def test_a_meeting_too_short_to_tell_is_made_up_for_in_the_next(launch):
    _busy_start(launch())
    t = launch()
    assert t._fw_wanted() == "base"
    for _ in range(RTF_WINDOW):
        t._measure(7.0, 0.7)
    assert t._fw_wanted() == "base" and launch()._fw_wanted() == "small"


def _meeting_at(t, work_per_s, lines=300):
    for _ in range(lines):
        t._measure(7.0, 7.0 * work_per_s)


@pytest.mark.parametrize("base", [0.18, 0.31])
def test_a_busy_start_costs_a_computer_that_just_keeps_up_one_more_launch_on_base(launch, base):
    """`base` alone can't tell it from one that is too slow (0.32): the larger model has to be tried."""
    _busy_start(launch())
    t = launch()                             # opened, no meeting: decides nothing
    _meeting_at(t, base, RTF_WINDOW - 1)
    t = launch()
    assert t._fw_wanted() == "base"
    _meeting_at(t, base)
    assert t._fw_wanted() == "base"          # never back in the middle of a meeting
    for _ in range(3):
        t = launch()
        assert t._fw_wanted() == "small"
        _meeting_at(t, 0.73)
        assert t._fw_wanted() == "small"


@pytest.mark.parametrize("small, base", [(1.2, 0.32), (1.8, 0.47)])
def test_the_intel_mac_in_riga_keeps_starting_on_base(launch, monkeypatch, small, base):
    """docs/intel-lag.md: its speed on both models, with the early step-down, a meeting every Sunday."""
    now, started = [time.time()], []
    monkeypatch.setattr("app.stt.time.time", lambda: now[0])
    for _ in range(12):
        t = launch()
        started.append(t._fw_wanted())
        if started[-1] == "small":
            _held(t, 7.0, 7.0 * small)
            _held(t, 7.0, 7.0 * small)
        assert t._fw_wanted() == "base"
        _meeting_at(t, base)
        now[0] += 7 * 86400
    # small again on the third Sunday, once; then after 30 days, where one step-down is enough
    assert [n for n, m in enumerate(started) if m == "small"] == [0, 2, 7]


def test_an_early_step_down_that_a_full_window_backs_is_remembered_at_once(launch):
    t = launch()
    for _ in range(5):
        t._measure(7.0, 9.0)
    t._held_slow = True
    _held(t, 7.0, 9.0)
    assert t._fw_wanted() == "base"
    for _ in range(3):
        t = launch()
        assert t._fw_wanted() == "base"
        _meeting_at(t, 0.4)


def test_quick_lines_without_text_do_not_make_a_computer_look_fast(launch):
    t = launch()
    _busy_start(t)
    for n in range(40):
        t._unsure = n % 4 == 0               # Whisper found no words
        t._measure(7.0, 0.7)
    assert launch()._fw_wanted() == "base"


def test_held_lines_a_little_faster_than_speech_do_not_step_down(monkeypatch):
    t, _ = _small(monkeypatch)
    for _ in range(5):
        _held(t, 9.0, HELD_STEP_S + 0.5)     # 0.77 s of work per second: under the ordinary limit too
    assert t._fw_wanted() == "small"


def test_slow_lines_that_were_not_held_are_judged_as_before(monkeypatch):
    t, _ = _small(monkeypatch)
    for _ in range(5):
        t._measure(7.0, 9.0)
    assert t._fw_wanted() == "small" and not t.stepped_down


def test_held_lines_whisper_was_unsure_of_say_nothing_about_the_computer(monkeypatch):
    """Noise is tried again at higher temperatures: slow on any CPU, and a step-down is remembered for 30 days."""
    t, _ = _small(monkeypatch)
    for _ in range(3):
        _held(t, 7.0, 9.0, unsure=True)
    assert t._fw_wanted() == "small"


def test_slow_held_lines_on_an_nvidia_gpu_are_judged_as_before(monkeypatch):
    monkeypatch.setattr("app.stt._cuda_usable", lambda: True)
    t, _ = _small(monkeypatch)
    for _ in range(3):
        _held(t, 7.0, 9.0)
    assert t._fw_wanted() == "small"


def test_held_lines_never_start_a_download(monkeypatch):
    t, fetched = _small(monkeypatch, on_disk=False)
    for _ in range(5):
        _held(t, 7.0, 9.0)
    assert t._fw_wanted() == "small" and fetched == []
    t._measure(7.0, 9.0)                     # six lines: the ordinary rule, which fetches it as before
    assert fetched == ["base"]


def test_a_line_goes_through_the_encoder_once():
    """Finding the language and writing the words ask for the same sound; the next line is a new one."""
    ran = []
    enc = _encode_once(lambda f: ran.append(1) or len(ran))
    a, b = np.zeros((80, 100)), np.ones((80, 100))
    assert [enc(a), enc(a.copy()), enc(b), enc(b[:, :50])] == [1, 1, 2, 3]


def test_transcribing_reuses_the_encoding_of_the_language_detection(monkeypatch):
    """With faster-whisper itself: both calls must hand the encoder identical features, or nothing is saved."""
    from faster_whisper.feature_extractor import FeatureExtractor
    from faster_whisper.transcribe import WhisperModel

    class Encoded(Exception):
        pass
    ran = []

    def encode(features):
        ran.append(features)
        return "encoded"
    m = WhisperModel.__new__(WhisperModel)
    m.feature_extractor, m.encode = FeatureExtractor(), _encode_once(encode)
    m.model = SimpleNamespace(is_multilingual=True, detect_language=lambda e: [[("<|en|>", 1.0)]])
    monkeypatch.setattr("app.stt._cuda_usable", lambda: False)
    t = Transcriber(SttCfg(engine="faster-whisper", faster_whisper_model="small", languages=["en", "ru"]))
    t._fw_model, t._fw_name = m, "small"
    audio = np.random.default_rng(1).normal(0, 0.1, 5 * 16000).astype(np.float32)
    assert t.language_probs(audio) == {"en": 1.0} and len(ran) == 1
    # What transcribe() encodes: its first window (faster_whisper/transcribe.py, generate_segments).
    from faster_whisper.audio import pad_or_trim
    features = m.feature_extractor(audio, chunk_length=None)
    assert m.encode(pad_or_trim(features[:, 0:features.shape[-1] - 1])) == "encoded" and len(ran) == 1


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
