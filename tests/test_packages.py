"""The Mac app leaves torch and transformers out and fetches them with the Wolof voice."""
import hashlib
import importlib.util
import json
import sys
import tarfile
from pathlib import Path

import pytest

from app import packages as pk


@pytest.fixture(autouse=True)
def torch_wolof_voice(monkeypatch):
    """These are the Mac's torch Wolof voice (Hugging Face + the library pack), on any test machine; the Windows
    ONNX voice is tests/test_wolof_voice.py."""
    monkeypatch.setattr("app.wolof_voice.onnx_voice", lambda: False)

REPO = Path(__file__).resolve().parent.parent


def _load_split():
    spec = importlib.util.spec_from_file_location("split_requirements", REPO / "mac" / "split_requirements.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _dep(*names):
    return [{"name": n} for n in names]


def test_split_keeps_shared_packages_in_the_app():
    lock = {"package": [
        {"name": "church-translate", "source": {"virtual": "."},
         "dependencies": _dep("mlx-whisper", "torch", "transformers", "numpy")},
        {"name": "mlx-whisper", "dependencies": _dep("torch", "numba", "huggingface-hub")},
        {"name": "torch", "dependencies": _dep("sympy", "numpy")},
        {"name": "transformers", "dependencies": _dep("huggingface-hub", "tokenizers")},
        {"name": "sympy", "dependencies": _dep("mpmath")},
        {"name": "numba"}, {"name": "numpy"}, {"name": "huggingface-hub"}, {"name": "tokenizers"}, {"name": "mpmath"},
    ]}
    lines = ["# via something\n", "numpy==2.0\n", "mlx-whisper==1 ; sys_platform == 'darwin'\n", "torch==2.14\n",
             "sympy==1\n", "mpmath==1\n", "huggingface-hub==2\n", "numba==1\n", "tokenizers==1\n", "transformers==5\n"]
    app, wolof = _load_split().split(lock, lines)
    assert {x.split("==")[0] for x in wolof} == {"torch", "transformers", "sympy", "mpmath", "tokenizers"}
    assert {x.split("==")[0] for x in app} == {"numpy", "mlx-whisper", "huggingface-hub", "numba"}


def test_real_lockfile_leaves_speech_recognition_in_the_app():
    import tomllib

    with open(REPO / "uv.lock", "rb") as f:
        only = _load_split().wolof_only(tomllib.load(f))
    assert {"torch", "transformers", "sympy"} <= only
    assert not {"mlx-whisper", "mlx", "numba", "scipy", "numpy", "huggingface-hub", "anthropic"} & only


@pytest.fixture
def libs(tmp_path, monkeypatch):
    """A small archive laid out like the real one, a manifest for it, and an empty download folder."""
    src = tmp_path / "src" / "wolof-libs-abc"
    src.mkdir(parents=True)
    (src / "fake_wolof_lib.py").write_text("VALUE = 7\n")
    archive = tmp_path / "wolof-libs-abc.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(src, arcname="wolof-libs-abc")
    manifest = {"id": "wolof-libs-abc", "url": "https://example.invalid/x.tar.gz",
                "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(), "size": archive.stat().st_size}
    (tmp_path / "wolof_libs.json").write_text(json.dumps(manifest))
    monkeypatch.setattr(pk, "LIBS_MANIFEST", tmp_path / "wolof_libs.json")
    monkeypatch.setattr(pk, "LIBS_DIR", tmp_path / "packages")
    (tmp_path / "packages").mkdir()
    monkeypatch.setattr(sys, "path", list(sys.path))
    return manifest, archive


def test_wolof_size_includes_the_libraries(libs):
    manifest, _ = libs
    assert pk.package_for("wo", "x").libs == manifest
    assert pk.package_for("wo", "x").size_mb == pk.SIZES_MB["wo"] + round(manifest["size"] / 1e6)


def test_no_manifest_means_no_libraries_to_fetch(tmp_path, monkeypatch):
    monkeypatch.setattr(pk, "LIBS_MANIFEST", tmp_path / "missing.json")
    p = pk.package_for("wo", "x")
    assert p.libs is None and p.size_mb == pk.SIZES_MB["wo"]


def test_unpack_activates_and_replaces_older_versions(libs):
    manifest, archive = libs
    old = pk.LIBS_DIR / "wolof-libs-old"
    old.mkdir()
    download = pk.LIBS_DIR / archive.name
    download.write_bytes(archive.read_bytes())

    pk._unpack_libs(download, manifest)

    assert (pk.LIBS_DIR / "wolof-libs-abc" / "fake_wolof_lib.py").exists()
    assert not old.exists() and not download.exists()
    assert sys.path[-1] == str(pk.LIBS_DIR / "wolof-libs-abc")   # last: what the app ships wins
    pk.activate_libs()
    assert sys.path.count(str(pk.LIBS_DIR / "wolof-libs-abc")) == 1


def test_damaged_download_is_refused_and_removed(libs):
    manifest, archive = libs
    download = pk.LIBS_DIR / archive.name
    download.write_bytes(archive.read_bytes() + b"x")

    with pytest.raises(RuntimeError, match="damaged"):
        pk._unpack_libs(download, manifest)

    assert not download.exists() and not (pk.LIBS_DIR / "wolof-libs-abc").exists()


def test_activate_ignores_a_download_not_finished(libs):
    manifest, _ = libs
    (pk.LIBS_DIR / "wolof-libs-abc.unpacking").mkdir()
    pk.activate_libs()
    assert not any("wolof-libs" in p for p in sys.path)
    assert not pk.Packages._present(pk.Package("wo", "Wolof voice", 1, libs=manifest))


# ---- English Joe/Kristin (0.2.x) → Mike/Kathleen

def test_saved_old_english_voice_becomes_the_new_one():
    from app.config import Settings, tts_for
    for old, new in (("en_US-joe-medium", "en_US-mike-medium"), ("en_US-kristin-medium", "en_US-kathleen-medium")):
        s = Settings.model_validate({"voices": {"en": {"engine": "piper", "voice": old, "speed": 1.2}}})
        assert s.voices["en"].voice == new and s.voices["en"].speed == 1.2
        assert tts_for(s, "en").voice == new
    keep = Settings.model_validate({"voices": {"en": {"engine": "piper", "voice": "en_US-mike-medium"}}})
    assert keep.voices["en"].voice == "en_US-mike-medium"


def _voice(dir, name):
    for ext in ("onnx", "onnx.json"):
        (dir / f"{name}.{ext}").write_text("x")


def test_english_with_the_old_voices_downloads_mike_and_kathleen(tmp_path, monkeypatch):
    import asyncio
    monkeypatch.setattr(pk, "PIPER_DIR", tmp_path)
    assert pk.replaced_languages() == []
    _voice(tmp_path, "en_US-joe-medium")
    _voice(tmp_path, "en_US-kristin-medium")
    assert pk.replaced_languages() == ["en"]

    async def fake_fetch(url, dest):
        dest.write_text("new")
    monkeypatch.setattr(pk, "_fetch", fake_fetch)
    packs = pk.Packages()
    en = packs.wanted(["en"])[1]
    assert en.id == "en" and set(en.piper_voices) == {"en_US-mike-medium", "en_US-kathleen-medium"}
    assert not pk.Packages._present(en)   # the old files don't count: "missing", so it downloads

    async def run():
        await packs._download(en)
    asyncio.run(run())
    assert en.state == "ready", en.error
    assert pk.Packages._present(en)
    assert not list(tmp_path.glob("en_US-joe-medium*")) and not list(tmp_path.glob("en_US-kristin-medium*"))
    assert pk.replaced_languages() == []


def test_download_endpoint_adds_languages_with_replaced_voices(tmp_path, monkeypatch):
    from app import main
    from app.config import Settings
    monkeypatch.setattr(main.S, "settings", Settings.model_validate({}), raising=False)
    monkeypatch.setattr(pk, "PIPER_DIR", tmp_path)
    _voice(tmp_path, "en_US-joe-medium")
    seen = []
    monkeypatch.setattr(pk.PACKAGES, "download_missing", lambda langs: seen.append(list(langs)))

    async def status(langs):
        return []
    monkeypatch.setattr(pk.PACKAGES, "status", status)
    monkeypatch.setattr(main, "require_operator", lambda request: None)
    from fastapi.testclient import TestClient
    r = TestClient(main.app).post("/api/packages/download", json={"languages": ["fr"]})
    assert r.status_code == 200 and seen == [["fr", "en"]]


# ---- removing a language frees its Hugging Face files (hub/blobs is one store all repos link into)

@pytest.fixture
def hub(tmp_path, monkeypatch):
    """An empty Hugging Face cache, and add(repo, name, content) laying a file out in it as a real download does."""
    from huggingface_hub.utils import _shared_blobs as store

    cache = tmp_path / "hub"
    cache.mkdir()
    monkeypatch.setattr("huggingface_hub.constants.HF_HUB_CACHE", str(cache))
    for name, folder in (("PIPER_DIR", "piper"), ("G2PW_DIR", "piper/g2pW"), ("LIBS_DIR", "libs")):
        monkeypatch.setattr(pk, name, tmp_path / folder)
    monkeypatch.setattr(pk.wolof_asr, "MODELS_DIR", tmp_path / "models")

    def installed(repo, only=()):
        files = [f for f in (pk._hf_dir(repo) / "snapshots").glob("*/*") if f.exists()]
        return bool(files) and set(only) <= {f.name for f in files}
    monkeypatch.setattr(pk, "_hf_cached", installed)

    def add(repo, name, content):
        folder, sha = pk._hf_dir(repo), hashlib.sha256(content).hexdigest()
        blob, link = folder / "blobs" / f"etag-{sha}", folder / "snapshots" / ("c" * 40) / name
        for d in (blob.parent, link.parent, folder / "refs"):
            d.mkdir(parents=True, exist_ok=True)
        (folder / "refs" / "main").write_text("c" * 40)
        how = {"blob_path": str(blob), "xet_hash": sha, "cache_dir": cache, "expected_size": len(content)}
        if not store.try_link_from_shared_store(**how):
            blob.write_bytes(content)
            assert store.publish_blob_to_shared_store(**how)
        link.symlink_to(Path("../../blobs") / blob.name)
        return store.shared_blob_path(cache, sha)
    return add


def _packs(**repos):
    packs = pk.Packages("org/speech")
    packs.items = {c: pk.Package(c, c, 1, hf_repos=r, state="ready") for c, r in repos.items()}
    return packs


def _listing(repo, commit="c" * 40, ref="main", **etags):
    """The file list and ref snapshot_download saves in a repo before it downloads anything: file name -> etag."""
    from huggingface_hub._tree_cache import TreeCacheEntry, write_tree_cache

    write_tree_cache(str(pk._hf_dir(repo)), commit, {n: TreeCacheEntry(1, "git-sha", e, 1) for n, e in etags.items()})
    (pk._hf_dir(repo) / "refs" / ref).parent.mkdir(parents=True, exist_ok=True)
    (pk._hf_dir(repo) / "refs" / ref).write_text(commit)


def _half(repo, etag="etag-big", tag="0123abcd"):
    half = pk._hf_dir(repo) / "blobs" / f"{etag}.{tag}.incomplete"
    half.parent.mkdir(parents=True, exist_ok=True)
    half.write_bytes(b"half")
    return half


async def test_removal_frees_the_file_in_the_shared_store(hub):
    ours, foreign = hub("org/voice", "model", b"voice"), hub("other/app", "model", b"not ours")
    await _packs(wo=("org/voice",)).remove("wo")
    assert not ours.exists() and not pk._hf_dir("org/voice").exists()
    assert foreign.read_bytes() == b"not ours"


async def test_a_file_or_repo_another_package_uses_survives(hub):
    same = hub("org/voice", "model", b"same bytes")
    assert hub("org/voice2", "model", b"same bytes") == same
    vocoder = hub("org/vocoder", "model", b"vocoder")
    packs = _packs(wo=("org/voice", "org/vocoder"), xx=("org/voice2", "org/vocoder"))
    await packs.remove("wo")
    assert same.read_bytes() == b"same bytes" and vocoder.read_bytes() == b"vocoder"
    assert (pk._hf_dir("org/voice2") / "snapshots" / ("c" * 40) / "model").read_bytes() == b"same bytes"
    assert [p["state"] for p in await packs.status(["wo", "xx"])][1:] == ["missing", "ready"]
    await packs.remove("xx")
    assert not same.exists() and not vocoder.exists()


async def test_files_another_program_added_to_a_repo_survive(hub):
    vocab, weights = hub("org/bert", "vocab.txt", b"vocab"), hub("org/bert", "weights", b"weights")
    packs = _packs(zh=("org/bert",))
    packs.items["zh"].hf_only = ("vocab.txt",)
    await packs.remove("zh")
    assert not vocab.exists() and weights.read_bytes() == b"weights"
    assert (await packs.status(["zh"]))[1]["state"] == "missing"


async def test_half_files_go_unless_their_download_is_running(hub):
    from huggingface_hub.utils import WeakFileLock

    hub("org/voice", "model", b"voice")
    dead, running, old_style = _half("org/voice"), _half("org/voice", "etag-two"), pk._hf_dir("org/voice") / "blobs" / "e.incomplete"
    old_style.write_bytes(b"resumable by an older huggingface_hub: not ours to judge")
    _listing("org/voice", model="etag-big", vocoder="etag-two", extra="e")
    packs = _packs(wo=("org/voice",))
    packs.items["wo"].state = "unknown"
    locks = pk._hf_dir("org/voice").parent / ".locks" / pk._hf_dir("org/voice").name
    with WeakFileLock(locks / "etag-two.lock"):
        assert (await packs.status(["wo"]))[1]["state"] == "ready"
        assert not dead.exists() and running.exists() and old_style.exists()
        with pytest.raises(ValueError, match="still downloading"):
            await packs.remove("wo")
        assert running.exists() and (await packs.status(["wo"]))[1]["state"] == "ready"
    await packs.remove("wo")
    assert not running.exists() and not pk._hf_dir("org/voice").exists()


async def test_removal_keeps_the_half_file_of_another_packages_download(hub):
    from huggingface_hub.utils import WeakFileLock

    voice = hub("org/voice", "model", b"voice")
    half = _half("org/vocoder")
    _listing("org/vocoder", model="etag-big")
    packs = _packs(wo=("org/voice", "org/vocoder"), xx=("org/vocoder",))
    packs.items["xx"].state = "downloading"
    folder = pk._hf_dir("org/vocoder")
    with WeakFileLock(folder.parent / ".locks" / folder.name / "etag-big.lock"):
        await packs.remove("wo")
    assert half.exists() and not voice.exists()


async def test_a_finished_download_clears_what_a_killed_one_left(hub, monkeypatch):
    dead = _half("org/voice")
    _listing("org/voice", model="etag-big")
    monkeypatch.setattr("huggingface_hub.snapshot_download", lambda repo, **kw: hub(repo, "model", b"voice"))
    packs = _packs(wo=("org/voice",))
    await packs._download(packs.items["wo"])
    assert packs.items["wo"].state == "ready" and not dead.exists()


@pytest.mark.parametrize("cut_short", [False, True])
@pytest.mark.parametrize("running", [False, True])
async def test_another_programs_half_file_in_a_shared_repo_survives(hub, running, cut_short):
    from contextlib import nullcontext

    from huggingface_hub.utils import WeakFileLock

    vocab = hub("org/bert", "vocab.txt", b"vocab")
    _listing("org/bert", **{"vocab.txt": "etag-vocab", "weights": "etag-weights"})
    ours, weights, unknown = _half("org/bert", "etag-vocab"), _half("org/bert", "etag-weights"), _half("org/bert", "etag-unknown")
    folder = pk._hf_dir("org/bert")
    if cut_short:   # their download moved main to a newer version, none of it finished: whose the rest is, is unknown
        (folder / "refs" / "main").write_text("d" * 40)
    packs = _packs(zh=("org/bert",))
    packs.items["zh"].hf_only, packs.items["zh"].state = ("vocab.txt",), "unknown"
    with WeakFileLock(folder.parent / ".locks" / folder.name / "etag-weights.lock") if running else nullcontext():
        assert (await packs.status(["zh"]))[1]["state"] == "ready"
        assert ours.exists() == cut_short and weights.exists() and unknown.exists()
        await packs.remove("zh")
    assert vocab.exists() == cut_short and weights.read_bytes() == b"half" and unknown.exists()


@pytest.mark.parametrize("finished", [False, True])
async def test_another_programs_version_of_a_repo_we_use_whole_survives(hub, finished):
    voice = hub("org/voice", "model", b"voice")
    _listing("org/voice", model="etag-big")
    _listing("org/voice", commit="d" * 40, ref="refs/pr/1", model="etag-big", weights="etag-weights")
    ours, theirs = _half("org/voice"), _half("org/voice", "etag-weights")
    if finished:
        blob = theirs.with_name("etag-weights")
        theirs.rename(blob)
        theirs = pk._hf_dir("org/voice") / "snapshots" / ("d" * 40) / "weights"
        theirs.parent.mkdir()
        theirs.symlink_to(blob)
    packs = _packs(wo=("org/voice",))
    packs.items["wo"].state = "unknown"
    assert (await packs.status(["wo"]))[1]["state"] == "ready"
    assert not ours.exists() and theirs.exists()
    await packs.remove("wo")
    assert not voice.exists() and theirs.read_bytes() == b"half"


async def test_the_file_list_is_saved_again_after_a_removal(hub):
    from huggingface_hub._tree_cache import read_tree_cache

    hub("org/voice", "model", b"voice")
    _listing("org/voice", model="etag-big")
    await _packs(wo=("org/voice",)).remove("wo")
    assert read_tree_cache(str(pk._hf_dir("org/voice")), "c" * 40) is None   # so snapshot_download fetches and saves it


def test_a_models_count_stays_up_once_its_archive_is_unpacked_and_deleted(hub):
    model = {"id": "wolof-asr-x", "url": "", "sha256": "", "size": 5}
    p = pk.Package("speech-wo", "Wolof", 1, model=model, state="downloading")
    archive = pk.wolof_asr.MODELS_DIR / "wolof-asr-x.tar.gz"
    archive.parent.mkdir()
    archive.write_bytes(b"12345")
    assert pk.Packages._done_bytes(p) == 5
    (archive.parent / "wolof-asr-x").mkdir()
    (archive.parent / "wolof-asr-x" / "config.json").write_text("{}")
    archive.unlink()
    assert pk.Packages._done_bytes(p) == 5   # not back to 0 just before it is ready


# ---- what the app's Remove box says a removal frees

async def test_the_reported_space_leaves_out_what_another_package_still_uses(hub, libs, tmp_path):
    manifest, _ = libs
    folder = pk.LIBS_DIR / manifest["id"]
    folder.mkdir(parents=True)
    (folder / "torch.bin").write_bytes(b"x" * 5_000_000)
    hub("org/voice", "model", b"a" * 3_000_000)
    hub("org/bert", "vocab.txt", b"b" * 1_000_000)
    hub("org/bert", "weights", b"another program's" * 100_000)
    packs = _packs(wo=("org/voice",), zh=("org/bert",))
    packs.items["zh"].hf_only = ("vocab.txt",)
    for p in packs.items.values():
        p.libs = manifest

    def disk():
        return sum(f.stat().st_size for f in tmp_path.rglob("*") if f.is_file() and not f.is_symlink())

    async def frees():
        return {p["id"]: p["frees_mb"] for p in await packs.status(["wo", "zh"])}

    assert await frees() == {"speech": None, "wo": 3.0, "zh": 1.0}   # both installed: the libraries stay
    before = disk()
    await packs.remove("wo")
    assert before - disk() == pytest.approx(3_000_000, abs=1000)
    assert await frees() == {"speech": None, "wo": None, "zh": 6.0}   # the last one takes them along
    before = disk()
    await packs.remove("zh")
    assert before - disk() == pytest.approx(6_000_000, abs=1000)
    assert not folder.exists()


async def test_the_reported_space_leaves_out_a_stored_file_another_repo_links(hub):
    hub("org/voice", "model", b"a" * 3_000_000)
    hub("org/voice", "own", b"b" * 1_000_000)
    hub("other/app", "model", b"a" * 3_000_000)
    assert (await _packs(wo=("org/voice",)).status(["wo"]))[1]["frees_mb"] == 1.0
