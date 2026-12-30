# Windows x64 本地打包

目标为 Windows 10/11 x64，使用 CPython 3.11 x64 和 PyInstaller。桌面界面依赖系统 .NET Framework 与 Microsoft Edge WebView2 Runtime。运行成品无需单独安装 Python、FFmpeg 或开发工具。

## 准备环境

若已有项目专用的 `.venv` 且依赖齐全，可以直接执行构建。新环境可在项目根目录执行以下 PowerShell 命令。

```powershell
py -3.11-64 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
& .\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

第二步通常需要联网。隔离环境可以先在同平台准备包含所有依赖的 wheel 目录，再使用 `pip install --no-index --find-links 路径 -r requirements.txt`。缺少 WebView2 的目标机可预先安装微软提供的 [Evergreen 离线独立安装程序](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution#offline-deployment)。本项目的打包脚本不下载或安装任何组件。

## 开发版回归检查

装好开发依赖和 Microsoft Edge 后，运行 `& .\.venv\Scripts\python.exe -B tools\check_dev.py`。脚本依次检查依赖、运行单元测试，再用临时曲库或模拟数据验证纯净模式切换与重启、4K 滚动和失焦、队列、歌词与光效。遇到失败会停止并返回对应退出码。此步骤不打包，真实声卡切换和 GPU 负载仍需在目标机验证。

## 构建与检查

源码仓库省略了九个声场测试信号。构建包含「添加测试音」功能的版本前，在项目根目录执行 `& .\.venv\Scripts\python.exe tools/calibration.py`。它使用开发依赖中的 SciPy 生成 `assets/scenes/01.flac` 至 `09.flac`，会覆盖该目录下同名文件。详见[测试信号](scenes.md)。

### 单文件 Release

```powershell
& .\tools\build.ps1 -OneFile
& .\.venv\Scripts\python.exe -B tools\verify_release.py .\dist\OTORA.exe
(Start-Process -FilePath .\dist\OTORA.exe -ArgumentList '--check-release' -WindowStyle Hidden -Wait -PassThru).ExitCode
```

单文件成品为 `dist\OTORA.exe`。构建时自动校验归档，第二条命令可单独复查。正常启动前请从托盘退出已运行的开发版。两种版本共用用户曲库和设置。

第三条命令运行 `--check-release`，返回 0 表示通过。它检查 ONNX Runtime 的 CPU 执行提供程序、CTranslate2 和 SentencePiece 的运行环境，并验证 NumPy 数组转为张量再读回后数值一致，随后用临时空曲库在隐藏窗口检查 WebView2 和本地接口。自检不会下载模型或执行歌声识别。

程序自带 ONNX Runtime。用户可在「歌词调整 → 离线歌声识别」按需下载[普通话包](lyrics.md#普通话歌声识别)（约 60 MiB）、[日语包](lyrics.md#日语歌声识别)（约 130 MiB）和[英语包](lyrics.md#英语歌声识别)（约 139 MiB），下载后在本机离线使用。构建产物不包含识别模型、英语包的人声分离模型或日语包的 IPADIC 读音词典。

[日语和英语 GPU 加速](models.md#日语和英语-gpu-加速)使用 `assets/gpu/` 中两个小型 ONNX 运算图。归档校验会核对这两个文件，并排除外置权重和可选 GPU 运行库。正式版仅从用户模型目录加载已安装的加速包。启动自检不运行 DirectML 推理，[实机验证方法](gpu-performance.md#开发验证)另列。

[离线翻译](lyrics.md#离线翻译)使用 CTranslate2 的 CPU 推理与 SentencePiece 分词。程序附带运行库，日译中、英译中两种权重由用户按需下载。验证时可用只有原文的日英混合歌词，检查「译」开关、切歌取消与缓存复用。

运行时会在系统临时目录展开依赖，正常退出时自动清理。内置测试音仅在主动添加时复制到个人数据目录，以便下次启动仍可使用。

### 目录版

```powershell
& .\tools\build.ps1
& .\dist\OTORA\OTORA.exe
```

打包前先关闭已有的 OTORA 窗口及托盘实例。脚本使用 `.venv`，检查解释器和依赖，在项目的 `build` 下创建独立暂存目录，然后检查播放器、图标、许可、音频库、WebView2、Python.NET 和 WinRT 数据文件。通过检查后把目录放到 `dist/OTORA`。若有旧版本，会保留到 `build/previous-*`。不会清空整个 `dist` 或 `build`，也不会改动用户音乐库。

复制时请保留 `OTORA.exe` 和 `_internal` 的相对位置。后者内含 `ui`、`assets`、`licenses`、Python 运行库和原生解码库。构建排除 SciPy、Qt、Tk 与非 Windows 的界面后端。NumPy 自带的 `libscipy_openblas*.dll` 属于必需的线性代数运行库。WebView2 的多架构加载器目录由 pywebview 初始化时逐一检查，均予以保留。

成品检查建议涵盖断网启动、带中文和空格的音频路径、拖入文件、播放/暂停/切歌、设备切换、歌词、系统托盘与退出后重新打开。此构建未使用代码签名证书。

## 发行边界

本地构建面向个人使用，许可证索引见 [NOTICE](../licenses/NOTICE.md)。对外分发需要单独检查下列事项。

- [Mutagen](https://pypi.org/project/mutagen/) 的许可证为 GPL-2.0-or-later。应用直接导入该库，在分发组合程序之前应评估整体许可兼容性及完整对应源码的提供方式。
- [FFmpeg 许可说明](https://www.ffmpeg.org/legal.html)和[组件文档](https://www.ffmpeg.org/general.html)都强调实际编译选项。本机 PyAV 18.1.1 包中的 FFmpeg 8.1.3 自报 LGPL v3 或更新版，轮包又包含 x264、x265 动态库及相应配置。应确认上游构建来源和实际适用条款，或自行构建只包含所需音频功能的可审计版本。相关原生库清单见 [ffmpeg-build.txt](../licenses/av/ffmpeg-build.txt)。
- pystray、原生库和随附小工具各自另有许可。应结合实际发布方式核对可替换性、版权声明、修改说明、源码及构建材料等要求。当前目录只提供已收集的许可和清单，没有包含所有原生依赖的完整源码。
- 若增加音源、字体、封面、插件或联网服务，还需分别确认素材授权、服务条款与数据处理约定。
