"""Offline alignment benchmark. Prints aggregate metrics and optional numeric track IDs.

Run with the development Python and --library to test the local read-only index.
--speech uses only the offline Chinese Windows desktop voice with timed events.
Add --noise to stress-test the same cue times with random transient sounds.
--language ja selects Japanese songs and counts kana as well as kanji.
--pack DIR also tries an already downloaded model for the selected language, including fallback
in the reported accuracy. No model or media is ever requested online.
--code PATH selects a different OTORA checkout for a paired baseline run.
--library --ids ID --annotation FILE compares one local recording with a
same-version karaoke TTML or word-timed LRC. It does not associate the file.
LRC starts can be early or approximate. They cannot verify individual syllables.
As a proxy, the library test also joins adjacent lines, hides the second cue
and compares the predicted interior character to that held-out timestamp.
"""

import argparse
import inspect
import json
import re
import sqlite3
import sys
import tempfile
import time
import wave
from contextlib import closing
from pathlib import Path

import numpy as np

HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
JAPANESE = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\u3400-\u9fff々〇ー]")
SENTENCES = (
    "请把窗户轻轻地关好", "今天下午我们一起去图书馆", "门口放着两双蓝色的鞋子",
    "河边的长椅刚刚刷过油漆", "数一数桌上还有多少个杯子", "请沿着中间的指示牌往前走",
    "终于找到了那把备用钥匙", "书店旁边新开了一家茶馆", "小黄狗正在沙发上睡觉",
    "等红灯变成绿灯再过马路", "前面的售票窗口已经关闭", "帮我拿一下蓝色的文件夹",
)


def interference(pcm, hz):
    """Add reproducible low background noise and short, unsynchronized bursts."""
    rng = np.random.default_rng(1123)
    voice = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    noise = .12 * rng.normal(size=len(voice))
    for _ in range(round(len(voice) / hz * 5)):
        length = rng.integers(hz // 20, hz // 5)
        at = rng.integers(0, len(voice) - length)
        noise[at:at + length] += rng.normal(size=length) * np.exp(-np.linspace(0, 5, length))
    # Overall speech/noise ratio of 10 dB. Keep all peak levels in range.
    noise *= np.sqrt(np.mean(voice**2) / (10 * np.mean(noise**2)))
    combined = voice + noise
    return (combined * (32000 / abs(combined).max())).astype("<i2").tobytes()


def speech(folder, noise=False):
    """Create disposable Mandarin speech. Use progress events, not bookmark times."""
    import clr
    clr.AddReference("System.Speech, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35")
    from System.IO import MemoryStream
    from System.Speech.AudioFormat import (
        AudioBitsPerSample,
        AudioChannel,
        SpeechAudioFormatInfo,
    )
    from System.Speech.Synthesis import SpeechSynthesizer

    synth = SpeechSynthesizer()
    try:
        voice = next((v.VoiceInfo.Name for v in synth.GetInstalledVoices()
                      if v.Enabled and v.VoiceInfo.Culture.Name == "zh-CN"), None)
        if voice is None:
            raise RuntimeError("Install a zh-CN desktop voice to run the offline speech check.")
        synth.SelectVoice(voice)
        # Match the engine's event clock. SetOutputToWaveStream may resample
        # to 22.05 kHz without adjusting 16 kHz speech-progress timestamps.
        hz = 16000
        pcm = SpeechAudioFormatInfo(hz, AudioBitsPerSample.Sixteen, AudioChannel.Mono)
        starts = []

        def on_word(_, event):
            starts.append((event.AudioPosition.TotalSeconds, event.CharacterCount))

        synth.SpeakProgress += on_word
        for rate in (-3, 0, 2):
            synth.Rate = rate
            rows, chunks, offset = [], [], 0.0
            for text in SENTENCES:
                data = MemoryStream()
                synth.SetOutputToAudioStream(data, pcm)
                starts.clear()
                # Separate timestamp callbacks per character, but the voice
                # still reads each sentence in one call without added breaks.
                syllables = "".join(f'<mark name="{i}"/>{ch}' for i, ch in enumerate(text))
                synth.SpeakSsml('<speak version="1.0" xml:lang="zh-CN" '
                                f'xmlns="http://www.w3.org/2001/10/synthesis">{syllables}</speak>')
                synth.SetOutputToNull()
                chunks.append(bytes(data.ToArray()))
                data.Dispose()
                if len(starts) != len(text) or any(n != 1 for _, n in starts):
                    raise RuntimeError("This voice did not report per-character timing.")
                words = [{"text": char, "start": offset + instant} for char, (instant, _) in zip(text, starts)]
                offset += len(chunks[-1]) / (2 * hz)
                rows.append({"text": text, "words": words, "start": words[0]["start"], "end": offset})
            path = folder / f"speech{rate}.wav"
            with wave.open(str(path), "wb") as output:
                output.setparams((1, 2, hz, 0, "NONE", ""))
                recording = b"".join(chunks)
                output.writeframes(interference(recording, hz) if noise else recording)
            yield f"zh-CN {rate:+}", str(path), offset, rows, 0, False
    finally:
        synth.Dispose()


def karaoke(track, text):
    from resonance.lyrics import parse_lyrics

    duration = track["duration"]
    doc = parse_lyrics(text, duration)
    if not doc["synced"] or not any(row.get("words") for row in doc["lines"]):
        raise ValueError("The reference must contain timed syllables.")
    # Only the sentence starts will be available to the word estimator.
    # Even the original line end can leak the timing of the last character.
    rows = doc["lines"]
    for row, end in zip(rows, [r["start"] for r in rows[1:]] + [duration]):
        row["end"] = end
    return track["id"], track["path"], duration, rows, 0, False


def library(home, selected, annotation=None, *, language="zh"):
    from resonance.lyric_credits import credit_indices
    from resonance.lyric_timing import LyricTiming, resolve_source
    from resonance.online_lyrics import OnlineLyrics

    if language == "ja":
        from resonance.japanese_text import is_japanese

    # Never initialize Library here: a benchmark must not migrate a user's DB.
    uri = (home / "library.sqlite3").as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        tracks = [dict(row) for row in db.execute(
            "SELECT id,path,duration,title,album,artist,size FROM tracks WHERE missing=0 ORDER BY id"
        )]
    if annotation:
        if annotation.stat().st_size > 2 * 1024 * 1024:
            raise ValueError("Annotation must be at most 2 MiB.")
        for track in tracks:
            if track["id"] in selected:
                yield karaoke(track, annotation.read_text(encoding="utf-8-sig"))
        return
    session = home / "session.json"
    notes = json.loads(session.read_text(encoding="utf8")).get("notes", {}) if session.exists() else {}
    online, timing = OnlineLyrics(home), LyricTiming(home)
    for track in tracks:
        key = track["id"]
        if selected and key not in selected:
            continue
        note = notes.get(str(key), {})
        override = note.get("file")
        doc, _ = resolve_source(track, override, online, note.get("preferOnline", False))
        if language == "ja":
            # A cached automatic timeline must not become its own reference.
            doc = timing.apply(track, doc, override, {"audioWordTiming": False, "autoAlignLyrics": False})
        else:
            doc = timing.apply(track, doc, override)
        if not doc["synced"]:
            continue
        offset = note.get("offset") or 0
        credits = set(credit_indices(track, doc["lines"]))
        rows = [row for i, row in enumerate(doc["lines"])
                if i not in credits and 0 <= row["start"] - offset < track["duration"]]
        text = "".join(row["text"] for row in rows)
        if language == "ja":
            if len(JAPANESE.findall(text)) < 40 or not is_japanese([r["text"] for r in rows]):
                continue
        elif len(HAN.findall(text)) < 40 or len(re.findall(r"[\u3040-\u30ff]", text)) >= 3:
            continue
        yield key, track["path"], track["duration"], rows, offset, bool(doc.get("timedLocally"))


def markers(words, language="zh"):
    # A native word spanning multiple characters only certifies its first onset.
    units = JAPANESE if language == "ja" else HAN
    result, index = {}, 0
    for word in words:
        length = len(units.findall(word["text"]))
        if length:
            result[index] = word["start"]
            index += length
    return result


def _ctc(language):
    if language == "ja":
        from resonance import japanese_ctc
        return japanese_ctc
    from resonance import mandarin_ctc
    return mandarin_ctc


def joined_onsets(rows, features, duration, offset, pack, scores, language="zh"):
    from resonance.lyric_words import align_words

    units = JAPANESE if language == "ja" else HAN
    joined, references = [], []
    for left, right in zip(rows[::2], rows[1::2]):
        if not units.search(left["text"]) or not units.search(right["text"]):
            continue
        joined.append(dict(text=left["text"] + " " + right["text"], start=left["start"], end=right["end"]))
        references.append((len(units.findall(left["text"])), right["start"]))
    predicted = align_words(joined, features, duration, offset=offset)
    if scores is not None:
        from resonance.mandarin_ctc import overlay
        _, traces = _ctc(language).locate(scores, pack[1], joined, duration, offset=offset)
        predicted, _ = overlay(joined, traces, predicted, duration, offset=offset, bands=features)
    errors = []
    for words, (index, start) in zip(predicted, references, strict=True):
        guess = markers(words, language)
        if index in guess:
            errors.append(abs(guess[index] - start))
    return errors, len(references)


def measure(key, path, duration, rows, offset, manual, *, pack=None, check_joined=False, language="zh"):
    from resonance.lyric_alignment import align_audio, audio_features
    from resonance.lyric_words import align_words

    start = time.perf_counter()
    features = audio_features(path, duration)
    source = [dict(text=row["text"], start=row["start"], end=row["end"]) for row in rows]
    # The two evaluations are independent. Neither may consume reference words.
    predicted = align_words(source, features, duration, offset=offset)
    scores, matched, times, global_traces = None, 0, None, {}
    if pack:
        from resonance.mandarin_ctc import overlay
        ctc = _ctc(language)
        model, vocab = pack
        scores = ctc.infer(model, path, duration)
        if scores is not None:
            _, anchors = ctc.locate(scores, vocab, source, duration, offset=offset)
            predicted, matched = overlay(source, anchors, predicted, duration, offset=offset, bands=features)
    word_time = time.perf_counter()
    if scores is not None:
        times, global_traces = ctc.locate(scores, vocab, [{"text": r["text"]} for r in rows], duration)
    located = bool(times)
    if not times:
        try:
            times = align_audio(path, [r["text"] for r in rows], duration, features=lambda: features)
        except ValueError:
            times = []
    line_errors = [abs(t - (r["start"] - offset)) for r, t in zip(rows, times, strict=bool(times))]
    # Measure the harder plain-text case separately, without using any line
    # timestamps, even for phrases where the recording already has them.
    plain_words = [[] for _ in rows]
    if times and any(r.get("words") for r in rows):
        plain = [dict(text=r["text"], start=a, end=b) for r, a, b in zip(rows, times, times[1:] + [duration])]
        plain_words = align_words(plain, features, duration)
        if global_traces:
            plain_words, _ = overlay(plain, global_traces, plain_words, duration, bands=features)
    word_errors, reference, estimated, eligible = [], 0, 0, 0
    plain_errors = []
    units = JAPANESE if language == "ja" else HAN
    for row, words, untimed in zip(rows, predicted, plain_words, strict=True):
        if len(units.findall(row["text"])) < 2:
            continue
        eligible += 1
        if words:
            assert "".join(w["text"] for w in words) == row["text"]
            estimated += 1
        true, guess = markers(row.get("words", []), language), markers(words, language)
        # The first character's time can be copied from the line itself.
        true.pop(0, None)
        reference += len(true)
        word_errors.extend(abs(t - guess[i]) for i, t in true.items() if i in guess)
        guess = markers(untimed, language)
        plain_errors.extend(abs(t - offset - guess[i]) for i, t in true.items() if i in guess)
    finished = time.perf_counter()
    hidden, count = joined_onsets(rows, features, duration, offset, pack, scores, language) if check_joined else ([], 0)
    return {
        "id": key, "manual": manual, "eligible": eligible, "estimated": estimated, "lines": len(rows),
        "ctc_global": located, "ctc_word_lines": matched,
        "line_errors": line_errors, "reference": reference, "word_errors": word_errors,
        "plain_word_errors": plain_errors,
        "hidden_cue_errors": hidden, "hidden_cues": count,
        "word_ms": round((word_time - start) * 1000), "total_ms": round((finished - start) * 1000),
    }


def metrics(errors, count):
    if not errors:
        return {"n": 0}
    ms = np.array(errors) * 1000
    return {
        "n": len(ms), "median_ms": round(float(np.median(ms)), 1),
        "p90_ms": round(float(np.percentile(ms, 90)), 1),
        "within_150ms_pct": round(float(np.mean(ms <= 150)) * 100, 1),
        "within_500ms_pct": round(float(np.mean(ms <= 500)) * 100, 1),
        # A fallback to line-only must not inflate apparent word precision.
        "all_within_150ms_pct": round(100 * int(np.count_nonzero(ms <= 150)) / count, 1),
    }


def summary(trials):
    def total(field):
        return sum(t[field] for t in trials)

    return {
        "tracks": len(trials), "manual_tracks": sum(t["manual"] for t in trials),
        "ctc_global_tracks": total("ctc_global"), "ctc_word_lines": total("ctc_word_lines"),
        "lines": total("lines"),
        "line_errors": metrics([v for t in trials for v in t["line_errors"]], total("lines")),
        "first_line_errors": metrics([t["line_errors"][0] for t in trials if t["line_errors"]], len(trials)),
        "word_cue_lines": total("estimated"), "eligible_lines": total("eligible"),
        "reference_word_starts": total("reference"),
        "word_errors": metrics([v for t in trials for v in t["word_errors"]], total("reference")),
        "plain_word_errors": metrics([v for t in trials for v in t["plain_word_errors"]], total("reference")),
        "hidden_cues": total("hidden_cues"),
        "hidden_cue_errors": metrics([v for t in trials for v in t["hidden_cue_errors"]], total("hidden_cues")),
        "decode_and_words_ms": total("word_ms"), "elapsed_ms": total("total_ms"),
    }


def load_pack(folder, language):
    from resonance.mandarin_pack import _verify
    if language == "ja":
        from resonance.japanese_pack import _FILES
        if _verify(folder, _FILES):
            return folder / _FILES[0][0], folder
    else:
        from resonance.mandarin_ctc import vocabulary
        from resonance.mandarin_pack import _FILES
        # --code may point at the Mandarin-only baseline before pack sharing.
        valid = _verify(folder) if len(inspect.signature(_verify).parameters) == 1 else _verify(folder, _FILES)
        if valid:
            return folder / _FILES[0][0], vocabulary(folder / _FILES[1][0])
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--code", type=Path, default=Path(__file__).resolve().parents[1])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--library", action="store_true")
    source.add_argument("--speech", action="store_true")
    parser.add_argument("--noise", action="store_true", help="add 10 dB SNR interference to --speech")
    parser.add_argument("--language", choices=("zh", "ja"), default="zh", help="Mandarin (default) or Japanese")
    parser.add_argument("--pack", type=Path, help="folder containing the model and vocabulary or IPADIC files")
    parser.add_argument("--home", type=Path)
    parser.add_argument("--ids", nargs="+", type=int)
    parser.add_argument("--annotation", type=Path, help="local UTF-8 karaoke reference for one --library track")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    if args.speech and args.language != "zh":
        parser.error("--speech supports Mandarin only")
    if args.noise and not args.speech:
        parser.error("--noise requires --speech")
    if args.annotation and (not args.library or len(args.ids or []) != 1):
        parser.error("--annotation requires --library --ids ID for exactly one local recording.")
    sys.path.insert(0, str(args.code.resolve()))
    from resonance import profile_home

    name = "Japanese" if args.language == "ja" else "Mandarin"
    pack = load_pack(args.pack, args.language) if args.pack else None
    if args.pack and not pack:
        parser.error(f"The local {name} pack is missing or does not match this version.")

    if args.speech:
        with tempfile.TemporaryDirectory() as folder:
            tests = [measure(*case, pack=pack) for case in speech(Path(folder), args.noise)]
            if args.details:
                for test in tests:
                    print(json.dumps(dict(id=test["id"], **summary([test]))))
            print(json.dumps(summary(tests)))
        return
    trials = []
    for case in library((args.home or profile_home()).resolve(), args.ids, args.annotation, language=args.language):
        try:
            trial = measure(*case, pack=pack, check_joined=True, language=args.language)
        except (OSError, ValueError) as exc:
            print(json.dumps({"id": case[0], "skipped": type(exc).__name__}), flush=True)
            continue
        trials.append(trial)
        if args.details:
            print(json.dumps(dict(id=case[0], **summary([trial]))), flush=True)
        if args.limit and len(trials) >= args.limit:
            break
    if not trials:
        parser.error(f"No timed {name} references were found.")
    print(json.dumps(summary(trials)))


if __name__ == "__main__":
    main()
