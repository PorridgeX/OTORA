"""Plan at most one local transition at a time, outside the playback lock."""

import logging
import threading


class MixQueue:
    def __init__(self, player):
        self.player = player
        self.slot = self.request = self.worker = None
        self.deferred = lambda: False
        self.lyrics = None

    def reset(self, *, clear=False):
        if clear and self.request is not None:
            self.player.engine.set_mix_plan(None, self.player.transitions, None)
        self.request = None

    def prepare(self, slot):
        if slot != self.slot:
            self.reset()
            self.slot = slot

    def tick(self, state):
        # Called under Player.lock. Waiting until the last part of the song
        # skips rapid browsing and lets normal lyric prefetch finish first.
        p = self.player
        if (self.request or self.worker or not state["playing"] or not p.cur or not p.prepared
                or p.loop or p.settings["pureListening"] or not hasattr(p.engine, "set_mix_plan")):
            return
        tracks = (p.cur, p.prepared[1])
        if (tracks[0]["id"] == tracks[1]["id"]
                or any(t["id"] <= 0 or t.get("missing") or t.get("online") for t in tracks)
                or not 1.8 < p.cur["duration"] - state["position"] <= 45 or self.deferred()):
            return
        settings = p.settings.copy()
        inputs = [(t.copy(), dict(p.notes.get(str(t["id"]), {}))) for t in tracks]
        self.request = object()
        self.worker = threading.Thread(target=self._plan, name="Local mix analysis", daemon=True,
                                       args=(self.request, inputs, settings, self.slot, p.transitions))
        self.worker.start()

    def _plan(self, request, inputs, settings, slot, transitions):
        p = self.player

        def active():
            return self.request is request and not p.dead.is_set() and not self.deferred()

        try:
            from .smart_mix import plan_mix

            for track, note in inputs:
                if not active():
                    return
                track["_mixGainDb"] = track["gainDb"] if settings["replaygain"] else 0
                if self.lyrics:
                    track["_mixLyrics"] = self.lyrics(track, note, settings)
                    track["_mixOffset"] = note.get("offset") or 0
            plan = plan_mix(inputs[0][0], inputs[1][0], active) if active() else None
            with p.lock:
                if active() and plan is not None:
                    p.engine.set_mix_plan(plan, transitions, slot)
        except Exception:
            logging.exception("Skipping unavailable mix")
        finally:
            with p.lock:
                if self.request is request and not active():
                    self.request = None
                self.worker = None
