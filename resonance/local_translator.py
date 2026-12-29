"""CPU-only translation of one song with a verified OPUS-MT pack."""

import os
import re

_BATCH = 4
_INPUT = 128
_OUTPUT = 96
_HAN = re.compile(r"[\u3400-\u9fff]")
_SPACES = re.compile(r"(?<=[\u3400-\u9fff]) +(?=[\u3400-\u9fff，。！？、])")
_PUNCTUATION = str.maketrans({",": "，", "?": "？", "!": "！", ":": "：", ";": "；", ".": "。"})


def _clean(value):
    value = " ".join(value.split())
    if not _HAN.search(value) or "\ufffd" in value or "<unk>" in value:
        return ""
    value = _SPACES.sub("", value)
    return re.sub(r"(?<=[\u3400-\u9fff])[,?!:;.] *(?![.\d])",
                  lambda m: m[0].strip().translate(_PUNCTUATION), value)


def translate(files, lines, active):
    """Return one string per cue. Discard all results if the song changes."""
    if not lines or not active():
        return []
    # Match the desktop OpenMP default even in standalone workers. On Windows,
    # CT2's MKL backend can retain large scratch buffers across model reloads.
    # Both settings are read at native initialization. Respect explicit choices.
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    os.environ.setdefault("CT2_USE_MKL", "0")
    # Keep both native libraries off the startup and cache-hit paths.
    import ctranslate2
    import sentencepiece

    model, _, vocab, source, target = files
    # Only the multilingual English pack accepts a Mandarin script selector.
    prefix = [">>cmn_Hans<<"] if b'">>cmn_Hans<<"' in vocab.read_bytes() else []
    encoder = sentencepiece.SentencePieceProcessor(model_proto=source.read_bytes())
    decoder = sentencepiece.SentencePieceProcessor(model_proto=target.read_bytes())
    if not active():
        return []
    result = [""] * len(lines)
    translator = ctranslate2.Translator(str(model.parent), device="cpu", compute_type="int8",
                                        inter_threads=1, intra_threads=2)
    try:
        for start in range(0, len(lines), _BATCH):
            if not active():
                return []
            batch, indices = [], []
            for i, line in enumerate(lines[start:start + _BATCH], start):
                if not line.strip() or len(line) > 240:
                    continue
                # Neither converted model adds EOS. Missing it can cause loops.
                tokens = prefix + encoder.encode(line.strip(), out_type=str) + ["</s>"]
                if len(tokens) <= _INPUT:
                    indices.append(i)
                    batch.append(tokens)
            if not batch:
                continue
            # The English model tends to extend short lines by repeating its
            # last phrase. Prefer concise hypotheses without trimming lyrics.
            output = translator.translate_batch(batch, beam_size=5 if prefix else 2,
                                                no_repeat_ngram_size=3 if prefix else 5,
                                                length_penalty=.5 if prefix else 1.,
                                                max_input_length=_INPUT, max_decoding_length=_OUTPUT)
            if not active():
                return []
            for i, row in zip(indices, output, strict=True):
                tokens = row.hypotheses[0]
                if tokens and len(tokens) < _OUTPUT and "<unk>" not in tokens:
                    result[i] = _clean(decoder.decode(tokens))
        return result
    finally:
        translator.unload_model()
        ctranslate2.clear_cpu_allocator_cache()
