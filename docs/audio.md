# 本地音频引擎

OTORA 统一使用 Windows 共享输出。打开「音频控制台」可跟随系统默认设备，或指定一个输出设备。播放时查看「播放链路」，可以对照源文件采样率和送入系统混音器的采样率。设备内部的处理和实际声压无法从这里读出。

## 启动与音量

启动时，`resonance/player.py` 从 `session.json` 读取仍受支持的设置。首次使用默认音量为 44%，之后沿用已保存的播放器音量。旧版的输出模式选择不再生效，也不会将音量调到最大。恢复上次播放位置时保持暂停，收到播放指令后才开始输出。程序不调整 Windows 主音量。

## 输出与调节

`resonance.engine.Engine` 在工作线程中用 PyAV 解码和预读。音源与设备共享采样率不同时，播放器重采样到设备的共享采样率，再通过 sounddevice 和 PortAudio 提交单声道或立体声 Float32 PCM。所有处理都在播放时进行，原文件保持不变。

- **十段均衡器**　控制台可选择和保存预设。重置按钮同时归零均衡器与前级增益。每段可调 ±12 dB，中心频率为 31、62、125、250、500、1k、2k、4k、8k、16k Hz。FFmpeg 峰值滤波器的 Q 值为 1.41。所有增益为零时跳过滤波，达到或超过奈奎斯特频率的频段也会跳过。均衡调整在预读的音频播放完后生效。
- **前级与曲目增益**　前级范围为 −24 至 +12 dB。启用 ReplayGain 后，播放器在前级上加上曲目标签中的增益，缺少标签时按 0 dB 计算。再按播放器音量缩放，最终样本限制在 ±1。多段同时提升可能造成削波失真，可以适当降低前级。
- **电平与频谱**　引擎在播放器增益处理后、进入系统混音前读取信号。频谱使用最近 4,096 帧、Hann 窗和 64 个对数频段。每个频点取左右声道中较大的振幅，避免反相素材相消。界面读取状态时才计算频谱。

## 传输控制

| 接口 | 行为 |
| --- | --- |
| `load(path, paused=False, position=0, gain_db=0)` | 异步替换当前会话。时间单位为秒，暂停加载仅读取元数据。 |
| `prepare(path, gain_db=0)` | 预排下一首，传入 `None` 取消。队列变化或发生自动接续后由上层重新调用。 |
| `pause(paused)` | 暂停时按淡出时长继续播放，尾音结束后保留位置。继续播放时按淡入时长恢复，也可在淡出途中恢复。自然结束后调用 `pause(False)` 从头重放。 |
| `seek(seconds)` | 定位到目标前的索引点，解码并跳过多余帧。保留暂停状态与预排项。压缩格式精度受时间戳和编码延迟影响。 |
| `configure(options)` | 支持 `volume`、`eq`、`preamp`、`replaygain`、`device` 和 `fadeInMs`、`fadeOutMs`（各 0 至 5000 毫秒）。更改设备时在当前位置重建会话。 |
| `devices()` | 枚举输出设备，设置 `device=-1` 使用系统默认输出。 |
| `status()` | 返回播放进度、设备、音源与输出采样率、增益、电平、频谱和欠载次数。播放时还提供输出格式、声道数及估算延迟。 |
| `stop()`、`close()` | 前者清空当前会话，后者同时结束工作线程。 |

播放时钟按已取用的媒体帧数推进，并用 PortAudio 的 DAC 时间戳估算设备排队延迟。等待解码时不凭墙钟增加进度。`loading` 表示正在打开或定位，`error` 有值表示失败，`ended` 表示自然结束。暂停指令会立即将 `playing` 设为假，`fadingOut` 为真时进度和歌词仍跟随尾音更新。

下一首预读就绪时，回调可在同一输出块内拼接两首 PCM，`transitions` 增加一次，`path` 切至下一曲，`ended` 保持为假。显式调用 `load` 会清零接续计数。编码器写入的首尾静音会被保留。

## 验证范围

在项目根目录运行 `python -m unittest discover -s tests -p test_engine.py -v`。测试用临时信号和模拟设备检查格式转换、重采样、暂停与定位、跨曲接续、均衡与音量、频谱、预读取消和设备不可用等情况。`tools/console_check.py` 使用模拟状态检查音频控制台。模拟测试无法验证实际声卡、驱动或扬声器的表现。

## 技术参考

定位与格式转换参见 [PyAV 容器接口](https://pyav.org/docs/stable/api/container.html) 和 [音频重采样接口](https://pyav.org/docs/stable/api/audio.html)。均衡参数见 [FFmpeg equalizer 滤波器文档](https://ffmpeg.org/ffmpeg-filters.html#equalizer)。输出参数与回调见 [sounddevice 音频流接口](https://python-sounddevice.readthedocs.io/en/latest/api/streams.html)。
