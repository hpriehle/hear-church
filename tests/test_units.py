import asyncio
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from app.backlog import BacklogPolicy
from app.broadcast.mixer import Clip, Mixer
from app.broadcast.stream import Mp3Broadcaster, find_frame_sync
from app.chunker import FRAME, SR, Chunker
from app.config import BacklogCfg, TranslateCfg, VadCfg, load_glossary, validate_glossary
from app.translate.claude_session import Usage
from app.translate.prompts import CONDENSE_TAG, build_system_prompt, clean_output, seed_message, user_message
from app.translate.router import Translator
from app.tts.speech_fr import speechify


# ------------------------------------------------------------------ speech text

@pytest.mark.parametrize("text,expected", [
    ("Lisons Jean 3:16 ensemble.", "Lisons Jean, chapitre 3, verset 16 ensemble."),
    ("Voir Doctrine et Alliances 88:118.", "Voir Doctrine et Alliances, chapitre 88, verset 118."),
    ("D&A 4:2", "Doctrine et Alliances, chapitre 4, verset 2"),
    ("1 Néphi 3:7", "Premier Néphi, chapitre 3, verset 7"),
    ("Alma 32:21-23", "Alma, chapitre 32, versets 21 à 23"),
    ("Moroni 10:4–5 nous invite", "Moroni, chapitre 10, versets 4 à 5 nous invite"),
    ("« Viens et suis-moi »", "Viens et suis-moi"),
    ("Nous avons 3 enfants.", "Nous avons 3 enfants."),
])
def test_speechify(text, expected):
    assert speechify(text) == expected


# ------------------------------------------------------------------ prompts

def test_clean_output():
    assert clean_output("<skip>") is None
    assert clean_output("  ") is None
    assert clean_output("Traduction : Bonjour.") == "Bonjour."
    assert clean_output("« Bonjour à tous. »") == "Bonjour à tous."
    assert clean_output("Bonjour.\n\n(Note: greeting)") == "Bonjour."
    assert clean_output(f"{CONDENSE_TAG} Bref.") == "Bref."


def test_system_prompt_has_glossary():
    g = load_glossary()
    p = build_system_prompt(g, "West Africa")
    assert "Sainte-Cène" in p and "Doctrine et Alliances" in p and "1 Néphi" in p
    assert "West Africa" in p
    assert user_message("hi", True).startswith(CONDENSE_TAG)
    assert "OK" in seed_message([("Hello", "Bonjour")])


def test_glossary_validation():
    validate_glossary(load_glossary())
    with pytest.raises(ValueError):
        validate_glossary({"terms": [{"en": "x"}]})


# ------------------------------------------------------------------ backlog

def test_backlog_policy():
    b = BacklogPolicy(BacklogCfg())
    assert b.speed_for(2) == 1.0
    assert 1.0 < b.speed_for(10) < 1.3
    assert b.speed_for(40) == 1.3
    assert b.update_condense(16) is True
    assert b.update_condense(12) is True      # hysteresis: stays on
    assert b.update_condense(8) is False


# ------------------------------------------------------------------ mixer + stream

def test_mixer_queue_drop_and_on_air():
    sr = 44100
    aired = []
    m = Mixer(sr, on_air=lambda c, t: aired.append(c.seq))
    tone = (np.sin(np.arange(sr * 5) / 10) * 8000).astype(np.int16)  # 5 s clips
    for i in range(1, 7):
        dropped = m.enqueue(Clip(i, tone.copy()), drop_above_s=25, drop_to_s=15)
    assert m.backlog_s <= 25.5
    assert dropped or len(m.queue) < 6
    frames = [m._next_frame() for _ in range(5)]
    assert all(len(f) == int(sr * 0.1) for f in frames)
    assert aired and aired[0] == m.queue[0].seq - 1 if m.queue else True


def test_mp3_broadcast_frames():
    b = Mp3Broadcaster(44100, 64, 1.0)
    sub, burst = b.subscribe()
    for _ in range(30):
        b.feed(np.zeros(4410, dtype=np.int16))
    got = b"".join(sub.queue.get_nowait() for _ in range(sub.queue.qsize()))
    assert len(got) > 20000  # ~3 s at 64 kbps
    assert find_frame_sync(got) == 0
    sub2, burst2 = b.subscribe()
    assert burst2[:1] == b"\xff"


# ------------------------------------------------------------------ chunker on real speech

def _speech_fixture(tmp: Path) -> np.ndarray | None:
    wav = tmp / "speech.wav"
    if sys.platform == "darwin" and shutil.which("say"):
        subprocess.run(["say", "-o", str(wav), "--data-format=LEI16@16000", "--file-format=WAVE",
                        "Brothers and sisters, I am grateful to be with you this morning. "
                        "The Lord has prepared a way for each of us to return to him."], check=True)
    elif shutil.which("piper") and Path("~/.local/share/piper-voices/en_US-lessac-medium.onnx").expanduser().exists():
        subprocess.run(["piper", "-m", str(Path("~/.local/share/piper-voices/en_US-lessac-medium.onnx").expanduser()),
                        "-f", str(wav)], input=b"Brothers and sisters, I am grateful to be with you this morning. "
                        b"The Lord has prepared a way for each of us to return to him.", check=True, capture_output=True)
    else:
        return None
    raw = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(wav), "-f", "f32le", "-ac", "1",
                          "-ar", str(SR), "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def test_chunker_cuts_on_pauses(tmp_path):
    speech = _speech_fixture(tmp_path)
    if speech is None:
        pytest.skip("no TTS available to make a speech fixture")
    silence = np.zeros(int(1.2 * SR), dtype=np.float32)
    audio = np.concatenate([silence, speech, silence, speech, silence, speech, silence])
    ch = Chunker(VadCfg())
    chunks = []
    for i in range(len(audio) // FRAME):
        chunks += ch.feed(audio[i * FRAME:(i + 1) * FRAME], i * FRAME / SR)
    chunks += ch.flush()
    assert len(chunks) >= 3
    assert all(c.duration <= VadCfg().hard_max_s + 0.1 for c in chunks)
    assert sum(c.voiced_s for c in chunks) > 0.7 * 3 * len(speech) / SR


def test_chunker_hard_cap_on_continuous_speech(tmp_path):
    speech = _speech_fixture(tmp_path)
    if speech is None:
        pytest.skip("no TTS available")
    # Remove pauses: tile the voiced parts tightly so there is no natural break for 30 s.
    voiced = speech[np.abs(speech) > 0.01]
    audio = np.tile(voiced, int(30 * SR / len(voiced)) + 1)[: 30 * SR]
    ch = Chunker(VadCfg())
    chunks = []
    for i in range(len(audio) // FRAME):
        chunks += ch.feed(audio[i * FRAME:(i + 1) * FRAME], i * FRAME / SR)
    assert chunks, "continuous speech must still be cut"
    assert max(c.duration for c in chunks) <= VadCfg().hard_max_s + 0.05


# ------------------------------------------------------------------ router fallback

class FakeSession:
    id = 99

    def __init__(self, delay=0.1, fail=False):
        self.delay, self.fail = delay, fail
        self.alive = self.ready = True
        self.pending_since = None
        self.turns = 0
        self.usage = Usage()
        self.rate_limit = None
        self.last_error = ""

    @property
    def busy(self):
        return self.pending_since is not None

    @property
    def busy_for(self):
        return time.monotonic() - self.pending_since if self.pending_since else 0

    async def ask(self, text):
        self.pending_since = time.monotonic()
        try:
            await asyncio.sleep(self.delay)
            if self.fail:
                raise RuntimeError("boom")
            return "claude: " + text
        finally:
            self.pending_since = None

    async def close(self):
        self.alive = False


def make_translator(claude_delay=0.1, ollama_delay=0.2, claude_fail=False, timeout=0.5):
    cfg = TranslateCfg(claude_timeout_s=timeout, ollama_timeout_s=2.0)
    t = Translator(cfg, load_glossary(), Path("/tmp/ct-test"))
    t.has_claude = True
    t.active = FakeSession(claude_delay, claude_fail)

    async def fake_ollama(system, history, english, condense=False, timeout_s=None, scripture=""):
        await asyncio.sleep(ollama_delay)
        return "ollama: " + english
    t.ollama.translate = fake_ollama
    return t


async def test_router_uses_claude_when_fast():
    t = make_translator(claude_delay=0.05)
    r = await t.translate("hello")
    assert r.engine == "claude" and r.text == "claude: hello"


async def test_router_falls_back_on_timeout():
    t = make_translator(claude_delay=3.0, ollama_delay=0.1, timeout=0.3)
    t0 = time.monotonic()
    r = await t.translate("hello")
    assert r.engine == "ollama" and "0.3s" in r.note
    assert time.monotonic() - t0 < 0.8
    # Claude still busy with the late request → next chunk goes straight to Ollama.
    r2 = await t.translate("again")
    assert r2.engine == "ollama" and "busy" in r2.note


async def test_router_falls_back_on_error():
    t = make_translator(claude_fail=True)
    r = await t.translate("hello")
    assert r.engine == "ollama" and "error" in r.note


async def test_router_late_claude_beats_slow_ollama():
    t = make_translator(claude_delay=0.6, ollama_delay=2.0, timeout=0.3)
    r = await t.translate("hello")
    assert r.engine == "claude" and "late" in r.note


async def test_router_ollama_only_mode():
    t = make_translator()
    t.cfg = TranslateCfg(mode="ollama")
    r = await t.translate("hello")
    assert r.engine == "ollama"


# ------------------------------------------------------------------ Piper voices

def test_piper_voices_and_synthesis():
    from app.config import TtsCfg
    from app.tts.engines import PIPER_DIR, PiperTts, list_voices

    if not (PIPER_DIR / "fr_FR-tom-medium.onnx").exists():
        pytest.skip("Piper voices not downloaded (./start.sh --setup)")
    voices = list_voices()
    assert voices[0]["id"] == "piper:fr_FR-tom-medium"
    assert any(v["voice"] == "fr_FR-siwis-medium" for v in voices)
    tts = PiperTts(TtsCfg(engine="piper", voice="fr_FR-siwis-medium"), 44100)
    assert tts.voice == "fr_FR-siwis-medium"
    t0 = time.monotonic()
    pcm = tts.synth("Frères et sœurs, je suis reconnaissant d'être avec vous. Bonne journée.")
    assert time.monotonic() - t0 < 3
    assert 2.0 < len(pcm) / 44100 < 8.0
    faster = tts.synth("Frères et sœurs, je suis reconnaissant d'être avec vous. Bonne journée.", speed=1.3)
    assert len(faster) < len(pcm)
    # Unknown voice falls back to an installed one instead of failing.
    assert PiperTts(TtsCfg(engine="piper", voice="nope"), 44100).voice.startswith("fr_FR-")


# ------------------------------------------------------------------ multi-language (French + Wolof)

def test_wolof_numbers_and_speech_text():
    from app.tts.normalize import speechify, wolof_number

    assert wolof_number(3) == "ñett"
    assert wolof_number(16) == "fukk ak juróom-benn"
    assert wolof_number(30) == "fanweer"
    assert wolof_number(118) == "téeméer ak fukk ak juróom-ñett"
    out = speechify("wo", "Yowaana 3:16 « Yàlla »")
    assert not any(ch.isdigit() for ch in out) and "«" not in out
    assert speechify("fr", "Jean 3:16") == "Jean, chapitre 3, verset 16"


def test_wolof_prompt():
    from app.languages import LANGUAGES

    g = load_glossary(LANGUAGES["wo"].glossary_file)
    p = build_system_prompt(g, "x", "wo")
    assert "Wolof" in p and "Yeesu Krist" in p and "never digits" in p
    assert "Sainte-Cène" not in p


def test_chunk_record_completes_only_when_every_language_is_done():
    from app.metrics import ChunkRecord, LangResult

    r = ChunkRecord(seq=1, audio_start_s=0, audio_dur_s=4, voiced_s=3, cut_reason="pause",
                    t_speech_start=0, t_speech_end=4, t_cut=4.1, en="Hello")
    r.out = {"fr": LangResult(), "wo": LangResult()}
    r.out["fr"].status = "aired"
    assert not r.complete
    r.out["wo"].status = "dropped"
    assert r.complete
    d = r.public()
    assert set(d["langs"]) == {"fr", "wo"} and d["langs"]["fr"]["status"] == "aired"


async def test_wolof_never_falls_back_to_ollama():
    from app.languages import LANGUAGES

    cfg = TranslateCfg(claude_timeout_s=0.2)
    t = Translator(cfg, load_glossary(LANGUAGES["wo"].glossary_file), Path("/tmp/ct-test"), LANGUAGES["wo"])
    t.has_claude = True
    t.active = FakeSession(delay=0.05, fail=True)
    called = []

    async def fake_ollama(*a, **k):
        called.append(1)
        return "nope"
    t.ollama.translate = fake_ollama
    r = await t.translate("hello")
    assert r.engine == "none" and r.text is None and not called
    t.active = FakeSession(delay=0.3)     # slower than the French deadline: Wolof still waits for Claude
    r = await t.translate("hello")
    assert r.engine == "claude"


def test_mixer_never_plays_stale_audio():
    sr = 44100
    skipped, aired = [], []
    m = Mixer(sr, on_air=lambda c, t: aired.append(c.seq), )
    m.on_skip = lambda c, age: skipped.append(c.seq)
    m.max_age_s = 30
    tone = (np.sin(np.arange(sr) / 10) * 8000).astype(np.int16)
    m.enqueue(Clip(1, tone.copy(), {"t_ref": time.monotonic() - 40}))   # too old
    m.enqueue(Clip(2, tone.copy(), {"t_ref": time.monotonic() - 5}))
    for _ in range(3):
        m._next_frame()
    assert skipped == [1] and aired == [2]


# ------------------------------------------------------------------ sign-in

def test_operator_sign_in_rules():
    from app import main
    from app.config import Settings

    main.S.settings = Settings.model_validate({"server": {"operator_pin": "s3cret"}})
    main.S.local_addrs = {"127.0.0.1"}
    tunnel = {"cf-connecting-ip": "203.0.113.9"}
    ok = lambda host, headers=None, query=None, cookies=None: main._is_operator(host, headers or {}, query or {}, cookies or {})
    assert ok("127.0.0.1")                                   # on the machine itself
    assert not ok("127.0.0.1", tunnel)                       # via the tunnel: never "local"
    assert ok("127.0.0.1", tunnel, {"key": "s3cret"})       # password in the link still works
    assert not ok("127.0.0.1", tunnel, {"key": "nope"})
    token = main._cookie_token("s3cret")
    assert token != "s3cret" and ok("203.0.113.9", tunnel, cookies={"op_pin": token})
    assert not ok("203.0.113.9", tunnel, cookies={"op_pin": "s3cret"})   # old plain cookies are refused
    main.S.settings = Settings.model_validate({"server": {"operator_pin": ""}})
    assert not ok("203.0.113.9", tunnel, {"key": ""})                   # no password set: nobody remote


def test_speaker_password_is_limited():
    from app import main
    from app.config import Settings

    main.S.settings = Settings.model_validate({"server": {"operator_pin": "boss", "speaker_pin": "talk"}})
    main.S.local_addrs = {"127.0.0.1"}
    tunnel = {"cf-connecting-ip": "203.0.113.9"}
    role = lambda query=None, cookies=None: main._role("127.0.0.1", tunnel, query or {}, cookies or {})
    assert role({"key": "boss"}) == "operator" and role({"key": "talk"}) == "speaker"
    assert role(cookies={"op_pin": main._cookie_token("talk", "speaker")}) == "speaker"
    assert role(cookies={"op_pin": main._cookie_token("talk")}) is None     # a speaker cookie can't pose as operator
    assert role({"key": "nope"}) is None
    d = main._public_settings()
    assert d["server"]["operator_pin"] == "set" and d["server"]["speaker_pin"] == "set"   # never sent
    assert "boss" not in str(d) and "talk" not in str(d)


def test_secrets_file(tmp_path):
    from app.config import load_secrets

    f = tmp_path / "secrets.env"
    f.write_text("# comment\nCLAUDE_CODE_OAUTH_TOKEN='sk-ant-oat01-abc'\nOTHER=ignored\nANTHROPIC_API_KEY=\n")
    assert load_secrets(f) == {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-abc"}


def test_save_secrets_keeps_other_lines_and_is_private(tmp_path):
    from app.config import claude_access, load_secrets, save_secrets

    f = tmp_path / "secrets.env"
    f.write_text("# comment\nCLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-old\nOTHER=1\n")
    save_secrets({"ANTHROPIC_API_KEY": "sk-ant-api03-new"}, f)
    assert load_secrets(f) == {"ANTHROPIC_API_KEY": "sk-ant-api03-new"}
    assert "# comment" in f.read_text() and "OTHER=1" in f.read_text()
    if sys.platform != "win32":   # Windows has no POSIX modes: the per-user %LOCALAPPDATA% ACL keeps it private
        assert f.stat().st_mode & 0o777 == 0o600
    assert claude_access(f) == "api_key"
    save_secrets({}, f)
    assert claude_access(f) == "login"


def test_mms_wolof_spelling():
    from app.tts.engines import mms_wolof_text

    assert mms_wolof_text("Xam naa ñu dëkk ci Yàlla, Mbóotaay") == "kham naa nu dekk ci yalla, mbootaay"
    assert mms_wolof_text("naqari") == "nakari"


async def test_no_fallback_waits_for_busy_claude_instead_of_dropping():
    from app.languages import LANGUAGES

    t = Translator(TranslateCfg(), load_glossary(LANGUAGES["wo"].glossary_file), Path("/tmp/ct-test"), LANGUAGES["wo"])
    t.has_claude = True
    t.active = FakeSession(delay=0.3)
    first = asyncio.create_task(t.translate("one"))
    await asyncio.sleep(0.05)              # the first reply is still on its way
    r = await t.translate("two")
    assert r.engine == "claude" and r.text and "busy" not in r.note
    assert (await first).engine == "claude"


def test_voice_speed_setting():
    from app.config import Settings, VoiceCfg, tts_for

    st = Settings(voices={"wo": VoiceCfg(engine="mms", voice="default", speed=1.25)})
    assert tts_for(st, "wo").speed == 1.25
    import pytest
    with pytest.raises(Exception):
        VoiceCfg(engine="mms", voice="default", speed=3)


def test_clean_output_never_lets_markup_through():
    # Seen live (2026-11-02): the model wrote this as a whole reply between two real sentences.
    assert clean_output("antml:reasoning_effort>5") is None
    for junk in ("<thinking>", "</function_calls>", "reasoning_effort", "{\"text\": \"x\"}", "Assistant: Bonjour",
                 "<parameter name=\"x\">"):
        assert clean_output(junk) is None, junk
    assert clean_output("Dernier jour.\nantml:reasoning_effort>5") == "Dernier jour."
    # Real French and Wolof pass untouched.
    for ok in ("de l'Église de Jésus-Christ des Saints des Derniers Jours.", "Jean 3:16, « Car Dieu a tant aimé »",
               "Yàlla mooy sunu Boroom, ñu ngi koy sant.", "Il est 10 h 30 : la réunion commence."):
        assert clean_output(ok) == ok.strip("«» ") or clean_output(ok) == ok, ok


def test_swear_words_are_masked_in_every_language():
    from app.profanity import censor

    assert censor("Bonjour, putain de merde, ce con est en retard.", "fr") == "Bonjour, **** de ****, ce **** est en retard."
    assert censor("Va te faire foutre, fils de pute, enculé !", "fr") == "Va te faire ****, ****, **** !"
    assert censor("J’en ai marre de ces CONNERIES.", "fr") == "J’en ai marre de ces ****."
    assert censor("That was a fucking shitshow, holy shit.", "en") == "That was a **** ****, holy ****."
    assert censor("Это пиздец, блять, сука.", "ru") == "Это ****, ****, ****."
    assert censor("El hijo de puta, joder, coño.", "es") == "El ****, ****, ****."
    assert censor("Yàlla mooy sunu Boroom. fuck", "wo") == "Yàlla mooy sunu Boroom. ****"   # English is always checked


def test_scripture_and_everyday_words_are_never_masked():
    from app.profanity import censor

    keep = {
        "en": ["The ass and the cock crowed; hell and damnation; Titus 3:5.", "Kick against the pricks.",
               "Babylon, the great whore.", "Shiitake, Scunthorpe, class, assess, cocktail, dickens."],
        "fr": ["Il est descendu en enfer, délivré de la gueule du lion, au bout d'un cul-de-sac.",
               "Les fous disent : il n'y a point de Dieu.", "Je suis en retard ; la culture, le culte, conseil, construire.",
               "La chatte du voisin ; une bâtisse ; la prostituée de toute la terre ; contre, concile."],
        "es": ["Las zorras tienen guaridas; la hostia; un negro; con amor; el cono."],
        "ru": ["Небеса и хлеб, хуже, победа, вебсайт, себе, требовать, худой."],
        "wo": ["Yàlla mooy sunu Boroom, ñu ngi koy sant."],
    }
    for lang, lines in keep.items():
        for line in lines:
            assert censor(line, lang) == line, (lang, line)


def test_the_voice_skips_masked_words():
    from app.profanity import unspoken

    assert unspoken("Bonjour, **** de ****, ce **** est en retard.") == "Bonjour, de, ce est en retard."
    assert unspoken("**** !") == "" and unspoken("****, ****") == ""


def test_prompts_follow_the_speakers_language():
    g = {"terms": [{"en": "stake", "fr": "pieu"}], "names": [{"en": "Isaiah", "fr": "Ésaïe"}],
         "books": [{"en": "John", "fr": "Jean"}], "local_names": ["Kouassi"]}
    en_fr = build_system_prompt(g, "francophones", "fr", "en")
    assert "talk in English" in en_fr and "- stake → pieu" in en_fr and "says them in" not in en_fr
    es_fr = build_system_prompt(g, "francophones", "fr", "es")
    assert "talk in Spanish" in es_fr and "than the Spanish did" in es_fr and "says them in Spanish" in es_fr
    fr_en = build_system_prompt(g, "", "en", "fr")
    assert "talk in French" in fr_en and "Your English" in fr_en
    assert "- pieu → stake" in fr_en and "- Ésaïe → Isaiah" in fr_en and "- Jean → John" in fr_en
    assert "Kouassi" in fr_en
    ru_g = {"terms": [{"en": "Relief Society", "fr": "Общество милосердия"}], "local_names": ["Kalniņš"]}
    ru_en = build_system_prompt(ru_g, "", "en", "ru")
    assert "talk in Russian" in ru_en and "pieu" not in ru_en
    assert "official Church Russian → English" in ru_en and "- Общество милосердия → Relief Society" in ru_en
    assert "Kalniņš" in ru_en
    fr_wo = build_system_prompt(g, "", "wo", "fr")
    assert "talk in French" in fr_wo and "Your Wolof" in fr_wo
    for p in (en_fr, es_fr, fr_en, ru_en, fr_wo):
        assert "{" not in p and "}" not in p


def test_whisper_prompt_has_no_english_words_before_another_language():
    from app.stt import build_prompt

    assert build_prompt(["Kouassi"], "", "en") == "Church talk. Names: Kouassi."
    assert build_prompt(["Kouassi"], "Mes frères", "fr") == "Kouassi. Mes frères"




def test_english_reads_the_speakers_glossary_backwards():
    from app.languages import glossary_for

    fr = {"terms": [{"en": "stake", "fr": "pieu"}], "local_names": ["Kouassi"]}
    ru = {"terms": [{"en": "Relief Society", "fr": "Общество милосердия"}], "local_names": ["Bērziņš"]}
    gs = {"fr": fr, "en": fr, "ru": ru, "wo": {}}
    assert glossary_for("en", "en", gs)["terms"] == fr["terms"]   # English speaker: English is passed through
    assert glossary_for("ru", "en", gs)["terms"] == ru["terms"] == glossary_for("ru", "fr", gs)["terms"]
    g = glossary_for("en", "ru", gs)
    assert g["terms"] == ru["terms"] and set(g["local_names"]) == {"Bērziņš", "Kouassi"}
    p = build_system_prompt(g, "", "en", "ru")
    assert "- Общество милосердия → Relief Society" in p and "pieu" not in p and "Kouassi" in p
    assert glossary_for("en", "fr", gs)["terms"] == fr["terms"]


def test_english_only_speech_model_is_not_used_for_another_language():
    from app.config import SttCfg
    from app.stt import Transcriber

    t = Transcriber(SttCfg(engine="faster-whisper", faster_whisper_model="small.en", language="en"))
    assert t._fw_wanted() == "small.en"
    t.cfg.language = "ru"
    assert t._fw_wanted() == "small"
    t.cfg.faster_whisper_model = "large-v3"
    assert t._fw_wanted() == "large-v3"


def test_slow_cpu_steps_down_one_model_size_and_no_further(monkeypatch):
    from app.config import SttCfg
    from app.stt import Transcriber

    # the smaller model counts as downloaded (a fresh machine, e.g. CI, would fetch it in the background first)
    monkeypatch.setattr(Transcriber, "_on_disk", staticmethod(lambda name: True))

    t = Transcriber(SttCfg(engine="faster-whisper", faster_whisper_model="small", language="ru"))
    for _ in range(5):
        t._measure(6.0, 6.0)                     # RTF 1.0, but not enough chunks yet to judge
    assert t._fw_wanted() == "small" and not t.stepped_down
    t._measure(6.0, 6.0)
    assert t._fw_wanted() == "base" and "small" in t.stepped_down and "base" in t.stepped_down
    for _ in range(10):
        t._measure(6.0, 9.0)                     # still too slow: base is the floor
    assert t._fw_wanted() == "base"
    t.cfg.language = "en"
    assert t._fw_wanted() == "base"              # the multilingual model stays multilingual


def test_mixed_speaker_meeting_steps_down_to_the_multilingual_model():
    from app.config import SttCfg
    from app.stt import Transcriber

    t = Transcriber(SttCfg(engine="faster-whisper", faster_whisper_model="small.en", language="en",
                           languages=["en", "ru"]))
    assert t._fw_wanted() == "small"             # English and Russian speakers: the English-only model can't do it
    t._step = 1
    assert t._fw_wanted() == "base"
    t.cfg.languages = ["en"]
    assert t._fw_wanted() == "base.en"


def test_step_down_is_remembered_for_the_next_launch_with_a_way_back(monkeypatch):
    from app import config, stt
    from app.config import SttCfg, load_settings
    from app.stt import Transcriber

    monkeypatch.setattr(Transcriber, "_on_disk", staticmethod(lambda name: True))
    monkeypatch.setattr(stt, "_CUDA", False)
    monkeypatch.setenv("HEARCHURCH_APP_VERSION", "0.3.0")
    cfg = dict(engine="faster-whisper", faster_whisper_model="small", language="ru")
    saved = lambda: load_settings(config.OVERRIDES_PATH.with_name("no-config.toml")).stt.stepped   # noqa: E731

    t = Transcriber(SttCfg(**cfg))
    assert t._fw_wanted() == "small" and not saved()      # a first launch: nothing remembered
    for _ in range(6):
        t._measure(6.0, 9.0)
    r = saved()                                           # remembered in the overrides file: model, when, speed
    assert r["model"] == "base" and r["from"] == "small" and r["rtf"] == 1.5 and r["app"] == "0.3.0"
    assert abs(r["at"] - time.time()) < 60

    nxt = Transcriber(SttCfg(**cfg, stepped=r))           # the next launch starts on base, without a warning
    assert nxt._fw_wanted() == "base" and not nxt.stepped_down
    assert Transcriber(SttCfg(**{**cfg, "faster_whisper_model": "small.en", "language": "en"},
                              stepped=r))._fw_wanted() == "base.en"

    # the way back: small gets another try after 30 days, in a new version of the app, or as another model
    assert Transcriber(SttCfg(**cfg, stepped={**r, "at": r["at"] - 31 * 86400}))._fw_wanted() == "small"
    assert Transcriber(SttCfg(**cfg, stepped={**r, "at": r["at"] - 29 * 86400}))._fw_wanted() == "base"
    monkeypatch.setenv("HEARCHURCH_APP_VERSION", "0.3.1")
    assert Transcriber(SttCfg(**cfg, stepped=r))._fw_wanted() == "small"
    monkeypatch.setenv("HEARCHURCH_APP_VERSION", "0.3.0")
    assert Transcriber(SttCfg(**{**cfg, "faster_whisper_model": "medium"}, stepped=r))._fw_wanted() == "medium"
    assert Transcriber(SttCfg(**cfg, stepped={"model": "tiny"}))._fw_wanted() == "small"   # not ours: ignored


def test_remembered_step_down_is_cpu_only(monkeypatch):
    from app import config, stt
    from app.config import SttCfg
    from app.stt import Transcriber

    monkeypatch.setattr(Transcriber, "_on_disk", staticmethod(lambda name: True))
    r = {"model": "base", "from": "small", "at": time.time(), "rtf": 1.5, "app": ""}
    monkeypatch.delenv("HEARCHURCH_APP_VERSION", raising=False)
    monkeypatch.setattr(stt, "_CUDA", False)
    assert Transcriber(SttCfg(engine="faster-whisper", faster_whisper_model="small", stepped=r))._step == 1

    m = Transcriber(SttCfg(engine="mlx", language="ru", stepped=r))     # Apple Silicon: not applied, never written
    assert m._step == 0
    for _ in range(8):
        m._measure(6.0, 9.0)
    assert not config.OVERRIDES_PATH.exists()

    monkeypatch.setattr(stt, "_CUDA", True)                             # NVIDIA GPU: not applied, never written
    g = Transcriber(SttCfg(engine="faster-whisper", faster_whisper_model="small", language="ru", stepped=r))
    assert g._step == 0 and g._fw_wanted() == "small"
    for _ in range(6):
        g._measure(6.0, 9.0)
    assert g._fw_wanted() == "base" and not config.OVERRIDES_PATH.exists()


def test_cpu_retries_an_unsure_line_with_one_candidate(monkeypatch):
    from app import stt
    from app.config import SttCfg
    from app.stt import Transcriber

    class Model:
        def transcribe(self, audio, **kw):
            self.kw = kw
            return iter([]), None

    t = Transcriber(SttCfg(engine="faster-whisper", faster_whisper_model="small", language="ru"))
    t._fw_model, t._fw_name = Model(), "small"
    monkeypatch.setattr(stt, "_CUDA", False)
    t._transcribe_raw(np.zeros(16000, dtype=np.float32), None)
    assert t._fw_model.kw["best_of"] == 1 and t._fw_model.kw["temperature"] == [0.0, 0.2, 0.4]   # retries stay
    monkeypatch.setattr(stt, "_CUDA", True)                    # NVIDIA GPU: as before
    t._transcribe_raw(np.zeros(16000, dtype=np.float32), None)
    assert t._fw_model.kw["best_of"] == 5


def test_fast_cpu_or_short_chunks_keep_the_model(monkeypatch):
    from app.config import SttCfg
    from app.stt import Transcriber

    # the smaller model counts as downloaded (a fresh machine, e.g. CI, would fetch it in the background first)
    monkeypatch.setattr(Transcriber, "_on_disk", staticmethod(lambda name: True))

    t = Transcriber(SttCfg(engine="faster-whisper", faster_whisper_model="small.en", language="en"))
    for _ in range(20):
        t._measure(6.0, 3.5)                     # RTF 0.58: what small measured on a 4-core Intel N95
        t._measure(0.8, 2.0)                     # a cough: too short to say anything about speed
    assert t._fw_wanted() == "small.en" and not t.stepped_down and abs(t.rtf - 0.583) < 0.01
    t._measure(6.0, 9.0)                         # one slow chunk (a temperature retry): still fine
    assert t._fw_wanted() == "small.en" and t.rtf < 0.8
    for _ in range(3):
        t._measure(6.0, 7.0)
    assert t._fw_wanted() == "base.en"           # slower than 0.8 over the last 8 chunks: steps down
    t.cfg.language = "ru"
    assert t._fw_wanted() == "base"


def test_apple_silicon_never_measures_or_steps_down():
    from app.config import SttCfg
    from app.stt import Transcriber

    t = Transcriber(SttCfg(engine="mlx", language="ru"))
    for _ in range(10):
        t._measure(6.0, 12.0)
    assert t.rtf == 0.0 and not t.stepped_down and t._step == 0


def test_speech_recognition_catches_up_when_far_behind():
    skip = BacklogPolicy.stt_skip
    assert skip(20.0, True, 12.0)                # said 20 s ago, newer speech waiting: skip it
    assert not skip(20.0, False, 12.0)           # the newest chunk is always heard
    assert not skip(8.0, True, 12.0)             # a few seconds behind is normal
    assert not skip(60.0, True, 0)               # 0 switches it off
    assert BacklogCfg().stt_behind_s == 12.0


def test_too_slow_without_the_smaller_model_fetches_it_and_steps_down_once_it_lands(monkeypatch):
    from app.config import SttCfg
    from app.stt import Transcriber

    t = Transcriber(SttCfg(engine="faster-whisper", faster_whisper_model="small", language="ru"))
    on_disk, fetched = {"base": False}, []
    monkeypatch.setattr(t, "_on_disk", lambda name: on_disk[name])
    monkeypatch.setattr("threading.Thread", lambda target, **kw: type("T", (), {"start": lambda self: fetched.append(kw["name"])})())
    for _ in range(10):
        t._measure(6.0, 7.0)
    assert t._fw_wanted() == "small" and fetched == ["fetch-base"]     # fetched once, not on every slow chunk
    on_disk["base"] = True
    t._measure(6.0, 7.0)
    assert t._fw_wanted() == "base"
    assert any("downloading" in e for e in t.events) and any("small → base" in e for e in t.events)


def test_intel_speech_package_lists_the_smaller_model_without_requiring_it():
    from app.packages import FASTER_WHISPER_MB, FASTER_WHISPER_STEP_MB, SIZES_MB, package_for

    p = package_for("speech", "Systran/faster-whisper-small")
    assert p.hf_repos == ("Systran/faster-whisper-small",)          # what makes it "ready" (0.2.0 installs: unchanged)
    assert p.hf_extra == ("Systran/faster-whisper-base",)
    assert p.size_mb == FASTER_WHISPER_MB + FASTER_WHISPER_STEP_MB
    apple = package_for("speech", "mlx-community/whisper-large-v3-turbo")
    assert apple.hf_extra == () and apple.size_mb == SIZES_MB["speech"]
    assert package_for("speech", "Systran/faster-whisper-base").hf_extra == ()
    # the default English model too: V3 meetings can have speakers of any language, so the step-down is multilingual
    assert package_for("speech", "Systran/faster-whisper-small.en").hf_extra == ("Systran/faster-whisper-base",)


def test_report_counts_catch_up_skips_apart_from_non_speech():
    from app.report import build_report

    def rec(seq, status, note="", t_cut=100.0, t_done=0.0, stt_ms=0.0):
        return {"seq": seq, "status": status, "note": note, "audio_start_s": seq * 5.0, "audio_dur_s": 5.0,
                "en": "", "t_cut": t_cut, "t_stt_done": t_done, "stt_ms": stt_ms, "langs": {}}

    recs = [rec(1, "done", t_done=104.0, stt_ms=3000), rec(2, "skipped", "empty"),
            rec(3, "skipped", "behind: said 14s ago, skipped to newer speech"),
            rec(4, "skipped", "behind: said 13s ago, skipped to newer speech")]
    md = build_report(recs, {"languages": {"en": {}}, "stt_events": ["model small → base (it needed 1.10s per second of speech)"]})
    assert "skipped as non-speech: 1" in md
    assert "2 chunks skipped to catch up · model small → base" in md


# ------------------------------------------------------------------ conversation page (/talk)

def test_talk_language_choice_leans_on_turn_order():
    from app.talk import choose_language

    assert choose_language({"en": 0.99, "es": 0.01}, "en", 0.65) == "en"   # clear speech wins
    assert choose_language({"en": 0.6, "es": 0.4}, "en", 0.65) == "es"     # unsure: the other person
    assert choose_language({"en": 0.8, "es": 0.2}, "en", 0.85) == "es"     # a short "sí" after English
    assert choose_language({"en": 0.4, "es": 0.6}, "", 0.65) == "es"       # first turn: no prior


def test_talk_turn_taking_ignores_the_mic_until_played():
    from app.talk import TalkCfg, TalkSession

    async def run():
        sent = []

        async def send(m):
            sent.append(m)

        s = TalkSession(None, None, None, send, TalkCfg(end_pause_s=0.6))
        class LoudVad:  # "speech" = anything loud
            def __call__(self, frame):
                return 1.0 if np.abs(frame).max() > 0.1 else 0.0

            def reset(self):
                pass
        s.vad = LoudVad()
        turns = []

        async def fake_turn(audio, forced, t_end, redo=False, voiced_s=99.0):
            turns.append((len(audio) / SR, voiced_s))
            s.state = "speaking"
        s._run_turn = fake_turn
        loud, quiet = np.full(SR, 0.3, np.float32), np.zeros(SR, np.float32)
        s.feed(quiet[: SR // 2])
        assert s.state == "listening"
        s.feed(loud)
        assert s.state == "hearing"
        s.feed(quiet)                     # 1 s of silence > 0.6 s: the turn ends
        await asyncio.sleep(0)
        assert len(turns) == 1 and 0.9 < turns[0][1] < 1.2
        s.feed(np.concatenate([loud, quiet]))   # talking over the translation: ignored
        await asyncio.sleep(0)
        assert len(turns) == 1 and s.state == "speaking"
        await s.control({"type": "played"})
        assert s.state == "listening"
        s.feed(np.full(SR // 10, 0.3, np.float32))   # a click: too short to be a turn
        s.feed(quiet)
        await asyncio.sleep(0)
        assert len(turns) == 1 and s.state == "listening"

    asyncio.run(run())


def test_lines_waiting_for_speech_recognition_step_down_even_below_the_rtf_limit(monkeypatch):
    """W1 on a 4-vCPU PC: small at RTF 0.57, but bursts of speech queued and lines waited 6-15 s for their turn.
    Waiting, not only the average speed, steps down (docs/intel-latency.md)."""
    from app.config import SttCfg
    from app.stt import STEP_DOWN_RTF, STEP_DOWN_WAIT_S, Transcriber

    monkeypatch.setattr(Transcriber, "_on_disk", staticmethod(lambda name: True))
    t = Transcriber(SttCfg(engine="faster-whisper", faster_whisper_model="small", language="en", languages=["en", "fr"]))
    for wait in [0.0, 1.0, 2.5, 0.5, 9.0, 1.5, 0.0, 3.0] * 3:   # keeping up: a long wait now and then is normal
        t.note_wait(wait)
        t._measure(6.0, 3.4)
    assert t._fw_wanted() == "small" and not t.stepped_down and t.wait <= STEP_DOWN_WAIT_S
    for _ in range(5):                                         # a burst: lines wait 6-15 s
        t.note_wait(8.0)
        t._measure(6.0, 3.4)
    assert t.rtf < STEP_DOWN_RTF
    assert t._fw_wanted() == "base" and "waited" in t.stepped_down
    assert any("small → base" in e and "waited" in e for e in t.events)


def test_a_wait_is_used_for_one_chunk_only():
    from app.config import SttCfg
    from app.stt import Transcriber

    t = Transcriber(SttCfg(engine="faster-whisper", faster_whisper_model="small", language="ru"))
    t.note_wait(30.0)
    t._measure(6.0, 3.0)
    t._measure(6.0, 3.0)
    assert sorted(q for _, _, q in t._recent) == [0.0, 30.0]
    m = Transcriber(SttCfg(engine="mlx", language="ru"))     # Apple Silicon: never measured
    m.note_wait(30.0)
    m._measure(6.0, 3.0)
    assert m.wait == 0.0 and m._step == 0


async def test_new_settings_start_nothing_for_a_language_never_switched_on(tmp_path):
    from app.languages import LANGUAGES

    def translator():
        t = Translator(TranslateCfg(mode="claude"), {}, tmp_path, LANGUAGES["ru"])
        t.has_claude, t.prepared = True, []

        async def prepare():
            t.prepared.append((t.cfg.claude_model, t.system_prompt))
        t._prepare_standby = prepare
        return t

    new = TranslateCfg(mode="claude", claude_model="other")
    off = translator()
    off.reload(new, {}, ["es"])
    off.restart_claude()
    await asyncio.sleep(0)
    assert off.prepared == [] and off._standby_task is None
    await off.start()                      # switched on: it starts with the new settings
    await asyncio.sleep(0)
    assert off.prepared == [("other", off.system_prompt)] and "Spanish" in off.system_prompt

    on = translator()
    await on.start()
    await asyncio.sleep(0)
    on._standby_task = None
    on.reload(new, {}, ["es"])             # a language in use restarts with them at once
    await asyncio.sleep(0)
    assert [m for m, _ in on.prepared] == [TranslateCfg().claude_model, "other"]
