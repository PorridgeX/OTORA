# OTORA 离线模型包

只听歌，下载 [OTORA.exe](https://github.com/PorridgeX/OTORA/releases/latest/download/OTORA.exe) 就够了。想跟唱或看中文译文，再选需要的包。已安装的识别包和共用运行库可以直接复用。智能无缝混音和 PULSE 节奏分析无需下载模型。

## 在播放器里下载

- **[伴奏跟唱](lyrics.md#伴奏跟唱)**　点歌词页的麦克风即可单独下载约 23 MiB 的人声分离模型。如果已经装过英语识别包，播放器会复用其中的模型。分离人声不需要歌词，也不限歌曲语言。
- **逐行、逐字对齐和日语注音**　打开「歌词调整 → 离线歌声识别」，按歌曲语言选包。日语歌里还有整句英文时，可以同时装日语和英语包。
- **中文译文**　打开「歌词设置 → 歌词翻译」，选择日译中或英译中。回到歌词页点「译」，已有译文会保留，只补缺少的行。v0.4.0 中这个入口叫「离线翻译」。

播放器优先从 Hugging Face 下载模型，日语词典从 PyPI 下载。原有五个识别和翻译包遇到超时、下载中断或文件校验失败时，播放器会自动从 OTORA 的 GitHub Release 重新下载对应的完整 ZIP。进度会从头计算，并标出「GitHub 备用源」。压缩包和其中的模型文件都校验通过后才会安装。

人声分离、对齐、注音和离线翻译都在本机完成。联网查找缺失歌词与可选的 [DeepSeek 翻译](lyrics.md#deepseek-翻译)有独立开关。对齐模型需要已有的歌词文本，不能从零听写整首歌。详见[歌词设置与校正](lyrics.md)。

## 歌词 GPU 加速

在「歌词调整 → 离线歌声识别」装好并开启对应语言包，再到同一页的「GPU 加速」打开相应开关。三个开关可以独立使用。已有的逐字缓存、歌词自带时间和手动校正会保留。新分析的个别字时间可能与 CPU 结果略有不同。

| 可选下载 | 下载大小 | 用途 |
| --- | ---: | --- |
| 普通话 | 无需另下权重 | 使用现有普通话包进行中文逐行、逐字对齐 |
| 日语 | 约 360 MiB | HuBERT 对齐和日语多音读法判断 |
| 英语 | 约 360 MiB | Wav2Vec2 对齐，配合英语识别包内已有的 MDX23C 分离人声 |
| 共用运行库 | 约 24 MiB | 首次下载加速包时自动安装，第二个语言包复用 |

普通话首次加速时，播放器会把随程序附带的 `zh.onnx` 运算图放到 `urktv-cmn-v2` 目录中，复用已校验的识别模型。若已安装共享运行库，全程离线。

日语和英语加速包从 Hugging Face 获取固定版本的权重，运行库来自 PyPI，下载后校验大小和 SHA-256。这三项暂时没有 GitHub 镜像。安装目录分别为模型目录下的 `gpu-ja-fp32-v1`、`gpu-en-fp32-v1` 和 `directml-v1.24.4`。显卡或驱动不支持时自动改用 CPU。离线翻译仍使用 CPU。

在「偏好设置 → 常规 → 性能」可以分别控制高负载限帧、暂停自动分析、暂停动态背景和频谱。后两项默认开启。游戏持续占用 GPU 时，播放器仍能显示缓存的歌词、译文、波形和节拍。未完成的自动分析会停止，负载回落后重新检查当前曲目和接下来三首歌。可以继续手动校正歌词。

详见[本地 GPU 加速实测和高负载保护](gpu-performance.md)。

## 从 GitHub 下载后离线安装

如果播放器里下载不方便，可以从 [v0.4.0 附件](https://github.com/PorridgeX/OTORA/releases/tag/v0.4.0) 单独下载下表中的 ZIP，再复制到离线电脑。压缩包大小与播放器内显示的上游下载量有所不同。

| 需要的功能 | 下载 ZIP | 解压后的目录 |
| --- | --- | --- |
| 普通话逐行、逐字对齐 | [普通话包 · 47 MiB](https://github.com/PorridgeX/OTORA/releases/download/v0.4.0/OTORA-align-zh.zip) | `urktv-cmn-v2` |
| 日语对齐、平假名与罗马音 | [日语包 · 99 MiB](https://github.com/PorridgeX/OTORA/releases/download/v0.4.0/OTORA-align-ja.zip) | `japanese-hubert-v1` |
| 英语逐词对齐，含人声分离 | [英语包 · 103 MiB](https://github.com/PorridgeX/OTORA/releases/download/v0.4.0/OTORA-align-en.zip) | `english-wav2vec2-v1` |
| 日语歌词翻译成中文 | [日译中 · 63 MiB](https://github.com/PorridgeX/OTORA/releases/download/v0.4.0/OTORA-translate-ja-zh.zip) | `opus-mt-ja-zh-ct2-int8` |
| 英语歌词翻译成中文 | [英译中 · 68 MiB](https://github.com/PorridgeX/OTORA/releases/download/v0.4.0/OTORA-translate-en-zh.zip) | `opus-mt-en-zh-ct2-int8` |

1. 运行一次 OTORA，然后从系统托盘退出。
2. 按 `Win + R`，输入 `%LOCALAPPDATA%\OTORA` 并回车。在包含 `library.sqlite3` 的目录里找到 `models`，没有就新建。早期用户的曲库可能仍在 `%LOCALAPPDATA%\Sonora`，这时用该目录下的 `models`。
3. 解压 ZIP，把表格最后一列对应的整个目录放进 `models`。以日语包为例，完成后应能看到 `models\japanese-hubert-v1\model_quantized.onnx`。注意避免多套一层 ZIP 同名目录。
4. 重新打开播放器。对应项目显示开关就说明已找到文件。日语读音可以在歌词页点「音」切换。

首次使用会校验模型文件。若提示校验失败，请重新下载对应包。可用 [v0.4.0 的 SHA256SUMS.txt](https://github.com/PorridgeX/OTORA/releases/download/v0.4.0/SHA256SUMS.txt) 核对五个模型压缩包。新版主程序请使用[同版本的校验值](https://github.com/PorridgeX/OTORA/releases/latest/download/OTORA.exe.sha256)。各包附有模型来源和许可文件，另见[第三方声明](../licenses/NOTICE.md)。

[返回 OTORA 首页](../README.md)
