"""The automatic input gain before the voice detector (audio_in.AutoGain), the "voice too quiet" warning, the gain
in the hub's health line, and the voice detector starting afresh after a long stretch without speech."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from app import pipeline as pipeline_mod
from app.audio_in import AutoGain, CaptureWorker, Source
from app.chunker import FRAME, FRAME_S, SR, Chunker
from app.config import VadCfg
from app.hear.api import health_line
from app.pipeline import Pipeline
from tests.test_units import _speech_fixture


class Arr(Source):
    label = "array"

    def __init__(self, x):
        self.x = x

    def blocks(self):
        for i in range(0, len(self.x), 1600):
            yield self.x[i:i + 1600], i / SR

    def stop(self):
        pass


class Spy(Chunker):
    """A chunker that keeps what it was fed."""

    def __init__(self, vad=None):
        super().__init__(VadCfg(), vad)
        self.fed = []

    def feed(self, frame, t):
        self.fed.append(frame.copy())
        return super().feed(frame, t)


def capture(x, chunker, auto_gain=True):
    voiced = []
    w = CaptureWorker(Arr(x.astype(np.float32)), chunker, 1.0, lambda c: voiced.append(c.voiced_s), lambda db: None,
                      lambda err: None, auto_gain=auto_gain)
    w.run()
    return w, sum(voiced)


def noise(seconds, rms, seed=0):
    return (np.random.default_rng(seed).standard_normal(int(seconds * SR)) * rms).astype(np.float32)


def never_speech(frame):
    return 0.0


never_speech.reset = lambda: None


def test_quiet_speech_is_detected_like_normal_speech(tmp_path):
    speech = _speech_fixture(tmp_path)
    if speech is None:
        pytest.skip("no TTS available to make a speech fixture")
    room = np.tile(speech, 4)
    room = room / np.sqrt(np.mean(room ** 2)) + noise(len(room) / SR, 0.25)   # a voice in a noisy room
    normal, quiet = room * 0.02, room * 0.0003                               # the same room 36 dB quieter
    _, want = capture(normal, Chunker(VadCfg()))
    _, without = capture(quiet, Chunker(VadCfg()), auto_gain=False)
    w, got = capture(quiet, Chunker(VadCfg()))
    assert want > 0.5 * len(room) / SR
    assert got > 0.95 * want            # as at the normal level
    assert got > without + 1.0          # and more than without the gain
    assert w.auto.gain == AutoGain.MAX


def test_silence_and_room_noise_are_not_speech():
    for x in (np.zeros(30 * SR), noise(30, 0.001), noise(30, 0.0001)):
        w, voiced = capture(x, Chunker(VadCfg()))
        assert voiced == 0.0
        assert w.auto.gain == AutoGain.MAX and not w.auto.too_quiet   # no speech heard: no warning


def test_loud_input_passes_unchanged_and_never_clips():
    loud = noise(5, 0.2)
    spy = Spy(never_speech)
    w, _ = capture(loud, spy)
    fed = np.concatenate(spy.fed)
    assert np.array_equal(fed, loud[:len(fed)]) and w.auto.gain == 1.0
    quiet = noise(20, 0.002)
    quiet[10 * SR:10 * SR + 800] = 0.95                      # a bang while the gain is fully up
    spy = Spy(never_speech)
    capture(quiet, spy)
    fed = np.concatenate(spy.fed)
    assert np.abs(fed).max() <= 0.95 + 1e-6                  # the gain dropped with the bang: nothing clipped
    assert np.sqrt(np.mean(fed[:9 * SR] ** 2)) > 0.015       # and the quiet part was raised


def test_gain_rises_slowly_so_it_does_not_pump_between_words():
    auto = AutoGain()
    auto(np.zeros(FRAME, np.float32), 0.03)                  # a word
    g0 = auto.gain
    for _ in range(int(1 / FRAME_S)):                        # a second's pause
        auto(np.zeros(FRAME, np.float32), 1e-9)
    assert g0 == pytest.approx(2.0) and auto.gain / g0 < 1.13   # 1 dB a second


def test_too_quiet_is_set_by_a_faint_voice_and_clears_with_a_louder_one():
    auto = AutoGain()
    for _ in range(300):
        auto.heard_speech(0.0005)                            # -66 dB: too faint even at the full gain
    assert auto.too_quiet
    auto.heard_speech(0.5)                                   # one cough doesn't clear it
    assert auto.too_quiet
    for _ in range(300):
        auto.heard_speech(0.004)                             # -48 dB: the gain is enough again
    assert not auto.too_quiet


def test_pipeline_warns_while_the_voice_is_too_quiet():
    p = Pipeline.__new__(Pipeline)
    p.worker = SimpleNamespace(source=None, auto=SimpleNamespace(gain=10.0, too_quiet=True))
    assert p.mic_info()["mic_warning"] == pipeline_mod.TOO_QUIET
    assert "too quietly" in pipeline_mod.TOO_QUIET
    p.worker.auto.too_quiet = False
    assert p.mic_info()["mic_warning"] is None
    p.worker = SimpleNamespace(source=SimpleNamespace(warning="unplugged", name="USB"),
                               auto=SimpleNamespace(gain=10.0, too_quiet=True))
    assert p.mic_info() == {"mic_name": "USB", "mic_warning": "unplugged"}   # a dead mic comes first


def test_health_line_shows_the_gain_and_stays_as_it_was_without_it():
    r = {"kind": "periodic", "window_s": 30.0, "mic": {"rms_db": -47.0, "speech_s": 18.0}, "asr": {"segments": 6}}
    assert health_line("harlem-1st", r) == "harlem-1st health: mic -47 dB speech 18s/30s, asr 6 seg"   # app ≤ 0.3.1
    assert "mic -47 dB gain x7.1 speech 18s/30s" in health_line("harlem-1st", {**r, "gain": 7.1})
    assert "gain x10.0 (voice still too quiet) speech" in health_line("harlem-1st",
                                                                       {**r, "gain": 10.0, "too_quiet": True})
    assert "gain" not in health_line("harlem-1st", {**r, "gain": None, "too_quiet": False})   # automatic gain off


def test_voice_detector_starts_afresh_after_a_long_stretch_without_speech():
    resets = []
    never_speech_counted = lambda frame: 0.0   # noqa: E731
    never_speech_counted.reset = lambda: resets.append(1)
    ch = Chunker(VadCfg(), never_speech_counted)
    for i in range(int(25 / FRAME_S)):
        ch.feed(np.zeros(FRAME, np.float32), i * FRAME_S)
    assert len(resets) == 2   # every 10 s without speech
