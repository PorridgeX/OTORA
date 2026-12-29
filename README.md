<h1 align="center">
  <img src="docs/otora.svg" width="236" alt="OTORA">
</h1>

<p align="center">
  Windows 音乐播放器 · 让封面为每首歌配色，让歌词跟着人声走
</p>

<p align="center">
  <strong><a href="https://github.com/PorridgeX/OTORA/releases/latest/download/OTORA.exe">下载 Windows x64 单文件版</a></strong>
  &nbsp;·&nbsp; <a href="CHANGELOG.md">v0.3.0 更新说明</a>
  &nbsp;·&nbsp; <a href="docs/guide.md">使用指南</a>
  &nbsp;·&nbsp; <a href="docs/story.md">从 SONORA 到 OTORA</a>
</p>

[![OTORA 深色播放台，正在播放《月に吠える》，下方是随心听、播放队列和整首歌的响度波形](docs/screenshots/player.jpg)](docs/screenshots/player.jpg)

把音乐文件夹拖进 **OTORA**，就能离线听歌，无需注册。在「随心听」里挑一张熟悉的封面，右侧的点阵随音乐跳动，底部的波形显示整首歌的起伏。想重听那段安静的间奏？试着把进度拖到波形变细的地方。

## v0.3.0 新功能

- **[粘贴 B 站链接，试听后下载到本地](docs/guide.md#在线试听与下载)**　在「在线」页选好分 P、曲名和歌手，保存为 M4A 或 MP3。OTORA 会嵌入可用封面，按歌手分文件夹并自动入库。也可以导入拾音 CSV 清单批量下载。仅支持 B 站允许下载且你有权播放和保存的公开普通投稿。
- **[普通话歌词离线对齐](docs/lyrics.md#普通话歌声识别)**　按需下载约 60 MiB 的识别包后，OTORA 能根据歌声与字音，为纯文本歌词补上逐行和逐字时间，也会尝试修正明显错位的时间轴。对齐全程在本机离线完成，不上传音频或歌词。
- **[设为默认播放器](docs/guide.md#设为默认播放器)**　在 Windows 中选好 OTORA 后，双击音频文件就能播放。播放器已打开时，新曲目会插入原队列。
- **[跟着四拍开唱](docs/lyrics.md#四拍倒数)**　前奏或长间奏快结束时，歌词平滑让出一行，四个圆点每拍亮起一个。下一拍，正好唱出第一个字。节拍不稳时，OTORA 会跳过倒数。
- **[后台更省内存](docs/guide.md#渲染与内存)**　封面按显示尺寸加载，最小化后暂停绘制、释放部分缓存，恢复窗口时减少闪白。

## 点开封面，跟着歌词听

**经典模式**下，歌词沿着封面右侧的斜线排开，每一句都保持水平。听到喜欢的一句，点一下就能回到那一刻。

[![经典歌词模式，同步歌词沿《春日影》封面右侧的斜线排列](docs/screenshots/lyrics-classic.jpg)](docs/screenshots/lyrics-classic.jpg)

切到**沉浸模式**，封面的蓝色铺满整个窗口。光影随鼓点亮起，再缓缓回落。鼠标停下几秒，上下两栏会自动隐去，只留下封面和歌词。

[![同一首《春日影》的沉浸歌词模式，青蓝色背景中高亮当前一句，远处歌词逐渐虚化](docs/screenshots/lyrics-immersive.jpg)](docs/screenshots/lyrics-immersive.jpg)

按 **L** 随时打开或收起歌词，按 **F11** 进入全屏。来回切换两种风格时，封面和每句歌词都会从当前位置滑向新的位置。动画走到一半，也可以反向切回。

## 只有一份纯文本，歌词也能滚起来

打开一首只有文字的歌，OTORA 会在本机估算每句的起点。已有逐字时间会优先保留，缺失的部分再从发声和停顿中估算。把握不大的句子会保留逐行显示。播放时还会在后台依次准备接下来 **3 首歌**的歌词，逐字结果重启后也能复用。

<p align="center">
  <a href="docs/screenshots/lyrics-adjust.jpg"><img src="docs/screenshots/lyrics-adjust.jpg" width="42%" alt="歌词调整首页，点句同步整首、偏移、逐句校正与歌词来源"></a>
  <a href="docs/screenshots/lyrics-editor.jpg"><img src="docs/screenshots/lyrics-editor.jpg" width="54%" alt="逐句校正《春日影》，对照波形试听第 13 句并调整时间"></a>
</p>

- **整首快了半拍**　点歌词页左上角的魔棒，选「点句同步整首」。听到某句的第一个字时点一下这句，整首歌词就会一起对齐。
- **只有几句没跟上**　打开「逐句校正」，对着波形试听。听到句首按回车，播放器会记下时间并选中下一句。自动逐字对齐会沿用你校正的句首。
- **听的是翻唱**　缺少本地歌词时，OTORA 会优先寻找同名、时长接近、带时间轴的版本。歌手不同也能匹配。想换一版，点「歌词来源」里的「联网搜索」，选好后点「应用」。

还可以隐藏作词、编曲等署名，编辑时仍能看到完整内容。[了解歌词匹配和校正](docs/lyrics.md)

## 记得封面，忘了歌名？

在音乐库里切到「大封面」，像翻唱片一样找专辑。找歌手时，拖动右侧的字母索引就能快速跳转，中文名也支持拼音首字母。进入歌手页，横幅会显示歌手原图，按钮和高亮色也会跟着换。

<p align="center">
  <a href="docs/screenshots/albums.jpg"><img src="docs/screenshots/albums.jpg" width="49%" alt="浅色音乐库，专辑封面网格和右侧首字母索引"></a>
  <a href="docs/screenshots/artist.jpg"><img src="docs/screenshots/artist.jpg" width="49%" alt="深色艺术家详情页，横幅显示ヰ世界情緒的原图，列表沿用头像的暖色"></a>
</p>

## 插播整张专辑，听完接回原队列

在专辑页点 **「插播专辑」**，让正在听的这首歌先唱完。下图里，《春日影》之后插入了 7 首带绿色标签的歌。整张专辑播完，队列会自动接回原本排在下一首的《老人と海》。

[![《夏草が邪魔をする》插入当前歌曲之后，右侧队列用绿色标签标出七首插播曲目](docs/screenshots/album-queue.jpg)](docs/screenshots/album-queue.jpg)

- **临时排个顺序**　按 **Q** 打开队列，用 **Ctrl** 多选或 **Shift** 连选，拖动整组歌曲。喜欢这次的顺序，可以直接存成歌单。
- **给通勤留 40 分钟**　新建智能歌单，筛选最近 30 天入库、播放次数为 0 的歌，再把总时长设为 40 分钟。下次打开，歌单会自动更新。

## 把播放器放到屏幕一侧

把窗口拖成竖屏，播放台的封面移到上方，专辑也能分两列浏览。打开歌词时，大封面让出空间，歌词居中铺开。

<p align="center">
  <a href="docs/screenshots/portrait-player.jpg"><img src="docs/screenshots/portrait-player.jpg" width="32%" alt="窄窗播放台，封面居上，波形和控制按钮分行显示"></a>
  <a href="docs/screenshots/portrait-albums.jpg"><img src="docs/screenshots/portrait-albums.jpg" width="32%" alt="窄窗音乐库，双列专辑封面和字母导航"></a>
  <a href="docs/screenshots/portrait-lyrics.jpg"><img src="docs/screenshots/portrait-lyrics.jpg" width="32%" alt="竖屏沉浸模式，歌词在整列中央显示"></a>
</p>

### 在桌面留一行歌词

点搜索旁的画中画图标，拖动**迷你播放条**到桌面一角。平时只显示封面、曲名和当前歌词，鼠标移上去就能收藏、切歌或调音量。支持置顶、鼠标穿透和双语歌词。

<p align="center">
  <a href="docs/screenshots/mini.png"><img src="docs/screenshots/mini.png" width="48%" alt="收起的迷你播放条，显示封面、曲名和当前歌词"></a>
  <a href="docs/screenshots/mini-expanded.png"><img src="docs/screenshots/mini-expanded.png" width="48%" alt="鼠标悬停后，迷你播放条展开收藏、播放、切歌和音量控件"></a>
</p>

## 想让颜色浓一点，光影动得轻一点？

在「偏好设置 → 外观设置」里分别拖动**色彩丰富度**和**呼吸幅度**，就能实时预览。开启「强调色跟随封面」，按钮、波形和歌词会一起换色。遇到特别喜欢的专辑，还能从封面色板里给它指定一个颜色。

<table>
  <tr>
    <td width="39%"><a href="docs/screenshots/appearance.jpg"><img src="docs/screenshots/appearance.jpg" alt="外观设置，实时预览沉浸背景，独立调节亮度、色彩丰富度和呼吸幅度"></a></td>
    <td width="61%">
      <a href="docs/screenshots/palette.jpg"><img src="docs/screenshots/palette.jpg" alt="从封面中提取五个候选色，已为专辑保存橙色"></a><br>
      <a href="docs/screenshots/equalizer.jpg"><img src="docs/screenshots/equalizer.jpg" alt="音频控制台的人声清晰预设和十段均衡器"></a>
    </td>
  </tr>
</table>

**从耳机换到音箱**　默认跟随 Windows 输出，切换设备后从原进度继续。新接入的 USB 解码器会出现在「音频控制台」里。手动指定的设备断开时会暂用系统默认输出，可能切到外放，接回后自动切回。你也可以调节十段均衡器、保存预设，或单独设置播放和暂停的淡入淡出时长。[了解音频输出](docs/audio.md)

## 开发手记

最早的 SONORA 装在另一台电脑上。后来，一个源码压缩包把它带了过来。一首《世末歌者》、一份不会滚动的歌词，又让我们开始研究歌手究竟在哪儿换气。

**[等下一句滚上来 · 从 SONORA 到 OTORA](docs/story.md)**

## 开始使用

1. 在 **Windows 10 / 11 x64** 上[下载单文件版](https://github.com/PorridgeX/OTORA/releases/latest/download/OTORA.exe)，双击运行。系统需具备 .NET Framework 和 Microsoft Edge WebView2 运行时。
2. 拖入音乐文件或文件夹，也可以按 **Ctrl + O** 导入。截图使用演示曲库，播放器不附带音乐。
3. 按 **Ctrl + K** 搜索第一首想听的歌。已有的同名歌词文件可以和音频放在一起。

**关于联网**　曲库、歌单和播放记录保存在本机。[自动联网搜词](docs/lyrics.md#联网匹配和缓存)默认开启，当前及接下来 3 首歌缺少本地歌词和缓存时，会用曲名和艺名搜索。关闭搜词后，已有歌词仍可离线对齐。艺术家图片只用艺名查询，两个开关都在偏好设置中。「在线」页解析、试听和下载时会访问 B 站。

[快捷键](docs/guide.md#快捷键)　·　[从源码启动](docs/guide.md#开发中直接启动)　·　[可选测试信号](docs/scenes.md)　·　[数据与备份](docs/guide.md#数据与边界)　·　[打包说明](docs/packaging.md)　·　[依赖许可](licenses/NOTICE.md)
