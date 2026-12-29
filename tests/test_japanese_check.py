"""Offline benchmark wiring with synthetic cues. No library or ONNX session required."""

import io
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from resonance import japanese_pack, mandarin_pack
from tools import mandarin_check as check


def words(*items):
    return [{"text": text, "start": start} for text, start in items]


class AlignmentCheckTests(unittest.TestCase):
    def test_mixed_script_onsets_respect_multicharacter_tokens(self):
        reference = words(("あ", 1), ("きゃ", 2), ("、", 2.2), ("海", 3), ("コー", 4), ("ト", 5))
        self.assertEqual(check.markers(reference, "ja"), {0: 1, 1: 2, 3: 3, 4: 4, 6: 5})
        self.assertEqual(check.markers(reference), {0: 3})

    def test_one_inference_for_timed_plain_and_joined_cues(self):
        rows = [
            {"text": "あか", "start": 1., "end": 3., "words": words(("あ", 1.), ("か", 1.5))},
            {"text": "アオ", "start": 3., "end": 5., "words": words(("ア", 3.), ("オ", 3.5))},
        ]
        scores = np.zeros((250, 47))
        timed = [words(("あ", 1.), ("か", 1.5)), words(("ア", 3.), ("オ", 3.5))]
        plain = [words(("あ", .75), ("か", 1.25)), words(("ア", 2.75), ("オ", 3.25))]
        joined = [words(("あか ", 1.), ("アオ", 3.125))]
        with (
            patch("resonance.lyric_alignment.audio_features", return_value=np.zeros((250, 32))),
            patch("resonance.lyric_words.align_words", side_effect=[[[], []], [[], []], [[]]]),
            patch("resonance.japanese_ctc.infer", return_value=scores) as infer,
            patch("resonance.japanese_ctc.locate", side_effect=[
                (None, {0: 1}), ([.75, 2.75], {0: 2}), (None, {0: 3}),
            ]) as locate,
            patch("resonance.mandarin_ctc.overlay", side_effect=[(timed, 2), (plain, 2), (joined, 1)]),
        ):
            trial = check.measure(7, "local.wav", 5., rows, .25, True, pack=("model", "dict"),
                                  language="ja", check_joined=True)
        infer.assert_called_once_with("model", "local.wav", 5.)
        timed_call, plain_call, joined_call = locate.call_args_list
        self.assertEqual(timed_call.args[1], "dict")
        self.assertNotIn("words", timed_call.args[2][0])
        self.assertEqual(plain_call.args[2], [{"text": "あか"}, {"text": "アオ"}])
        self.assertNotIn("offset", plain_call.kwargs)
        self.assertEqual(joined_call.args[2], [{"text": "あか アオ", "start": 1., "end": 5.}])
        self.assertEqual(joined_call.kwargs["offset"], .25)
        self.assertEqual(trial["eligible"], 2)
        self.assertEqual(trial["ctc_word_lines"], 2)
        self.assertEqual(trial["line_errors"], [0., 0.])
        self.assertEqual(trial["word_errors"], [0., 0.])
        self.assertEqual(trial["plain_word_errors"], [0., 0.])
        self.assertEqual(trial["hidden_cue_errors"], [.125])

    def test_language_filter_and_no_automatic_reference(self):
        texts = ["あいうえお" * 9, "甲乙丙丁戊" * 9]
        tracks = [{"id": i, "path": f"{i}.wav", "duration": 10.} for i in range(2)]

        def resolve(track, *_):
            return {"synced": True, "lines": [{"text": texts[track["id"]], "start": 1., "end": 9.}]}, None

        with (
            TemporaryDirectory() as folder, patch("sqlite3.connect") as connect,
            patch("resonance.online_lyrics.OnlineLyrics"),
            patch("resonance.lyric_timing.LyricTiming") as timing,
            patch("resonance.lyric_timing.resolve_source", side_effect=resolve),
            patch("resonance.lyric_credits.credit_indices", return_value=[]),
        ):
            connect.return_value.execute.return_value = tracks
            apply = timing.return_value.apply
            apply.side_effect = lambda track, doc, *args: doc
            self.assertEqual([r[0] for r in check.library(Path(folder), [], language="ja")], [0])
            self.assertFalse(apply.call_args.args[-1]["autoAlignLyrics"])
            self.assertEqual([r[0] for r in check.library(Path(folder), [])], [1])

    def test_verified_packs_and_mandarin_baseline(self):
        folder = Path("fixture")
        with (
            patch.object(mandarin_pack, "_verify", return_value=True) as verify,
            patch("resonance.mandarin_ctc.vocabulary", return_value={"test": 1}) as vocab,
        ):
            self.assertEqual(check.load_pack(folder, "ja"), (folder / "model_quantized.onnx", folder))
            verify.assert_called_once_with(folder, japanese_pack._FILES)
            vocab.assert_not_called()
            self.assertEqual(check.load_pack(folder, "zh")[1], {"test": 1})
            verify.assert_called_with(folder, mandarin_pack._FILES)
            verify.return_value = False
            self.assertIsNone(check.load_pack(folder, "ja"))
            with patch.object(mandarin_pack, "_verify", lambda path: path == folder):
                self.assertEqual(check.load_pack(folder, "zh")[1], {"test": 1})

    def test_speech_remains_mandarin_only(self):
        with (
            patch.object(sys, "argv", ["check", "--speech", "--language", "ja"]),
            patch.object(sys, "stderr", new_callable=io.StringIO) as err,
            self.assertRaises(SystemExit),
        ):
            check.main()
        self.assertIn("Mandarin only", err.getvalue())
