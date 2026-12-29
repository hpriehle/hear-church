"""French Tom and Spanish claude → siwis and sharvard: new installs, installs that keep an old voice, and the setting."""
import asyncio
import json
from pathlib import Path

import numpy as np
import pytest

from app import config, packages, talk
from app.config import Settings, load_settings, tts_for
from app.tts import engines

TOM, SIWIS = "fr_FR-tom-medium", "fr_FR-siwis-medium"
ALD, CLAUDE, SHARVARD = "es_MX-ald-medium", "es_MX-claude-high", "es_ES-sharvard-medium"


class FakePiper:
    def __init__(self, path):
        self.path, self.speakers = path, []

    def synthesize(self, text, syn_config):
        self.speakers.append(syn_config.speaker_id)
        yield type("Chunk", (), {"sample_rate": 22050, "audio_int16_array": np.ones(100, np.int16)})()


@pytest.fixture
def install(tmp_path, monkeypatch):
    """install(voices on disk, overrides, old_voices): a computer with those Piper files and settings."""
    monkeypatch.setattr(engines, "PIPER_DIR", tmp_path)
    monkeypatch.setattr(packages, "PIPER_DIR", tmp_path)
    monkeypatch.setattr(engines, "_PIPER_LOADED", {})
    monkeypatch.setattr(engines, "_share_cpu", lambda *a: None)
    monkeypatch.setattr("piper.PiperVoice.load", lambda path, **kw: FakePiper(path))

    def make(*voices, overrides=None, old_voices=False):
        for v in voices:
            add(v)
        if old_voices:   # as in config.toml, which the overrides file is merged over
            overrides = {**(overrides or {}), "tts": {**(overrides or {}).get("tts", {}), "old_voices": True}}
        config.OVERRIDES_PATH.write_text(json.dumps(overrides or {}))
        return load_settings()

    def add(voice):
        for ext in ("onnx", "onnx.json"):
            (tmp_path / f"{voice}.{ext}").write_text("x")
    make.add = add
    return make


def picked(voice):
    return {"tts": {"engine": "piper", "voice": voice}} if voice == TOM else \
        {"voices": {"es": {"engine": "piper", "voice": voice}}}


def catalog(code):
    return [v["voice"] for v in engines.voice_catalog()[code]]


def speaks(settings, code):
    tts = engines.make_tts(tts_for(settings, code), 22050)
    assert len(tts.synth("x"))
    return tts.voice


def test_the_setting_in_config_toml(tmp_path):
    shipped = config.CONFIG_PATH.read_text()
    assert shipped.count("\nold_voices = false\n") == 1
    assert load_settings().tts.voice == SIWIS and config.old_voices_kept(load_settings()) == set()
    on = tmp_path / "config.toml"
    on.write_text(shipped.replace("\nold_voices = false\n", "\nold_voices = true\n"))
    assert load_settings(on).tts.voice == TOM and config.old_voices_kept(load_settings(on)) == {TOM, CLAUDE}


def test_new_install_gets_only_the_clean_voices(install):
    s = install()
    assert tts_for(s, "fr").voice == SIWIS and tts_for(s, "es").voice == ALD
    assert catalog("fr") == [SIWIS] and catalog("es") == [ALD, SHARVARD]
    fr, es = packages.package_for("fr", ""), packages.package_for("es", "")
    assert fr.piper_voices == (SIWIS,) and es.piper_voices == (ALD, SHARVARD) and (fr.size_mb, es.size_mb) == (63, 140)
    assert Settings.model_validate({"tts": {"engine": "say", "voice": "Thomas"}}).tts.voice == SIWIS
    assert engines.voice_label("es", SHARVARD) == "Female 1 - Elena"


def test_the_setting_brings_both_back(install):
    s = install(old_voices=True)
    assert tts_for(s, "fr").voice == TOM and tts_for(s, "es").voice == ALD
    assert catalog("fr") == [SIWIS, TOM] and catalog("es") == [ALD, SHARVARD, CLAUDE]
    fr, es = packages.package_for("fr", ""), packages.package_for("es", "")
    assert fr.piper_voices == (SIWIS, TOM) and es.piper_voices == (ALD, SHARVARD, CLAUDE)
    assert (fr.size_mb, es.size_mb) == (127, 203)


@pytest.mark.parametrize("voice, code, others", [(TOM, "fr", ()), (TOM, "fr", (SIWIS,)), (CLAUDE, "es", (ALD,))])
def test_a_picked_old_voice_stays_without_a_download(install, voice, code, others):
    s = install(voice, *others, overrides=picked(voice))
    assert speaks(s, code) == voice and voice in catalog(code)
    p = packages.package_for(code, "")
    assert voice in p.piper_voices and packages.Packages._present(p)
    assert packages.replaced_languages() == []


def test_a_follower_of_the_french_default_moves_to_siwis_once_it_is_there(install):
    s = install(TOM)
    assert tts_for(s, "fr").voice == SIWIS
    assert not packages.Packages._present(packages.package_for("fr", "")) and packages.replaced_languages() == ["fr"]
    tts = engines.make_tts(tts_for(s, "fr"), 22050)
    assert tts.voice == TOM and len(tts.synth("x"))        # not silent meanwhile
    (engines.PIPER_DIR / f"{SIWIS}.onnx").write_text("x")  # its .json is still coming
    assert len(tts.synth("x")) and tts.voice == TOM and speaks(s, "fr") == TOM
    install.add(SIWIS)
    assert len(tts.synth("x")) and tts.voice == SIWIS
    assert packages.replaced_languages() == []


def test_the_download_leaves_the_old_file_and_remove_takes_it(install, monkeypatch):
    install(TOM)

    async def fetch(url, dest):
        dest.write_text("x")
    monkeypatch.setattr(packages, "_fetch", fetch)
    packs = packages.Packages()
    fr = packs.wanted(["fr"])[1]
    asyncio.run(packs._download(fr))
    assert fr.state == "ready" and {p.name for p in engines.PIPER_DIR.glob("*.onnx")} == {f"{TOM}.onnx", f"{SIWIS}.onnx"}
    monkeypatch.setattr(packs, "_others_in_use", lambda p: [])
    packs._delete(fr)
    assert not list(engines.PIPER_DIR.glob("fr_*"))


def test_sharvard_speaks_with_its_female_speaker(install):
    s = install(SHARVARD, ALD, overrides=picked(SHARVARD))
    tts = engines.make_tts(tts_for(s, "es"), 22050)
    tts.synth("x")
    assert tts.voice == SHARVARD and tts._pv.speakers == [1]
    ald = engines.make_tts(tts_for(install(), "es"), 22050)
    ald.synth("x")
    assert ald.voice == ALD and ald._pv.speakers == [None]


@pytest.mark.parametrize("overrides, voice", [({}, SHARVARD), (picked(CLAUDE), CLAUDE)])
def test_the_conversation_page_uses_the_same_female_voice(install, overrides, voice):
    install(ALD, CLAUDE, SHARVARD, overrides=overrides)
    assert len(talk.TalkSession._synth("es", "Hola."))
    assert [Path(p).name for p in engines._PIPER_LOADED] == [f"{voice}.onnx"]
