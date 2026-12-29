"""Optional Japanese phoneme CTC and the UTF-8 IPADIC reading dictionary."""

from __future__ import annotations

import tarfile

from .mandarin_pack import _copy_verified, _ModelPack

_MODEL_URL = (
    "https://huggingface.co/mnaoizyyy/charsiu-js-models/resolve/"
    "d22b7e9b99d5fb2bed3e10fa8014917c2a4403dd/japanese-hubert-base-phoneme-ctc/model_quantized.onnx"
)
_IPADIC_URL = (
    "https://files.pythonhosted.org/packages/e7/4e/"
    "c459f94d62a0bef89f866857bc51b9105aff236b83928618315b41a26b7b/ipadic-1.0.0.tar.gz"
)
_ARCHIVE = ("ipadic-1.0.0.tar.gz", 13_413_189, "f5923d31eca6131acaaf18ed28d8998665b1347b640d3a6476f64650e9a71c07")
_FILES = (
    ("model_quantized.onnx", 122_970_180, "ad29e980cb0f50044854bf25324506ace4ff0c48b98b4d194953028236c3ab6f"),
    ("sys.dic", 49_199_027, "223af63996d5d9a104d8c8baaf32029fbbf6a370d7dff33fe19fda2e92ac0ac1"),
    ("matrix.bin", 3_463_716, "ee44d7350cdcb680ebd699f83e121be1dc63310f8832d55bcb537a068177611a"),
    ("COPYING", 3_795, "fca02d9adb601d101eccdf3131119abfff2d9c825ef5c759d7a89ebbaa972099"),
)


class JapanesePack(_ModelPack):
    _title = "日语模型"
    _corrupt = "日语模型或词典校验失败，请重新下载。"

    def __init__(self, home):
        super().__init__(home, "japanese-hubert-v1", _FILES, ((_MODEL_URL, _FILES[0]), (_IPADIC_URL, _ARCHIVE)))

    def _download(self, stage):
        if not super()._download(stage):
            return False
        # The pinned source distribution is only a data container. Never
        # execute its installer or derive a destination path from a member.
        archive = stage / _ARCHIVE[0]
        wanted = {"ipadic-1.0.0/ipadic/dicdir/" + spec[0]: spec for spec in self._files[1:]}
        try:
            with tarfile.open(archive, "r|gz") as bundle:
                for member in bundle:
                    if member.offset_data + member.size > 54 * 1024 * 1024:
                        return False
                    spec = wanted.pop(member.name, None)
                    if spec is None:
                        continue
                    if not member.isfile() or member.size != spec[1]:
                        return False
                    with bundle.extractfile(member) as source:
                        if not _copy_verified(source, stage, spec):
                            return False
        except (tarfile.TarError, EOFError):
            return False
        archive.unlink()
        return not wanted
