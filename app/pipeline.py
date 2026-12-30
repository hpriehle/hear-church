"""Orchestrates: capture → VAD chunks → speech-to-text (once) → one Channel per translation language.

Speech recognition finds each chunk's language among the meeting's speaker languages (its source). Every
translation language that is switched on gets every chunk: translated, or passed through when the chunk is
already in that language. Each Channel (see channel.py) translates, voices and streams its language on its own,
in order.
A chunk's record is complete when every language has finished with it (aired, dropped, skipped…).
"""
from __future__ import annotations

import asyncio
import logging
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from .languages import glossary_for
from .profanity import censor
from .scripture import SOURCES, Library, RefDetector, ScriptureFeed, bible_for, install
from .audio_in import CaptureWorker, FileSource, MicSource, Source
from .backlog import BacklogPolicy
from .channel import MAX_HELD_S, Channel
from .chunker import Chunk, Chunker, SileroVad
from .config import HOME, LOG_DIR, Settings, tts_for
from .metrics import ChunkRecord, LangResult, MetricsLog, live_stats
from .languages import SPEAKER_LANGUAGES
from .stt import AutoLanguage, SttResult, Transcriber, build_prompt, resolve_engine
from . import wolof_asr
from .translate.prompts import whisper_hints

log = logging.getLogger("pipeline")

TOO_QUIET = ("The microphone hears the speaker too quietly. Move the Mac closer or turn up Input volume in "
             "Sound settings.")


class Pipeline:
    live = None                    # Live English: (LiveSender, mDNS closer) while it sends the room audio
    _live_lock = threading.Lock()

    def __init__(self, settings: Settings, glossaries: dict[str, dict[str, Any]], operator, stt: Transcriber):
        self.settings = settings
        self.glossaries = glossaries
        self.operator = operator
        self.stt = stt
        self.channels: dict[str, Channel] = {}
        self.hints = self._hints()
        self.vad = SileroVad()

        self.chunk_q: asyncio.Queue[Chunk] = asyncio.Queue()
        self.records: dict[int, ChunkRecord] = {}
        self.stt_exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="stt")
        self.stt_ready = asyncio.Event()
        self._stt_ready_at = 0.0        # monotonic: when speech recognition finished loading (see stt_held)
        self.stt_loading = False
        self.loop: asyncio.AbstractEventLoop | None = None

        self.worker: CaptureWorker | None = None
        self.running = False
        self.capturing = False
        self.source_label = ""
        self.started_at = 0.0
        self.level_db = -90.0
        self.metrics: MetricsLog | None = None
        self.prev_en = ""               # the last recognised text (any language), for Whisper's prompt
        self.prev_lang = ""             # its language
        self.source = ""                # the language of the last recognised chunk ("" before the first)
        self._seq = 0
        self.session_id: str | None = None  # one per run; listeners only ever see the current one
        # The current (or last) meeting's id: kept after it ends, so the operator's transcript can tell its lines
        # from an earlier meeting's. Every chunk carries the id of the meeting it was heard in.
        self.meeting_id = ""
        self._stats_cache: tuple[int, dict[str, Any]] | None = None
        self._tasks: list[asyncio.Task] = []
        self.last_error = ""
        self.last_report: Path | None = None
        self._caff = None
        self._usage_at_start: dict[str, dict[str, float]] = {}
        self.on_drained: Callable[[], None] | None = None
        # called with (seq, seconds of speech, languages it is translated into) for every chunk Whisper heard words
        # in: the Hear Church meter (engine.PublishClient). A tap must be quick and never raise into the meeting.
        self.speech_taps: list[Callable[[int, float, list[str]], None]] = []
        self.library = Library(HOME / "scripture")   # published scripture wording (see scripture.py)
        self.refs = RefDetector(settings.scripture.max_verses)
        self._installing: dict[str, asyncio.Task] = {}
        self.health = None              # health.HealthCollector: counters for the hub's meeting health reports
        self.stt_skipped = 0            # chunks skipped because CPU speech recognition fell behind
        self._behind_logged = -1e9
        self._stepped_announced = ""
        # Each chunk's language is detected among all languages; one spoken that isn't a speaker language is
        # recognised as itself (never forced into one: that would be Whisper's free translation) and, once it is
        # heard for sure, added to the meeting's speaker languages by `on_new_speaker` (main.auto_add_speaker).
        # Wolof can't be heard by the detector: never added, and a meeting with Wolof routes by wolof_asr.route.
        self.autolang = AutoLanguage(set(SPEAKER_LANGUAGES) - wolof_asr.UNDETECTABLE)
        self.on_new_speaker: Callable[[str], None] | None = None
        # Wolof speech recognition (its own model, see wolof_asr.py), loaded while Wolof is a speaker language.
        self.wolof = wolof_asr.WolofRecogniser(stt.engine)
        self._wolof_missing_told = False

    def add_channel(self, ch: Channel) -> None:
        self.channels[ch.code] = ch
        self._setup_scripture()

    def _setup_scripture(self) -> None:
        """Give each language its scripture files, downloading its Bible (about 1.5 MB) the first time."""
        cfg = self.settings.scripture
        self.refs.max_verses = cfg.max_verses
        self.library.forget()
        for code, ch in self.channels.items():
            ch.scripture.clear()
            bible = bible_for(code, cfg.bibles)
            on = cfg.enabled and bool(self.library.files(code, bible))
            ch.scripture = ScriptureFeed(self.library if on else None, code, bible, cfg.window_s)
            if cfg.enabled and bible and not (self.library.folder / f"{code}.{bible}.txt.gz").exists():
                self._install_bible(code, bible)

    def _install_bible(self, code: str, bible: str) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return   # not running yet (tests, setup): the next settings change tries again
        if code in self._installing and not self._installing[code].done():
            return

        async def run() -> None:
            try:
                await install(code, bible, self.library.folder)
                self._setup_scripture()
            except Exception as e:
                log.warning("couldn't download %s for %s: %s", SOURCES[bible].title, code, e)
        self._installing[code] = asyncio.create_task(run())

    @property
    def on_channels(self) -> dict[str, Channel]:
        """The languages being translated right now (each can be switched off live)."""
        return {c: ch for c, ch in self.channels.items() if ch.on}

    @property
    def speakers(self) -> list[str]:
        """The meeting's speaker languages: each chunk is recognised as one of these."""
        return list(self.settings.meeting.speakers)

    @property
    def speaker(self) -> str:
        """The language being spoken now: the last chunk's, or the first speaker language before any speech."""
        return self.source if self.source in self.speakers else self.speakers[0]

    def translating(self) -> dict[str, "Channel"]:
        """The channels that get each chunk: every translation language switched on (the chunk's own language
        passes it through)."""
        return self.on_channels

    def glossary(self, code: str) -> dict[str, Any]:
        return glossary_for(code, self.speakers, self.glossaries, self.settings.church)

    def _recognise(self, audio, prev_src: str):
        """Speech-recognition thread: the chunk's language (the speaker languages are a prior, see AutoLanguage),
        then its words.

        With Wolof among the speaker languages (docs/wolof-speaker.md), Whisper's detector, which can't hear Wolof,
        only picks out the other speaker languages when it is sure (wolof_asr.route); the rest is Wolof, heard by
        the Wolof model. Nothing is added to the speaker languages automatically then: a Wolof chunk the detector
        takes for French or Javanese twice in a row must not turn the meeting's Wolof into Whisper's French."""
        speakers = self.speakers
        if wolof_asr.WOLOF in speakers:
            others = [c for c in speakers if c not in wolof_asr.UNDETECTABLE]
            lang, detected = wolof_asr.route(self.stt.language_probs(audio) if others else {}, speakers, prev_src)
            add = ""
        else:
            d = self.autolang.decide(self.stt.language_probs(audio), speakers, prev_src)
            lang, detected, add = d.language, d.detected, d.add
        if lang == wolof_asr.WOLOF:
            res = self._recognise_wolof(audio)
        else:
            prompt = build_prompt(self.hints, self.prev_en if self.prev_lang == lang else "", lang)
            res = self.stt.transcribe(audio, prompt, lang)
        res.detected, res.add = detected, add
        return res

    def _recognise_wolof(self, audio) -> SttResult:
        """A Wolof chunk: the Wolof model, with Whisper's checks for empty, non-speech and repeated output."""
        try:
            return self.stt.transcribe(audio, "", wolof_asr.WOLOF, raw=self.wolof.transcribe)
        except wolof_asr.ModelMissing:
            if not self._wolof_missing_told:
                self._wolof_missing_told = True
                self._tell("warning", "Wolof speech recognition is still downloading: Wolof speech is skipped until "
                                      "it's ready.")
            return SttResult(text="", ms=0.0, language=wolof_asr.WOLOF, dropped_reason="no Wolof model")

    def _tell(self, level: str, text: str) -> None:
        """A line in the operator's log, from any thread."""
        msg = {"type": "log", "level": level, "text": text}
        if self.loop and self.loop.is_running():
            self.loop.call_soon_threadsafe(self.operator.publish, msg)
        else:
            self.operator.publish(msg)

    def sync_wolof(self) -> None:
        """Load the Wolof model while Wolof is a speaker language (and it's downloaded), free it when it no longer
        is. On the speech-recognition thread, so a load never runs alongside a chunk."""
        wolof = getattr(self, "wolof", None)
        if wolof is None:
            return
        want = wolof_asr.WOLOF in self.speakers
        if want:
            self._wolof_missing_told = False
        if want == wolof.ready or (want and not wolof.available()):
            return

        def run() -> None:
            if want:
                if not wolof.load() and wolof.error:
                    self._tell("error", wolof.error)
            else:
                wolof.unload()
        self.stt_exec.submit(run)

    def _hints(self) -> list[str]:
        hints: list[str] = []
        for g in self.glossaries.values():
            for h in whisper_hints(g):
                if h not in hints:
                    hints.append(h)
        return hints

    # ------------------------------------------------------------ lifecycle
    def start_tasks(self) -> None:
        self.loop = asyncio.get_running_loop()
        self._tasks = [asyncio.create_task(self._stt_stage())]
        for ch in self.channels.values():
            ch.start_tasks()

    async def load_stt(self) -> None:
        """Load speech recognition (once; safe to call again after a failure or a finished download)."""
        if self.stt.ready or self.stt_loading:
            return
        self.stt_loading = True
        try:
            await asyncio.get_running_loop().run_in_executor(self.stt_exec, self.stt.load)
            self._stt_ready_at = time.monotonic()
            self.stt_ready.set()
            if self.last_error.startswith("Speech recognition failed"):
                self.last_error = ""
        except Exception as e:
            self.last_error = f"Speech recognition failed to load: {e}"
            log.exception("STT load failed")
        finally:
            self.stt_loading = False

    def mic_info(self) -> dict[str, Any]:
        """`mic_name` / `mic_warning` for /api/status: the microphone in use and why it isn't delivering sound, or
        that the voice is too quiet even with the automatic gain (the app shows the sentence on its main screen)."""
        src = self.worker.source if self.worker else None
        quiet = TOO_QUIET if self.auto_gain()[1] else None
        return {"mic_name": getattr(src, "name", None), "mic_warning": getattr(src, "warning", None) or quiet}

    def auto_gain(self) -> tuple[float | None, bool]:
        """The automatic gain in use (None when it is off or nothing is captured) and whether speech is still too
        quiet with it."""
        auto = getattr(self.worker, "auto", None)
        return (auto.gain, auto.too_quiet) if auto else (None, False)

    def capture_stats(self) -> dict[str, Any]:
        """What the voice detector saw since the last call (CaptureWorker.take_stats), for the health report."""
        take = getattr(self.worker, "take_stats", None)
        return take() if take else {}

    def live_english(self) -> dict[str, Any]:
        """For /api/status: the setting, and while sending, how many phones listen and on which input path."""
        live = self.live
        return {"on": self.settings.audio.live_english, "sending": live is not None,
                "listeners": live[0].listener_count() if live else 0,
                "low_latency": bool(live and getattr(live[0], "low_latency", False))}

    def sync_live_english(self) -> None:
        """Start or stop Live English to match the setting and the meeting (in a thread: mDNS blocks)."""
        threading.Thread(target=self._sync_live, name="live-english", daemon=True).start()

    def _sync_live(self, failed=None) -> None:
        """`failed`: the own-input sender that stopped by itself; Live goes on, on the meeting's input."""
        with self._live_lock:
            src = self.worker.source if self.worker else None
            want = bool(self.capturing and self.settings.audio.live_english and isinstance(src, MicSource))
            wanted = (src._switch_to or src.wanted) if want else None   # the input chosen, even if not switched yet
            if self.live is not None and (not want or self.live[0] is failed
                                          or getattr(self.live[0], "input", wanted) != wanted):
                if src is not None:
                    src.tap = None
                (sender, close), self.live = self.live, None
                sender.stop()
                if close:
                    close()
                log.info("Live English: stopped")
            if want and self.live is None:
                name = self.settings.engine.name or socket.gethostname()
                from live.sender import ChildSender, LiveSender, TapSource, advertise, local_ip
                if failed is None:
                    try:
                        device = src.name if wanted == src.wanted else (wanted[0] or None)
                        sender = ChildSender(device, wanted[1], name, on_exit=lambda s: self._sync_live(failed=s))
                        sender.input = wanted
                        self.live = (sender, None)
                        log.info("Live English: sending the room audio on port %d from its own input "
                                 "(%.1f ms capture latency)", sender.port, sender.latency_ms)
                        return
                    except Exception as e:
                        log.warning("Live English: own input failed (%s); using the meeting's input (~55 ms later)", e)
                else:
                    log.warning("Live English: its own input stopped; using the meeting's input (~55 ms later)")
                try:
                    sender = LiveSender(TapSource())
                    close = advertise(name, local_ip(), sender.port)
                    sender.start()
                    src.tap = sender.source.push
                    self.live = (sender, close)
                    log.info("Live English: sending the room audio on port %d from the meeting's input", sender.port)
                except Exception as e:  # never stops the meeting
                    log.warning("Live English could not start: %s", e)

    def start(self, kind: str, device: str | None = None, file: str | Path | None = None,
              speed: float = 1.0, start_s: float = 0.0, max_s: float | None = None,
              record: bool = False, source: Source | None = None) -> None:
        if self.capturing:
            raise RuntimeError("already running")
        a = self.settings.audio
        if source is not None:
            pass
        elif kind == "mic":
            source = MicSource(device if device is not None else a.input_device, a.input_channel)
        elif kind == "file":
            if not file:
                raise ValueError("no test file chosen")
            source = FileSource(file, speed=speed, start_s=start_s, max_s=max_s)
        else:
            raise ValueError(f"unknown source {kind!r}")
        self.vad.reset()
        self.refs.reset()
        self.source = ""
        self.stt_skipped = 0
        self.stt.events.clear()
        if hasattr(self, "autolang"):   # test doubles built without __init__ have none
            self.autolang.reset()
        chunker = Chunker(self.settings.vad, self.vad)
        if self.metrics:
            self.metrics.close()
        self.metrics = MetricsLog(LOG_DIR, "session")
        for ch in self.channels.values():
            ch.backlog = BacklogPolicy(self.settings.backlog)
            ch.behind_s = None
            if record:
                ch.recording = ch.broadcaster.start_recording(
                    self.metrics.path.with_name(f"{self.metrics.path.stem}-{ch.code}.mp3"))
            u = ch.translator.usage()
            self._usage_at_start[ch.code] = {k: getattr(u, k) for k in ("input", "cache_read", "cache_write", "output", "cost_usd", "turns")}
        # New meeting id before capture starts: every chunk it hears carries it (chunks from an earlier meeting still
        # finishing keep theirs, and the operator's transcript leaves them out).
        mid = time.strftime("%Y%m%d-%H%M%S")
        if self.meeting_id.startswith(mid):   # two meetings in the same second
            mid += f"-{int(self.meeting_id.rsplit('-', 1)[-1]) + 1 if self.meeting_id.count('-') > 1 else 2}"
        self.meeting_id = self.session_id = mid
        self._stats_cache = None
        self.worker = CaptureWorker(source, chunker, a.input_gain, self._on_chunk_thread,
                                    self._on_level_thread, self._on_end_thread, auto_gain=a.auto_gain)
        self.capturing = True
        self.running = True
        self.source_label = source.label
        self.started_at = time.time()
        self.last_error = ""
        self.worker.start()
        self.sync_live_english()
        self._hold_awake()
        for ch in self.on_channels.values():
            ch.translator.prepare_fallback()
        log.info("started: %s → %s", source.label, ", ".join(self.on_channels) or "no languages")
        # New session: phones clear what they show, and nobody is sent captions from earlier runs.
        for ch in self.channels.values():
            ch.hub.history.clear()
            ch.hub.publish({"type": "session", "session": self.session_id, "live": True})
        # The operator's transcript (web page, Mac app) starts empty, with a column per translation language.
        self.operator.publish({"type": "meeting", "meeting": self.meeting_id, "speakers": self.speakers,
                               "targets": list(self.on_channels)})
        self.operator.publish({"type": "log", "level": "info", "text": f"Started — {source.label}"})

    def stop(self) -> None:
        if self.worker:
            self.worker.stop()
        self.operator.publish({"type": "log", "level": "info", "text": "Stop requested — finishing what was already said"})

    # ------------------------------------------------------------ capture thread callbacks
    def _health(self, what: str, *args) -> None:
        """Count something for the meeting health report (health.py); never stops a meeting."""
        h = getattr(self, "health", None)   # test doubles built without __init__ have none
        if h is not None:
            try:
                getattr(h, what)(*args)
            except Exception:  # pragma: no cover
                pass

    def _on_chunk_thread(self, chunk: Chunk) -> None:
        chunk.meeting = self.meeting_id   # the meeting it was heard in (a later meeting may start before it is done)
        self._health("chunk", chunk.voiced_s)
        self.loop.call_soon_threadsafe(self.chunk_q.put_nowait, chunk)

    def _on_level_thread(self, db: float) -> None:
        self.level_db = db
        self._health("level", db)

    def _on_end_thread(self, err: str | None) -> None:
        self.loop.call_soon_threadsafe(self._capture_ended, err)

    def _capture_ended(self, err: str | None) -> None:
        self.capturing = False
        self.worker = None
        self.sync_live_english()
        if err:
            self.last_error = f"Capture: {err}"
            self.operator.publish({"type": "log", "level": "error", "text": self.last_error})
        self.operator.publish({"type": "log", "level": "info", "text": "Capture ended"})
        asyncio.create_task(self._wait_drained())

    async def _wait_drained(self) -> None:
        # Let in-flight chunks finish in every language, then mark the run as stopped.
        while not self.chunk_q.empty() or self.records or not all(ch.idle for ch in self.channels.values()):
            if self.capturing:
                return
            await asyncio.sleep(0.25)
        if self.capturing:
            return
        self.running = False
        self.release_awake()
        # Session over: phones that are open keep their text, but nobody who opens the page later gets it.
        self.session_id = None
        for ch in self.channels.values():
            ch.hub.history.clear()
            ch.hub.publish({"type": "status", "live": False})
        if any(ch.recording for ch in self.channels.values()):
            await asyncio.sleep(1.0)  # tail of the last clip
            for ch in self.channels.values():
                if ch.recording:
                    ch.broadcaster.stop_recording(ch.recording)
                    ch.recording = None
        if self.metrics:
            try:
                self._write_report()
            except Exception:  # pragma: no cover
                log.exception("report failed")
        log.info("run finished; metrics in %s", self.metrics.path if self.metrics else "-")
        if self.on_drained:
            self.on_drained()

    # ------------------------------------------------------------ records
    def publish_rec(self, rec: ChunkRecord) -> None:
        self.operator.publish({"type": "chunk", **rec.public()})

    def lang_done(self, rec: ChunkRecord) -> None:
        """A language finished with this chunk (aired, dropped, skipped…); finalize once all have."""
        if rec.complete:
            self._finalize(rec)
        else:
            self.publish_rec(rec)

    def _finalize(self, rec: ChunkRecord) -> None:
        if rec.status == "pending":
            rec.status = "done"
        self.publish_rec(rec)
        self._health("finished", rec)
        if self.metrics:
            self.metrics.write(rec)
        self.records.pop(rec.seq, None)

    async def _stt_stage(self) -> None:
        while True:
            chunk = await self.chunk_q.get()
            self._seq += 1
            rec = ChunkRecord(seq=self._seq, audio_start_s=round(chunk.start_s, 2), audio_dur_s=round(chunk.duration, 2),
                              voiced_s=round(chunk.voiced_s, 2), cut_reason=chunk.reason,
                              t_speech_start=chunk.t_speech_start, t_speech_end=chunk.t_speech_end, t_cut=chunk.t_cut,
                              meeting=chunk.meeting or self.meeting_id)
            self.records[rec.seq] = rec
            try:
                await self.stt_ready.wait()
                if self._behind(chunk, rec):
                    self._health("stt_behind")
                    self._finalize(rec)
                    continue
                note_wait = getattr(self.stt, "note_wait", None)
                if note_wait:   # the time it queued behind earlier speech (not because the model was loading)
                    held = self.stt_held(chunk)
                    note_wait(0.0 if held else time.monotonic() - chunk.t_cut, held)
                res = await self.loop.run_in_executor(self.stt_exec, self._recognise, chunk.audio, self.source)
            except Exception as e:
                log.exception("stt failed")
                self._health("stt_failed")
                rec.status, rec.note = "failed", f"stt: {e}"
                self._finalize(rec)
                continue
            rec.stt_ms = round(res.ms, 1)
            rec.t_stt_done = time.monotonic()
            self._health("recognised", rec.voiced_s, bool(res.text), rec.t_stt_done - rec.t_speech_end)
            if self.stt.stepped_down and self.stt.stepped_down != self._stepped_announced:
                self._stepped_announced = self.stt.stepped_down
                self.operator.publish({"type": "log", "level": "warning", "text": self.stt.stepped_down})
            if not res.text:
                rec.status, rec.note = "skipped", res.dropped_reason
                self._finalize(rec)
                continue
            src = res.language or self.speaker
            self._health("language", getattr(res, "detected", ""), src, self.speakers)
            if getattr(res, "add", "") and self.on_new_speaker:
                try:
                    self.on_new_speaker(res.add)
                except Exception:  # pragma: no cover - never stops a meeting
                    log.exception("couldn't add the speaker language %s", res.add)
            if src != self.source:
                if self.source:
                    log.info("#%d: now %s", rec.seq, src)
                self.source = src
            rec.src = src
            rec.en = censor(res.text, src)   # masked before translation: no translation can carry it
            self.prev_en, self.prev_lang = res.text, src
            chans = self.translating()
            rec.out = {code: LangResult() for code in chans}
            if not chans:  # every language switched off: the operator still sees what was said
                self._finalize(rec)
                continue
            self.publish_rec(rec)
            # Billed: the languages this chunk is translated into. One passed through (the chunk is already in
            # that language) is not a translation.
            translated = [c for c in chans if c != src]
            for tap in self.speech_taps:
                try:
                    tap(rec.seq, rec.voiced_s, translated)
                except Exception:  # pragma: no cover - metering never stops a meeting
                    log.exception("speech tap failed")
            if src == "en" and any(ch.scripture.enabled for ch in chans.values()):
                refs = self.refs.feed(rec.en)
                if refs:
                    log.info("scripture #%d: %s", rec.seq, ", ".join(r.usfm for r in refs))
                    for ch in chans.values():
                        ch.scripture.prefetch(refs)
            for ch in chans.values():
                ch.mt_q.put_nowait(rec)

    def stt_held(self, line: Chunk | ChunkRecord) -> bool:
        """Begun while CPU speech recognition was still loading: late because of that, not because it is slow."""
        return self.stt.engine == "faster-whisper" and line.t_speech_start < self._stt_ready_at

    def _behind(self, chunk: Chunk, rec: ChunkRecord) -> bool:
        """CPU speech recognition slower than the speaker: skip this chunk (marked on `rec`) when it
        was said long ago and newer speech is waiting, so captions catch up instead of drifting a minute behind.
        Apple Silicon (mlx) is many times faster than real time and never skips. A line begun while recognition was
        loading is only skipped once it is too old to be voiced (MAX_HELD_S)."""
        if self.stt.engine != "faster-whisper":
            return False
        behind = time.monotonic() - chunk.t_speech_end
        limit = self.settings.backlog.stt_behind_s
        if limit > 0 and self.stt_held(chunk):
            limit = max(limit, MAX_HELD_S)
        if not BacklogPolicy.stt_skip(behind, not self.chunk_q.empty(), limit):
            return False
        rec.status, rec.note = "skipped", f"behind: said {behind:.0f}s ago, skipped to newer speech"
        self.stt_skipped += 1
        now = time.monotonic()
        if now - self._behind_logged >= 60:
            self._behind_logged = now
            log.warning("speech recognition %.0fs behind: skipping to newer speech", behind)
            self.operator.publish({"type": "log", "level": "warning",
                                   "text": f"Speech recognition is {behind:.0f}s behind on this computer: "
                                           "skipping to the newest speech"})
        return True

    # ------------------------------------------------------------ misc
    def _hold_awake(self) -> None:
        """While a run is active, keep the Mac awake and its screen on (not while the server just waits).

        The screen matters too: when it turns off and locks, the browser tab recording the microphone
        can be held back, and the translation goes quiet."""
        import os
        import shutil
        import subprocess
        import sys

        if self._caff is None and sys.platform == "darwin" and shutil.which("caffeinate"):
            self._caff = subprocess.Popen(["caffeinate", "-dims", "-w", str(os.getpid())])

    def release_awake(self) -> None:
        if self._caff is not None:
            self._caff.terminate()
            self._caff = None

    def _run_info(self) -> dict[str, Any]:
        st = self.settings
        stt_engine = resolve_engine(st.stt.engine)
        stt_model = st.stt.model if stt_engine == "mlx" else (self.stt.model_name or st.stt.faster_whisper_model)
        langs = {}
        for code, ch in self.channels.items():
            u = ch.translator.usage()
            u0 = self._usage_at_start.get(code, {})
            usage = {k: getattr(u, k) - u0.get(k, 0) for k in ("input", "cache_read", "cache_write", "output", "cost_usd", "turns")}
            langs[code] = {"name": ch.lang.name, "tts": f"{ch.tts.cfg.engine} voice={ch.tts.voice}",
                           "fallback": ch.lang.fallback, "usage": usage}
        return {
            "source": self.source_label,
            "stt": f"{stt_engine} {stt_model}",
            "translator": (f"Hear Church translator {st.translate.claude_model} (effort {st.translate.claude_effort}), French fallback "
                           f"after {st.translate.claude_timeout_s:g}s to Ollama {st.translate.ollama_model}"),
            "languages": langs,
            "stt_events": list(self.stt.events),
        }

    def _write_report(self) -> None:
        import json

        from .report import build_report

        info = self._run_info()
        base = self.metrics.path
        base.with_name(base.stem + "-info.json").write_text(json.dumps(info, indent=2, ensure_ascii=False))
        records = sorted(self.metrics.records, key=lambda r: r["seq"])
        out = base.with_name(base.stem + "-report.md")
        out.write_text(build_report(records, info))
        self.last_report = out
        self.operator.publish({"type": "log", "level": "info", "text": f"Report written: logs/{out.name}"})

    async def say_test(self) -> None:
        await asyncio.gather(*(ch.say_test() for ch in self.on_channels.values()), return_exceptions=True)

    def _switch_input(self, settings: Settings) -> None:
        """A new input chosen during a meeting: the meeting goes on, on the new input (Live too)."""
        old, new = self.settings.audio, settings.audio
        src = self.worker.source if self.worker else None
        if isinstance(src, MicSource) and (old.input_device, old.input_channel) != (new.input_device, new.input_channel):
            src.switch(new.input_device, new.input_channel)

    def apply_settings(self, settings: Settings, glossaries: dict[str, dict[str, Any]]) -> None:
        self._switch_input(settings)
        self.settings = settings
        self.glossaries = glossaries
        self.hints = self._hints()
        self.stt.cfg = settings.stt
        self.sync_wolof()
        self.sync_live_english()
        for code, ch in self.channels.items():
            ch.backlog.cfg = settings.backlog
            ch.mixer.max_age_s = settings.backlog.drop_above_s + 5
            ch.mixer.volume = settings.tts.volume
            new_tts = tts_for(settings, code)
            if new_tts.model_dump() != ch.tts.cfg.model_dump():
                ch.tts.reload(new_tts)
            ch.translator.reload(settings.translate, self.glossary(code), self.speakers)
        self._setup_scripture()

    def _stt_model(self) -> str:
        if self.stt.engine == "mlx":
            return str(self.settings.stt.model).rsplit("/", 1)[-1]
        return self.stt.model_name or self.settings.stt.faster_whisper_model

    def meeting_stats(self) -> dict[str, Any]:
        """The current (or last) meeting so far: lines, skips, delays per language and Claude use (the operator's
        Stats). Recomputed only when a line finished."""
        records = self.metrics.records if self.metrics else []
        if self._stats_cache and self._stats_cache[0] == len(records):
            stats = self._stats_cache[1]
        else:
            stats = live_stats(records)
            self._stats_cache = (len(records), stats)
        usage: dict[str, float] = {}
        for code, ch in self.channels.items():
            if code not in self._usage_at_start:
                continue
            u, u0 = ch.translator.usage(), self._usage_at_start[code]
            for k in ("input", "cache_read", "cache_write", "output", "cost_usd", "turns"):
                usage[k] = round(usage.get(k, 0) + getattr(u, k) - u0.get(k, 0), 4)
        return {**stats, "in_progress": len(self.records), "usage": usage}

    def status(self) -> dict[str, Any]:
        chans = {code: {**ch.status(), "paused": False, "passthrough": code == self.source}
                 for code, ch in self.on_channels.items()}
        return {
            "running": self.running,
            "speaker": self.speaker,
            "speakers": self.speakers,
            "source": self.source or None,
            "capturing": self.capturing,
            "source": self.source_label,
            "started_at": self.started_at,
            "level_db": round(self.level_db, 1),
            "auto_gain": self.auto_gain()[0],
            "backlog_s": max((c["backlog_s"] for c in chans.values()), default=0.0),
            "behind_s": {code: c["behind_s"] for code, c in chans.items() if c["behind_s"] is not None},
            "queues": {"stt": self.chunk_q.qsize()},
            "stt_ready": self.stt.ready,
            "stt_engine": self.stt.engine,
            "stt_rtf": round(self.stt.rtf, 2),
            "stt_wait_s": round(getattr(self.stt, "wait", 0.0), 1),   # median queue wait before recognition
            "stt_skipped": self.stt_skipped,
            "stt_model": self._stt_model(),
            "stt_stepped_down": self.stt.stepped_down,
            "meeting_id": self.meeting_id or None,
            "meeting_stats": self.meeting_stats(),
            "channels": chans,
            "metrics_file": str(self.metrics.path.name) if self.metrics else "",
            "last_error": self.last_error,
        }
