<h1 align="center">
  <img src="docs/otora.svg" width="236" alt="OTORA">
</h1>

<p align="center">
  Windows 本地音乐播放器 · 让封面为每首歌配色
</p>

<p align="center">
  <strong><a href="https://github.com/PorridgeX/OTORA/releases/latest/download/OTORA.exe">下载 OTORA.exe</a></strong>
  &nbsp;·&nbsp; <a href="https://github.com/PorridgeX/OTORA/releases/latest">版本说明</a>
  &nbsp;·&nbsp; <a href="docs/guide.md">使用指南</a>
</p>

[![OTORA 深色播放台，正在播放《月に吠える》，下方是随心听、播放队列和整首歌的响度波形](docs/screenshots/player.jpg)](docs/screenshots/player.jpg)

把音乐文件夹拖进 **OTORA**，就能离线听歌，无需注册。从「随心听」里挑一张熟悉的封面，右侧的点阵随音乐跳动，底部的波形显示整首歌的起伏。想重听那段安静的间奏？试着把进度拖到波形变细的地方。

## 点开封面，跟着歌词听

**经典模式**下，歌词沿着封面右侧的斜线排开，每一句都保持水平。听到喜欢的一句，点一下就能回到那一刻。

[![经典歌词模式，同步歌词沿《春日影》封面右侧的斜线排列](docs/screenshots/lyrics-classic.jpg)](docs/screenshots/lyrics-classic.jpg)

切到**沉浸模式**，封面的蓝色铺满整个窗口。光影随鼓点亮起，再缓缓回落。鼠标停下几秒，上下两栏会自动隐去，只留下封面和歌词。

[![同一首《春日影》的沉浸歌词模式，青蓝色背景中高亮当前一句，远处歌词逐渐虚化](docs/screenshots/lyrics-immersive.jpg)](docs/screenshots/lyrics-immersive.jpg)

按 **L** 随时打开或收起歌词，按 **F11** 进入全屏。歌词快了半拍？打开「按句校准」，在歌手唱出第一个字时点一下对应的句子，整首歌词就会跟着对齐。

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

## 挑一个颜色，调一种声音

| 专辑配色 | 十段均衡器 |
| :--- | :--- |
| [![从封面中提取五个候选色，已为专辑保存橙色](docs/screenshots/palette.jpg)](docs/screenshots/palette.jpg) | [![音频控制台的人声清晰预设和前级增益调节](docs/screenshots/equalizer.jpg)](docs/screenshots/equalizer.jpg) |
| 开启「强调色跟随封面」，波形、按钮和歌词就会一起换色。你也可以为每张专辑单独指定颜色。 | 从「人声清晰」或「低频增强」开始微调，为耳机保存一套预设。淡入淡出的时长也可以单独设置。 |

## 开始使用

1. 在 **Windows 10 / 11 x64** 上[下载单文件版](https://github.com/PorridgeX/OTORA/releases/latest/download/OTORA.exe)，双击运行。系统需具备 .NET Framework 和 Microsoft Edge WebView2 运行时。
2. 拖入音乐文件或文件夹，也可以按 **Ctrl + O** 导入。截图使用演示曲库，播放器不附带音乐。
3. 按 **Ctrl + K** 搜索第一首想听的歌。已有的同名歌词文件可以和音频放在一起。

**关于联网**　曲库、歌单和播放记录保存在本机。默认开启的[歌词匹配](docs/lyrics.md#联网匹配和缓存)会在缺少本地歌词和缓存时用曲名与艺名搜索，艺术家图片只用艺名查询。两项都能在偏好设置中关闭。

[快捷键](docs/guide.md#快捷键)　·　[从源码启动](docs/guide.md#开发中直接启动)　·　[可选测试信号](docs/scenes.md)　·　[数据与备份](docs/guide.md#数据与边界)　·　[打包说明](docs/packaging.md)　·　[依赖许可](licenses/NOTICE.md)
