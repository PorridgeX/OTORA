<h1 align="center">
  <img src="docs/otora.svg" width="236" alt="OTORA">
</h1>

<p align="center">
  Windows 音乐播放器 · 让封面为每首歌配色，让歌词跟着人声走
</p>

<p align="center">
  <strong><a href="https://github.com/PorridgeX/OTORA/releases/latest/download/OTORA.exe">下载 Windows x64 单文件版</a></strong>
  &nbsp;·&nbsp; <a href="docs/models.md">离线模型包</a>
  &nbsp;·&nbsp; <a href="CHANGELOG.md">v0.8.0 更新说明</a>
  &nbsp;·&nbsp; <a href="docs/guide.md">使用指南</a>
  &nbsp;·&nbsp; <a href="docs/story.md">从 SONORA 到 OTORA</a>
</p>

[![新版播放台正在播放《月に吠える》。左侧为曲绘、歌名和当前歌词，右侧为队列和随心听](docs/screenshots/player.jpg)](docs/screenshots/player.jpg)

把音乐文件夹拖进 **OTORA**，就能离线听歌，无需注册。在宽屏播放台上，左侧曲绘下方会跟着唱到的那一句更新，右边能看到接下来要放的歌。点一下整片曲绘就能展开歌词。想回来时，点左上角的 **OTORA**。

## 想自己唱这一段

点歌词页上方的麦克风，切到[伴奏跟唱](docs/lyrics.md#伴奏跟唱)。拿不准第一句从哪儿进？把人声音量留在 **20%**，让原唱带着你唱。再点一次麦克风就能听回原曲，换歌也会恢复原唱。

[![《春日影》的经典歌词页，伴奏跟唱面板保留 20% 原唱](docs/screenshots/karaoke.jpg)](docs/screenshots/karaoke.jpg)

人声分离在本机完成，无需录音。装过英语识别包就能直接用，也可以只下载约 **23 MiB** 的分离模型。没有歌词的歌也能唱。

## 把鼓点放到整块屏幕上

挑一首鼓点鲜明的歌，按 **L** 打开歌词，切到 **PULSE**。低频推开一道波纹，细碎的鼓声点亮星尘。OTORA 会在本机提前分析节奏，画面在重拍落下之前就开始蓄力。

[![PULSE 深空模式，蓝紫色光带穿过星尘，右侧是同步双语歌词，左下角显示 176 BPM](docs/screenshots/pulse.png)](docs/screenshots/pulse.png)

*点开查看 4K 原图。点工具栏的「深空」可以依次切到「波场」「环阵」「裂隙」。想让画面铺满屏幕，点旁边的全景按钮。*

更喜欢看曲绘？切到**液态玻璃**，专辑封面铺满背景，浮起的顶栏和播放栏在边缘折射出画面的颜色。几秒不碰鼠标，左侧的曲目信息也能一起隐去。

两种模式都在开发中，资源占用较高，默认关闭。先在 **「偏好设置 → 常规 → 实验室」** 分别开启，再到「外观」调整玻璃质感，或单独调节底鼓和军鼓带来的画面变化。[试试新模式](docs/lyrics.md#歌词模式与记忆)

## 让显卡帮忙对歌词

点歌词页的魔棒，装好对应的歌声识别包，再到 **「歌词调整 → GPU 加速」** [开启普通话、日语或英语加速](docs/models.md#歌词-gpu-加速)。听英文歌时，显卡还能先分离人声，再对齐每个词。普通话直接复用原来的识别包。

在一台 RTX 5060 Ti 上，7 首中文歌从空缓存开始对齐，新版 CPU 共用 **34.89 秒**，开启 GPU 后用时 **14.32 秒**。[查看中、日、英实测结果](docs/gpu-performance.md)

打游戏时把歌词留在副屏，显卡忙起来，OTORA 会暂停自动分析、动态背景和频谱，歌词照常滚动。回到桌面，负载降下来就会自动恢复。可以在 **「偏好设置 → 常规 → 性能」** 分别调整。

## 纯净听歌模式

写东西或玩游戏时，只想在后台放歌？打开 **「偏好设置 → 常规 → 播放模式」** 里的[纯净听歌模式](docs/guide.md#渲染与内存)。动效和频谱停下来，波形换成直线进度条，自动搜词、对齐和翻译也会暂停。

有时间轴的歌词仍会随歌声逐行滚动，点一句就能跳到那句重听。关闭纯净听歌模式，之前的设置会自动恢复。

## 只想改这一句

歌里的 *home* 指的是故乡？在「歌词设置 → 重新翻译」里选中那一句，把这句话告诉 [DeepSeek](docs/lyrics.md#deepseek-翻译)。其他满意的译文原样保留，下次再听，直接读本机缓存。想给整首歌换种语气也可以。

在「歌词设置 → 歌词翻译」里，可为 DeepSeek 选择即时、低、高或最高思考强度。各档单独缓存，切换后首次翻译可能产生新的 API 费用。

## 跟唱日语和英语歌曲

「明日」唱的是「あした」，还是「あす」？装好[日语包](docs/lyrics.md#日语歌声识别)，开启「日语歌声识别」，OTORA 会把几种读法放回这一句里，听听哪一种更贴近歌声。遇到歌手特别的唱法，还可以在 **「歌词调整 → 校正日语读音」** 里只改这一次。

点歌词页的 **「音」** 选读音，再点 **「译」** 看中文。读音在上，原文居中，译文在下。切换时，前后两句轻轻让开位置。歌手拖长尾音，译文的最后一个字也跟着慢慢亮起来。

<p align="center">
  <a href="docs/screenshots/lyrics-hiragana.png"><img src="docs/screenshots/lyrics-hiragana.png" width="49%" alt="日语歌词示例，汉字上方标平假名，原文下方显示中文译文"></a>
  <a href="docs/screenshots/lyrics-romaji.png"><img src="docs/screenshots/lyrics-romaji.png" width="49%" alt="同一句日语歌词示例，上方显示整句罗马音，下方保留中文译文"></a>
</p>

*同一句示例歌词，都唱到了「光」。左图只给汉字标平假名，右图显示整句罗马音，下方都保留中文译文。点击图片可查看原图。*

- **副歌换成英文**　装好[英语包](docs/lyrics.md#英语歌声识别)，英文歌词可以逐词高亮。中文或日语歌里夹着整句英文，OTORA 也会尝试为这一行切换模型。
- **歌词没有译文**　在「歌词设置 → 歌词翻译」下载[离线翻译包](docs/lyrics.md#离线翻译)，或填入自己的 API Key 启用 [DeepSeek](docs/lyrics.md#deepseek-翻译)。播放器会保留自带译文，补上缺译的部分。
- **想让英文细一点**　在「歌词设置 → 歌词外观」分别调整中文、英文、日语的粗细。即使几种文字出现在同一句里，也能单独调节英文。

点歌词页的魔棒，在 **「歌词调整 → 离线歌声识别」** 按需下载语种包。识别包和翻译包下载失败时，播放器会自动切到 GitHub 备用源。**对齐、注音和离线翻译在本机完成，不上传音频或歌词。**

[选择适合自己的模型包](docs/models.md)　·　[开发手记《有些字要听过才知道》](docs/story.md#有些字要听过才知道)

## 从 B 站听到本地曲库

看到喜欢的翻唱，把链接、分享文案或 BV 号粘进 **「在线」**，挑好分 P，直接试听。想留下这一版，可以把长长的投稿标题改成曲名，再填上演唱者。选好 M4A 或 MP3 下载，OTORA 会把可用的封面嵌进音频，按歌手分文件夹，自动加入曲库。

[![在线页演示，选择第 2 个分 P 试听，在右侧填写曲名和歌手，底部预览保存位置并选择 M4A 或 MP3](docs/screenshots/online.jpg)](docs/screenshots/online.jpg)

*图中使用 OTORA 自制宣传片演示，链接、分 P 和保存位置为示例。* 还可以单独保存封面，或导入拾音 CSV 批量下载。仅支持 B 站允许下载且你有权播放和保存的公开普通投稿。[查看在线使用指南](docs/guide.md#在线试听与下载)

## 一份没有时间轴的歌词

这首《世末歌者》的歌词原本只有文字。打开 **「歌词调整 → 离线歌声识别」**，下载约 60 MiB 的[普通话歌声识别包](docs/lyrics.md#普通话歌声识别)，OTORA 就能听着歌声找出每一句的起点，再按字音补上逐字时间。**对齐全程在本机完成，不上传音频或歌词。**

[![经典模式下的《世末歌者》，第 15 句唱到一半，文字和下划线跟随歌声亮起](docs/screenshots/lyrics-aligned.jpg)](docs/screenshots/lyrics-aligned.jpg)

截图停在 **00:58.56**。点开魔棒，进入「逐句校正」，就能看到这一版的对齐结果。57 行里有 52 行补上了逐字时间，把握不大的句子保留逐行显示。歌词自带的逐字标注和手动校正过的句首都会优先保留。

<p align="center">
  <a href="docs/screenshots/lyrics-adjust.jpg"><img src="docs/screenshots/lyrics-adjust.jpg" width="38%" alt="歌词调整里的自动逐行对齐、自动逐字对齐和普通话歌声识别开关"></a>
  <a href="docs/screenshots/lyrics-editor.jpg"><img src="docs/screenshots/lyrics-editor.jpg" width="58%" alt="逐句校正《世末歌者》，波形停在 00:58.56，第 15 句高亮，逐字覆盖 52 行"></a>
</p>

### 想自己微调几句？

- **整首快了半拍**　点歌词页左上角的魔棒，选「点句同步整首」。听到某句的第一个字时点一下这句，整首歌词就会一起对齐。
- **只有几句没跟上**　打开「逐句校正」，对着波形试听。听到句首按回车，播放器会记下时间并选中下一句。自动逐字对齐会沿用你校正的句首。
- **听的是翻唱**　缺少本地歌词时，OTORA 会优先寻找同名、时长接近、带时间轴的版本。歌手不同也能匹配。想换一版，点「歌词来源」里的「联网搜索」，选好后点「应用」。

还可以隐藏作词、编曲等署名，编辑时仍能看到完整内容。播放时会在后台依次准备接下来 **3 首歌**的歌词，重启后也能复用逐字结果。[了解歌词匹配和校正](docs/lyrics.md)

## 数到四，下一拍开唱

还是《世末歌者》。听到 **01:53** 左右，长间奏快结束了，歌词轻轻让出一行。图里第三个点刚亮，等第四个点亮起，再过一拍就唱下一句。

[![《世末歌者》沉浸模式，间奏结束前四个点依次亮起，第三拍带有柔和光晕](docs/screenshots/count-in.jpg)](docs/screenshots/count-in.jpg)

经典和沉浸模式都支持[四拍倒数](docs/lyrics.md#四拍倒数)。前奏或长间奏结束前才会出现，节拍没把握时自动跳过。光晕大小可以在「歌词设置 → 高亮流光」里调。

## 让每首歌记住自己的歌词模式

<p align="center">
  <a href="docs/screenshots/lyrics-classic.jpg"><img src="docs/screenshots/lyrics-classic.jpg" width="49%" alt="经典模式下《春日影》的歌词沿封面右侧斜线排列"></a>
  <a href="docs/screenshots/lyrics-immersive.jpg"><img src="docs/screenshots/lyrics-immersive.jpg" width="49%" alt="沉浸模式下同一首《春日影》，青蓝色背景中高亮当前一句"></a>
</p>

**经典模式**下，每句歌词的起点沿着封面右侧的斜线排列。切到**沉浸模式**，封面的蓝色铺满窗口，光影随鼓点亮起，再缓缓回落。鼠标划过进度条会留下一点余光，按住拖动时更亮。鼠标停下几秒，上下两栏会自动隐去，只留下封面和歌词。

按 **L** 打开或收起歌词，按 **F11** 进入全屏。切换风格时，封面和每句歌词都会从当前位置滑向新的位置。动画走到一半，也可以反向切回。

整张专辑都想用沉浸模式，唯独其中一首想看 PULSE？先在专辑页选「歌词模式」，再播放那一首，切到 PULSE，点亮左上角的**小锁**。下次听到这首歌就会自动切换，下一首再回到沉浸。艺术家页面也能单独指定。

在沉浸模式下按下暂停，背景缓缓停住，歌词和按键收起光晕。没等灯熄完就按播放，光会从半路折回来。边听歌边玩游戏时，播放器也能[自动降低渲染负载](docs/guide.md#渲染与内存)，优先让歌词跟上。

## 记得封面，忘了歌名？

在音乐库里切到「大封面」，像翻唱片一样找专辑。找歌手时，拖动右侧的字母索引就能快速跳转，中文名也支持拼音首字母。进入歌手页，横幅会显示歌手原图，按钮和高亮色也会跟着换。

<p align="center">
  <a href="docs/screenshots/albums.jpg"><img src="docs/screenshots/albums.jpg" width="49%" alt="浅色音乐库，专辑封面网格和右侧首字母索引"></a>
  <a href="docs/screenshots/artist.jpg"><img src="docs/screenshots/artist.jpg" width="49%" alt="深色艺术家详情页，横幅显示ヰ世界情緒的原图，列表沿用头像的暖色"></a>
</p>

## 临时想听一首，听完接回原队列

搜索或筛选后只剩一首歌，点播放就能插播，原来的随机顺序也会保留。想听歌手的整张专辑，点名字下方的专辑数就能浏览。点歌曲数又能回到单曲列表。

在专辑页点 **「插播专辑」**，让正在听的这首歌先唱完。下图里，《春日影》之后插入了 7 首带绿色标签的歌。整张专辑播完，队列会自动接回原本排在下一首的《老人と海》。

[![《夏草が邪魔をする》插入当前歌曲之后，右侧队列用绿色标签标出七首插播曲目](docs/screenshots/album-queue.jpg)](docs/screenshots/album-queue.jpg)

- **临时排个顺序**　按 **Q** 打开队列，用 **Ctrl** 多选或 **Shift** 连选，拖动整组歌曲。喜欢这次的顺序，可以直接存成歌单。
- **给通勤留 40 分钟**　新建智能歌单，筛选最近 30 天入库、播放次数为 0 的歌，再把总时长设为 40 分钟。下次打开，歌单会自动更新。
- **让两首歌自然接上**　在「偏好设置 → 播放」打开[智能无缝混音](docs/audio.md#智能无缝混音)。上一首的尾奏遇到合拍的前奏，声音和封面会一起过渡。留给人声的间隔不够，或节奏差得太远时，就照常切歌。分析全程离线，无需下载模型。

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

**[从头读《等下一句滚上来》](docs/story.md)**　·　**[接着读 0.8.0 的故事](docs/story.md#留一点原唱)**　·　[副屏上的那首歌](docs/story.md#副屏上的那首歌)

## 开始使用

1. 在 **Windows 10 / 11 x64** 上[下载单文件版](https://github.com/PorridgeX/OTORA/releases/latest/download/OTORA.exe)，双击运行。系统需具备 .NET Framework 和 Microsoft Edge WebView2 运行时。
2. 拖入音乐文件或文件夹，也可以按 **Ctrl + O** 导入。截图使用演示曲库，播放器不附带音乐。
3. 按 **Ctrl + K** 搜索第一首想听的歌。已有的同名歌词文件可以和音频放在一起。

**换电脑，也把歌单和手调的歌词带走**　在「偏好设置 → 常规 → 数据备份与迁移」点「管理数据」，把曲库、偏好和译文保存为一个 `.otora` 文件。想连歌一起搬，记得勾选「本地音乐文件」。只是换了硬盘盘符？选「重新定位音乐」即可。[查看备份与迁移步骤](docs/backup.md)

也可以把 OTORA [设为 Windows 默认播放器](docs/guide.md#设为默认播放器)。双击音频文件就能插播，原来的队列还在。收起到托盘后，播放器会[暂停绘制、释放部分缓存](docs/guide.md#渲染与内存)，让后台听歌少占些内存。

**关于联网**　曲库、歌单和播放记录保存在本机。[自动联网搜词](docs/lyrics.md#联网匹配和缓存)默认开启，当前及接下来 3 首歌缺少本地歌词和缓存时，会用曲名和艺名搜索。关闭搜词后，已有歌词仍可离线对齐。艺术家图片只用艺名查询，两个开关都在偏好设置中。「在线」页解析、试听和下载时会访问 B 站。

**DeepSeek 翻译和辅助识别署名默认关闭**。翻译会发送歌曲信息和待译歌词，手动重译还会发送已有的 AI 译文及建议。辅助识别署名可单独开启，中文歌也适用，只发送歌曲信息和可疑行。两项都不会发送音频，使用你的 API Key，[按用量计费](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)。

[快捷键](docs/guide.md#快捷键)　·　[从源码启动](docs/guide.md#开发中直接启动)　·　[可选测试信号](docs/scenes.md)　·　[数据与备份](docs/backup.md)　·　[打包说明](docs/packaging.md)　·　[依赖许可](licenses/NOTICE.md)
