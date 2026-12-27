# Windows 窗口与系统媒体控制

在普通窗口或最大化时，按住顶栏空白处拖到屏幕左右边缘，在 Windows 出现贴靠预览后松开即可分屏。也可以按 Win + ← 或 Win + →。F11 全屏期间不启动窗口拖动。贴靠由 Windows 管理，需在系统的「设置 → 系统 → 多任务处理」中启用。播放器不会修改系统设置。

为适配 [Windows 贴靠布局](https://learn.microsoft.com/zh-cn/windows/apps/desktop/modernize/ui/apply-snap-layout-menu)，最小窗口设为 480 × 420 个逻辑像素。窄窗下导航和进度条会分行显示。窗口过窄时，音乐库隐藏专辑列，音质详情仍可在「音频信息」查看。实际可用布局取决于屏幕大小、缩放比例和任务栏位置。

右上角方框和双击标题栏空白处用于最大化或还原。四角按钮和 F11 从任一页面切换全屏。全屏下将指针移至屏幕顶部可展开顶栏，用 Esc 或 F11 恢复进入全屏前的窗口状态。歌词的展开、收起与窗口大小互相独立。

`resonance/window.py` 在 WinForms 窗口创建时接入原生消息。顶栏拖动通过 `WM_NCLBUTTONDOWN` 和 `HTCAPTION` 交给系统。最大化使用当前显示器的工作区，全屏使用整个显示器边界。两者都由系统保留普通窗口的还原位置。运行 `.venv\Scripts\python.exe tools\window_check.py` 可在隔离桌面中检查窗口样式、半屏尺寸、拖动请求、按键和歌词页。测试会在系统移动循环前截住拖动请求，不触发桌面贴靠预览。

## 系统媒体控制

`resonance/media.py` 通过 Windows 的 System Media Transport Controls（SMTC）把当前曲目接入系统媒体面板和键盘媒体键。媒体键由 Windows 分派，程序不会注册全局键盘钩子，也不会管理其他播放器的会话。

## 生命周期

1. 创建 `MediaControls(callback)`。独立的 COM 多线程单元负责所有 WinRT 对象。系统播放器没有音源，关闭自动命令管理，实际解码和输出由音频引擎承担。此做法遵循 [Microsoft 手动控制 SMTC 的说明](https://learn.microsoft.com/en-us/windows/apps/develop/media-playback/system-media-transport-controls)。
2. 在曲目、播放状态或封面变化时调用 `update(track, playing, cover_path)`。启动时只恢复暂停选曲，不会抢占媒体焦点。首次播放后发布标题、歌手、专辑、专辑艺术家和本地封面，可在暂停后使用系统按钮继续。
3. 回调参数为 `play`、`pause`、`previous`、`next` 或 `stop`。系统把播放切换键转换为播放或暂停命令。事件进入工作线程队列，回调应把操作转交应用控制器。
4. 清空选曲时调用 `update(None, False)`。退出时调用 `close()` 撤销按钮订阅并关闭会话。应用无须频繁更新播放进度。本实现没有向系统发布可拖动的时间轴。

## 兼容性与验证

Windows 缺少媒体组件或未安装 PyWinRT 时，`available` 为假，`error` 给出原因。图库封面读取失败或超过 4 MiB 时只发布文本。媒体集成的失败不会阻断音频播放。详细依赖见 `requirements.txt`，PyInstaller 会使用 PyWinRT 自带的钩子收集各命名空间的 `_table.pywinrt` 文件。

开发机 Windows 10 19045 实测使用临时测试会话，验证标题、中文歌手、专辑和封面均可由系统读回。只向该测试会话发送了播放、暂停、上一首、下一首及停止命令，均收到相应回调。移除封面后系统不再显示上一首图片，清空选曲后会话撤销。另验证了无 WinRT 包时的降级路径。Windows 11 的面板布局、蓝牙耳机的键位和驱动行为需各自在目标设备上复核。
