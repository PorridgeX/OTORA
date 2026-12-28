"""Playback coordinator. The desktop, tray and SMTC all drive this state machine."""

from collections import Counter, defaultdict, deque
from copy import deepcopy
from dataclasses import dataclass
import json
import logging
import math
import os
from pathlib import Path
import random
import threading
import time

from .engine import FADE_FIELDS, Engine, migrate_device, valid_fade_ms, validate_fades
from .media import MediaControls

DEFAULTS = dict(
    volume=0.44,
    preamp=0,
    eq=[0] * 10,
    replaygain=False,
    fadeInMs=0,
    fadeOutMs=0,
    device=-1,
    shuffle=False,
    repeat="all",
    theme="light",
    accent="#ffe334",
    coverAccent=False,
    artistPhotos=True,
    motion=True,
    progressStyle="wave",
    density="normal",
    lyricSize=29,
    lyricWeight=None,  # Use the original type weight of the selected layout.
    lyricStyle="ambient",
    lyricLayout="diagonal",
    autoHideLyrics=True,
    autoBrightness=True,
    lyricBrightness=44,
    ambientPulse=125,
    ambientRichness=100,
    lyricBlur=100,
    lyricGlow=100,
    lyricInk="auto",
    onlineLyrics=True,
    autoAlignLyrics=True,
    audioWordTiming=True,
    hideLyricCredits=True,
    translations=True,
    tray=False,
    spectrum=True,
    resume=True,
    font="auto",
    presets={},
    browseLayouts={},
)

_LYRIC_RANGES = {
    "lyricSize": (range(16, 49), "歌词字号"),
    "lyricWeight": (range(300, 901, 10), "歌词字重"),
    "lyricBrightness": (range(101), "背景亮度"),
    "ambientPulse": (range(0, 201, 5), "沉浸背景呼吸幅度"),
    "ambientRichness": (range(0, 201, 5), "沉浸背景色彩丰富度"),
    "lyricBlur": (range(201), "歌词模糊强度"),
    "lyricGlow": (range(201), "歌词高亮流光强度"),
}

_LAYOUT_PAGES = frozenset((
    "songs", "artist", "album", "folder", "favorites", "history", "search",
    "playlists", "playlist", "artistDetail", "albumDetail", "folderDetail",
))


def _valid_lyric_value(key, value):
    if key == "lyricWeight" and value is None:
        return True
    return type(value) is int and value in _LYRIC_RANGES[key][0]


def _layouts(value):
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if k in _LAYOUT_PAGES and v in ("list", "grid")}


@dataclass(eq=False, slots=True)
class _Entry:
    """Each occurrence has its own identity, including copies of the playing track."""

    id: int
    interlude: bool = False
    run: tuple[str, str] | None = None  # (scope, name) for an immediate selection


class Player:
    def __init__(self, lib, data, *, engine=None, media=True):
        self.lib, self.data = lib, Path(data)
        self.lock = threading.RLock()
        self.dead = threading.Event()
        self.config = self.data / "session.json"
        try:
            saved = json.loads(self.config.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        self.settings = deepcopy(DEFAULTS)
        if isinstance(saved.get("settings"), dict):
            # Drop obsolete options on load, just as for live configuration.
            self.settings.update({k: v for k, v in saved["settings"].items() if k in DEFAULTS})
        self.settings["browseLayouts"] = _layouts(self.settings["browseLayouts"])
        if not isinstance(self.settings["coverAccent"], bool):
            self.settings["coverAccent"] = False
        for key in ("audioWordTiming", "autoHideLyrics", "onlineLyrics", "autoAlignLyrics",
                    "autoBrightness", "artistPhotos", "hideLyricCredits"):
            if not isinstance(self.settings[key], bool):
                self.settings[key] = DEFAULTS[key]
        for key in _LYRIC_RANGES:
            if not _valid_lyric_value(key, self.settings[key]):
                self.settings[key] = DEFAULTS[key]
        for key in FADE_FIELDS:
            if not valid_fade_ms(self.settings[key]):
                self.settings[key] = DEFAULTS[key]
        if self.settings["lyricInk"] not in ("auto", "white", "black"):
            self.settings["lyricInk"] = DEFAULTS["lyricInk"]
        if self.settings["lyricStyle"] not in ("classic", "ambient"):
            self.settings["lyricStyle"] = DEFAULTS["lyricStyle"]
        if self.settings["lyricLayout"] not in ("vertical", "diagonal"):
            self.settings["lyricLayout"] = DEFAULTS["lyricLayout"]
        if self.settings["progressStyle"] not in ("wave", "line"):
            self.settings["progressStyle"] = DEFAULTS["progressStyle"]
        self.notes = saved["notes"] if isinstance(saved.get("notes"), dict) else {}
        self.engine = engine or Engine()
        if engine is None:
            self.settings["device"] = migrate_device(self.settings["device"])
        try:
            self.engine.configure(self.settings)
        except (ValueError, TypeError):
            self.settings = deepcopy(DEFAULTS)
            self.engine.configure(self.settings)
        self.queue_version = 0
        self._restore_queue(saved)
        self.cur = self.prepared = self.loop = None
        self.revision = self.transitions = 0
        self.update_at = self.sleep_at = 0
        self.played = self.unwritten = 0.0
        self.counted = False
        self._anchor = 0.0
        self._wanted = False
        self._checkpoint = time.monotonic()
        self._media_key = None
        self.media = MediaControls(self.command) if media else None
        i = saved.get("index", -1)
        restored = self.lib.get(self.queue[i]) if type(i) is int and 0 <= i < len(self.queue) else None
        if saved.get("queue") == [] and i == -1:
            self._select(-1, True)
        elif not restored or restored["missing"]:
            self.reset()
        else:
            at = saved.get("position", 0) if self.settings["resume"] else 0
            if not isinstance(at, (int, float)) or not math.isfinite(at):
                at = 0
            self._select(i, True, at)
        self.worker = threading.Thread(target=self._run, daemon=True, name="Listening session")
        self.worker.start()

    def _schedule(self):
        self.revision += 1
        self.update_at = time.monotonic() + 0.65

    def _replace_queue(self, entries, natural=None):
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
        if not _ids(ids):
            ids = []
        entries = [_Entry(i) for i in ids]
        temporary = saved.get("interlude")
        if _positions(temporary, len(ids)) and len(temporary) < len(ids):
            for i in temporary:
                entries[i].interlude = True
        for kind in ("artist", "album"):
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
        self._replace_queue(entries, natural)

    def _save(self):
        s = self._sync()
        # Keep older artistRuns sessions readable, even for self-titled albums.
        temporary, runs = [], {"artist": defaultdict(list), "album": defaultdict(list)}
        for i, entry in enumerate(self._entries):
            if entry.interlude:
                temporary.append(i)
            if entry.run:
                kind, name = entry.run
                runs[kind][name].append(i)
        state = dict(
            queue=self.queue,
            interlude=temporary,
            index=self.index,
            position=0 if s["ended"] else s["position"],
            settings=self.settings,
            notes=self.notes,
        )
        for kind, groups in runs.items():
            if groups:
                state[kind + "Runs"] = groups
        if self.settings["shuffle"] and self._natural != self._entries:
            slots = {entry: i for i, entry in enumerate(self._entries)}
            state["naturalOrder"] = [slots[entry] for entry in self._natural]
        tmp = self.config.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, self.config)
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
        delta = max(0.0, position - self._anchor)
        self._anchor += delta
        self.played += delta
        self.unwritten += delta
        if self.unwritten >= 10:
            self._store_time()

    def _sync(self, s=None):
        """Observe a completed splice before changing its prepared queue slot."""
        if s is None:
            s = self.engine.status()
        if s.get("error") and not s.get("outputWaiting") and self._wanted:
            # A decoder fault is terminal. A missing sink can come back.
            self._wanted = False
            self.engine.pause(True)
        if self.cur and s["transitions"] != self.transitions and self.prepared:
            self._credit(self.cur["duration"])
            self.transitions = s["transitions"]
            self._select(self.prepared[0], paused=not self._wanted, automatic=True)
        if self.cur:
            self._credit(s["position"])
        return s

    def _seek(self, seconds):
        self._anchor = max(0, min(seconds, self.cur["duration"]))
        self.engine.seek(self._anchor)

    def _step(self, delta=1, automatic=False):
        if not self.queue:
            return -1
        if automatic and self.settings["repeat"] == "one":
            if self.is_interlude(self.index + 1):
                return self.index + 1
            current = self._entries[self.index]
            if current.run and (current.interlude or self.index + 1 < len(self.queue)):
                # This selection started immediately, so continue at the next
                # original slot. Explicit album inserts still repeat their anchor.
                return (self.index + 1) % len(self.queue)
            i = self.index
            while self.is_interlude(i):
                i -= 1
            return i if i >= 0 else (self.index + 1) % len(self.queue)
        i = self.index + delta
        if automatic and i >= len(self.queue) and self.settings["repeat"] == "off":
            return -1
        return i % len(self.queue)

    def _prepare(self):
        i = self._step(automatic=True) if self.cur and not self.loop else -1
        track = self.lib.get(self.queue[i]) if i >= 0 else None
        if track and not track["missing"]:
            self.prepared = (i, track)
            self.engine.prepare(track["path"], track["gainDb"])
        else:
            self.prepared = None
            self.engine.prepare(None)

    def _select(self, i, paused=False, at=0, automatic=False):
        self._store_time()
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

    def start(self, opts, track_id=None, randomize=False):
        ids = self.lib.query_ids({**opts, "missing": False})
        if not ids:
            raise ValueError("没有可以播放的曲目")
        with self.lock:
            self._sync()
            natural = [_Entry(i) for i in ids]
            entries = natural[:]
            if randomize:
                self.settings["shuffle"] = True
            if self.settings["shuffle"]:
                random.shuffle(entries)
                if track_id in ids:
                    chosen = natural[ids.index(track_id)]
                    entries.remove(chosen)
                    entries.insert(0, chosen)
            self._replace_queue(entries, natural)
            self._select(self.queue.index(track_id) if track_id in self.queue else 0)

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
        key = (kind, name)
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

        with self.lock:
            self._sync()
            # Starting from empty makes this selection the regular queue. Rotate
            # it in place only while it still contains exactly this selection.
            if not self._entries or (
                len(self.queue) == len(ids)
                and all(not item.interlude and item.run == key for item in self._entries)
                and Counter(self.queue) == Counter(ids)
            ):
                self._replace_queue([_Entry(i, run=key) for i in ids])
                self._select(0)
                return
            current = self._entries[self.index] if self.cur else None
            run = [_Entry(i, True, key) for i in ids]

            def splice(order):
                # Only replace a previous temporary run. Regular slots can
                # have the same metadata and track ID as the inserted songs.
                kept, at = [], 0
                for item in order:
                    if not item.interlude or item.run != key:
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

    def _add_tracks(self, ids, after_current, version, album=False):
        if not _ids(ids) or not ids:
            raise ValueError("请选择要加入的曲目")
        if any(not track or track["missing"] for track in self.lib.get_many(ids)):
            raise ValueError("曲目不存在")
        with self.lock:
            self._sync()
            self._check_version(version)
            extra = [_Entry(i, album and self.cur is not None) for i in ids]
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
            self._prepare()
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
            elif removing_current and current.interlude and (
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
            missing = [i for i, track in enumerate(self.queue) if track not in valid]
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
            values = {k: v for k, v in opts.items() if k in DEFAULTS}
            validate_fades(values)
            if "browseLayouts" in values:
                values["browseLayouts"] = _layouts(values["browseLayouts"])
            if "coverAccent" in values and not isinstance(values["coverAccent"], bool):
                raise ValueError("封面取色应为开关值")
            if "artistPhotos" in values and not isinstance(values["artistPhotos"], bool):
                raise ValueError("联网获取艺术家图片应为开关值")
            if "audioWordTiming" in values and not isinstance(values["audioWordTiming"], bool):
                raise ValueError("音频逐字对齐应为开关值")
            if "hideLyricCredits" in values and not isinstance(values["hideLyricCredits"], bool):
                raise ValueError("自动隐藏非演唱信息应为开关值")
            if "autoHideLyrics" in values and not isinstance(values["autoHideLyrics"], bool):
                raise ValueError("自动隐藏控件应为开关值")
            if "onlineLyrics" in values and not isinstance(values["onlineLyrics"], bool):
                raise ValueError("自动联网匹配歌词应为开关值")
            if "autoAlignLyrics" in values and not isinstance(values["autoAlignLyrics"], bool):
                raise ValueError("自动对齐歌词应为开关值")
            if "autoBrightness" in values and not isinstance(values["autoBrightness"], bool):
                raise ValueError("自动亮度应为开关值")
            for key, (allowed, label) in _LYRIC_RANGES.items():
                if key in values and not _valid_lyric_value(key, values[key]):
                    step = f"，步长为 {allowed.step}" if allowed.step > 1 else ""
                    raise ValueError(f"{label}应为 {allowed.start} 到 {allowed[-1]} 的整数{step}")
            if "lyricInk" in values and values["lyricInk"] not in ("auto", "white", "black"):
                raise ValueError("未知的歌词颜色")
            if "lyricStyle" in values and values["lyricStyle"] not in ("classic", "ambient"):
                raise ValueError("未知的歌词样式")
            if "lyricLayout" in values and values["lyricLayout"] not in ("vertical", "diagonal"):
                raise ValueError("未知的歌词排列")
            if "progressStyle" in values and values["progressStyle"] not in ("wave", "line"):
                raise ValueError("未知的进度条样式")
            self.engine.configure(values)
            shuffle = self.settings["shuffle"]
            self.settings.update(values)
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
                self._select(self._step(1 if action == "next" else -1))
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
        read = getattr(self.engine, "transport_status", self.engine.status)
        s = self._sync(read())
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
                elif self.is_interlude(self.index):
                    # Repeat is off and the album followed the final ordinary track.
                    i = self.index
                    while self.is_interlude(i):
                        i -= 1
                    self._select(i, paused=True)
                else:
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

    def status(self):
        with self.lock:
            state = self._sync()
            state.update(
                track=self.cur,
                playRequested=self._play_requested(state),
                revision=self.revision,
                queueVersion=self.queue_version,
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
