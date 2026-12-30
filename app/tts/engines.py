"""TTS engines: macOS `say` (default) and Piper (optional). Both return int16 mono PCM at the stream rate."""
from __future__ import annotations

import asyncio
import logging
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import wave
from pathlib import Path

import numpy as np

from ..config import MODELS_DIR, OLD_VOICES, PIPER_DIR, TtsCfg, old_voices_kept

log = logging.getLogger("tts")


def _read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        ch = w.getnchannels()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1).astype(np.int16)
    return data, sr


def _tempo(pcm: np.ndarray, sr: int, factor: float) -> np.ndarray:
    """Speak faster/slower without changing the pitch (ffmpeg atempo), for voices with no speed control."""
    if abs(factor - 1.0) < 0.02 or not len(pcm) or not shutil.which("ffmpeg"):
        return pcm
    factor = min(2.0, max(0.5, factor))
    r = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "s16le", "-ar", str(sr), "-ac", "1",
                        "-i", "pipe:0", "-filter:a", f"atempo={factor:.3f}", "-f", "s16le", "pipe:1"],
                       input=pcm.astype(np.int16).tobytes(), capture_output=True, timeout=30)
    return np.frombuffer(r.stdout, dtype=np.int16) if r.returncode == 0 and r.stdout else pcm


def _resample(pcm: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    if sr_in == sr_out:
        return pcm
    import soxr

    return soxr.resample(pcm, sr_in, sr_out).astype(np.int16)


_TRANSFORMERS_LOCK = threading.Lock()


def _from_transformers(*names: str) -> list:
    """`from transformers import ...`, safe while another voice is importing it for the first time: transformers
    swaps itself in sys.modules when its import ends, so an import that waited for that gets a module without names."""
    import transformers  # noqa: F401  (waits for that import; what it returns may be the old module)

    with _TRANSFORMERS_LOCK:   # each name imports more modules, which import each other
        return [getattr(sys.modules["transformers"], n) for n in names]


# ------------------------------------------------------------------ Piper

DEFAULT_PIPER_VOICES = {"fr_FR-siwis-medium", "es_MX-ald-medium", "ru_RU-denis-medium", "pt_BR-cadu-medium",
                        "uk_UA-tetiana-high", "fa_IR-amir-medium", "ne_NP-chitwan-medium", "vi_VN-vais1000-medium",
                        "zh_CN-chaowen-medium", "en_US-mike-medium", "lv_LV-aivars-medium"}
# Models that hold several speakers → the one we use (sharvard: 0 = male, 1 = female).
PIPER_SPEAKERS = {"es_ES-sharvard-medium": 1}
# What the operator sees for each voice: a common first name for that language, never a model or engine name.
_VOICE_PEOPLE = {
    "fr": [("fr_FR-siwis-medium", "Female", "Camille"), ("fr_FR-tom-medium", "Male", "Julien")],
    "wo": [("male", "Male", "Moussa"), ("female", "Female", "Fatou")],
    "es": [("es_MX-ald-medium", "Male", "Carlos"), ("es_ES-sharvard-medium", "Female", "Elena"),
           ("es_MX-claude-high", "Female", "Lucía")],
    "ru": [("ru_RU-denis-medium", "Male", "Ivan"), ("ru_RU-dmitri-medium", "Male", "Alexei")],
    "pt": [("pt_BR-cadu-medium", "Male", "João"), ("pt_BR-faber-medium", "Male", "Pedro")],
    "uk": [("uk_UA-tetiana-high", "Female", "Olena"), ("uk_UA-oleksa-high", "Male", "Andriy")],
    "fa": [("fa_IR-amir-medium", "Male", "Ali"), ("fa_IR-ganji-medium", "Male", "Reza")],
    "ne": [("ne_NP-chitwan-medium", "Male", "Ram")],
    "vi": [("vi_VN-vais1000-medium", "Female", "Lan")],
    "zh": [("zh_CN-chaowen-medium", "Female", "Mei")],
    "en": [("en_US-mike-medium", "Male", "Mike"), ("en_US-kathleen-medium", "Female", "Kathleen")],
    "lv": [("lv_LV-aivars-medium", "Male", "Jānis")],
}
_PIPER_LOADED: dict[str, object] = {}


def voice_label(lang: str, voice: str) -> str:
    """e.g. "Male 2 - Alexei": numbered within its language, the same whichever voices are downloaded."""
    seen: dict[str, int] = {}
    for v, kind, name in _VOICE_PEOPLE.get(lang, ()):
        seen[kind] = seen.get(kind, 0) + 1
        if v == voice:
            return f"{kind} {seen[kind]} - {name}"
    return "Voice"


def _on_disk(voice: str) -> bool:
    return all((PIPER_DIR / f"{voice}.{ext}").exists() for ext in ("onnx", "onnx.json"))


def voice_catalog() -> dict[str, list[dict]]:
    """Every voice each language offers, downloaded or not, so the operator can hear them before downloading.
    An old voice (config.OLD_VOICES) only where this computer has it or keeps it.
    The Mac app plays each from a recording built into it: mac/make_voice_samples.py makes them."""
    kept = old_voices_kept()
    return {lang: [{"id": f"{'speecht5' if lang == 'wo' else 'piper'}:{v}", "engine": "speecht5" if lang == "wo" else "piper",
                    "voice": v, "label": voice_label(lang, v), "lang": lang}
                   for v, _, _ in people if v not in OLD_VOICES or v in kept or _on_disk(v)]
            for lang, people in _VOICE_PEOPLE.items()}


def list_piper_voices(lang: str = "fr") -> list[dict]:
    out = []
    for p in sorted(PIPER_DIR.glob("*.onnx")):
        if not _on_disk(p.stem):
            continue
        parts = p.stem.split("-")  # fr_FR-tom-medium
        if not parts[0].startswith(lang):
            continue
        out.append({"id": f"piper:{p.stem}", "engine": "piper", "voice": p.stem, "label": voice_label(lang, p.stem), "lang": parts[0]})
    # Default first.
    return sorted(out, key=lambda v: v["voice"] not in DEFAULT_PIPER_VOICES)


def list_voices(lang: str = "fr") -> list[dict]:
    """Every voice for one language the operator can pick, across engines."""
    return list_piper_voices(lang)


# Where speech recognition runs on the CPU (Intel Macs, Windows PCs), each voice gets this many threads instead of
# onnxruntime's default of one per core: with a pool per voice, their busy-waiting threads took the cores from
# recognition and lines were heard 20 s late (docs/intel-lag.md). 0 = onnxruntime's default.
PIPER_CPU_THREADS = 1


def _share_cpu(voice, path: str) -> None:
    """Reload a Piper voice's model on PIPER_CPU_THREADS threads. Apple Silicon and PCs with an NVIDIA GPU
    (recognition on the GPU) keep onnxruntime's default."""
    from ..stt import _cuda_usable, resolve_engine

    if not PIPER_CPU_THREADS or resolve_engine("auto") != "faster-whisper" or _cuda_usable():
        return
    import onnxruntime

    opts = onnxruntime.SessionOptions()
    opts.intra_op_num_threads = PIPER_CPU_THREADS
    opts.inter_op_num_threads = 1
    voice.session = onnxruntime.InferenceSession(path, sess_options=opts, providers=["CPUExecutionProvider"])


class PiperTts:
    """Piper running in-process: the voice model is loaded once, a sentence takes ~0.1–0.2 s."""

    name = "piper"

    def __init__(self, cfg: TtsCfg, out_sr: int):
        self.cfg = cfg
        self.out_sr = out_sr
        self._lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        from piper import PiperVoice

        cfg = self.cfg
        voice = cfg.voice if _on_disk(cfg.voice) else ""
        if not voice:
            available = [v["voice"] for v in list_piper_voices(cfg.lang)]
            if not available:
                raise RuntimeError("no Piper voice in models/piper — run ./start.sh --setup")
            voice = available[0]
            if cfg.voice:
                log.warning("Piper voice %r not found; using %s", cfg.voice, voice)
        self.voice = voice
        path = str(PIPER_DIR / f"{voice}.onnx")
        if path not in _PIPER_LOADED:
            if voice.startswith("zh_"):   # its tokenizer needs transformers, which the Mac app downloads
                from ..packages import activate_libs

                activate_libs()
                _from_transformers("BertTokenizer")   # Piper imports it by itself
            _PIPER_LOADED[path] = PiperVoice.load(path, download_dir=PIPER_DIR)
            _share_cpu(_PIPER_LOADED[path], path)
        self._pv = _PIPER_LOADED[path]

    def synth(self, text: str, speed: float = 1.0) -> np.ndarray:
        from piper import SynthesisConfig

        # length_scale < 1 speaks faster. cfg.rate is in words per minute, relative to ~175.
        length = 1.0 / max(0.5, speed * self.cfg.rate / 175.0)
        with self._lock:
            if self.voice != self.cfg.voice and _on_disk(self.cfg.voice):   # its download finished meanwhile
                self._load()
                log.info("Piper voice %s is ready: using it", self.voice)
            chunks = list(self._pv.synthesize(text, syn_config=SynthesisConfig(
                length_scale=length, speaker_id=PIPER_SPEAKERS.get(self.voice))))
        if not chunks:
            return np.zeros(0, dtype=np.int16)
        sr = chunks[0].sample_rate
        gap = np.zeros(int(0.12 * sr), dtype=np.int16)  # Piper yields one chunk per sentence
        parts = []
        for c in chunks:
            parts += [c.audio_int16_array.reshape(-1), gap]
        return _resample(np.concatenate(parts[:-1]), sr, self.out_sr)


# ------------------------------------------------------------------ SpeechT5 (Wolof)

WOLOF_DIR = MODELS_DIR / "wolof"
SPEECHT5_MODEL = "bilalfaye/speecht5_tts-wolof"   # fine-tuned on ~40k sentences by native Wolof speakers (v1: steadier than v0.2)
SPEECHT5_VOCODER = "microsoft/speecht5_hifigan"
_SPEECHT5_LOADED: dict[str, object] = {}


# Meta's MMS Wolof voice (CC BY-NC 4.0): one voice, about 4x faster than SpeechT5 on a plain CPU.
MMS_WOLOF_MODEL = "rnjema-unima/mms-tts-wol-baseline"
_MMS_LOADED: dict = {}


def _torch_available() -> bool:
    from ..packages import activate_libs

    activate_libs()   # the Mac app downloads these with the Wolof voice
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
    except ImportError:
        return False
    return True


def speecht5_available() -> bool:
    from ..wolof_voice import model_dir, onnx_voice

    runs = model_dir() is not None if onnx_voice() else _torch_available()
    return runs and any(WOLOF_DIR.glob("speaker-*.npy"))


def list_wolof_voices() -> list[dict]:
    if not speecht5_available():
        return []
    # The MMS voice is non-commercial (CC BY-NC), so the paid app never offers it.
    return [{"id": f"speecht5:{p.stem[8:]}", "engine": "speecht5", "voice": p.stem[8:],
             "label": voice_label("wo", p.stem[8:]), "lang": "wo"}
            for p in sorted(WOLOF_DIR.glob("speaker-*.npy"))]


def mms_wolof_text(text: str) -> str:
    """The MMS voice learned Wolof written without accents, x or q (x as "kh"): spell it the same way."""
    t = text.lower().replace("x", "kh").replace("q", "k")
    return "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))


class SpeechT5Tts:
    """Wolof voice. The model takes a speaker profile (x-vector) that sets the voice; runs on CPU
    (faster than the Mac GPU for this model). Speaks sentence by sentence, with a length cap so a
    sentence can never turn into a long babble."""

    name = "speecht5"
    SR = 16000

    def __init__(self, cfg: TtsCfg, out_sr: int):
        import torch

        SpeechT5ForTextToSpeech, SpeechT5HifiGan, SpeechT5Processor = _from_transformers(
            "SpeechT5ForTextToSpeech", "SpeechT5HifiGan", "SpeechT5Processor")
        self.cfg = cfg
        self.out_sr = out_sr
        voice = cfg.voice or "female"
        path = WOLOF_DIR / f"speaker-{voice}.npy"
        if not path.exists():
            raise RuntimeError(f"Wolof voice profile {path.name} missing (models/wolof)")
        self.voice = voice
        if "model" not in _SPEECHT5_LOADED:
            torch.set_num_threads(4)
            _SPEECHT5_LOADED["processor"] = SpeechT5Processor.from_pretrained(SPEECHT5_MODEL)
            _SPEECHT5_LOADED["model"] = SpeechT5ForTextToSpeech.from_pretrained(SPEECHT5_MODEL).eval()
            _SPEECHT5_LOADED["vocoder"] = SpeechT5HifiGan.from_pretrained(SPEECHT5_VOCODER).eval()
        self._proc = _SPEECHT5_LOADED["processor"]
        self._model = _SPEECHT5_LOADED["model"]
        self._voc = _SPEECHT5_LOADED["vocoder"]
        self._spk = torch.tensor(np.load(path), dtype=torch.float32).reshape(1, -1)
        self._lock = threading.Lock()

    def _sentence(self, text: str) -> np.ndarray:
        import torch

        ids = self._proc(text=text, return_tensors="pt")["input_ids"]
        with torch.inference_mode():
            # maxlenratio caps the output at ~6 frames per input token: a normal sentence is ~2-3.
            wav = self._model.generate_speech(ids, self._spk, vocoder=self._voc, threshold=0.4,
                                              minlenratio=0.0, maxlenratio=6.0)
        return wav.float().numpy()

    def synth(self, text: str, speed: float = 1.0) -> np.ndarray:
        parts = [p.strip() for p in re.split(r"(?<=[.!?;:])\s+", text) if p.strip()]
        gap = np.zeros(int(0.15 * self.SR), dtype=np.float32)
        out = []
        with self._lock:
            for p in parts or [text]:
                out += [self._sentence(p), gap]
        audio = np.concatenate(out[:-1]) if out else np.zeros(0, np.float32)
        pcm = (np.clip(audio / max(1e-6, float(np.abs(audio).max())) * 0.9, -1, 1) * 32767).astype(np.int16)
        return _resample(_tempo(pcm, self.SR, self.cfg.speed * speed), self.SR, self.out_sr)


class SpeechT5OnnxTts:
    """The same Wolof voice on onnxruntime (Windows): app/tts/speecht5_onnx.py, downloaded as the "wo" package.
    The decoder writes one sentence while the vocoder turns the one before into sound."""

    name = "speecht5"

    def __init__(self, cfg: TtsCfg, out_sr: int):
        from ..wolof_voice import model_dir
        from .speecht5_onnx import SpeechT5Onnx

        self.cfg = cfg
        self.out_sr = out_sr
        voice = cfg.voice if cfg.voice in ("male", "female") else "male"
        path = WOLOF_DIR / f"speaker-{voice}.npy"
        if not path.exists():
            raise RuntimeError(f"Wolof voice profile {path.name} missing (models/wolof)")
        folder = model_dir()
        if folder is None:
            raise RuntimeError("the Wolof voice isn't downloaded")
        self.voice = voice
        if _SPEECHT5_LOADED.get("onnx_dir") != folder:
            _SPEECHT5_LOADED["onnx"] = SpeechT5Onnx(folder)
            _SPEECHT5_LOADED["onnx_dir"] = folder
            log.info("Wolof voice: SpeechT5 on onnxruntime (%s)", folder.name)
        self._m = _SPEECHT5_LOADED["onnx"]
        self.SR = self._m.sr
        self._spk = np.load(path).astype(np.float32).reshape(1, -1)
        self._lock = threading.Lock()

    def synth(self, text: str, speed: float = 1.0) -> np.ndarray:
        parts = [p.strip() for p in re.split(r"(?<=[.!?;:])\s+", text) if p.strip()] or [text]
        gap = np.zeros(int(0.15 * self.SR), dtype=np.float32)
        with self._lock:
            # As the torch voice: stop at 0.4, at most ~6 frames per input character (never a long babble).
            waves = self._m.speak_all(parts, self._spk, threshold=0.4, maxlenratio=6.0)
        out = []
        for w in waves:
            out += [w, gap]
        audio = np.concatenate(out[:-1]) if out else np.zeros(0, np.float32)
        pcm = (np.clip(audio / max(1e-6, float(np.abs(audio).max())) * 0.9, -1, 1) * 32767).astype(np.int16)
        return _resample(_tempo(pcm, self.SR, self.cfg.speed * speed), self.SR, self.out_sr)


class MmsTts:
    """Wolof voice from Meta's MMS project (one voice). Fast enough for a server without a GPU."""

    name = "mms"

    def __init__(self, cfg: TtsCfg, out_sr: int):
        import torch

        AutoTokenizer, VitsModel = _from_transformers("AutoTokenizer", "VitsModel")
        self.cfg = cfg
        self.out_sr = out_sr
        self.voice = "default"
        if "model" not in _MMS_LOADED:
            torch.set_num_threads(4)
            _MMS_LOADED["tokenizer"] = AutoTokenizer.from_pretrained(MMS_WOLOF_MODEL)
            _MMS_LOADED["model"] = VitsModel.from_pretrained(MMS_WOLOF_MODEL).eval()
        self._tok = _MMS_LOADED["tokenizer"]
        self._model = _MMS_LOADED["model"]
        self._chars = {k for k in self._tok.get_vocab() if len(k) == 1}
        self.SR = self._model.config.sampling_rate
        self._lock = threading.Lock()

    def synth(self, text: str, speed: float = 1.0) -> np.ndarray:
        import torch

        # The voice ignores punctuation, so pause between sentences and clauses ourselves.
        parts = ["".join(c for c in mms_wolof_text(p) if c in self._chars).strip()
                 for p in re.split(r"(?<=[.!?;:,])\s+", text)]
        gap = np.zeros(int(0.12 * self.SR), dtype=np.float32)
        out = []
        with self._lock, torch.inference_mode():
            for p in parts:
                if p:
                    ids = self._tok(p, return_tensors="pt")
                    out += [self._model(**ids).waveform[0].float().numpy(), gap]
        audio = np.concatenate(out[:-1]) if out else np.zeros(0, np.float32)
        pcm = (np.clip(audio / max(1e-6, float(np.abs(audio).max())) * 0.9, -1, 1) * 32767).astype(np.int16)
        # The model's own speaking_rate falls short (each sound has a minimum length), so time-stretch.
        return _resample(_tempo(pcm, self.SR, self.cfg.speed * speed), self.SR, self.out_sr)


def list_voices_for(code: str) -> list[dict]:
    if code == "wo":
        return list_wolof_voices()
    return list_voices(code)


def make_tts(cfg: TtsCfg, out_sr: int):
    if cfg.engine == "piper":
        return PiperTts(cfg, out_sr)
    from ..wolof_voice import onnx_voice

    if cfg.engine == "speecht5":
        return SpeechT5OnnxTts(cfg, out_sr) if onnx_voice() else SpeechT5Tts(cfg, out_sr)
    if cfg.engine == "mms":
        # CC BY-NC 4.0: never in the paid app (Mac, Windows), even if a setting or caller asks for it (config.py
        # already swaps a saved "mms" for SpeechT5 there; this is the last line of defence).
        if sys.platform == "darwin" or onnx_voice():
            raise ValueError("the MMS Wolof voice is licensed for non-commercial use only and is not available "
                             "in the Hear Church app")
        return MmsTts(cfg, out_sr)
    raise ValueError(f"unknown voice engine {cfg.engine!r}")


class TtsRunner:
    """Runs the (blocking) engine in a worker thread and reports timing.

    With lazy=True the engine is loaded by `await load()` in the background (the Wolof model takes
    a few seconds), and synth() waits for it instead of failing. After a failed load the next line loads it
    again, then a line every 5, 10, ... 30 s at most.
    """

    def __init__(self, cfg: TtsCfg, out_sr: int, lazy: bool = False):
        self.cfg = cfg
        self.out_sr = out_sr
        self.engine = None
        self.error = ""
        self.ready = asyncio.Event()   # no load is running: there is an engine, or the last load failed
        self.ready_at = 0.0            # when load() last got the voice (monotonic)
        self._load_lock = asyncio.Lock()
        self._fails = 0
        self._retry_at = 0.0
        if not lazy:
            self.reload(cfg)
            self.ready.set()

    async def load(self) -> None:
        async with self._load_lock:
            if self.engine is None:
                self.ready.clear()   # lines wait for this load instead of failing with the last one's error
                await asyncio.to_thread(self.reload, self.cfg)
                if self.engine:
                    self.ready_at = time.monotonic()
                self._fails = 0 if self.engine else self._fails + 1
                self._retry_at = time.monotonic() + min(30, 5 * (self._fails - 1))
            self.ready.set()  # on the event loop, not from the worker thread

    def reload(self, cfg: TtsCfg) -> None:
        self.cfg = cfg
        try:
            self.engine = make_tts(cfg, self.out_sr)
            self.error = ""
            log.info("TTS: %s voice=%s rate=%s", self.engine.name, self.engine.voice, cfg.rate)
        except Exception as e:
            # Keep the previous engine if there was one.
            self.error = str(e)
            log.warning("TTS unavailable (%s %s): %s", cfg.engine, cfg.voice, e)

    def unload(self) -> None:
        """The operator removed this language's voice: free it, and load from nothing if it comes back."""
        self.engine = None
        self.error = ""
        self.ready.clear()
        for path in [p for p in _PIPER_LOADED if Path(p).name.startswith(self.cfg.lang)]:
            del _PIPER_LOADED[path]
        if self.cfg.lang == "wo":   # the ONNX Wolof voice's sessions (its files are deleted)
            _SPEECHT5_LOADED.pop("onnx", None)
            _SPEECHT5_LOADED.pop("onnx_dir", None)

    @property
    def voice(self) -> str:
        return getattr(self.engine, "voice", "")

    async def synth(self, text: str, speed: float = 1.0) -> tuple[np.ndarray, float]:
        if not self.ready.is_set():
            await asyncio.wait_for(self.ready.wait(), 120)
        if self.engine is None and time.monotonic() >= self._retry_at:
            await self.load()
        if self.engine is None:
            raise RuntimeError(self.error or "no TTS engine")
        t0 = time.monotonic()
        pcm = await asyncio.to_thread(self.engine.synth, text, speed)
        return pcm, (time.monotonic() - t0) * 1000
