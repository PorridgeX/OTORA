"""Opt-in, independently verified OPUS-MT translation packs."""

from .mandarin_pack import _ModelPack

_PACKS = {
    "en": ("d9f68516b000fe2c45ffb54955bec1d3fa487dd1", (
        ("model.bin", 79_567_635, "327584c20bb83c7e89d595bcfa30b6ef3771c10816f707e892c4bbb1f808a8fb"),
        ("config.json", 233, "72901fbd8abd89fb5cf4a388f26fc681f5c4c58a1e1a88b30b879f107270e7ee"),
        ("shared_vocabulary.json", 1_368_888, "4821251fdc0a6c9e889837b42427a90cb3240f71aef89681a5a6de525182a634"),
        ("source.spm", 806_435, "5775ddc9e3ff2fae91554da56468ad35ff56edaba870fea74447bc7234bfdaa8"),
        ("target.spm", 804_600, "81dc94efa84e4025ef38d25d5d07429fe41e3eb29d44003f1db6fe98487b0052"),
    )),
    "ja": ("095091cc2a8642db847f8d20359a68ead0723cf6", (
        ("model.bin", 79_568_155, "7ab464d2b671fa1f1245e5565bf1fca90bbeefdcfb8b2fc88e80839bd31f746e"),
        ("config.json", 234, "93022870e65ce5864615f9bc688c8004a745d9cde30d2e991d2dd4513d6ade42"),
        ("shared_vocabulary.json", 1_427_317, "7070c03f37d0671cdf4400ca77504ea6ffbc5084aeb2e6d0e89e0001fb5edd51"),
        ("source.spm", 1_312_134, "25103859c8bbbe317e69b07551c55c53dc7943eebf078c56fbf5bc7f96d63289"),
        ("target.spm", 1_312_134, "fe81460cde65383464718c26789ff8c5d818719c3f2c2c3cd36f42532579c56e"),
    )),
}


class TranslationPack(_ModelPack):
    VERSION = 1
    _corrupt = "翻译模型或词表校验失败，请重新下载。"

    def __init__(self, home, lang):
        revision, files = _PACKS[lang]
        if lang == "en":
            self.VERSION = 2  # Invalidate cached English translations on decoder changes.
        self._title = {"en": "英语翻译包", "ja": "日语翻译包"}[lang]
        name = f"opus-mt-{lang}-zh-ct2-int8"
        base = f"https://huggingface.co/guxiangzhuier/{name}/resolve/{revision}/"
        downloads = [(base + spec[0] + "?download=true", spec) for spec in files]
        super().__init__(home, name, files, downloads)
