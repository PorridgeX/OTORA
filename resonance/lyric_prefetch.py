"""One quiet, interruptible look ahead in the actual playback queue."""

import logging
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from .lyric_timing import resolve_source

TIMING_OPTIONS = ("autoAlignLyrics", "audioWordTiming", "mandarinTiming", "japaneseTiming", "englishTiming",
                  "mandarinGpu", "japaneseGpu", "englishGpu")
_OPTIONS = (*TIMING_OPTIONS, "onlineLyrics")
logger = logging.getLogger(__name__)


class _Plan(NamedTuple):
    current: int
    queue: tuple
    settings: tuple


class LyricPrefetch:
    def __init__(self, player, timing, online, scenes, *, defer=lambda: False):
        self.defer = defer
        self.player = player
        self.timing = timing
        self.online = online
        self.scenes = scenes
        self._requests = []
        self._plan = None
        self._pending = []
        self.analyzing_key = None

    def start(self):
        threading.Thread(target=self._run, name="Upcoming lyrics", daemon=True).start()

    def _run(self):
        # Independent of WebView polling, which stops when minimized. Leave idle
        # time between tracks and wait out rapid skips before doing any I/O.
        while not self.player.dead.wait(1):
            try:
                self.step()
            except Exception:
                logger.exception("Preparing upcoming lyrics")

    @contextmanager
    def foreground(self, key=None):
        """Give the editor and foreground decoder priority, sharing identical work."""
        with self.player.lock:
            self._requests.append(key)
        try:
            yield
        finally:
            with self.player.lock:
                self._requests.remove(key)

    @property
    def pack_revision(self):
        # These counters only increase when an installation succeeds.
        t = self.timing
        return (t.pack.revision + t.japanese_pack.revision + t.english_pack.revision
                + t.mandarin_gpu.revision + t.japanese_gpu.revision + t.english_gpu.revision)

    def _state(self):
        p = self.player
        if not p.cur or not p._wanted or p.dead.is_set() or p.loop or p.settings.get("pureListening") or self.defer():
            return None
        # Don't use player.revision: volume adjustments and seeks don't change
        # upcoming songs. No database or file access while holding the lock.
        return _Plan(p.cur["id"], (p.index, p.queue_version, p.settings["repeat"]),
                     (self.pack_revision, *(p.settings[k] for k in _OPTIONS)))

    def invalidate(self):
        with self.player.lock:
            self._pending.clear()
            self._plan = None

    def _note(self, track_id):
        note = self.player.notes.get(str(track_id), {})
        return note.get("file"), note.get("offset"), note.get("preferOnline") is True

    def step(self):
        p = self.player
        with p.lock:
            plan = self._state()
            if plan is None or plan != self._plan:
                self._plan = plan
                self._pending = list(p.upcoming_ids(3)) if plan else []
                return
            if not self._pending or self._requests:
                return
            track_id = self._pending.pop(0)
            note = self._note(track_id)
            options = {k: p.settings[k] for k in _OPTIONS}

        cancelled = False

        def active():
            nonlocal cancelled
            if cancelled:
                return False
            with p.lock:
                now = self._state()
                # If this song just became current, let its pending foreground
                # request reuse the same decoder, even across a gapless splice.
                key = self.analyzing_key
                promoted = key and now and now.current == track_id and now.settings == plan.settings
                valid = self._plan == plan and (now == plan or promoted) and self._note(track_id) == note
                if not valid or any(not promoted or k != key for k in self._requests):
                    cancelled = True
                return not cancelled

        try:
            self._prepare(track_id, note, options, active)
        finally:
            self.analyzing_key = None
            if cancelled:
                # Rebuild once foreground work has settled, even if only a
                # manual edit (no queue change) interrupted the decoder.
                self.invalidate()

    def _prepare(self, track_id, note, options, active):
        track = self.player.lib.get(track_id)
        if (not track or track["missing"] or not 0 < track["duration"] <= 1200
                or Path(track["path"]).parent == self.scenes or not active()):
            return
        override, offset, preferred = note
        options.update(offset=offset, preferOnline=preferred)
        doc, _ = resolve_source(track, override, self.online, preferred)
        if not doc["lines"] and options["onlineLyrics"] and not override and active():
            found = self.online.lookup(track, background=True, active=active)
            if not found.get("lyrics") or not found.get("cached", True) or not active():
                return
            doc, _ = resolve_source(track, override, self.online, preferred)
        if not doc["lines"] or not active():
            return
        prepared = self.timing.apply(track, doc, override, options)
        key = prepared.get("analysisKey")
        if key and active():
            self.analyzing_key = key
            self.timing.analyze(track, override, self.online, key, options, active, background=True)
