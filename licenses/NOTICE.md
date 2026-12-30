# OTORA 第三方组件说明

本目录记录 Windows x64 个人离线构建使用的第三方软件。软件著作权归各自权利人所有，原始授权文本和免责声明以各组件子目录中的文件为准。这里同时收录了构建工具的许可。具体 Python 包版本由项目根目录的 `requirements.txt` 固定。

| 组件 | 用途与许可 |
| --- | --- |
| CPython 3.11.0 | Python 运行时，见 `Python-3.11.0-LICENSE.txt`。内置 SQLite 采用[公有领域声明](https://sqlite.org/copyright.html)。 |
| NumPy | 数值运算和频谱分析。BSD 等多种许可，OpenBLAS 及相关运行库声明见 `numpy/LICENSE.txt`。 |
| ONNX Runtime 1.32.0 | 本机 CPU 推理，MIT。原始许可、第三方声明及隐私说明见 `onnxruntime/`。 |
| [ONNX Runtime DirectML 1.24.4](https://pypi.org/project/onnxruntime-directml/1.24.4/) | 可选的 Windows x64 GPU 运行库。安装时从原始 wheel 一并提取 LICENSE 和 ThirdPartyNotices.txt，随运行库保存在 `models/directml-v1.24.4/`。 |
| 日语和英语 GPU 加速包 | 使用 [Japanese HuBERT](https://huggingface.co/prj-beatrice/japanese-hubert-base-phoneme-ctc/tree/1ec4eb3c45b2a1cafb7c477d447df34ca03070f2) 和 [Wav2Vec2](https://huggingface.co/facebook/wav2vec2-base-960h/tree/22aad52d435eb6dbaf354bdad9b0da84ce7d6156) 的原始 FP32 权重。OTORA 生成固定窗口的 ONNX 图，权重按需下载。Apache-2.0 许可全文见 `packaging/LICENSE.APACHE`。 |
| FlatBuffers 26.12.11、Protobuf 7.37.1 | ONNX Runtime 的 Python 环境依赖。许可分别见 `flatbuffers/LICENSE`（Apache-2.0）和 `protobuf/LICENSE`（BSD-3-Clause）。 |
| [URKTV 普通话演唱对齐模型](https://huggingface.co/urktv/urktv-align-cmn/tree/ee05aaa53f0c1991adf97294d6ca0dd535539dd4) | 按需下载的小型 int8 模型及词表，用于普通话歌词对齐。Apache-2.0 许可和上游改动说明见 `urktv-align-cmn/LICENSE`、`urktv-align-cmn/NOTICE`。 |
| [Japanese HuBERT phoneme CTC](https://huggingface.co/prj-beatrice/japanese-hubert-base-phoneme-ctc) | 日语包按需下载 [charsiu-js 的 INT8 ONNX 转换版](https://huggingface.co/mnaoizyyy/charsiu-js-models/tree/d22b7e9b99d5fb2bed3e10fa8014917c2a4403dd/japanese-hubert-base-phoneme-ctc)，该权重及音素表采用 [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0)，许可全文见 `packaging/LICENSE.APACHE`。 |
| [IPADIC](https://pypi.org/project/ipadic/1.0.0/) | 日语包仅提取 IPADIC 1.0.0 中的词典和连接矩阵。Copyright 2000, 2001, 2002, 2003 Nara Institute of Science and Technology. 原始声明随词典安装在 `models/japanese-hubert-v1/COPYING`。 |
| [Wav2Vec2 Base 960h](https://huggingface.co/facebook/wav2vec2-base-960h) | 英语包按需下载 [MixDirective 的 ONNX 转换版及原词表](https://huggingface.co/MixDirective/wav2vec2-base-960h-onnx/tree/0d4c5dd9249432d9c415ee33d53cad7a28159690)。上游将 Meta AI 的原模型转换为 ONNX，对矩阵乘法进行 INT8 动态量化，未重新训练。Apache-2.0 许可全文见 `packaging/LICENSE.APACHE`。 |
| [URKTV 人声分离模型](https://huggingface.co/urktv/urktv-separation/tree/93e25bf6c6b83d1a919caef7d60327c6e6740200) | 英语包按需下载 `urktv-sep-fast-v2.onnx`，在本机提取用于歌词对齐的人声特征。Copyright (c) 2026 URKTV。MIT 许可及上游声明见 `urktv-separation/LICENSE`。 |
| [CTranslate2 4.9.5](https://github.com/OpenNMT/CTranslate2/tree/v4.9.5) | 在本机 CPU 上运行翻译模型。MIT 许可见 `ctranslate2/LICENSE`，依赖 PyYAML 6.0.5 的 MIT 许可见 `pyyaml/LICENSE`。 |
| [Intel OpenMP 2025.3.0](https://pypi.org/project/intel-openmp/2025.3.0/) | CTranslate2 Windows 版随附的 `libiomp5md.dll` 与此版本的文件哈希一致。Intel 开发工具许可及第三方声明见 `ctranslate2/intel-openmp/`。 |
| [SentencePiece 0.2.3](https://github.com/google/sentencepiece/tree/v0.2.3) | 翻译时分词及解码，Apache-2.0 许可见 `sentencepiece/LICENSE`。Windows 轮包附带的 Microsoft Visual C++ 和 OpenMP 运行库适用微软的授权条款。 |
| [OPUS-MT 英译中](https://huggingface.co/guxiangzhuier/opus-mt-en-zh-ct2-int8/tree/d9f68516b000fe2c45ffb54955bec1d3fa487dd1) | 可选下载 [Zoowr 转换的 INT8 模型](https://huggingface.co/Zoowr/opus-mt-en-zh-ct2-int8)的镜像，源自 [Helsinki-NLP](https://huggingface.co/Helsinki-NLP/opus-mt-en-zh)。Apache-2.0 许可全文见 `sentencepiece/LICENSE`。 |
| [OPUS-MT 日译中](https://huggingface.co/guxiangzhuier/opus-mt-ja-zh-ct2-int8/tree/095091cc2a8642db847f8d20359a68ead0723cf6) | 转换版发布者标注 [MIT](https://opensource.org/license/mit)，未指明基础模型。根据分词器、词表、输出层偏置及部分量化权重的比对，推定来源为 [shun89/opus-mt-ja-zh](https://huggingface.co/shun89/opus-mt-ja-zh/tree/0728b51b9be02330f7bce262a4d47f611fd3a2a4)。离线包附 MIT 和 Apache-2.0 声明。主程序不含模型权重。 |
| PyAV 18.1.1 | Python 音视频接口，BSD-3-Clause。原生 FFmpeg 等库单独授权。 |
| FFmpeg 8.1.3 | 解码、重采样和滤镜。动态库自行报告 LGPL v3 或更新版，同时包含 x264、x265 的配置与 DLL，详见下文。 |
| sounddevice、PortAudio | Windows 音频输出，MIT。此构建只保留 x64 的非 ASIO 版 PortAudio。 |
| Mutagen | 音频标签与图片，GPL-2.0-or-later。 |
| Pillow、charset-normalizer | 图像与编码，MIT-CMU、MIT。 |
| pywebview、Microsoft WebView2 SDK | 桌面窗口与网页界面。pywebview 使用 BSD-3-Clause，WebView2 SDK 1.0.3856.49 原始声明见 `pywebview/WebView2-LICENSE.txt` 和 `pywebview/WebView2-NOTICE.txt`。系统 WebView2 Runtime 由 Microsoft 单独提供。 |
| pythonnet、clr_loader、Bottle、six | .NET 桥接与窗口依赖，MIT。 |
| cffi、pycparser、typing_extensions | 原生接口与辅助类型，MIT-0、BSD-3-Clause、PSF-2.0。 |
| proxy-tools | 代理对象。发行元数据标记 MIT，源码与[上游许可](https://github.com/jtushman/proxy_tools/blob/master/LICENSE.txt)标记 BSD，本目录保留上游文本。 |
| pystray | 系统托盘，LGPL v3。 |
| PyWinRT 运行时与 Windows 命名空间投影 | 系统媒体控制，MIT。 |
| Lucide | 图标授权见 `ui/lucide-LICENSE.txt`，与本目录同级的 `ui` 文件夹内。 |
| PyInstaller | 构建工具，GPL 附引导程序例外。另收录 hooks-contrib、altgraph、packaging、pefile、pywin32-ctypes 和 setuptools 的许可文本。 |

## 原生编解码库

`av/ffmpeg-build.txt` 记录了本机 PyAV 轮包的 FFmpeg 配置和随附 DLL 清单。`av/upstream.txt` 列出额外收录的上游许可文本来源。该轮包的配置包含 `--enable-libx264` 和 `--enable-libx265`。[FFmpeg 官方组件文档](https://www.ffmpeg.org/general.html)将这两项列为 GPL 组件。请在对外提供安装包前核对实际二进制、可再分发条件和对应源码。相关 GPL 与 LGPL 文本见 `mutagen/COPYING`、`pystray/COPYING` 与 `pystray/COPYING.LGPL`。

本构建用于个人本地运行，未附所有原生依赖的对应源码、版本匹配的构建工具链及完整再发行材料。重新分发前还需根据目标地区核对编解码专利、系统运行库及素材权利。
