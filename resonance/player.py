"""Playback coordinator. The desktop, tray and SMTC all drive this state machine."""

from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from itertools import count
import logging
from pathlib import Path
import random
import threading
import time

from . import development_timing_cache
from .engine import Engine, migrate_device
from .media import MediaControls
from .mix_queue import MixQueue
from .playback_session import DEFAULTS as DEFAULTS
from .playback_session import SessionStore, restore_settings, validated_settings


_slots = count(1)
_RUN_KINDS = ("artist", "album", "single")
_SINGLE = ("single", "selection")


@dataclass(eq=False, slots=True)
class _Entry:
    """Each occurrence has its own identity, including copies of the playing track."""

    id: int
    interlude: bool = False
    run: tuple[str, str] | None = None  # (scope, name or release key) for an immediate selection
    slot: int = field(default_factory=_slots.__next__, init=False, repr=False)


@dataclass(slots=True)
class _PreviewOrigin:
    entry: _Entry
    position: float
    paused: bool


class Player:
    def __init__(self, lib, data, *, engine=None, media=True):
        self.lib, self.data = lib, Path(data)
        self.lock = threading.RLock()
        self.dead = threading.Event()
        self.config = self.data / "session.json"
        self._session = SessionStore(self.config)
        saved = self._session.load()
        self.settings = restore_settings(saved.get("settings"))
        # A GPU test on an older profile starts accelerated. Respect later opt-outs.
        if development_timing_cache(self.data) is not None:
            previous = saved.get("settings")
            for key in ("mandarinGpu", "japaneseGpu", "englishGpu"):
                if not isinstance(previous, dict) or key not in previous:
                    self.settings[key] = True
        self.notes = saved["notes"] if isinstance(saved.get("notes"), dict) else {}
        self.engine = engine or Engine()
        if engine is None:
            self.settings["device"] = migrate_device(self.settings["device"])
        self.engine.configure(self.settings)
        self.queue_version = 0
        self._preview_origin = None
        self.cur = self.prepared = self.loop = None
        self.revision = self.transitions = 0
        self.update_at = self.sleep_at = 0
        self.played = self.unwritten = 0.0
        self.counted = False
        self._anchor = 0.0
        self._wanted = False
        self._checkpoint = time.monotonic()
        self._media_key = None
        self.mix = MixQueue(self)
        self.media = MediaControls(self.command) if media else None
        self._restore_queue(saved)
        self.worker = threading.Thread(target=self._run, daemon=True, name="Listening session")
        self.worker.start()

    def _schedule(self):
        self.revision += 1
        self.update_at = time.monotonic() + 0.65

    def _replace_queue(self, entries, natural=None):
        self._awaiting_first_import = False
        self._entries = entries
        self._natural = natural if natural is not None and self.settings["shuffle"] else entries
        # Keep the ID list materialized for frequent status and virtual-window reads.
        self.queue = [item.id for item in entries]
        self.index = -1
        self.queue_version += 1

    @property
    def base(self):
        return [item.id for item in self._natural]

    def is_interlude(self, index):
        return 0 <= index < len(self._entries) and self._entries[index].interlude

    def _restore_queue(self, saved):
        ids = saved.get("queue")
        if not ids or not _ids(ids):
            if ids == [] and saved.get("index", -1) == -1 and not saved.get("awaitingFirstImport"):
                self._replace_queue([])
                # Older sessions saved both a brand-new library and a user
                # clear as []. Only infer first run when the library is empty.
                if "awaitingFirstImport" not in saved:
                    self._awaiting_first_import = not self.lib.present_ids()
                self._select(-1, True)
            else:
                self.reset()
            return
        entries = [_Entry(i) for i in ids]
        temporary = saved.get("interlude")
        if _positions(temporary, len(ids)) and len(temporary) < len(ids):
            for i in temporary:
                entries[i].interlude = True
        for kind in _RUN_KINDS:
            runs = saved.get(kind + "Runs")
            if isinstance(runs, dict):
                for name, positions in runs.items():
                    if name and _positions(positions, len(ids)):
                        key = (kind, name)
                        for i in positions:
                            entries[i].run = key
        natural = None
        order, base = saved.get("naturalOrder"), saved.get("base")
        if self.settings["shuffle"]:
            if _positions(order, len(ids)) and len(order) == len(ids):
                natural = [entries[i] for i in order]
            elif _ids(base) and Counter(base) == Counter(ids):
                # Sessions from before slot identity only retained the two ID lists.
                occurrences = defaultdict(deque)
                for item in entries:
                    occurrences[item.id].append(item)
                natural = [occurrences[i].popleft() for i in base]
        # Resolve saved slots before filtering missing IDs. Repeated songs have
        # distinct positions and can belong to different temporary selections.
        i = saved.get("index")
        current = entries[i] if type(i) is int and 0 <= i < len(entries) else None
        valid = set(self.lib.present_ids())
        retained = [entry for entry in entries if entry.id in valid]
        if not retained:
            self.reset()
            return
        if len(retained) != len(entries):
            if natural is not None:
                natural = [entry for entry in natural if entry.id in valid]
            if all(entry.interlude for entry in retained):
                for entry in retained:
                    entry.interlude = False
        self._replace_queue(retained, natural)
        if current not in retained:
            # Resume at the next surviving occurrence. Never transfer the
            # missing track's saved playback time to its replacement.
            following = sum(entry.id in valid for entry in entries[:i]) if current else 0
            self._select(min(following, len(retained) - 1), True)
            return
        at = saved.get("position", 0) if self.settings["resume"] else 0
        if type(at) not in (int, float) or not 0 <= at <= 1e9:
            at = 0
        self._select(retained.index(current), True, at)

    def _save(self):
        s = self._sync()
        entries, natural = self._entries, self._natural
        index, position = self.index, 0 if s["ended"] else s["position"]
        if self.cur and self.cur["id"] < 0:
            # A preview lives for one session. Restore the interrupted occurrence
            # even if the queue contains duplicates or has since been reordered.
            entries = [entry for entry in entries if entry.id > 0]
            natural = [entry for entry in natural if entry.id > 0]
            origin = self._preview_origin
            if origin and origin.entry in entries:
                index, position = entries.index(origin.entry), origin.position
            else:
                index, position = min(index, len(entries) - 1), 0.0
        # Keep older artistRuns sessions readable, even for self-titled albums.
        temporary, runs = [], {kind: defaultdict(list) for kind in _RUN_KINDS}
        for i, entry in enumerate(entries):
            if entry.interlude:
                temporary.append(i)
            if entry.run:
                kind, name = entry.run
                runs[kind][name].append(i)
        state = dict(
            queue=[entry.id for entry in entries],
            interlude=temporary,
            index=index,
            position=position,
            settings=self.settings,
            notes={k: v for k, v in self.notes.items() if not str(k).startswith("-")},
        )
        if not entries:
            state["awaitingFirstImport"] = self._awaiting_first_import
        for kind, groups in runs.items():
            if groups:
                state[kind + "Runs"] = groups
        if self.settings["shuffle"] and natural != entries:
            slots = {entry: i for i, entry in enumerate(entries)}
            state["naturalOrder"] = [slots[entry] for entry in natural]
        self._session.save(state)
        self.update_at = 0
        self._checkpoint = time.monotonic()

    def reset(self):
        with self.lock:
            if self.cur:
                self._sync()
            natural = [_Entry(i) for i in self.lib.query_ids(dict(missing=False))]
            entries = natural[:]
            if self.settings["shuffle"]:
                random.shuffle(entries)
            self._replace_queue(entries, natural)
            self._awaiting_first_import = not entries
            self._select(0, True)

    def _store_time(self):
        if not self.cur or self.unwritten <= 0:
            return
        count = not self.counted and self.played >= min(self.cur["duration"] / 2, 30)
        self.lib.record(self.cur["id"], self.unwritten, count)
        self.counted |= count
        self.unwritten = 0.0

    def _credit(self, position):
        # Charge advances of the audible media clock, never elapsed UI time.
        # A new seek or load explicitly resets the anchor. Ignore DAC jitter.
        if self.cur["id"] < 0:
            return
        delta = max(0.0, position - self._anchor)
        self._anchor += delta
        self.played += delta
        self.unwritten += delta
        if self.unwritten >= 10:
            self._store_time()

    def _transport_status(self):
        # Transport commands never consume the spectral meter. Older adapters
        # may only implement the regular status snapshot.
        read = getattr(self.engine, "transport_status", None)
        state = read() if read else None
        return state if isinstance(state, dict) else self.engine.status()

    def _sync(self, s=None):
        """Match a completed splice to its actual occurrence in the edited queue."""
        if not isinstance(s, dict):
            s = self._transport_status()
        slot = s.pop("_slot", None)
        mix_end = s.pop("_mixEnd", None)
        mixed = s.pop("_mixedSeconds", 0)
        mix_slot = s.pop("_mixSlot", None)
        progress = s.pop("mixProgress", None)
        if s.get("error") and not s.get("outputWaiting") and self._wanted:
            # A decoder fault is terminal. A missing sink can come back.
            self._wanted = False
            self.engine.pause(True)
        if self.cur and s["transitions"] != self.transitions and (slot is not None or self.prepared):
            self._credit(mix_end if mix_end is not None else self.cur["duration"])
            self.transitions = s["transitions"]
            target = self.prepared[0] if self.prepared else -1
            if slot is not None and (target < 0 or self._entries[target].slot != slot):
                target = next((i for i, item in enumerate(self._entries) if item.slot == slot), -1)
            if target >= 0:
                self._select(target, paused=not self._wanted, automatic=True, at=mixed)
            else:
                # A removal raced with the handoff. The output is still on
                # the removed track, so actually load its replacement.
                if self.prepared:
                    self._select(self.prepared[0], paused=not self._wanted)
                else:
                    self._select(self.index, paused=True, at=self.cur["duration"])
                fresh = self._transport_status()
                fresh.pop("_slot", None)
                return fresh
        if self.cur:
            self._credit(s["position"])
        if (progress is not None and self.prepared and mix_slot == self._entries[self.prepared[0]].slot
                and self.settings["smartMix"] and not self.settings["pureListening"]):
            s["mix"] = dict(progress=progress, next=self.prepared[1])
        return s

    def _seek(self, seconds):
        self._anchor = max(0, min(seconds, self.cur["duration"]))
        self._queue_finished = False
        self._seek_to_end = self._anchor >= self.cur["duration"] > 0
        self.engine.seek(self._anchor)

    def _step(self, delta=1, automatic=False):
        if not self.queue:
            return -1
        if not automatic:
            return (self.index + delta) % len(self.queue)
        return self._automatic_index(self.index, self.index + 1)

    def _automatic_index(self, index, following):
        if self.settings["repeat"] == "one":
            if self.is_interlude(following):
                return following
            current = self._entries[index]
            if current.id < 0 and self._preview_origin:
                current = self._preview_origin.entry
            if current.run and (current.interlude or following < len(self.queue)):
                # This selection started immediately, so continue at the next
                # original slot. Explicit album inserts still repeat their anchor.
                return following % len(self.queue)
            while self.is_interlude(index):
                index -= 1
            return index if index >= 0 else following % len(self.queue)
        if following >= len(self.queue) and self.settings["repeat"] == "off":
            return -1
        return following % len(self.queue)

    def upcoming_ids(self, limit=3):
        """Predict distinct local tracks without changing the queue or touching the decoder."""
        with self.lock:
            if not self.cur or self.loop or limit <= 0:
                return ()
            ids = []
            index, following = self.index, self.index + 1
            end = len(self.queue)
            # Shuffle is already reflected in the queue. Visit at most one cycle.
            for _ in range(len(self.queue)):
                target = self._automatic_index(index, following)
                if target < 0 or target == index:
                    break
                if target == 0 and following == len(self.queue):
                    # Wrapping must skip the played prefix of a temporary album
                    # that will have been removed by the time we get back to it.
                    end = self.index
                    while self.is_interlude(end) and self.is_interlude(end - 1):
                        end -= 1
                    following = 0
                if target >= end:
                    break
                track_id = self.queue[target]
                if track_id > 0 and track_id != self.cur["id"] and track_id not in ids:
                    ids.append(track_id)
                    if len(ids) == limit:
                        break
                # A repeat-one return to the anchor retires the inserted block.
                index, following = target, max(following, target + 1)
            return tuple(ids)

    def _prepare(self, inserted=None):
        i = self._step(automatic=True) if self.cur and not self.loop else -1
        track = self.lib.get(self.queue[i]) if i >= 0 else None
        if track and not track["missing"]:
            self.prepared = (i, track)
            path, gain, slot = track["path"], track["gainDb"], self._entries[i].slot
        else:
            self.prepared = None
            path, gain, slot = None, 0, None
        self.mix.prepare(slot)
        publish = getattr(self.engine, "prepare_slot", None)
        if publish is None:
            self.engine.prepare(path, gain)
        elif publish(path, gain, slot, self.transitions) is False:
            # The callback already committed a different occurrence while
            # we were fetching metadata. Keep "play next" after that song.
            state = self._transport_status()
            if inserted and state["_slot"] != slot:
                self._rebase_insert(inserted, state["_slot"])
            self._sync(state)

    def _rebase_insert(self, inserted, slot):
        current = self._entries[self.index]
        actual = next((e for e in self._entries if e.slot == slot), None)
        if not actual or actual is current:
            return
        moving = set(inserted)

        def follow(order):
            kept = [entry for entry in order if entry not in moving]
            at = kept.index(actual) + 1
            kept[at:at] = inserted
            return kept

        natural = follow(self._natural) if self.settings["shuffle"] else None
        self._replace_queue(follow(self._entries), natural)
        self.index = self._entries.index(current)

    def _select(self, i, paused=False, at=0, automatic=False):
        self.mix.reset()
        self._store_time()
        if self.cur and self.cur["id"] < 0:
            target = self.queue[i] if 0 <= i < len(self.queue) else 0
            if target != self.cur["id"]:
                self.notes.pop(str(self.cur["id"]), None)
            if target >= 0:
                if self.index >= 0 and self.queue[self.index] < 0:
                    # Resume regular interlude handling from the interrupted slot.
                    i -= int(i > self.index)
                    self._detach_preview()
                self._preview_origin = None
        if self.is_interlude(self.index) and not self.is_interlude(i):
            i = self._finish_interlude(i)
        elif self.is_interlude(self.index) and i == self.index + 1:
            run = self._entries[self.index].run
            if (run and self._entries[i].run != run
                    and not any(self.is_interlude(j) and self._entries[j].run == run
                                for j in range(i, len(self.queue)))):
                # Retire only the inner run when an interrupted selection resumes.
                i = self._finish_interlude(i, run)
        self.loop = None
        self.played = self.unwritten = 0.0
        self.counted = False
        self.cur = self.lib.get(self.queue[i]) if 0 <= i < len(self.queue) else None
        self.index = i if self.cur else -1
        self._anchor = max(0, min(at, self.cur["duration"])) if self.cur else 0.0
        self._queue_finished = self._seek_to_end = False
        self._wanted = bool(self.cur and not paused)
        if self.cur:
            if not automatic:
                self.engine.load(self.cur["path"], paused, self._anchor, self.cur["gainDb"])
                self.transitions = 0
            self._prepare()
        else:
            self.engine.stop()
            self.prepared = None
        self._schedule()

    def start(self, opts, track_id=None, randomize=False, *, ordered=False):
        ids = self.lib.query_ids({**opts, "missing": False})
        if not ids:
            raise ValueError("没有可以播放的曲目")
        # Decide from all playable results, before applying a page's shuffle
        # command. A single selection must not reorder the surrounding queue.
        if len(ids) == 1:
            if track_id is not None and (type(track_id) is not int or track_id != ids[0]):
                raise ValueError("曲目列表已变化，请重新选择")
            self._play_run(ids, _SINGLE)
            return
        with self.lock:
            self._sync()
            natural = [_Entry(i) for i in ids]
            entries = natural[:]
            if randomize:
                self.settings["shuffle"] = True
            elif ordered:
                self.settings["shuffle"] = False
            if self.settings["shuffle"]:
                random.shuffle(entries)
                if track_id in ids:
                    chosen = natural[ids.index(track_id)]
                    entries.remove(chosen)
                    entries.insert(0, chosen)
            self._replace_queue(entries, natural)
            self._select(self.queue.index(track_id) if track_id in self.queue else 0)

    def play_preview(self, track_id):
        """Audition one in-memory track in the ordinary transport and queue."""
        with self.lock:
            if type(track_id) is not int or track_id >= 0 or not self.lib.get(track_id):
                raise ValueError("试听已失效，请重新加载")
            state = self._sync()
            if self.cur and self.cur["id"] < 0:
                # Reuse this slot in both orders without losing the original clock.
                self._entries[self.index].id = self.queue[self.index] = track_id
                self.queue_version += 1
                self._select(self.index)
                return
            origin = self._entries[self.index] if self.cur else None
            if origin:
                self._preview_origin = _PreviewOrigin(
                    origin, 0.0 if state["ended"] else state["position"], not self._play_requested(state)
                )
            entry = _Entry(track_id, interlude=origin is not None)
            at = self.index + 1
            entries = self._entries[:at] + [entry] + self._entries[at:]
            natural = None
            if self.settings["shuffle"] and origin:
                slot = self._natural.index(origin) + 1
                natural = self._natural[:slot] + [entry] + self._natural[slot:]
            self._replace_queue(entries, natural)
            self._select(at)

    def cancel_preview(self, track_id):
        """Roll back a failed buffer only if its exact audition is still active."""
        with self.lock:
            if self.dead.is_set() or type(track_id) is not int or track_id >= 0:
                return
            state = self._sync()
            if self.cur and self.cur["id"] == track_id:
                self._edit_positions([self.index], state)

    def _detach_preview(self):
        """Remove just the audition, preserving any surrounding album/artist run."""
        origin = self._preview_origin
        self._replace_queue(self._entries[:self.index] + self._entries[self.index + 1:],
                            [item for item in self._natural if item.id > 0])
        if origin and origin.entry in self._entries:
            self.index = self._entries.index(origin.entry)

    def play_artist(self, opts, track_id=None, randomize=False):
        self._play_collection("artist", opts, track_id, randomize)

    def play_album(self, opts, track_id=None, randomize=False):
        self._play_collection("album", opts, track_id, randomize)

    def _play_collection(self, kind, opts, track_id, randomize):
        """Play a detail view now, returning to the next original slot at the end."""
        label = "专辑" if kind == "album" else "艺术家"
        name = opts.get(kind) if isinstance(opts, dict) else None
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"请选择{label}")
        release = opts.get("releaseKey") if kind == "album" else None
        key = (kind, release if isinstance(release, str) and release.strip() else name)
        if kind == "album" and not opts.get("sort"):
            opts = {**opts, "sort": "album"}
        # Use the same filters and order as the detail view, across all virtual
        # pages. Fetch only IDs and never hold the player lock during this query.
        ids = self.lib.query_ids({**opts, "missing": False})
        if not ids:
            raise ValueError(f"该{label}没有可播放的曲目")
        if randomize:
            random.shuffle(ids)
        if track_id is not None:
            if type(track_id) is not int:
                raise ValueError("请选择有效的曲目")
            try:
                start = ids.index(track_id)
            except ValueError:
                raise ValueError("曲目列表已变化，请重新选择") from None
            ids = ids[start:] + ids[:start]
        self._play_run(ids, key, legacy=(kind, name))

    def _play_run(self, ids, key, legacy=None):
        """Insert a temporary selection into both the playing and natural orders."""
        with self.lock:
            self._sync()
            if self.cur and self.cur["id"] < 0:
                self._detach_preview()
            if key == _SINGLE and self.index >= 0:
                # Reuse only the current or immediately following occurrence.
                # Jumping to a more distant copy would skip intervening songs.
                following = self.index + 1
                if following == len(self.queue) and self.settings["repeat"] != "off":
                    following = 0
                for at in (self.index, following):
                    if at < len(self.queue) and self.queue[at] == ids[0]:
                        self._select(at)
                        return
            replaceable = {key}
            if legacy is not None and key != legacy:
                # v0.5.0 saved album runs by title. Only retire the old run
                # if every occurrence belongs to the selected release. A
                # same-named run spanning several releases must stay intact.
                previous = {entry.id for entry in self._entries if entry.run == legacy}
                if previous and previous.issubset(ids):
                    replaceable.add(legacy)
            # Starting from empty makes this selection the regular queue. Rotate
            # it in place only while it still contains exactly this selection.
            if not self._entries or (
                len(self.queue) == len(ids)
                and all(not item.interlude and item.run in replaceable for item in self._entries)
                and Counter(self.queue) == Counter(ids)
            ):
                self._replace_queue([_Entry(i, run=None if key == _SINGLE else key) for i in ids])
                self._select(0)
                return
            current = self._entries[self.index] if self.index >= 0 else None
            run = [_Entry(i, True, key) for i in ids]

            def splice(order):
                # Only replace a previous temporary run. Regular slots can
                # have the same metadata and track ID as the inserted songs.
                kept, at = [], 0
                for item in order:
                    if not item.interlude or item.run not in replaceable:
                        kept.append(item)
                    if item is current:
                        at = len(kept)
                kept[at:at] = run
                return kept, at

            entries, at = splice(self._entries)
            natural = splice(self._natural)[0] if self.settings["shuffle"] else None
            self._replace_queue(entries, natural)
            self._select(at)

    def _finish_interlude(self, target, run=None):
        """Discard the temporary block while keeping the exact destination slot."""
        start = end = self.index
        while self.is_interlude(start - 1) and (not run or self._entries[start - 1].run == run):
            start -= 1
        while self.is_interlude(end) and (not run or self._entries[end].run == run):
            end += 1
        removed = set(self._entries[start:end])
        self._replace_queue(self._entries[:start] + self._entries[end:],
                            [item for item in self._natural if item not in removed])
        return target if target < start else target - len(removed)

    def _check_version(self, version, required=False):
        if version is None and not required:
            return
        if type(version) is not int or version != self.queue_version:
            raise ValueError("播放队列已变化，请重新选择")

    def insert_album(self, ids, version=None):
        self._add_tracks(ids, True, version, album=True)

    def open_files(self, ids):
        """Play Explorer's selection immediately and keep the original queue."""
        self._add_tracks(ids, True, None, album=True, play_now=True)

    def _add_tracks(self, ids, after_current, version, album=False, *, play_now=False):
        if not _ids(ids) or not ids:
            raise ValueError("请选择要加入的曲目")
        if any(not track or track["missing"] for track in self.lib.get_many(ids)):
            raise ValueError("曲目不存在")
        with self.lock:
            self._sync()
            self._check_version(version)
            if play_now and self.cur and ids == [self.cur["id"]]:
                self._select(self.index)
                return
            temporary = album and any(item.id > 0 for item in self._entries)
            extra = [_Entry(i, temporary) for i in ids]
            if not self.cur:
                self._replace_queue(extra)
                self._select(0, paused=not album)
                return
            current = self.index
            at = current + 1 if after_current else len(self.queue)
            entries = self._entries[:at] + extra + self._entries[at:]
            natural = None
            if self.settings["shuffle"]:
                slot = self._natural.index(self._entries[current]) + 1 if after_current else len(self._natural)
                natural = self._natural[:slot] + extra + self._natural[slot:]
            self._replace_queue(entries, natural)
            self.index = current
            if play_now:
                self._select(at)
                return
            self._prepare(inserted=extra if after_current else None)
            self._schedule()

    def _edit_positions(self, indices, state, *, to=None):
        if not _positions(indices, len(self.queue)) or not indices:
            raise ValueError("请选择有效的队列位置")
        selected = set(indices)
        retained = [e for i, e in enumerate(self._entries) if i not in selected]
        items = [self._entries[i] for i in sorted(indices)]
        current = self._entries[self.index]
        removing_current = to is None and self.index in selected
        next_index = self.index - sum(i < self.index for i in indices)
        if to is not None:
            # 'to' is a gap in the original list. Extract the selected slots
            # before translating it, so downward drags don't overshoot.
            if type(to) is not int or not 0 <= to <= len(self.queue):
                raise ValueError("无效的队列目标位置")
            at = to - sum(i < to for i in indices)
            retained[at:at] = items
            if retained == self._entries:
                return
            natural = self._natural
        else:
            removed = set(items)
            if retained and all(e.interlude for e in retained):
                for e in retained:
                    e.interlude = False
            elif removing_current and current.id > 0 and current.interlude and (
                next_index == len(retained) or not retained[next_index].interlude
            ):
                # Deleting the last remaining song of the interlude is also
                # an exit. Drop its played prefix just as a normal advance does.
                end = next_index
                while next_index and retained[next_index - 1].interlude:
                    next_index -= 1
                removed.update(retained[next_index:end])
                del retained[next_index:end]
            natural = [e for e in self._natural if e not in removed]
        self._replace_queue(retained, natural)
        if removing_current:
            origin = self._preview_origin
            if origin and origin.entry in retained:
                self._select(retained.index(origin.entry), paused=origin.paused, at=origin.position)
            else:
                self._select(min(next_index, len(retained) - 1), not self._wanted or bool(state["error"]))
            return
        self.index = retained.index(current)
        self._prepare()
        self._schedule()

    def change_queue(self, action, value=None, version=None):
        if action in ("append", "insert", "appendMany", "insertMany"):
            ids = value if action.endswith("Many") else [value]
            self._add_tracks(ids, action.startswith("insert"), version)
            return
        with self.lock:
            s = self._sync()
            self._check_version(version, required=action in ("move", "removeMany"))
            if action == "jump":
                if type(value) is int and 0 <= value < len(self.queue):
                    self._select(value)
                return
            if action == "clear":
                self._replace_queue([])
                self._select(-1)
                return
            if action in ("remove", "removeMany"):
                self._edit_positions([value] if action == "remove" else value, s)
                return
            if action == "move" and isinstance(value, dict) and type(value.get("to")) is int:
                self._edit_positions(value.get("indices"), s, to=value["to"])
                return
            raise ValueError("无效的播放队列操作")

    def reconcile(self):
        # Hiding a folder changes future queues, not the one already playing.
        valid = set(self.lib.present_ids())
        with self.lock:
            state = self._sync()
            # A preview may have registered while the database read was in flight.
            missing = [i for i, track in enumerate(self.queue)
                       if track not in valid and not (track < 0 and self.lib.get(track))]
            if not self.cur and not self._awaiting_first_import:
                return
            if not self.cur or len(missing) == len(self.queue):
                self.reset()
                return
            if missing:
                self._edit_positions(missing, state)
                if self.cur:
                    self.cur = self.lib.get(self.cur["id"])
                return
            self.cur = self.lib.get(self.cur["id"])
            self._prepare()
            self._schedule()

    def update(self, opts):
        with self.lock:
            self._sync()
            values = validated_settings(opts)
            self.engine.configure(values)
            shuffle = self.settings["shuffle"]
            self.settings.update(values)
            if {"smartMix", "pureListening", "replaygain"} & values.keys():
                self.mix.reset(clear=True)
            if self.settings["shuffle"] != shuffle and self.cur:
                current = self._entries[self.index]
                entries = self._natural
                if self.settings["shuffle"]:
                    # A temporary album travels with the song it follows.
                    groups = []
                    for item in entries:
                        if not item.interlude or not groups:
                            groups.append([])
                        groups[-1].append(item)
                    group = next(g for g in groups if current in g)
                    groups.remove(group)
                    random.shuffle(groups)
                    entries = group + [item for g in groups for item in g]
                self._replace_queue(entries, self._natural)
                self.index = entries.index(current)
            if "repeat" in opts or "shuffle" in opts:
                self._prepare()
            self._schedule()

    def _play_requested(self, state):
        # Seeking reloads the decoder and briefly stops the audible clock.
        # The button should still offer exactly what the next toggle will do.
        return bool(self.cur and self._wanted and not state["ended"]
                    and (not state.get("error") or state.get("outputWaiting")))

    def command(self, action, value=None):
        with self.lock:
            if self.dead.is_set():
                return
            if action == "sleep":
                self.sleep_at = time.monotonic() + 60 * value if value else 0
                return
            if not self.cur and action in ("play", "toggle", "next", "previous"):
                self.reset()
            if not self.cur:
                return
            s = self._sync()
            if action in ("next", "previous"):
                i = self._step(1 if action == "next" else -1)
                origin = self._preview_origin
                resume = action == "previous" and origin and self._entries[i] is origin.entry
                self._select(i, at=origin.position if resume else 0)
            if action in ("play", "pause", "toggle", "stop"):
                pause = action in ("pause", "stop") or action == "toggle" and self._play_requested(s)
                self._wanted = not pause
                if not pause and s["ended"]:
                    self._select(self.index)
                else:
                    self.engine.pause(pause)
                if pause:
                    self._sync()
                    self._store_time()
                if action == "stop":
                    self.loop = None
                    self._prepare()
                    self._seek(0)
            if action == "seek":
                if self.loop and not self.loop[0] <= value < self.loop[1]:
                    self.loop = None
                    self._prepare()
                self._seek(value)
            if action == "loop":
                if value and not (
                    len(value) == 2
                    and 0 <= value[0] < value[1] <= self.cur["duration"]
                    and value[1] - value[0] >= 0.3 - 1e-9
                ):
                    raise ValueError("循环终点应比起点晚至少 0.3 秒")
                self.loop = value
                self._prepare()
                if value:
                    self._seek(value[0])
            self._schedule()

    def _run(self):
        while not self.dead.wait(0.075):
            try:
                with self.lock:
                    self._tick()
            except Exception:
                logging.exception("Playback monitor")
                self.dead.wait(1)

    def _tick(self):
        t = time.monotonic()
        # The 75 ms monitor never consumes levels. Keep status-only clocks usable.
        read = self._transport_status
        s = self._sync(read())
        if self.settings["smartMix"] and self._wanted:
            self.mix.tick(s)
        if self.sleep_at and t >= self.sleep_at:
            self.sleep_at = 0
            self.command("pause")
            s = read()
        if self.cur and self._wanted:
            if self.loop and (s["playing"] and s["position"] >= self.loop[1] or s["ended"]):
                self._seek(self.loop[0])
            elif s["ended"]:
                i = self._step(automatic=True)
                if i >= 0:
                    self._select(i)
                elif self._preview_origin and self._preview_origin.entry in self._entries:
                    origin = self._preview_origin
                    self._select(self._entries.index(origin.entry), paused=True, at=origin.position)
                elif self.is_interlude(self.index):
                    # Repeat is off and the album followed the final ordinary track.
                    i = self.index
                    while self.is_interlude(i):
                        i -= 1
                    self._select(i, paused=True)
                else:
                    # EOF can also precede a splice or a loop. Only this branch
                    # has actually exhausted the queue without a successor.
                    self._queue_finished = not self._seek_to_end
                    self._wanted = False
                    self.engine.pause(True)
                    self._store_time()
        key = (
            self.cur and (self.cur["id"], self.cur["title"], self.cur["artist"], self.cur["album"]),
            s["playing"],
        )
        if self.media and key != self._media_key:
            self._media_key = key
            self.media.update(
                self.cur, s["playing"], self.lib.cover(self.cur["id"], 256) if self.cur else None
            )
        # A pause fade may outlast the save debounce. Persist the last
        # audible frame, including any listening time accrued during the tail.
        if self.update_at and t >= self.update_at and not s.get("fadingOut"):
            if not self._wanted:
                self._store_time()
            self._save()
        elif s["playing"] and t - self._checkpoint > 25:
            self._save()

    def status(self, *, meters=True):
        with self.lock:
            read = self.engine.status if meters else self._transport_status
            state = self._sync(read())
            state.update(
                track=self.cur,
                playRequested=self._play_requested(state),
                queueFinished=self._queue_finished and state["ended"],
                revision=self.revision,
                queueVersion=self.queue_version,
                shuffle=self.settings["shuffle"],
                index=self.index,
                count=len(self.queue),
                loop=self.loop,
                sleep=max(0, self.sleep_at - time.monotonic()),
            )
            return state

    def close(self):
        self.dead.set()
        self.worker.join(timeout=1.0)
        with self.lock:
            try:
                try:
                    self._save()
                finally:
                    self._store_time()
            finally:
                self.engine.close()
                if self.media:
                    self.media.close()


def _ids(items):
    return isinstance(items, list) and all(type(x) is int and 0 < x < 2**63 for x in items)


def _positions(items, length):
    return (isinstance(items, list) and len(items) <= length and
            all(type(i) is int and 0 <= i < length for i in items) and len(set(items)) == len(items))
