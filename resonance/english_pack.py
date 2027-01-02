"""Optional English Wav2Vec2 alignment and URKTV singing-voice separation."""

from .mandarin_pack import _ModelPack

_BASE = "https://huggingface.co/MixDirective/wav2vec2-base-960h-onnx/resolve/0d4c5dd9249432d9c415ee33d53cad7a28159690/"
_VOCALS = "https://huggingface.co/urktv/urktv-separation/resolve/93e25bf6c6b83d1a919caef7d60327c6e6740200/"
_FILES = (
    ("model.int8.onnx", 121_954_282, "02bcb2e690107934e4636ff883a2623f2f4a186530d42594296df87711789202"),
    ("vocab.json", 291, "b59065abf6bd25e5639a49a8223e4f7384a8c44c0284d06a6e841c7d5d6e0019"),
    ("urktv-sep-fast-v2.onnx", 24_030_061, "4bd8a2a9aa6555f1e71258415b0e888baa36ac6a8fd33ac87db7354e4d33e6dc"),
)


class VocalPack(_ModelPack):
    """The separator alone is language-independent and needs no ASR weights."""
    _title = "人声分离模型"
    _corrupt = "人声分离模型校验失败，请重新下载。"

    def __init__(self, home):
        spec = _FILES[2]
        super().__init__(home, "vocals-fast-v2", (spec,), [(_VOCALS + spec[0] + "?download=true", spec)])


class EnglishPack(_ModelPack):
    _title = "英语模型"
    _corrupt = "英语模型、词表或人声分离模型校验失败，请重新下载。"

    def __init__(self, home):
        downloads = [(base + spec[0] + "?download=true", spec)
                     for base, spec in zip((_BASE, _BASE, _VOCALS), _FILES, strict=True)]
        super().__init__(home, "english-wav2vec2-v1", _FILES, downloads)
        self.vocals = VocalPack(home)
        self.vocals._sources.append(self._folder)
