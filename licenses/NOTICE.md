# OTORA 第三方组件说明

本目录记录 Windows x64 个人离线构建使用的第三方软件。软件著作权归各自权利人所有，原始授权文本和免责声明以各组件子目录中的文件为准。这里同时收录了构建工具的许可。具体 Python 包版本由项目根目录的 `requirements.txt` 固定。

| 组件 | 用途与许可 |
| --- | --- |
| CPython 3.11.0 | Python 运行时，见 `Python-3.11.0-LICENSE.txt`。内置 SQLite 采用[公有领域声明](https://sqlite.org/copyright.html)。 |
| NumPy | 数值运算和频谱分析。BSD 等多种许可，OpenBLAS 及相关运行库声明见 `numpy/LICENSE.txt`。 |
| ONNX Runtime 1.32.0 | 本机 CPU 推理，MIT。原始许可、第三方声明及隐私说明见 `onnxruntime/`。 |
| FlatBuffers 26.12.11、Protobuf 7.37.1 | ONNX Runtime 的 Python 环境依赖。许可分别见 `flatbuffers/LICENSE`（Apache-2.0）和 `protobuf/LICENSE`（BSD-3-Clause）。 |
| [URKTV 普通话演唱对齐模型](https://huggingface.co/urktv/urktv-align-cmn/tree/ee05aaa53f0c1991adf97294d6ca0dd535539dd4) | 按需下载的小型 int8 模型及词表，用于普通话歌词对齐。Apache-2.0 许可和上游改动说明见 `urktv-align-cmn/LICENSE`、`urktv-align-cmn/NOTICE`。 |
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
