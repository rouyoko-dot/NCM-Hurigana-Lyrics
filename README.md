<p align="center"><img src="https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/app_icon.png" alt="网易云振假名桌面歌词图标" width="96"></p>

# 网易云振假名桌面歌词

[![Release](https://img.shields.io/github/v/release/rouyoko-dot/NCM-Hurigana-Lyrics?label=Release)](https://github.com/rouyoko-dot/NCM-Hurigana-Lyrics/releases)
[![Platform](https://img.shields.io/badge/Platform-Windows-0078D4)](https://github.com/rouyoko-dot/NCM-Hurigana-Lyrics)

## 这个工具的作用

播放日语歌时，可以替代网易云自带的桌面歌词使用，自动识别日文汉字标注假名读音，自动识别存在误差，用户可自行修正读音。可以自选显示中文翻译或者罗马音，中文翻译来自网易云歌词文件内，原本没有翻译那就没有。片假名可以自选是否显示平假名注音或者英文（有的话）。也可以设置歌词背景透明度。

本程序没有主窗口，一切操作都在托盘菜单和歌词条菜单进行。

> **注意**：振假名是一直出现的，所以如果听中文歌时有些汉字也会被标上注音。

## 下载地址

**[下载地址](https://github.com/rouyoko-dot/NCM-Hurigana-Lyrics/releases/latest)**

## 系统要求

- Windows 10 / 11

## 开始使用

1. 把整个文件夹解压到任意位置（例如 `D:\网易云振假名桌面歌词`）。**不要在压缩包里直接双击运行。**
2. 双击文件夹里的「网易云振假名桌面歌词.exe」。
3. 程序启动后图标在右下角任务栏的托盘里（可能要点开「^」才看到）。未启动状态图标是深蓝色![深蓝色托盘图标](https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/tray_dark.png)。
   > **提示**：如果网易云里有系统媒体控制（SMTC）相关开关，建议打开。
4. 右键托盘图标 →「启动」，托盘图标变成粉色![粉色托盘图标](https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/tray_pink.png)，桌面歌词才会出现；启动前它不识别任何东西。
5. 再点击托盘的「连接并重启网易云」，会打断播放让网易云先关闭再打开，托盘图标变成蓝色![蓝色托盘图标](https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/tray_blue.png)，连接成功。查找不到网易云客户端的话需要在设置里自定义客户端路径。
   - ![手动对齐模式图标](https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/mode_manual.png) **手动对齐模式**：该模式不连接网易云，启动后必须手动切一次歌，工具才能识别歌名歌词并对轴，而且该模式下拖动播放器进度条后时间轴会乱，需要再手动对齐。
   - ![直连模式图标](https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/mode_direct.png) **直连模式**：通过端口启动网易云，实现播放进度和歌词滚动同步。连接失败的时候自动切换成手动对齐模式。
6. 本地找不到这首歌的歌词时，会自动上网取一次并存在电脑里，下次直接就能用。

## 托盘菜单

<p align="center"><img src="https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/tray_menu.png" alt="托盘菜单"></p>

| 菜单项 | 作用 |
| --- | --- |
| 启动 / 停止 | 按钮文字随状态切换；启动后才开始识别歌曲、读歌词、显示歌词条 |
| 连接并重启网易云 | 勾选表示已直连；未勾选时点击会重启客户端并连接，已勾选时点击会断开直连、切回手动对齐 |
| 显示歌词条 | 临时隐藏/显示歌词条；未启动时不可用 |
| 歌词置顶 | 勾选后歌词条保持在其他窗口上方 |
| 锁定桌面歌词 / 解锁桌面歌词 | 切换是否完全鼠标穿透；锁定时鼠标能点到下面的窗口 |
| 副行内容 | 子菜单：无 / 中文翻译 / 罗马音 |
| 片假名标注 | 子菜单：关 / 平假名 / 英文 |
| 联网抓词 | 默认勾选；取消后**完全不发请求**，只用手头已有的歌词 |
| 更多设置... | 字体、字号、颜色、背景不透明度、热键等 |
| 手动联网搜词... | 自动匹配猜错时，手动搜索网易云歌词 |
| 载入 LRC 文件... | 打开文件选择框 |
| 粘贴歌词... | 弹出多行文本框 |
| 帮助 | 打开软件内帮助 |
| 关于 | 查看版本和版权（GitHub 地址在「帮助」里） |
| 退出 | 关掉程序 |

## 调整菜单栏

<p align="center"><img src="https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/menu_bar.jpg" alt="歌词条按钮和菜单"></p>

1. 鼠标移到歌词上会浮出一排按钮：音符（选句） / 播放 / `−0.5s` / 复位 / `+0.5s` / 设置 / 锁定 / 关闭。
2. 锁定后鼠标能穿过去点后面的窗口和播放器；把鼠标移到歌词条上会浮出一枚开锁按钮，点它即可解锁，单击托盘图标也可以解锁；关闭只是把歌词条藏起来，程序还在托盘里。
3. 设置里可以调整置顶、切换单双行、副行内容（译文/罗马音）、片假名注解、文字方向、对齐方式、其他设置（字体、字号、字色、背景透明度等）。
4. 解锁状态可以直接拖动歌词条换位置，拖四角可以改大小。
5. 直连模式下点音符，可以在选歌词后跳转播放。手动对齐模式没有跳转作用。

<p align="center"><img src="https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/settings_menu.png" alt="设置菜单"></p>

<p align="center"><img src="https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/lyrics_bar.jpg" alt="桌面歌词条效果"></p>

## 歌词匹配与处理

1. 自动匹配可能因同名曲目、翻唱或投稿差异而选取错误的歌词。此时可在齿轮菜单选择「联网搜词」（托盘菜单中显示为「手动联网搜词」），输入歌名或歌手，并从搜索结果中选择与当前曲目一致的歌词。所选歌词保存于本地歌词库，后续优先使用。
2. 当前歌词文件不正确时，可在齿轮菜单选择「删除当前歌词」。删除后可重新执行联网搜词、载入 LRC 文件或粘贴歌词。

## 时间轴不对的情况

1. 误差不大的时候可以通过调整菜单栏的 `−0.5s` / `+0.5s` 微调，按住不放可以小幅连续调；点「复位」，把这首歌之前的手动调整清掉。会提示总共调整了多少时间。
2. ![粉色托盘图标](https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/tray_pink_small.png) 手动对齐模式下有时候会出现时间轴差很多的情况，可以点击音符手动选择听到的歌词对齐到当前播放进度，有误差再微调。
3. 手动对齐模式下切一下歌通常就能正常对轴，要是失败了可以先点一次复位再切歌。
4. 如果发现所有歌都有相同的误差，可以通过「更多设置」里的整体时间补偿来调整。

## 纠正读音

1. 发现注音有错误，解锁后右键歌词里的词可以改读音，可选只改这一首或应用全部歌曲；右键罗马音那行可以整行改写。

   <p align="center"><img src="https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/pronunciation_edit_lyrics.jpg" alt="右键歌词中的词修改读音"></p>

2. 片假名、英文、数字、标点、特殊符号都支持手动增加读音注解。

   <p align="center"><img src="https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/pronunciation_edit.jpg" alt="修改读音窗口"></p>

3. 改完马上生效，重启不失效，支持导出导入备份。

   <p align="center"><img src="https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/settings_backup.png" alt="自定义注音库的导出与导入"></p>

## 其他功能

可以设置不同歌词排版方式、字体和颜色、背景透明度等，也可以根据个人需要设置三种热键。

<p align="center"><img src="https://raw.githubusercontent.com/rouyoko-dot/NCM-Hurigana-Lyrics/main/docs/images/settings_general.png" alt="更多设置窗口"></p>

## 程序文件结构和数据

解压后：

```text
网易云振假名桌面歌词/
├─ 网易云振假名桌面歌词.exe
├─ 启动说明.txt
└─ _internal/        # 程序运行必需，含词典、运行库，不能删
```

首次运行后自动生成（和 exe 同级的 `data/`）：

```text
data/
├─ run.log                      # 运行日志
├─ settings.json                # 你的设置
├─ offsets.json                 # 歌词对准记录
├─ pronunciations.json          # 读音纠错库
├─ lyrics_cache.json            # 歌词缓存清单
├─ lyrics_match.json            # 联网抓词匹配记录
├─ pronunciations_export.json   # 只有手动导出才出现
└─ lyrics/*.lrc                 # 抓到的歌词文件
```

> **注意**：`_internal/data/` 是程序自带的只读词典，**不能删**；外面那个 `data/` 才是个人数据。

---

## 特别感谢

这个小工具一开始做的时候只能手动对齐歌词，不会跟着播放进度自动识别，后来看到了 GitHub 上 [Cloudmusic-Lyrics-Singing](https://github.com/AsaMisogi/Cloudmusic-Lyrics-Singing) 这个项目才解决了识别进度的问题，在这里感谢作者 [@朝禊ASOGI](https://space.bilibili.com/315312)。虽然咏伴这个软件也有能看假名的桌面歌词，但是其他功能太多了我用不上，所以还是选择继续开发我自己的小工具。

---

作者：好呆呆

---

## 版权与免责声明

本工具仅用于个人学习与辅助显示，歌词版权归原作者及版权方所有。本仓库暂未提供 LICENSE，默认保留所有权利（© 2026 好呆呆）。
