"""Optional Windows System Media Transport Controls for a custom PCM renderer."""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from queue import SimpleQueue
import sys
import threading
from typing import Callable


def _thumbnail(path):
    # Hand Windows a copy. The shell does not need the source path or file handle.
    from winrt.windows.storage.streams import (
        DataWriter,
        InMemoryRandomAccessStream,
        RandomAccessStreamReference,
    )

    with Path(path).open("rb") as source:
        data = source.read(4 * 1024 * 1024 + 1)
    if not data or len(data) > 4 * 1024 * 1024:
        return None
    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    try:
        writer.write_bytes(data)
        writer.store_async().get()
        writer.detach_stream()
    finally:
        writer.close()
    stream.seek(0)
    return RandomAccessStreamReference.create_from_stream(stream)


class MediaControls:
    """All WinRT calls live on one MTA thread, independent of audio and the WebView."""

    def __init__(self, callback: Callable[[str], None]):
        self._callback = callback
        self._events = SimpleQueue()
        self._closed = threading.Event()
        self.available = False
        self.error = ""
        self._worker = None
        if sys.platform == "win32":
            self._worker = threading.Thread(target=self._run, name="Windows SMTC", daemon=True)
            self._worker.start()

    def update(self, track: dict | None, playing: bool, cover_path: str | None = None):
        if self._worker and not self._closed.is_set():
            # Snapshot only the fields exposed in the system playback panel.
            metadata = (
                None
                if not track
                else (
                    str(track.get("title") or "")[:1024],
                    str(track.get("artist") or "")[:1024],
                    str(track.get("album") or "")[:1024],
                    str(track.get("albumArtist") or "")[:1024],
                    cover_path,
                )
            )
            self._events.put((metadata, bool(playing)))

    def close(self):
        self._closed.set()
        self._events.put(None)
        if self._worker and self._worker is not threading.current_thread():
            self._worker.join(timeout=1.5)

    def _run(self):
        try:
            from winrt.runtime import ApartmentType, init_apartment, uninit_apartment

            init_apartment(ApartmentType.MULTI_THREADED)
            try:
                self._session()
            finally:
                uninit_apartment()
        except Exception as exc:
            # Includes Windows N without Media Feature Pack, or no PyWinRT installed.
            self.error = str(exc)
        finally:
            self.available = False
            self._closed.set()

    def _session(self):
        from winrt.windows.media import MediaPlaybackStatus, MediaPlaybackType
        from winrt.windows.media import SystemMediaTransportControlsButton as Button
        from winrt.windows.media.playback import MediaPlayer

        commands = {
            Button.PLAY: "play",
            Button.PAUSE: "pause",
            Button.STOP: "stop",
            Button.NEXT: "next",
            Button.PREVIOUS: "previous",
        }

        def pressed(sender, args):
            # WinRT can call back on a system thread. Do not call application code there.
            command = commands.get(args.button)
            if command and not self._closed.is_set():
                self._events.put(command)

        # This object has no media source. Only the main engine plays audio.
        player = MediaPlayer()
        token = None
        controls = None
        try:
            player.command_manager.is_enabled = False
            controls = player.system_media_transport_controls
            controls.is_enabled = False
            for name in commands.values():
                setattr(controls, f"is_{name}_enabled", True)
            token = controls.add_button_pressed(pressed)
            display = controls.display_updater
            current = None
            self.available = True
            while not self._closed.is_set():
                event = self._events.get()
                if event is None or self._closed.is_set():
                    break
                if isinstance(event, str):
                    if current is not None:
                        try:
                            self._callback(event)
                        except Exception as exc:
                            self.error = str(exc)
                    continue
                metadata, playing = event
                if metadata is None:
                    if current is not None:
                        controls.playback_status = MediaPlaybackStatus.CLOSED
                        controls.is_enabled = False
                        display.clear_all()
                        display.update()
                        current = None
                    continue
                if current is None and not playing:
                    # Restoring the previous selection at startup must not take media focus.
                    continue
                if current != metadata:
                    display.clear_all()
                    display.type = MediaPlaybackType.MUSIC
                    props = display.music_properties
                    props.title, props.artist, props.album_title, props.album_artist, cover = metadata
                    if cover:
                        with suppress(Exception):
                            image = _thumbnail(cover)
                            if image:
                                display.thumbnail = image
                    display.update()
                    if current is None:
                        controls.is_enabled = True
                    current = metadata
                controls.playback_status = (
                    MediaPlaybackStatus.PLAYING if playing else MediaPlaybackStatus.PAUSED
                )
        finally:
            if token is not None:
                with suppress(Exception):
                    controls.remove_button_pressed(token)
            if controls is not None:
                with suppress(Exception):
                    controls.playback_status = MediaPlaybackStatus.CLOSED
                    controls.is_enabled = False
            player.close()
