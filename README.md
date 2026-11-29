# bili-audio

B 站音频和字幕归档工具，支持原始音轨下载、音质核验、自动分轨，以及按分 P 保存播放器提供的多条字幕（含 AI 字幕）。两条或更多字幕可按播放时间对照。

## 特性

- 直连 B 站接口（WBI 签名），不依赖 yt-dlp / BBDown
- 可按分 P 导出字幕或随音频保存，并自动生成 SRT 和 LRC
- 扫码登录，Cookie 用 Windows DPAPI 加密保存，不落明文
- 音轨优先级：`Hi-Res 无损 FLAC` > `杜比全景声`（可选）> `最高 AAC`（回退）
- DASH fMP4 → FLAC **只转封装不重编码**（`-c:a copy`）
- 分片并发下载、断点续传、流地址过期自动重新取流
- 写入标签与封面（标题 / UP 主 / 曲号 / 来源 BV）
- **真伪核验**：ffmpeg 解码 + 纯 Python FFT，测量有效带宽与截断陡峭度，给出结论和频谱图
- **音源质检**：粘贴链接即可远程采样打分（1-100），逐段给出评语，完全不下载整首歌
- **自动分轨**：静音检测 + 波形图手动微调，或直接粘贴简介/评论里的曲目表按时间切分；自动编号、写标签
- **多格式输出**：FLAC / ALAC / WAV / MP3 / AAC / iPod 专用（ALAC 16bit/44.1k），有损格式带低中高预设
- 下载进度条、实时 MB/s 与剩余时间；自动记住上次的输出目录
- 完成后可直接打开下载文件夹；分轨支持自定义歌手、专辑与封面
- 命令行 + PySide6 图形界面：单条下载、批量下载、音质检测和自动分轨

## 安装

```powershell
pip install -r requirements.txt
# ffmpeg：放到项目目录，或加入 PATH，或设置 BILI_AUDIO_FFMPEG
winget install Gyan.FFmpeg
```

## 使用

```powershell
# 登录（二维码图片保存到 %APPDATA%\bili-audio\login_qr.png，手机 B 站扫码）
.\ba.cmd login

# 不方便扫码时：导入 cookies.txt，或直接粘贴 SESSDATA
.\ba.cmd login --cookie-file cookies.txt
.\ba.cmd login --sessdata "xxxx%2Cxxxx"

# 查看账号 / 大会员状态
.\ba.cmd whoami

# 只解析，看看这个视频有哪些音轨
.\ba.cmd info BV1xxxxxxxxx

# 下载（默认下载所有分 P）
.\ba.cmd dl BV1xxxxxxxxx

# 查看字幕轨编号，只保存第 1 P 的第 2 条字幕，或导出全部并生成时间轴对照
.\ba.cmd subtitles BV1xxxxxxxxx --list
.\ba.cmd subtitles BV1xxxxxxxxx -p 1 --track 2
.\ba.cmd subtitles BV1xxxxxxxxx --compare -o D:\Music\bili

# 下载原始音轨，并为实际下载的分 P 保存全部可用字幕
.\ba.cmd dl BV1xxxxxxxxx -f source --subtitles

# 下载第 1 P 的原始音轨，只保存第 2 条字幕
.\ba.cmd dl BV1xxxxxxxxx -f source -p 1 --subtitle-track 2

# 同时保留杜比全景声、指定输出目录、8 线程
.\ba.cmd dl "https://www.bilibili.com/video/BV1xxxxxxxxx" -o D:\Music\bili --atmos -t 8

# 只下第 2、5~7 个分 P
.\ba.cmd dl BV1xxxxxxxxx -p 2,5-7

# 核验本地文件
.\ba.cmd verify "D:\Music\bili\xxx.flac"

# 在线质检：远程采样打分（1-100），不下载整首歌
.\ba.cmd score BV1xxxxxxxxx
.\ba.cmd score BV1xxxxxxxxx -s 12 --json report.json

# 自动分轨：第一种，静音检测（会下载整轨到临时目录）
.\ba.cmd split BV1xxxxxxxxx --threshold -35 --min-silence 1.2

# 自动分轨：第二种，按曲目表文本（不下载整轨，直接远程切）
.\ba.cmd split BV1xxxxxxxxx --list tracklist.txt

# 图形界面
.\ba.cmd gui
```

也可以直接双击 `main.pyw`，或双击 `ba.cmd`（不带参数时都会打开图形界面）。

## 输出

- 单 P：`输出目录/视频标题.flac`（或 `.m4a` / `.eac3`）
- 多 P：`输出目录/视频标题/01 分P标题.flac`
- 每个音频旁边有同名 `.json`，记录实际音轨 ID、码率、采样率、位深、有效带宽与结论
- 核验时额外生成 `xxx.flac.spectrum.png` 频谱图
- 图形界面的两个下载页都默认勾选「清理文件名」，去掉音频文件名中的空格、标点和表情，保留分 P 编号和扩展名。取消勾选则沿用原有命名规则。

## 多轨字幕

- 图形界面「下载无损音频」页解析视频后，会在「下载设置」下按分 P 显示可下载的字幕复选框。默认不勾选；开始下载时，只将勾选的字幕和歌词保存到对应音频旁。修改分 P 并离开输入框后会重新读取字幕。
- 建议先运行 `.\ba.cmd login`，字幕可用性以当前账号和各分 P 的播放器接口返回为准。`subtitles` 命令不需要 FFmpeg，默认处理全部分 P，可用 `-p 2,5-7` 选取其中几段。
- `subtitles --list` 显示每个分 P 的轨道编号和可用状态；`subtitles --track 2` 只下载对应分 P 的第 2 轨。不加 `--track` 时下载全部可用轨。编号按每个分 P 独立计算，建议用 `-p` 选中需要的分 P。指定的轨不存在或没有下载地址时会提示，且不回退到其他轨。
- `subtitles` 将 UTF-8 SRT 保存到 `输出目录/BV号/`。`dl --subtitles` 将全部 SRT 写到对应音频旁；`dl --subtitle-track 2` 则只保存第 2 轨。文件名含轨序号和平台语言码，同语言的多轨也能区分。
- 下载完字幕后，从每条字幕的开始时间和文字自动生成 UTF-8 LRC。成功导出单轨时，LRC 与对应音频使用相同主文件名；多轨各自保留带编号和语言码的 LRC。已有不同内容的同名歌词会保留，新歌词使用带轨道后缀的文件名。
- `subtitles --compare` 在一个分 P 至少导出两轨时生成 `*.subtitle.compare.json`。报告以第一轨为参照，按时间重叠列出文本，保留一对多和未对齐的字幕。它用于人工比对，不能判定语义或纠正识别错误。
- 播放器语言标签有时与正文不同。导出时保留平台原始标签和时间轴，并提示检测到的汉字或日文假名。AI 字幕可能有漏字、断句或听写错误。只有烧录在画面里的字幕不在此功能范围内。

## 批量下载

1. 打开「批量下载」页。每行粘贴一个 BV 号、视频链接或 B 站空间合集链接；也可以导入 UTF-8 TXT 清单。合集会分页展开，相同视频只排一次队。
2. 选择分 P 和下载预设，再点「批量解析」。列表只预览每个视频首个所选分 P 的音轨，实际下载会逐 P 判断。分 P 默认 `all`，指定的分 P 缺失时不会改下其他分 P。
3. 按需勾选字幕并选择下载模式，再点击「开始批量下载」。每批建立新的 `batch-…` 目录，按 BV 分开保存。默认完整解码检查，失败的分 P 重试一次，其余项目继续。点击「停止」后会完成当前分 P，再写出结果。

默认预设保留原始编码，选轨顺序为 Hi-Res FLAC → AAC → 杜比。也可选杜比优先、FLAC 优先、MP3、iPod、ALAC、WAV 或 AAC，参数列表随预设切换。FLAC 优先时，遇到有损源会保留原轨；格式转换失败也会尝试保留原轨。

批量解析后可以勾选字幕类型。「中文 10/18」表示 18 个所选分 P 中有 10 个提供普通中文字幕。每个所选分 P 算一首，未勾选时只下载音频。勾选顺序标为 1、2、3，取消勾选后再勾会排到末尾。

- 「全部下载」保存所有勾选类型的可用字幕轨，每条导出为 SRT 和 LRC。
- 「按优先级下载」每首只保存第一条成功导出的字幕，缺失或失败时继续尝试后面的已选类型。

下载前显示预计有歌词的首数，下载后显示实际首数。每种已勾选字幕都至少成功保存过一份 LRC 时，界面显示「已完全覆盖」。每种字幕的实际覆盖首数和各分 P 的文件路径记录在 `summary.json`。

每批的 `progress.jsonl` 记录各分 P 的下载与重试，`summary.json` 记录解析失败、实际音轨、输出、降级、解码检查和未完成项。单独的字幕失败也会记录，已经下载成功的音频会保留。

## 评论区下载

打开独立的「评论下载」页签，每行输入一个 BV 号、视频链接或 B 站合集链接，即可批量导出。同一稿件的多个分 P 共用一个评论区。

- 排序默认使用 B 站的「热门评论」顺序，也可以按最新时间。置顶评论排在前面并计入上限。
- 勾选「仅保留 UP 主发帖或回复的楼」后，按用户 ID 匹配稿件 UP 主。选中的楼会保存全部可见回复。
- 上限按每个视频筛选后保留的主评论楼数计算，楼中楼不计入。保持「不限」会继续翻页至评论区结尾。

```powershell
# 只下载评论，不需要 FFmpeg
.\ba.cmd comments BV1vzf7BdExA --sort hot --up-only --limit 20 -o .\comments

# 下载音频并把评论放在音频旁
.\ba.cmd dl BV1vzf7BdExA --comments
```

JSON 保存账号当前可见的主评论、置顶标记和楼中楼，包含正文、昵称、点赞数及 Unix 时间戳。默认文件名是 `BV号.comments.json`，筛选或限量导出会在文件名中加入对应标记。请求失败或点击「停止」时，已经读取并符合筛选条件的结果会保存为 `*.comments.partial.json`。

## 音源质检（打分 1-100）

`score` 不会下载整首歌，而是用 ffmpeg 通过 HTTP Range 在多个时间点直接读取几百毫秒音频做 FFT：

- 按视频长度自动分段（每段约 3 分钟，最多 12 段），每段取三个位置、挑最响的一段，避免前奏/淡出误判
- 每段测：有效带宽、相对 Nyquist 比例、截断陡峭度、峰值、削波比例
- 综合评分维度：编码是否无损、有效带宽、是否有硬截断、位深、削波、分段一致性
- 每段输出一句评语，例如：
  `01:27–01:56 有效带宽 18.1 kHz（Nyquist 的 76%），陡峭度 0.55。高频偏窄，疑似有损来源或升频。`

评分参考：

| 分数 | 含义 |
| --- | --- |
| 90-100 | 优秀，真无损，Hi-Res 带宽完整 |
| 80-89 | 良好，无损但带宽约 CD 级 |
| 65-79 | 一般，高频偏窄，疑似有损来源 |
| 45-64 | 存疑，高频明显缺失 |
| <45 | 差，基本是假无损或有损音轨 |

> 评分是工程启发式，用来快速筛掉明显造假的音源；最终仍建议结合 `.spectrum.png` 频谱图判断。

## 自动分轨

打开「自动分轨」页，或使用命令行 `ba split`。

**方式一：静音检测**

1. 载入音轨（支持 FLAC / 杜比 / AAC）
2. 点「检测静音并显示波形」——会把整轨下载到 `输出目录/.bili_audio_tmp`，导出后自动删除
3. 波形上显示每段的切点，拖动橙色标记可微调；也可「在最大空白处加分割点」、选中后按 Delete 删除
4. 导出：`输出目录/专辑名/01.flac`、`02.flac`……，并写入 `tracknumber` 标签

**方式二：曲目表文本**

很多整轨专辑的简介/置顶评论里都有这样的列表：

```
1. Sunset (2019 Y.Nakamura Remastering) 0:00
2. Syndrome 3:24
...
15. Flash 1:00:01
16. ひとひら 1:04:27
```

整段粘贴进去点「识别曲目」，软件会尽量兼容不同写法：

- 序号：`1.` `01` `1、` `1)` `Track 5` `【03】`
- 时间：`3:24`、`1:04:27`、全角冒号、时间在行首或行尾
- 歌名：去掉序号/时间后剩下的整段文本

识别结果会先显示成表格（序号/歌名/开始/结束/时长），确认无误再导出。这个模式**不需要预先下载整轨**，导出时按时间段直接远程读取，只传输需要的部分。勾选「用识别到的歌名命名文件」后得到 `01 Sunset (...).flac`。

> 分轨导出时：FLAC 源用无损重编码（`-c:a flac`，不改变音质），AAC/E-AC3 源直接 `-c:a copy`。

**分轨元数据**

导出前可以自定义：

- **歌手**：默认取 UP 主名
- **专辑**：默认取视频标题（同时作为导出文件夹名）
- **封面**：选择一个本地图片，会嵌入每一首分轨（FLAC / MP3 / M4A / WAV）

命令行对应参数：

```powershell
.\ba.cmd split BV1xxxx --list tracklist.txt `
  --album "专辑名" --artist "歌手名" --cover cover.jpg
```

下载或分轨完成后，完成弹窗里有「打开文件夹」按钮，可以直接在资源管理器里定位到输出目录。

## 输出格式

`dl` 和 `split` 都支持以下格式（`-f/--format`），有损格式用 `--preset low|medium|high` 选择参数，默认 **medium**。

| 格式 | 扩展名 | 预设 | 参数 |
| --- | --- | --- | --- |
| `flac`（默认） | `.flac` | 原样 | 保持源采样率/位深，转封装不重编码 |
| `ipod` | `.m4a` | 兼容预设 | **ALAC · 44.1kHz · 16bit · 立体声 · triangular_hp 抖动** |
| `alac` | `.m4a` | 原样 / CD 兼容 | Apple Lossless |
| `wav` | `.wav` | 16bit/44.1k、24bit/原采样率 | PCM 未压缩，体积很大 |
| `mp3` | `.mp3` | 低 V5 / 中 V2 / 高 V0 | LAME VBR，约 130 / 190 / 245 kbps |
| `aac` | `.m4a` | 低 128k / 中 192k / 高 256k | ffmpeg AAC |
| `source` | 源格式 | — | 只用于 `dl`：保留原始流（FLAC/AAC/E-AC3） |

```powershell
.\ba.cmd dl BV1xxxxxxxxx -f mp3 --preset high
.\ba.cmd dl BV1xxxxxxxxx -f ipod
.\ba.cmd dl BV1xxxxxxxxx -f wav --preset cd
.\ba.cmd split BV1xxxxxxxxx --list tracklist.txt -f ipod
.\ba.cmd split BV1xxxxxxxxx --list tracklist.txt -f mp3 --preset low
```

**iPod 专用预设**按文档实现：ALAC / `.m4a` / 44.1kHz / 16bit / 立体声；降位深时用高质量抖动；不做响度归一化、EQ、动态压缩或淡入淡出；保留标题、艺人、专辑、曲目编号与封面。若源本身是 44.1kHz/16bit，则不会做无意义的重采样。

> 注意：MP3/AAC 是有损格式，转过去会再次损失音质；AAC 源转无损格式也不会恢复已丢失的信息，工具会明确提示。分轨默认「跟随源格式」，需要统一格式时再显式选择。

## 打包 exe

已打包三个版本：

```
D:\program\dist\bili-audio\bili-audio.exe                      # 图形界面（文件夹版），双击即开，无黑框
D:\program\dist\bili-audio-cli\bili-audio-cli.exe              # 命令行版本
D:\program\dist\bili-audio-portable\bili-audio-portable.exe    # 单文件便携版，内含 ffmpeg
```

- **GUI 版是 Windows GUI 子系统程序**，不会创建控制台窗口，因此没有黑框闪烁
- **便携版只有一个 exe（约 126 MB）**，ffmpeg 已打包在内，可以单独拷到任何地方运行；首次启动会解压到临时目录，稍慢几秒
- 命令行使用 `bili-audio-cli.exe`，例如：
  ```powershell
  .\bili-audio-cli\bili-audio-cli.exe whoami
  .\bili-audio-cli\bili-audio-cli.exe dl BV1xxxx -f ipod
  ```
- 文件夹版同目录的 `_internal` 文件夹和 `ffmpeg.exe` 必须一起保留，不能只拷 exe
- 下载页和分轨页会记住上次使用的输出目录（`%APPDATA%\bili-audio\config.json`），下次打开自动填入
- 重新打包：

```powershell
# GUI（无控制台）
pyinstaller --noconfirm --onedir --windowed --name bili-audio `
  --distpath D:\program\dist --workpath build_gui --specpath build_gui main.py

# CLI（控制台）
pyinstaller --noconfirm --onedir --console --name bili-audio-cli `
  --exclude-module PySide6 --exclude-module shiboken6 `
  --distpath D:\program\dist --workpath build_cli --specpath build_cli main.py

# 单文件便携版（内含 ffmpeg）
pyinstaller --noconfirm --onefile --windowed --name bili-audio-portable `
  --add-binary "D:\program\bili_audio\ffmpeg.exe;." `
  --distpath D:\program\dist\bili-audio-portable `
  --workpath build_portable --specpath build_portable main.py
```

> 未签名的 exe 首次运行可能被 SmartScreen 提示，选择「更多信息 → 仍要运行」即可。

## 核验结论怎么读

| 结论 | 含义 |
| --- | --- |
| 无损（带宽充足） | 容器是 FLAC，且频谱能量接近 Nyquist（或明显超过 22kHz），没有硬截断 |
| 无损封装，但高频带宽受限 | 是无损封装，有效带宽约 19~22kHz（常见于 44.1kHz 源或做过降频） |
| 疑似升频 | 有硬截断且带宽低于当前采样率，例如 44.1kHz 源被转成 48kHz/96kHz |
| 疑似假无损 | 有效带宽只有 16~19kHz，或截断明显，源头很可能是有损音源 |
| 疑似假无损（硬截断） | 高频存在陡峭截断，基本可以确定来自有损编码（MP3/AAC） |
| 非无损编码 | 本身是 AAC / E-AC3，不可能是无损 |

> 说明：核验只能判断「这条音轨是否被有损压缩或升频过」，无法证明它的母带来源。真正的 Hi-Res 也取决于 UP 主是否上传了无损源；绝大多数普通视频最高只有 192K AAC。

## 说明与边界

- 需要大会员账号才能拿到 `30251` FLAC；非大会员会明确提示并回退 AAC（可用 `--no-aac` 关闭回退）
- 第一版只支持普通投稿视频（BV/av/短链）与多 P；番剧 PGC、付费课程、充电专属未适配
- 下载的视频音频仅供个人学习与备份，请遵守 B 站用户协议与著作权法
- 音质打分仅供参考，打分根据高频混叠截断来判断，歌曲EQ，LIVE版，录音室质量都肯能影响分数，不代表真实音源质量
