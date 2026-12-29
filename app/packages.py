"""Models a meeting needs on this computer, and downloading the missing ones (the Mac app).

Speech recognition and the Wolof voice come from the Hugging Face cache (~/.cache/huggingface); the Piper
voices (French, Spanish, Russian) go to PIPER_DIR. Each package reports its size and, while downloading, the bytes on disk so far.
Phase 4 adds hashes, more languages and our own download host.

The Wolof voice also needs torch and transformers (about 800 MB), which the Mac app leaves out and fetches
from hearchurch.com with that voice: wolof_libs.json in the app names the signed archive and its hash
(mac/wolof_libs.sh builds it). From a checkout there is no such file: the libraries are in the virtualenv.

Wolof speech recognition ("speech-wo", for a Wolof speaker language) comes from hearchurch.com too, never from
Hugging Face: wolof_asr.json names this computer's model archive and its hash (docs/wolof-speaker.md).
On Windows the Wolof voice is an ONNX model from hearchurch.com in the same way (wolof_voice.json), with no torch.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import importlib
import json
import logging
import os
import re
import shutil
import sys
import tarfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

import httpx

from . import wolof_asr, wolof_voice
from .config import HOME, OLD_VOICES, PIPER_DIR, ROOT, load_settings, old_voices_kept

log = logging.getLogger("packages")

PIPER_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/{family}/{region}/{name}/{quality}/{voice}.{ext}"
# Only voices whose licence allows a paid service: not ru_RU-irina (unknown) or ru_RU-ruslan (non-commercial).
PIPER_VOICES = {
    "fr": ("French voice", ("fr_FR-siwis-medium",)),
    "es": ("Spanish voices", ("es_MX-ald-medium", "es_ES-sharvard-medium")),
    "ru": ("Russian voices", ("ru_RU-denis-medium", "ru_RU-dmitri-medium")),
    "pt": ("Portuguese voices", ("pt_BR-cadu-medium", "pt_BR-faber-medium")),
    "uk": ("Ukrainian voices", ("uk_UA-tetiana-high", "uk_UA-oleksa-high")),
    "fa": ("Persian voices", ("fa_IR-amir-medium", "fa_IR-ganji-medium")),
    "ne": ("Nepali voice", ("ne_NP-chitwan-medium",)),
    "vi": ("Vietnamese voice", ("vi_VN-vais1000-medium",)),
    "zh": ("Chinese voice", ("zh_CN-chaowen-medium",)),
    "en": ("English voices", ("en_US-mike-medium", "en_US-kathleen-medium")),
    "lv": ("Latvian voice", ("lv_LV-aivars-medium",)),   # CC0 1.0; the only Latvian voice in piper-voices
}
# Voices an older version downloaded for a language, since replaced: where they are on disk, that language gets its
# new voices on the next launch (so it stays downloaded) and the old files go.
REPLACED_VOICES = {"en_US-joe-medium": "en", "en_US-kristin-medium": "en"}


def _installed(voice: str) -> bool:
    return all(dest.exists() for _, dest in _piper_files(voice))


def _voices(code: str) -> tuple[str, ...]:
    """The Piper voices of a language on this computer: an old voice it keeps (config.OLD_VOICES) comes with it, and
    whoever picked one isn't made to download the voice that took its place."""
    s = load_settings()
    kept = [v for v in OLD_VOICES if v.startswith(code) and v in old_voices_kept(s)]
    skip = set() if s.tts.old_voices else {OLD_VOICES[v] for v in kept if not _installed(OLD_VOICES[v])}
    return (*(v for v in PIPER_VOICES[code][1] if v not in skip), *kept)


def replaced_languages() -> list[str]:
    """Languages downloaded with voices this version no longer uses."""
    codes = [code for voice, code in REPLACED_VOICES.items() if any(dest.exists() for _, dest in _piper_files(voice))]
    codes += [v[:2] for v in OLD_VOICES if _installed(v) and not all(map(_installed, _voices(v[:2])))]
    return list(dict.fromkeys(codes))


def _delete_replaced(code: str) -> None:
    for voice, c in REPLACED_VOICES.items():
        if c == code:
            for _, dest in _piper_files(voice):
                dest.unlink(missing_ok=True)


WOLOF_REPOS = ("bilalfaye/speecht5_tts-wolof", "microsoft/speecht5_hifigan")
# What Piper's Chinese voice needs beyond the voice itself. Piper would fetch these on the first sentence, into the
# working directory (inside the signed app), so they come with the voice. Pinned because Piper runs the config.py inside.
G2PW_URL = ("https://huggingface.co/datasets/rhasspy/piper-checkpoints/resolve/"
            "8d418f0288a50aed603547ee751193fa7910bfe3/zh/zh_CN/_resources/g2pw.tar.gz")
G2PW_SHA256 = "252c6f561c11014fbb243d70aec993a816d82109887b91edcda0261ab9967060"
G2PW_BYTES = 112_991_734
G2PW_DIR = PIPER_DIR / "g2pW"   # where PiperVoice.load(download_dir=PIPER_DIR) looks
G2PW_TABLES = Path(__file__).parent / "tts" / "g2pw_data"   # from the g2pW package, which would pull in transformers
BERT_TOKENIZER = "bert-base-chinese"
BERT_TOKENIZER_FILES = ("vocab.txt", "tokenizer_config.json", "config.json", "tokenizer.json")
# Download sizes in MB (measured), shown before a download starts and used for its progress.
# The speech figure is the mlx model; Intel Macs use the smaller CPU model (FASTER_WHISPER_MB).
FASTER_WHISPER_MB = 486
FASTER_WHISPER_STEP_MB = 148    # the "base" model it can step down to (see stt.FW_LADDER)
SIZES_MB = {"speech": 1615, "fr": 63, "wo": 634, "es": 140, "ru": 127, "pt": 126, "uk": 228, "fa": 127, "ne": 63, "vi": 63, "zh": 176, "en": 126, "lv": 64}
# config.OLD_VOICES and the voices that took their place, for a computer that keeps an old one
VOICE_MB = {"fr_FR-tom-medium": 64, "fr_FR-siwis-medium": 63, "es_MX-claude-high": 63, "es_ES-sharvard-medium": 77}
# Wolof speech recognition before its model is published (wolof_asr.json): the expected sizes.
WOLOF_ASR_MB = {"mlx": 1700, "onnx": 330}
WOLOF_VOICE_ONNX_MB = 260   # the ONNX Wolof voice, before wolof_voice.json names it
LIBS_MANIFEST = ROOT / "wolof_libs.json"
LIBS_DIR = HOME / "packages"


def _libs() -> dict[str, Any] | None:
    """The Wolof libraries this version of the app downloads, or None if it has them already."""
    try:
        return json.loads(LIBS_MANIFEST.read_text())
    except FileNotFoundError:
        return None


def activate_libs() -> None:
    """Make downloaded libraries importable. They go last: what the app ships always wins."""
    libs = _libs()
    if libs:
        path = str(LIBS_DIR / libs["id"])
        if os.path.isdir(path) and path not in sys.path:
            sys.path.append(path)
            importlib.invalidate_caches()


@dataclass
class Package:
    id: str
    name: str
    size_mb: int
    hf_repos: tuple[str, ...] = ()
    hf_only: tuple[str, ...] = ()   # just these files of hf_repos, when the rest isn't needed
    hf_extra: tuple[str, ...] = ()  # downloaded with it, but not needed for it to count as ready
    g2pw: bool = False
    piper_voices: tuple[str, ...] = ()
    libs: dict[str, Any] | None = None
    model: dict[str, Any] | None = None   # a model from our download host (wolof_asr.json): {"id", "url", "sha256", ...}
    unavailable: str = ""        # why it can't be downloaded (not published for this computer yet)
    state: str = "unknown"       # "ready" | "missing" | "downloading" | "failed"
    error: str = ""
    done_bytes: int = 0
    frees_mb: float | None = None   # what removing it now would free on disk; only when ready
    hf_had: int = 0              # bytes of hf_repos complete on disk when this download started
    hf_bars: list[list[Any]] = field(default_factory=list, repr=False)   # per repo: its progress bars, counting bytes
    task: asyncio.Task | None = field(default=None, repr=False)

    def public(self) -> dict[str, Any]:
        total = self.size_mb * 1_000_000
        done = total if self.state == "ready" else min(self.done_bytes, int(total * 0.99))
        return {"id": self.id, "name": self.name, "state": self.state, "error": self.error,
                "size_mb": self.size_mb, "done_mb": round(done / 1e6, 1), "frees_mb": self.frees_mb}


def _hf_cached(repo: str, only: tuple[str, ...] = ()) -> bool:
    from huggingface_hub import snapshot_download

    try:
        snapshot_download(repo, local_files_only=True, allow_patterns=list(only) or None)
        return True
    except Exception:
        return False


def _hf_dir(repo: str) -> Path:
    from huggingface_hub.constants import HF_HUB_CACHE

    return Path(HF_HUB_CACHE) / ("models--" + repo.replace("/", "--"))


def _bytes_complete(repo: str) -> int:
    """Bytes of a repo's finished files. The links are followed: the big files sit in a store all repos share
    (hub/blobs). A download cut short leaves an .incomplete file that is never used again: not counted."""
    files = {os.path.realpath(os.path.join(root, f))
             for root, _dirs, names in os.walk(_hf_dir(repo) / "snapshots") for f in names}
    return sum(os.path.getsize(f) for f in files if os.path.exists(f))


HALF_FILE = re.compile(r"(.+?)(\.[0-9a-f]{8})?\.incomplete")   # <etag>.<random>.incomplete; older versions: no random


def _commit(repo: str) -> str:
    """The version of a repo we download (main). Any other version in the store is another program's."""
    ref = _hf_dir(repo) / "refs" / "main"
    return ref.read_text().strip() if ref.exists() else ""


def _etags(repo: str, only: tuple[str, ...] = ()) -> set[str]:
    """What the store calls the files we download from a repo, from the file list snapshot_download saves there."""
    from huggingface_hub._tree_cache import read_tree_cache   # get_cached_repo_tree leaves out the sha256

    files = read_tree_cache(str(_hf_dir(repo)), _commit(repo)) or {}
    return {e.lfs_sha256 or e.blob_id for name, e in files.items() if not only or name in only}


def _clear_half_files(repo: str, only: tuple[str, ...] = ()) -> bool:
    """Delete what a killed download of our files (just `only`, if given) left in a repo: every try writes its own
    <etag>.<random>.incomplete, so it is never used again. Any other half file is another program's, and stays.
    False if one of ours is still being written: its download holds the file's lock."""
    from huggingface_hub.utils import WeakFileLock

    folder, ours, idle = _hf_dir(repo), _etags(repo, only), True
    for f in (folder / "blobs").glob("*.incomplete"):
        if (m := HALF_FILE.fullmatch(f.name)) and m[2] and m[1] in ours:
            try:
                with WeakFileLock(folder.parent / ".locks" / folder.name / f"{m[1]}.lock", timeout=0.1):
                    f.unlink(missing_ok=True)
            except OSError:   # includes the lock's Timeout
                idle = False
    return idle


def _bytes(files: Iterable[Path]) -> int:
    return sum(f.stat().st_size for f in files if f.is_file() and not f.is_symlink())


@functools.lru_cache(maxsize=1)
def _libs_bytes(folder: Path, changed: int) -> int:
    """The unpacked libraries are 19,000 files, too many to count at every status poll during a meeting."""
    return _bytes(folder.rglob("*"))


def _repo_deletion(repo: str, only: tuple[str, ...] = ()) -> Any:
    """The plan to delete a repo (just our files, if another program has more in it, finished or half) and the files
    in the store all repos share (hub/blobs) that no other repo links to, with the bytes that frees."""
    from huggingface_hub import DeleteCacheStrategy
    from huggingface_hub.utils._shared_blobs import expected_shared_blob_freed_size, shared_blob_target

    folder = _hf_dir(repo)
    # Listed here, not by scan_cache_dir, which leaves out a repo whose download was cut short.
    links = {f for f in (folder / "snapshots").rglob("*") if not f.is_dir()}
    main = folder / "snapshots" / (_commit(repo) or "none")
    ours = {f for f in links if main in f.parents and (not only or f.name in only)}
    etags = _etags(repo, only)
    foreign_half = any((m := HALF_FILE.fullmatch(f.name)) and m[1] not in etags
                       for f in (folder / "blobs").glob("*.incomplete"))
    whole = ours == links and not foreign_half

    def blobs(files: set[Path]) -> set[Path]:   # one hop: the repo's own link into the shared store, not the store's file
        return {Path(os.path.abspath(f.parent / os.readlink(f))) for f in files if f.is_symlink()}

    doomed = set(folder.rglob("*")) if whole else ours | (blobs(ours) - blobs(links - ours))
    stored = {t for f in doomed if (t := shared_blob_target(f, folder.parent))}
    freed = _bytes(doomed) + sum(
        expected_shared_blob_freed_size(t, blob_paths_to_delete=doomed, cache_dir=folder.parent) for t in stored)
    return DeleteCacheStrategy(expected_freed_size=freed, refs=frozenset(), snapshots=frozenset(),
                               repos=frozenset({folder} if whole else ()), files=frozenset(() if whole else ours),
                               blobs=frozenset(() if whole else doomed - ours), cache_dir=folder.parent)


def _delete_repo(repo: str, only: tuple[str, ...] = ()) -> None:
    from huggingface_hub import _tree_cache

    if not _hf_dir(repo).exists():
        return
    plan = _repo_deletion(repo, only)
    plan.execute()
    if plan.repos:   # it remembers the file lists, and would not save them again with the next download
        with _tree_cache._IN_MEMORY_TREE_CACHE_LOCK:
            _tree_cache._IN_MEMORY_TREE_CACHE.clear()


def _hf_download(p: Package, repo: str, only: tuple[str, ...] = ()) -> None:
    """Download a repo, counting its bytes as they arrive: the file on disk lags far behind, because hf-xet keeps
    what it receives in memory and writes it in order, in big blocks."""
    from huggingface_hub import snapshot_download
    from huggingface_hub.utils import tqdm

    bars: list[Any] = []
    p.hf_bars.append(bars)

    class Bar(tqdm):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.got = 0   # not tqdm's own n, which stands still when no bar is shown (no terminal)
            if kwargs.get("unit") == "B":   # bytes received and bytes written; the third bar counts files
                bars.append(self)
            super().__init__(*args, **kwargs)

        def update(self, n: float | None = 1) -> bool | None:
            self.got += n or 0
            return super().update(n)

    snapshot_download(repo, allow_patterns=list(only) or None, tqdm_class=Bar)


def _piper_files(voice: str) -> list[tuple[str, Path]]:
    region, name, quality = voice.split("-")   # fr_FR-tom-medium
    return [(PIPER_URL.format(family=region[:2], region=region, name=name, quality=quality, voice=voice, ext=ext),
             PIPER_DIR / f"{voice}.{ext}") for ext in ("onnx", "onnx.json")]


def package_for(code: str, stt_model: str, asr_runtime: str = "") -> Package | None:
    if code == wolof_asr.PACKAGE_ID:   # Wolof speech recognition: needed when Wolof is a speaker language
        from .stt import resolve_engine

        rt = asr_runtime or wolof_asr.runtime(resolve_engine("auto"))
        entry = wolof_asr.manifest(rt)
        size = round(entry["size"] / 1e6) if entry else WOLOF_ASR_MB[rt]
        return Package(code, "Wolof speech recognition", size, model=entry,
                       unavailable="" if entry else "Wolof speech recognition can't be downloaded yet.")
    if code == "speech":
        if "faster-whisper" not in stt_model:
            return Package("speech", "Speech recognition", SIZES_MB["speech"], hf_repos=(stt_model,))
        # Intel Macs: also the next smaller model, which a CPU too slow for the first steps down to mid-meeting
        # (stt.FW_LADDER). Not required: installs from before it was added keep working, and fetch it only if
        # their Mac proves too slow (stt.Transcriber._fetch).
        from .stt import FW_LADDER

        # The smaller model is the multilingual one ("small.en" too steps down to "base"): a meeting's speakers can
        # be any language. An English-only meeting steps down to "base.en", fetched when needed.
        repo, size = stt_model.rsplit("-", 1)
        size = size.removesuffix(".en")
        extra = ()
        if size in FW_LADDER[:-1]:
            extra = (f"{repo}-{FW_LADDER[FW_LADDER.index(size) + 1]}",)
        return Package("speech", "Speech recognition", FASTER_WHISPER_MB + FASTER_WHISPER_STEP_MB * len(extra),
                       hf_repos=(stt_model,), hf_extra=extra)
    if code == "zh":
        name, voices = PIPER_VOICES[code]
        libs = _libs()
        size = SIZES_MB[code] + (round(libs["size"] / 1e6) if libs else 0)
        return Package(code, name, size, piper_voices=voices, hf_repos=(BERT_TOKENIZER,),
                       hf_only=BERT_TOKENIZER_FILES, g2pw=True, libs=libs)
    if code in PIPER_VOICES:
        name, usual = PIPER_VOICES[code]
        voices = _voices(code)
        size = SIZES_MB[code] + sum(VOICE_MB[v] for v in voices if v not in usual) \
            - sum(VOICE_MB[v] for v in usual if v not in voices)
        return Package(code, name, size, piper_voices=voices)
    if code == "wo" and wolof_voice.onnx_voice():   # Windows: the ONNX voice from our download host, no torch
        entry = wolof_voice.manifest()
        return Package("wo", "Wolof voice", round(entry["size"] / 1e6) if entry else WOLOF_VOICE_ONNX_MB, model=entry,
                       unavailable="" if entry else "The Wolof voice can't be downloaded yet.")
    if code == "wo":
        libs = _libs()
        size = SIZES_MB["wo"] + (round(libs["size"] / 1e6) if libs else 0)
        return Package("wo", "Wolof voice", size, hf_repos=WOLOF_REPOS, libs=libs)
    return None


class Packages:
    def __init__(self, stt_model: str = "mlx-community/whisper-large-v3-turbo") -> None:
        self.stt_model = stt_model
        self.asr_runtime = ""            # "mlx" | "onnx" for the Wolof model ("": from this computer)
        self.items: dict[str, Package] = {}
        self._libs_lock = asyncio.Lock()   # Wolof and Chinese can start at once and share one archive
        self.on_ready: Callable[[], None] | None = None   # e.g. load the voices that were missing

    def wanted(self, languages: list[str]) -> list[Package]:
        """Speech recognition (always needed) plus a package per language that has one."""
        out = []
        for code in ["speech", *languages]:
            if code not in self.items:
                p = package_for(code, self.stt_model, self.asr_runtime)
                if p is None:
                    continue
                self.items[code] = p
            out.append(self.items[code])
        return out

    async def status(self, languages: list[str]) -> list[dict[str, Any]]:
        for p in self.wanted(languages):
            if p.state == "downloading":
                p.done_bytes = await asyncio.to_thread(self._done_bytes, p)
            else:
                was = p.state
                p.state = "ready" if await asyncio.to_thread(self._present, p) else ("failed" if p.error else "missing")
                if p.state == "ready" and was != "ready":   # left by a version that did not clear them
                    await asyncio.to_thread(lambda: [_clear_half_files(r, p.hf_only) for r in p.hf_repos + p.hf_extra])
            p.frees_mb = await asyncio.to_thread(self._frees_mb, p) if p.state == "ready" else None
        return [p.public() for p in self.wanted(languages)]

    @staticmethod
    def _present(p: Package) -> bool:
        if p.unavailable:   # not published for this computer yet
            return False
        if p.model:   # Wolof speech recognition, or the ONNX Wolof voice
            return wolof_asr.installed(p.model)
        if not all(_hf_cached(r, p.hf_only) for r in p.hf_repos):
            return False
        if p.libs and not (LIBS_DIR / p.libs["id"]).is_dir():
            return False
        if p.g2pw and not (G2PW_DIR / "g2pw.onnx").exists():
            return False
        return all(dest.exists() for v in p.piper_voices for _, dest in _piper_files(v))

    @staticmethod
    def _done_bytes(p: Package) -> int:
        n = p.hf_had + sum(max((b.got for b in bars), default=0) for bars in p.hf_bars)
        if p.model:
            archive = wolof_asr.MODELS_DIR / f'{p.model["id"]}.tar.gz'
            part = archive.with_name(archive.name + ".part")
            if part.exists():
                n += part.stat().st_size
            elif archive.exists() or wolof_asr.installed(p.model):   # downloaded: being checked and unpacked, or just done
                n += p.model["size"]
        if p.libs:
            archive = LIBS_DIR / f'{p.libs["id"]}.tar.gz'
            part = archive.with_name(archive.name + ".part")
            if part.exists():
                n += part.stat().st_size
            elif archive.exists() or (LIBS_DIR / p.libs["id"]).is_dir():
                n += p.libs["size"]
        if p.g2pw:
            part = PIPER_DIR / "g2pw.tar.gz.part"
            if part.exists():
                n += part.stat().st_size
            elif (PIPER_DIR / "g2pw.tar.gz").exists() or (G2PW_DIR / "g2pw.onnx").exists():
                n += G2PW_BYTES
        for v in p.piper_voices:
            for _, dest in _piper_files(v):
                for f in (dest, dest.with_name(dest.name + ".part")):
                    if f.exists():
                        n += f.stat().st_size
        return n

    async def remove(self, code: str) -> None:
        """Delete one language's downloaded voice. Speech recognition is needed for every language, so it stays."""
        p = self.items.get(code) or package_for(code, self.stt_model, self.asr_runtime)
        if p is None or code == "speech":
            raise ValueError(f"{code} can't be removed")
        if p.state == "downloading":
            raise ValueError(f"{p.name} is still downloading: wait for it to finish, then remove it.")
        self.items[code] = p
        await asyncio.to_thread(self._delete, p)
        p.state, p.error, p.done_bytes = "missing", "", 0
        log.info("removed %s", p.name)

    def _others_in_use(self, p: Package) -> list[Package]:
        """The other packages that are installed or downloading: what they share with p must stay."""
        known = {c: package_for(c, self.stt_model, self.asr_runtime)
                 for c in ("speech", wolof_asr.PACKAGE_ID, "wo", *PIPER_VOICES)} | self.items
        return [o for c, o in known.items() if o and c != p.id and (o.state == "downloading" or self._present(o))]

    @staticmethod
    def _own_repos(p: Package, others: list[Package]) -> list[str]:
        """The repos a removal deletes: not those another package uses."""
        shared = {r for o in others for r in o.hf_repos + o.hf_extra}
        return [r for r in p.hf_repos + p.hf_extra if r not in shared]

    @staticmethod
    def _own_paths(p: Package, others: list[Package]) -> list[Path]:
        """The files and folders outside the Hugging Face cache that a removal deletes: not the libraries another
        package uses."""
        paths = [wolof_asr.model_dir(p.model)] if p.model else []
        if p.g2pw:
            paths += [G2PW_DIR, G2PW_DIR.with_name("g2pW.part"), PIPER_DIR / "g2pw.tar.gz", PIPER_DIR / "g2pw.tar.gz.part"]
        if p.libs and not any(o.libs for o in others):
            paths += [LIBS_DIR / (p.libs["id"] + end) for end in ("", ".unpacking", ".tar.gz", ".tar.gz.part")]
        for v in dict.fromkeys((*p.piper_voices, *(v for v in OLD_VOICES if v.startswith(p.id)))):
            for _, dest in _piper_files(v):
                paths += [dest, dest.with_name(dest.name + ".part")]
        return paths

    def _frees_mb(self, p: Package) -> float | None:
        """What removing a package now would free on disk (more than its download: that is compressed)."""
        if p.id == "speech":   # can't be removed
            return None
        others = self._others_in_use(p)
        try:
            n = sum(_repo_deletion(r, p.hf_only).expected_freed_size for r in self._own_repos(p, others))
            for path in self._own_paths(p, others):
                if p.libs and path.name == p.libs["id"]:
                    n += _libs_bytes(path, path.stat().st_ctime_ns)
                else:
                    n += _bytes([path, *path.rglob("*")])
        except OSError:   # files came or went meanwhile: the next status has it
            return None
        return round(n / 1e6, 1)

    def _delete(self, p: Package) -> None:
        others = self._others_in_use(p)
        own = self._own_repos(p, others)
        idle = {repo: _clear_half_files(repo, p.hf_only) for repo in p.hf_repos + p.hf_extra}
        if not all(idle[repo] for repo in own):   # by another program, or a try that just failed
            raise ValueError(f"{p.name} is still downloading: wait for it to finish, then remove it.")
        if p.model:
            wolof_asr.remove(p.model)
        for repo in own:
            _delete_repo(repo, p.hf_only)
        for path in self._own_paths(p, others):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)

    def download_missing(self, languages: list[str]) -> None:
        for p in self.wanted(languages):
            if p.unavailable:
                p.state, p.error = "failed", p.unavailable
                continue
            if p.state in ("missing", "failed") and (p.task is None or p.task.done()):
                p.state, p.error, p.done_bytes = "downloading", "", 0
                p.hf_had, p.hf_bars = 0, []   # here, not in the task: status() may run first, and read the failed attempt
                p.task = asyncio.create_task(self._download(p))

    async def _download(self, p: Package) -> None:
        try:
            p.hf_had = await asyncio.to_thread(lambda: sum(map(_bytes_complete, p.hf_repos + p.hf_extra)))
            if p.model:
                archive = wolof_asr.MODELS_DIR / f'{p.model["id"]}.tar.gz'
                await _fetch(p.model["url"], archive)
                await asyncio.to_thread(wolof_asr.install, archive, p.model)
            if p.libs:
                async with self._libs_lock:
                    if not (LIBS_DIR / p.libs["id"]).is_dir():
                        archive = LIBS_DIR / f'{p.libs["id"]}.tar.gz'
                        await _fetch(p.libs["url"], archive)
                        await asyncio.to_thread(_unpack_libs, archive, p.libs)
            for repo in p.hf_repos:
                await asyncio.to_thread(_hf_download, p, repo, p.hf_only)
            for repo in p.hf_extra:
                try:
                    await asyncio.to_thread(_hf_download, p, repo)
                except Exception as e:   # optional: the package is ready without it
                    log.warning("optional %s of %s not downloaded: %s", repo, p.name, e)
            for repo in p.hf_repos + p.hf_extra:
                await asyncio.to_thread(_clear_half_files, repo, p.hf_only)
            if p.g2pw and not (G2PW_DIR / "g2pw.onnx").exists():
                archive = PIPER_DIR / "g2pw.tar.gz"
                await _fetch(G2PW_URL, archive)
                await asyncio.to_thread(_unpack_g2pw, archive)
            for v in p.piper_voices:
                for url, dest in _piper_files(v):
                    if not dest.exists():
                        await _fetch(url, dest)
            p.state = "ready"
            await asyncio.to_thread(_delete_replaced, p.id)
            log.info("downloaded %s", p.name)
            if self.on_ready:
                self.on_ready()
        except Exception as e:  # try again later: the Hugging Face cache keeps the files that were finished
            if p.hf_repos and not any(o.hf_repos and o.state == "downloading" for o in self.items.values() if o is not p):
                # hf-xet leaves the failed file's other streams running, and they would take the line from the next
                # try. This ends every xet download, so not while another package has one; before "failed" is shown.
                from huggingface_hub.utils._xet import abort_xet_session

                await asyncio.to_thread(abort_xet_session)
            p.state, p.error = "failed", str(e)[:200] or type(e).__name__
            log.warning("download of %s failed: %s", p.name, p.error)


async def _fetch(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    async with httpx.AsyncClient(follow_redirects=True, timeout=60) as client:
        async with client.stream("GET", url) as r:
            r.raise_for_status()
            with open(part, "wb") as f:
                async for chunk in r.aiter_bytes(1 << 16):
                    f.write(chunk)
    part.replace(dest)


def _unpack_g2pw(archive: Path) -> None:
    """Check the archive against the pinned hash and unpack it, so a half-finished unpack never looks installed."""
    digest = hashlib.sha256()
    with open(archive, "rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    if digest.hexdigest() != G2PW_SHA256:
        archive.unlink(missing_ok=True)
        raise RuntimeError("the Chinese pronunciation model didn't match its checksum")
    tmp = G2PW_DIR.with_name("g2pW.part")
    shutil.rmtree(tmp, ignore_errors=True)
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(tmp, filter="data")
    for table in G2PW_TABLES.iterdir():
        if table.name != "LICENCE":
            shutil.copy(table, tmp / table.name)
    shutil.rmtree(G2PW_DIR, ignore_errors=True)
    tmp.replace(G2PW_DIR)
    archive.unlink(missing_ok=True)


def _unpack_libs(archive: Path, libs: dict[str, Any]) -> None:
    """Check the archive against the hash the signed app carries, unpack it, and drop any older version."""
    digest = hashlib.sha256()
    with open(archive, "rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    if digest.hexdigest() != libs["sha256"]:
        archive.unlink()
        raise RuntimeError("the Wolof libraries download was damaged")
    work = LIBS_DIR / f'{libs["id"]}.unpacking'
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    with tarfile.open(archive) as tar:
        tar.extractall(work, filter="data")
    (work / libs["id"]).rename(LIBS_DIR / libs["id"])   # all at once: a partial folder never counts as installed
    shutil.rmtree(work)
    archive.unlink()
    for old in LIBS_DIR.glob("wolof-libs-*"):
        if old.is_dir() and old.name != libs["id"]:
            shutil.rmtree(old, ignore_errors=True)
    activate_libs()


PACKAGES = Packages()
