"""One output language: translator → voice → its own mixer/MP3 stream, plus its caption feed.

Every channel receives the same chunks from the shared speech-recognition stage and works through them in
order, independently of the other languages. A chunk already in the channel's language is passed through: the
original words become its caption and its voice reads them (no translation).
"""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections import OrderedDict
from typing import TYPE_CHECKING, Any

from .backlog import BacklogPolicy
from .broadcast.hub import Hub
from .broadcast.mixer import Clip, Mixer
from .broadcast.stream import Mp3Broadcaster, encode_clip
from .languages import Language
from .metrics import ChunkRecord
from .translate.router import Translator
from .tts.engines import TtsRunner
from .profanity import unspoken
from .scripture import ScriptureFeed
from .tts.normalize import speechify

if TYPE_CHECKING:  # pragma: no cover
    from .pipeline import Pipeline

log = logging.getLogger("channel")

MAX_HELD_S = 240.0        # a line said before recognition or its voice was ready is heard, unless later than this
MAX_LOAD_WAIT_S = 60.0   # the most that waiting for the voice can add to backlog.drop_above_s for the lines after
LOAD_WAIT_FADE = 0.2     # that addition shrinks by this much per second: slower than speech at max_speed catches up


class Channel:
    def __init__(self, pipeline: "Pipeline", lang: Language, translator: Translator, tts: TtsRunner,
                 mixer: Mixer, broadcaster: Mp3Broadcaster, hub: Hub):
        self.p = pipeline
        self.lang = lang
        self.code = lang.code
        self.translator = translator
        self.tts = tts
        self.mixer = mixer
        self.broadcaster = broadcaster
        self.hub = hub
        self.backlog = BacklogPolicy(pipeline.settings.backlog)
        self.mt_q: asyncio.Queue[ChunkRecord] = asyncio.Queue()
        self.tts_q: asyncio.Queue[ChunkRecord] = asyncio.Queue()
        self.clips: OrderedDict[int, bytes] = OrderedDict()
        self.caption_no = 0
        self.avg_clip_s = 4.0
        self.avg_tts_s = 0.5
        self.load_wait_s = 0.0   # how long lines waited for the voice to load; 0 again once caught up
        self.held_late_s = 0.0   # how late the last line held for speech recognition starts; 0 again once caught up
        self.held_at = 0.0       # when that was (monotonic)
        self.behind_s: float | None = None   # the last caption's delay behind the speaker (shown on the Mac's transcript)
        self.recording = None
        self._last_stage_log: dict[str, float] = {}
        self.on = True           # translating into this language (switched live on the operator page)
        self.scripture = ScriptureFeed(None, None)   # set up by the pipeline
        self._started = False
        self._tasks: list[asyncio.Task] = []
        mixer.on_air = self._on_air
        mixer.on_skip = self._on_skip
        mixer.max_age_s = pipeline.settings.backlog.drop_above_s + 5

    def start_tasks(self) -> None:
        self._tasks += [asyncio.create_task(self._mt_stage()), asyncio.create_task(self._tts_stage())]

    def activate(self) -> None:
        """Start this language's Claude session and load its voice, the first time it is switched on."""
        if self._started:
            if self.tts.engine is None:   # its voice was removed and has been downloaded again
                self._tasks.append(asyncio.create_task(self.tts.load()))
            return
        self._started = True
        self._tasks += [asyncio.create_task(self.translator.start()), asyncio.create_task(self.tts.load())]

    # ------------------------------------------------------------ state
    def total_backlog(self) -> float:
        return self.mixer.backlog_s + (self.mt_q.qsize() + self.tts_q.qsize()) * self.avg_clip_s

    def _late_limit(self, rec: ChunkRecord) -> float:
        """How far behind the speaker this line may start before its sound is skipped."""
        limit = self.backlog.drop_above_s
        if self.tts.engine is None or rec.t_speech_end < self.tts.ready_at or self.p.stt_held(rec):
            return max(limit, MAX_HELD_S)
        now = time.monotonic()
        return limit + max(0.0, self.load_wait_s - LOAD_WAIT_FADE * (now - self.tts.ready_at),
                           self.held_late_s - LOAD_WAIT_FADE * (now - self.held_at))

    @property
    def idle(self) -> bool:
        return self.mt_q.empty() and self.tts_q.empty() and self.mixer.backlog_s <= 0.05

    def status(self) -> dict[str, Any]:
        return {
            "name": self.lang.name,
            "on": self.on,
            "backlog_s": round(self.mixer.backlog_s, 1),
            "behind_s": self.behind_s,
            "pipeline_backlog_s": round(self.total_backlog(), 1),
            "queues": {"translate": self.mt_q.qsize(), "tts": self.tts_q.qsize()},
            "speed": self.backlog.speed_for(self.total_backlog()),
            "condense": self.backlog.condense,
            "tts": {"engine": self.tts.cfg.engine, "voice": self.tts.voice, "error": self.tts.error},
            "listeners": {"stream": self.broadcaster.listeners, "captions": self.hub.count},
            "underruns": self.mixer.underruns,
        }

    # ------------------------------------------------------------ stages
    def _log_stage_error(self, stage: str, rec: ChunkRecord, merged: list[ChunkRecord] | None = None) -> None:
        """One bad record must not kill the language: log it (traceback at most every 30 s), mark it failed."""
        now = time.monotonic()
        if now - self._last_stage_log.get(stage, -1e9) >= 30:
            self._last_stage_log[stage] = now
            log.exception("[%s] %s stage failed on #%s (continuing)", self.code, stage, rec.seq)
        else:
            log.warning("[%s] %s stage failed on #%s (continuing): %r", self.code, stage, rec.seq, sys.exc_info()[1])
        for r in [rec, *(merged or [])]:
            res = r.out.get(self.code)
            if res is not None and res.status not in ("aired", "dropped", "skipped", "merged", "failed"):
                res.status, res.note = "failed", f"{stage}: internal error"
            try:
                self.p.lang_done(r)
            except Exception:
                log.exception("[%s] could not finish #%s", self.code, r.seq)

    async def _mt_stage(self) -> None:
        while True:
            rec = await self.mt_q.get()
            try:
                await self._mt_one(rec)
            except asyncio.CancelledError:
                raise
            except Exception:
                self._log_stage_error("translate", rec)

    def _original(self, rec: ChunkRecord) -> bool:
        return bool(rec.src) and rec.src == self.code

    async def _mt_one(self, rec: ChunkRecord) -> None:
        res = rec.out[self.code]
        if self._original(rec):
            await self._pass_through(rec)
            return
        english = rec.en
        # Falling behind? Translate the waiting chunks together in one request (only chunks in the same language:
        # one passed through, or in another language, waits for its own turn).
        merged: list[ChunkRecord] = []
        while not self.mt_q.empty() and len(merged) < 3 and getattr(self.mt_q._queue[0], "src", "") == rec.src:
            merged.append(self.mt_q.get_nowait())
        if merged:
            english = " ".join([rec.en] + [m.en for m in merged])
            res.merged = [m.seq for m in merged]
            res.t_ref_end = merged[-1].t_speech_end
            for m in merged:
                mr = m.out[self.code]
                mr.status, mr.note = "merged", f"merged into #{rec.seq}"
                self.p.lang_done(m)
        res.condensed = self.backlog.update_condense(self.total_backlog())
        # A verse named in this chunk is usually fetched within half a second: worth waiting for.
        await self.scripture.settle(0.8)
        verse_note = self.scripture.note()
        try:
            tr = await self.translator.translate(english, res.condensed, scripture=verse_note)
        except Exception as e:  # pragma: no cover
            log.exception("[%s] translate crashed", self.code)
            res.status, res.note = "failed", f"translate: {e}"
            self.p.lang_done(rec)
            return
        res.mt_ms = round(tr.ms, 1)
        res.engine = tr.engine
        res.note = tr.note
        if not tr.text:
            res.status = "failed" if tr.engine == "none" else "skipped"
            self.p.lang_done(rec)
            return
        res.text = tr.text
        caption = self._caption(rec, tr.text)
        credit = self.scripture.credit_for(tr.text) if verse_note else None
        if credit:   # the caption reproduces a published verse: its Bible's attribution goes with it
            caption["credit"] = credit
            res.note = (res.note + f" scripture: {credit['reference']} ({credit['source']})").strip()
        await self._send_caption(rec, caption)

    def _caption(self, rec: ChunkRecord, text: str) -> dict[str, Any]:
        res = rec.out[self.code]
        res.t_caption = time.monotonic()
        res.status = "captioned"
        lag = res.caption_lag(rec)
        self.behind_s = round(max(0.0, lag), 1) if lag is not None else self.behind_s
        self.caption_no += 1
        res.caption_no = self.caption_no
        caption = {"type": "caption", "seq": res.caption_no, "session": self.p.session_id,
                   "lang": self.code, "text": text, "ts": time.time()}
        if rec.src:
            caption["src"] = rec.src
        return caption

    async def _send_caption(self, rec: ChunkRecord, caption: dict[str, Any]) -> None:
        self.hub.publish(caption, remember=True)
        self.p.publish_rec(rec)
        await self.tts_q.put(rec)

    async def _pass_through(self, rec: ChunkRecord) -> None:
        """The chunk is already in this language: its caption is what was said, read by this language's voice."""
        res = rec.out[self.code]
        res.engine, res.mt_ms, res.text = "original", 0.0, rec.en
        caption = self._caption(rec, rec.en)
        caption["original"] = True
        await self._send_caption(rec, caption)

    async def _tts_stage(self) -> None:
        while True:
            rec = await self.tts_q.get()
            try:
                await self._tts_one(rec)
            except asyncio.CancelledError:
                raise
            except Exception:
                self._log_stage_error("voice", rec)

    async def _tts_one(self, rec: ChunkRecord) -> None:
        sr = self.mixer.sr
        res = rec.out[self.code]
        # Hard cap on delay even when the voice itself is the bottleneck: don't voice what is
        # already too far behind the speaker (its caption has been shown).
        age = time.monotonic() - (res.t_ref_end or rec.t_speech_end)
        projected = age + self.avg_tts_s + self.mixer.backlog_s   # when this would start playing
        if projected <= self.backlog.drop_to_s:
            self.load_wait_s = self.held_late_s = 0.0
        elif self.idle:   # the held lines have been heard: a late line now is slow recognition or translation
            self.held_late_s = 0.0
        if projected > self._late_limit(rec):
            res.status, res.note = "dropped", f"audio skipped (would start {projected:.0f}s behind)"
            self.p.lang_done(rec)
            return
        spoken = unspoken(res.text)   # masked swear words are skipped, not read out
        if not spoken:
            res.status, res.note = "dropped", "only masked words: nothing to say"
            self.p.lang_done(rec)
            return
        speed = self.backlog.speed_for(self.total_backlog())
        t0, ms, loading = time.monotonic(), 0.0, self.tts.engine is None
        try:
            pcm, ms = await self.tts.synth(speechify(self.code, spoken), speed)
        except Exception as e:
            log.warning("[%s] tts failed: %s", self.code, e)
            res.status, res.note = "failed", (res.note + f" tts: {e}").strip()
            self.p.lang_done(rec)
            return
        finally:
            if loading:   # what synth() took beyond speaking
                self.load_wait_s = min(MAX_LOAD_WAIT_S, self.load_wait_s + time.monotonic() - t0 - ms / 1000)
        res.tts_ms = round(ms, 1)
        self.avg_tts_s = 0.7 * self.avg_tts_s + 0.3 * ms / 1000
        res.speed = speed
        res.t_audio_ready = time.monotonic()
        if self.p.stt_held(rec):   # the lines after it wait for its sound: they may be about as late
            self.held_at = res.t_audio_ready
            self.held_late_s = self.held_at - (res.t_ref_end or rec.t_speech_end) + self.mixer.backlog_s
        limit = self._late_limit(rec)
        clip = Clip(rec.seq, pcm, {"t_ref": (res.t_ref_end or rec.t_speech_end) + limit - self.backlog.drop_above_s,
                                   "limit": limit})
        # A newer line never pushes out one that was allowed to be later.
        limit = max(c.meta.get("limit", 0.0) for c in [clip, *self.mixer.queue])
        dropped = self.mixer.enqueue(clip, limit, self.backlog.drop_to_s)
        res.clip_s = round(clip.duration(sr), 2)
        self.avg_clip_s = 0.8 * self.avg_clip_s + 0.2 * res.clip_s
        res.backlog_at_enqueue = round(self.mixer.backlog_s, 2)
        self.p.publish_rec(rec)
        for d in dropped:
            drec = self.p.records.get(d.seq)
            if drec and self.code in drec.out:
                dr = drec.out[self.code]
                dr.status, dr.note = "dropped", "audio dropped (more than %.0fs behind)" % self.backlog.drop_above_s
                self.p.lang_done(drec)
        # Clip-by-clip fallback mode for phones that use it.
        mp3 = await asyncio.to_thread(encode_clip, clip.pcm, sr, self.p.settings.stream.bitrate_kbps)
        self.clips[rec.seq] = mp3
        while len(self.clips) > 80:
            self.clips.popitem(last=False)
        self.hub.publish({"type": "clip", "seq": res.caption_no, "url": f"/clips/{self.code}/{rec.seq}.mp3"})

    def _on_air(self, clip: Clip, t: float) -> None:
        rec = self.p.records.get(clip.seq)
        if rec and self.code in rec.out:
            res = rec.out[self.code]
            self.hub.publish({"type": "onair", "seq": res.caption_no})
            res.t_on_air = t
            res.status = "aired"
            self.p.lang_done(rec)

    def _on_skip(self, clip: Clip, age: float) -> None:
        rec = self.p.records.get(clip.seq)
        if rec and self.code in rec.out:
            res = rec.out[self.code]
            res.status, res.note = "dropped", f"audio skipped ({age:.0f}s behind)"
            self.p.lang_done(rec)

    # ------------------------------------------------------------ misc
    async def say_test(self) -> None:
        pcm, _ = await self.tts.synth(speechify(self.code, self.lang.test_sentence), 1.0)
        self.mixer.enqueue(Clip(0, pcm))
