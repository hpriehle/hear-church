"""The Hear Church Mac app's engine: direct API translator, env overrides, files outside the code folder."""
import asyncio
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from anthropic.types.beta import BetaMessage

from app.config import TranslateCfg
from app.translate.api_session import ApiSession, cost_usd, model_id
from app.translate.claude_session import Usage
from app.translate.router import Translator


def _reply(text: str, stop: str = "end_turn") -> BetaMessage:
    return BetaMessage.model_validate({
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "content": [{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": text}],
        "stop_reason": stop, "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 1000,
                  "cache_creation_input_tokens": 20},
    })


class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        self.calls.append({**kw, "messages": [dict(m) for m in kw["messages"]]})
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


async def test_api_session_keeps_an_append_only_cached_conversation():
    client = FakeClient([_reply("Bonjour."), _reply("Merci.")])
    s = ApiSession("SYSTEM", "opus", "low", client=client)
    await s.start()
    assert await s.ask("Hello.") == "Bonjour."
    assert await s.ask("Thank you.") == "Merci."
    first, second = client.calls
    assert first["model"] == "claude-opus-5-5" and first["system"] == "SYSTEM"
    assert first["output_config"] == {"effort": "low"} and first["cache_control"] == {"type": "ephemeral"}
    assert first["fallbacks"] == "default" and first["betas"] == ["server-side-fallback-2026-07-01"]
    # The second request repeats the first exchange unchanged, thinking block included.
    assert [m["role"] for m in second["messages"]] == ["user", "assistant", "user"]
    assert second["messages"][1]["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig"}
    assert s.usage.turns == 2 and s.usage.cache_read == 2000 and not s.busy
    assert s.usage.cost_usd == pytest.approx(2 * (10 * 4 + 5 * 20 + 1000 * 0.2 + 20 * 5) / 1e6)


async def test_api_session_drops_an_unanswered_sentence_and_reports_refusals():
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    client = FakeClient([anthropic.APIConnectionError(request=req), _reply("", stop="refusal")])
    s = ApiSession("SYSTEM", "sonnet", "", client=client)
    await s.start()
    with pytest.raises(RuntimeError, match="cannot reach the translation service"):
        await s.ask("Hello.")
    assert s.messages == [] and s.alive and not s.busy
    with pytest.raises(RuntimeError, match="declined"):
        await s.ask("Hello again.")
    assert client.calls[1]["model"] == "claude-sonnet-5-5" and client.calls[1]["output_config"] is anthropic.omit


async def test_api_session_needs_a_key(monkeypatch, tmp_path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("app.config.SECRETS_PATH", tmp_path / "none.env")
    monkeypatch.setattr("app.config.load_secrets", lambda path=None: {})
    with pytest.raises(RuntimeError, match="no API key"):
        await ApiSession("S", "opus", "low").start()


def test_model_ids_and_prices():
    assert model_id("opus") == "claude-opus-5-5" and model_id("claude-x") == "claude-x"
    assert cost_usd("claude-haiku-5-5", Usage(input=1_000_000)) == pytest.approx(0.10)


def test_router_uses_the_api_without_the_claude_cli(monkeypatch, tmp_path):
    monkeypatch.setattr("app.translate.router.claude_binary", lambda: None)
    t = Translator(TranslateCfg(mode="claude", backend="api"), {}, tmp_path)
    assert t.has_claude and t.status()["claude"]["state"] != "missing"
    assert not Translator(TranslateCfg(mode="claude"), {}, tmp_path).has_claude


def test_cli_appearing_later_turns_claude_on(monkeypatch, tmp_path):
    """Subscription token in the Mac app: Claude Code may be installed after the translator was made."""
    found = {"bin": None}
    monkeypatch.setattr("app.translate.router.claude_binary", lambda: found["bin"])
    t = Translator(TranslateCfg(mode="claude", backend="cli"), {}, tmp_path)
    assert not t.has_claude
    found["bin"] = "/usr/local/bin/claude"
    assert t.has_claude


def test_subscription_token_from_the_app_counts_as_token(monkeypatch, tmp_path):
    from app.config import claude_access

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-" + "x" * 40)
    assert claude_access(tmp_path / "none.env") == "token"


def test_env_overrides_win(monkeypatch):
    from app import config

    monkeypatch.setenv("HEARCHURCH_HUB_URL", "wss://hearchurch.com/ws/engine")
    monkeypatch.setenv("HEARCHURCH_DEVICE_TOKEN", "dev-123")
    monkeypatch.setenv("HEARCHURCH_LISTENER_URL", "https://hearchurch.com/c/maple-ward")
    s = config.load_settings()
    assert s.engine.hub_url == "wss://hearchurch.com/ws/engine" and s.engine.device_token == "dev-123"
    assert s.server.public_url == "https://hearchurch.com/c/maple-ward"


def test_home_keeps_writable_files_outside_the_code(tmp_path):
    """With HEARCHURCH_HOME, settings/logs/voices go there and the glossaries are copied there once."""
    code = ("import json; from app import config, languages; "
            "print(json.dumps([str(config.OVERRIDES_PATH), str(config.LOG_DIR), str(config.PIPER_DIR), "
            "str(languages.LANGUAGES['wo'].glossary_file), str(config.MODELS_DIR)]))")
    root = Path(__file__).resolve().parent.parent
    out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, check=True,
                         env={"HEARCHURCH_HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}).stdout
    import json

    overrides, logs, piper, wo_glossary, models = json.loads(out)
    assert overrides.startswith(str(tmp_path)) and logs.startswith(str(tmp_path)) and piper.startswith(str(tmp_path))
    assert Path(wo_glossary) == tmp_path / "glossary.wo.json" and (tmp_path / "glossary.json").exists()
    assert models == str(root / "models")


def test_app_flag_is_parsed():
    root = Path(__file__).resolve().parent.parent
    out = subprocess.run([sys.executable, "-m", "app", "--help"], cwd=root, capture_output=True, text=True).stdout
    assert "--app" in out


async def test_packages_follow_the_languages(monkeypatch, tmp_path):
    from app import packages

    monkeypatch.setattr("app.wolof_voice.onnx_voice", lambda: False)   # the Mac's torch voice, on any test machine

    monkeypatch.setattr(packages, "PIPER_DIR", tmp_path)
    monkeypatch.setattr(packages, "_hf_cached", lambda repo, only=(): repo != "bilalfaye/speecht5_tts-wolof")
    fetched = []

    async def fake_fetch(url, dest):
        fetched.append(url)
        dest.write_text("x")

    monkeypatch.setattr(packages, "_fetch", fake_fetch)
    monkeypatch.setattr("huggingface_hub.snapshot_download", lambda repo, **kw: (_ for _ in ()).throw(OSError("offline")))
    p = packages.Packages()
    ready = []
    p.on_ready = lambda: ready.append(1)
    st = {x["id"]: x for x in await p.status(["fr", "wo", "xx"])}
    assert {k: v["state"] for k, v in st.items()} == {"speech": "ready", "fr": "missing", "wo": "missing"}
    assert st["speech"]["done_mb"] == st["speech"]["size_mb"] == 1615 and st["fr"]["done_mb"] == 0
    p.download_missing(["fr", "wo"])
    await asyncio.gather(*(x.task for x in p.items.values() if x.task))
    st = {x["id"]: (x["state"], x["error"]) for x in await p.status(["fr", "wo"])}
    assert st["fr"] == ("ready", "") and st["wo"] == ("failed", "offline") and len(fetched) == 4 and ready == [1]
    assert [x["id"] for x in await p.status(["fr"])] == ["speech", "fr"]


async def test_download_progress_counts_bytes_as_they_arrive(tmp_path, monkeypatch):
    """hf-xet keeps what it receives in memory and writes it late, and finished files sit in a store shared by all
    repos: the count follows the bytes received, on top of the files that were already complete."""
    from app import packages

    monkeypatch.setattr("huggingface_hub.constants.HF_HUB_CACHE", str(tmp_path))
    monkeypatch.setattr(packages, "_hf_cached", lambda repo, only=(): False)
    repo = packages._hf_dir("org/speech")
    for d in (repo / "blobs", repo / "snapshots" / "rev", tmp_path / "blobs"):
        d.mkdir(parents=True)
    (tmp_path / "blobs" / "store").write_bytes(b"x" * 2_000_000)                # complete, in the shared store
    (repo / "blobs" / "etag").symlink_to(tmp_path / "blobs" / "store")
    (repo / "snapshots" / "rev" / "vocab").symlink_to(repo / "blobs" / "etag")
    (repo / "blobs" / "big.1234.incomplete").write_bytes(b"x" * 5_000_000)      # cut short earlier: starts over
    bars, step, go_on = {}, asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def fake_snapshot(repo, tqdm_class=None, **kw):
        if tqdm_class:
            bars[repo] = [tqdm_class(total=0, unit="B", disable=True) for _ in range(2)]
            tqdm_class(total=4, disable=True).update(1)                         # counts files, not bytes
        if len(bars) == 2 or not tqdm_class:
            loop.call_soon_threadsafe(step.set)
        assert go_on.wait(10)

    monkeypatch.setattr("huggingface_hub.snapshot_download", fake_snapshot)
    p = packages.Packages("org/speech")
    p.items = {c: packages.Package(c, c, size_mb=100, state="missing", hf_repos=(r,))
               for c, r in (("speech", "org/speech"), ("fr", "org/other"))}

    async def done():
        return [x["done_mb"] for x in await p.status(["fr"])]

    p.download_missing(["fr"])
    try:
        await asyncio.wait_for(step.wait(), 10)
        assert await done() == [2.0, 0.0]
        received, written = bars["org/speech"]
        received.update(30_000_000)
        assert await done() == [32.0, 0.0]                                      # nothing written yet
        written.update(20_000_000)
        bars["org/other"][0].update(7_000_000)
        assert await done() == [32.0, 7.0]                                      # each counts its own bytes, once
        received.update(500_000_000)
        assert await done() == [99.0, 7.0]                                      # never 100% before it is ready
    finally:
        go_on.set()
    await asyncio.gather(*(x.task for x in p.items.values()))
    assert [x.state for x in p.items.values()] == ["ready", "ready"]


async def test_a_retried_download_does_not_show_the_failed_attempts_bytes(tmp_path, monkeypatch):
    from app import packages

    monkeypatch.setattr("huggingface_hub.constants.HF_HUB_CACHE", str(tmp_path))
    monkeypatch.setattr(packages, "_hf_cached", lambda repo, only=(): False)
    attempts, go_on = [], threading.Event()

    def fake_snapshot(repo, tqdm_class, **kw):
        bar = tqdm_class(total=0, unit="B", disable=True)
        attempts.append(bar)
        if len(attempts) == 1:
            bar.update(600_000_000)
            raise OSError("line cut")
        bar.update(5_000_000)
        assert go_on.wait(10)

    monkeypatch.setattr("huggingface_hub.snapshot_download", fake_snapshot)
    p = packages.Packages("org/speech")
    speech = p.wanted([])[0]
    await p.status([])
    p.download_missing([])
    await speech.task
    assert (await p.status([]))[0]["state"] == "failed"
    p.download_missing([])
    assert p._done_bytes(speech) == 0                                           # before the new task has run at all
    try:
        async with asyncio.timeout(10):
            while len(attempts) < 2 or not (await p.status([]))[0]["done_mb"]:
                await asyncio.sleep(0.01)
        assert (await p.status([]))[0]["done_mb"] == 5.0
    finally:
        go_on.set()
    await speech.task


async def test_a_failed_download_ends_its_leftover_streams_unless_another_is_running(tmp_path, monkeypatch):
    from app import packages

    monkeypatch.setattr("huggingface_hub.constants.HF_HUB_CACHE", str(tmp_path))
    aborts = []
    monkeypatch.setattr("huggingface_hub.utils._xet.abort_xet_session", lambda: aborts.append(1))
    monkeypatch.setattr("huggingface_hub.snapshot_download", lambda repo, **kw: (_ for _ in ()).throw(OSError("line cut")))
    p = packages.Packages("org/speech")
    speech = p.wanted([])[0]
    other = p.items["wo"] = packages.Package("wo", "wo", size_mb=100, state="downloading", hf_repos=("org/voice",))
    await p._download(speech)
    assert speech.state == "failed" and not aborts
    other.state = "failed"
    await p._download(speech)
    assert speech.state == "failed" and aborts == [1]


def test_local_sharing_lets_in_only_this_meetings_key(monkeypatch):
    from fastapi.testclient import TestClient

    from app import main
    from app.config import Settings

    s = Settings()
    s.server.sharing = "local"
    monkeypatch.setattr(main.S, "settings", s, raising=False)
    monkeypatch.setattr(main.S, "app_mode", True)
    monkeypatch.setattr(main.S, "local_addrs", {"127.0.0.1"}, raising=False)
    monkeypatch.setattr(main.S, "listen_key", "k3y")
    lan = "192.168.1.20"
    assert main._may_listen("127.0.0.1", {}, {})                      # this Mac
    assert not main._may_listen("127.0.0.1", {"cf-ray": "x"}, {})     # relayed: not this Mac
    assert not main._may_listen(lan, {}, {})
    assert not main._may_listen(lan, {}, {"hc_listen": "old"})
    assert main._may_listen(lan, {}, {"hc_listen": "k3y"})
    assert main.listener_url().endswith("/s/k3y")

    c = TestClient(main.app)   # its client address ("testclient") counts as another device on the Wi-Fi
    assert c.get("/s/nope", follow_redirects=False).status_code == 403
    r = c.get("/s/k3y", follow_redirects=False)
    assert r.status_code == 303 and r.cookies.get("hc_listen") == "k3y"
    assert c.get("/static/listener/listener.js").status_code == 200
    for path in ("/operator", "/api/state", "/api/hc/signup", "/admin", "/static/operator/operator.js"):
        assert c.get(path).status_code == 403, path

    s.server.sharing = "cloud"    # on hearchurch.com instead: nobody on the Wi-Fi gets in
    assert not main._may_listen(lan, {}, {"hc_listen": "k3y"})
    main.new_listen_key()
    assert main.S.listen_key != "k3y"


async def test_api_session_forgets_a_reply_with_markup():
    client = FakeClient([_reply("Bonjour."), _reply("antml:reasoning_effort>5"), _reply("Merci.")])
    s = ApiSession("SYSTEM", "sonnet", "", client=client)
    await s.start()
    assert await s.ask("Hello.") == "Bonjour."
    await s.ask("Last days.")               # the router's clean_output drops it; the context must not keep it
    assert [m["role"] for m in s.messages] == ["user", "assistant"]
    assert await s.ask("Thank you.") == "Merci."
    assert "antml" not in str(client.calls[2]["messages"])



def _meeting_engine(monkeypatch, settings):
    """main with a pipeline of fake channels, nothing written to disk."""
    from app import main
    from app.pipeline import Pipeline

    pipe = Pipeline.__new__(Pipeline)
    pipe.settings, pipe.channels, pipe.source, pipe.glossaries = settings, {}, "", {}
    sent: dict[str, list] = {}
    reloaded: list = []

    def chan(code):
        sent[code] = []
        return SimpleNamespace(code=code, on=code in settings.meeting.targets, lang=SimpleNamespace(name=code),
                               activate=lambda: None,
                               hub=SimpleNamespace(publish=lambda m, remember=False, c=code: sent[c].append(m)))
    pipe.channels = {c: chan(c) for c in ("fr", "wo", "en", "lv", "ru")}
    pipe.apply_settings = lambda st, g: reloaded.append(list(st.meeting.speakers))
    saved: dict = {}
    monkeypatch.setattr(main.S, "pipeline", pipe, raising=False)
    monkeypatch.setattr(main.S, "settings", settings, raising=False)
    monkeypatch.setattr(main.S, "glossaries", {}, raising=False)
    monkeypatch.setattr(main.S, "operator", SimpleNamespace(publish=lambda m: None), raising=False)
    monkeypatch.setattr(main.S, "engine_hub", SimpleNamespace(set_languages=lambda c: None), raising=False)
    monkeypatch.setattr(main, "full_status", lambda: {})
    monkeypatch.setattr(main, "save_override", lambda k, v: saved.__setitem__(k, v))
    return main, pipe, sent, saved, reloaded


def test_speaker_language_switch_legacy(monkeypatch):
    """Older settings / the 0.2 Mac app: English follows the speaker; the speaker's own language now passes the
    original through instead of pausing."""
    from app.config import Settings

    main, pipe, sent, saved, reloaded = _meeting_engine(monkeypatch, Settings(languages=["fr", "wo"]))
    assert list(pipe.translating()) == ["fr", "wo"] and main.S.settings.meeting.auto_en

    main.set_speaker("fr")
    assert pipe.channels["en"].on and list(pipe.translating()) == ["fr", "wo", "en"]
    assert main.S.settings.meeting.speakers == ["fr"] and main.S.settings.stt.language == "fr"
    assert saved["meeting"]["targets"] == ["fr", "wo", "en"] and saved["languages"] == ["fr", "wo"]
    msg = next(m for m in sent["fr"] if m.get("type") == "speaker")
    assert msg["passthrough"] and msg["speakers"] == ["fr"]
    assert reloaded == [["fr"]]   # interpreters learn the new source

    main.set_languages(["wo"], persist=False)          # the legacy switches leave English alone
    assert pipe.channels["en"].on and not pipe.channels["fr"].on

    main.set_speaker("en")
    assert not pipe.channels["en"].on and main.S.settings.meeting.targets == ["fr", "wo"]


def test_meeting_sets_several_speakers_and_targets(monkeypatch):
    """The new way: speakers and targets set explicitly; English is a target like any other, kept as chosen."""
    from fastapi import HTTPException

    from app.config import Settings

    main, pipe, sent, saved, _ = _meeting_engine(monkeypatch, Settings(languages=["fr"]))
    monkeypatch.setattr(main, "require_speaker", lambda r: "operator")
    monkeypatch.setattr(main, "_public_settings", lambda: {})

    class Req:
        def __init__(self, body):
            self.body = body

        async def json(self):
            return self.body

    out = asyncio.run(main.api_settings(Req({"meeting": {"speakers": ["ru", "lv"], "targets": ["en", "lv"]}})))
    assert out["ok"]
    m = main.S.settings.meeting
    assert (m.speakers, m.targets, m.auto_en) == (["ru", "lv"], ["en", "lv"], False)
    assert [c for c, ch in pipe.channels.items() if ch.on] == ["en", "lv"]
    assert saved["meeting"] == {"speakers": ["ru", "lv"], "targets": ["en", "lv"], "auto_en": False}
    assert main.legacy_speaker() == "ru"   # old hubs pause nobody who gets the Latvian original
    main.set_speaker("en")                 # auto_en is off: English stays a target with an English speaker
    assert main.S.settings.meeting.targets == ["en", "lv"]
    for bad in ({"speakers": []}, {"targets": ["xx"]}, {"speakers": ["xx"]}):
        with pytest.raises(HTTPException):
            asyncio.run(main.api_settings(Req({"meeting": bad})))
    assert main.S.settings.meeting.targets == ["en", "lv"]
