# Easy Meeting Notes

[English](./README.md) · 中文

[![checks](https://github.com/rzhao999/easy-meeting-notes/actions/workflows/ci.yml/badge.svg)](https://github.com/rzhao999/easy-meeting-notes/actions/workflows/ci.yml)

在自己的 Mac 上生成会议纪要，不需要往会议里拉机器人。

![一场会议从录音、整理到出现在面板中的过程：纪要、待办清单和搜索](docs/demo.gif)

*面板演示（会议内容均为虚构）：录音、整理、生成好的纪要、待办清单、搜索。*

这是一个 macOS 菜单栏应用。它会在会议开始时察觉到，负责录音，然后用
[whisper.cpp](https://github.com/ggerganov/whisper.cpp) 在本机完成转写，最后保存为一个
Markdown 文件，里面有摘要、决定事项、待办事项和完整的逐字稿。Zoom、Teams、Google Meet、
FaceTime、Slack huddle、微信，以及其他任何会用到麦克风的应用都可以用。

**目前是 Beta 版。** 作者本人每天在一台 Mac 上使用。哪些情况还没有测试过，见
[局限](#局限)；遇到问题请提 issue。

- **会议里不会出现机器人。** 它录的是 Mac 本机的声音：系统声音（其他参会者）和你的麦克风（你自己）。
- **音频不会离开这台 Mac。** 转写在本地完成，逐字稿一保存，音频就会被删除。
- **普通的 Markdown 文件**，存放在你指定的文件夹里。可以选择用 git 记录历史，也可以选择推送到你自己的私有仓库。
- **本地面板**：支持搜索、跨会议的待办清单、给发言人改名，以及从任意一行开始回放。
- **发言人姓名**：Zoom 会议中从会议窗口读取；会议标题取自你的日历。

## 录音之前：征得同意与隐私

**在很多地方，未经其他参会者同意就录音是违法的。** 没有机器人入会，会议界面里也不会显示你在录音，
所以除非你告诉他们，别人是不会知道的。如何使用这个工具由你自己负责。以下内容不构成法律意见，
请自行确认你和其他参会者所在地的规定。

- **所有人同意。** 有些地方要求通话中的*每一个人*都同意，例如美国的加利福尼亚、佛罗里达、伊利诺伊、
  马里兰、马萨诸塞、蒙大拿、新罕布什尔、宾夕法尼亚和华盛顿州。参会者来自多个地方时，按其中最严格的规定执行。
- **欧盟和英国。** 根据 GDPR，对人的录音属于个人数据：你需要有合法依据，必须告知对方，并且要谨慎处理逐字稿。
- **单方同意。** 在其他地方（例如美国联邦法律和美国大多数其他州），你自己同意可能就够了，但告诉别人一声仍然是应有的礼貌。
- **工作单位和学校** 往往有自己的录音规定，即使法律允许也一样。

应用在征得同意这件事上能帮你做的：

1. 会议开始时，弹出的面板会提醒你在录音前**告知所有人并征得同意**。检测到的会议，只有在你点击
   **All agreed: record** 之后才会开始录音。如果 30 秒内没有操作，卡片会关闭，这场会议**不会**被录音
   （除非你关闭了 `askBeforeRecording`）。
2. **Copy notice** 会把一段简短的告知文字复制到剪贴板，方便粘贴到会议聊天里（可以用 `consentNotice`
   修改内容）。也可以在会议开头口头说明，这样这段话也会留在逐字稿里。
3. 如果有人不同意，点击 **Don't record**。录音过程中，随时可以用屏幕顶部红色条上的 **Pause** 或 **Stop**。
4. 每份逐字稿的文件头都会记下当时是如何征得同意的（`consent: confirmed: you clicked All agreed`、
   `started by hand from the menu`，或者在未确认时给出警告），以后需要时可以证明你问过。
5. 这个面板不会出现在屏幕共享中。

哪些内容会离开你的 Mac：

- **音频：永远不会。**
- **逐字稿文本（用于生成纪要）：** 当 `summarize` 开启时（默认开启），每份逐字稿的文本会通过 `claude`
  命令行工具发送给 Anthropic。把 `summarize` 设为 `false` 就可以让所有内容都留在本机，逐字稿照常生成。
- **把逐字稿推送到 GitHub：** 只有在你开启 `pushToGitHub` 并给逐字稿文件夹配置了远程仓库时才会发生。请使用**私有**仓库。

## 系统要求

- macOS 14.4 或更高版本（推荐 Apple 芯片，转写速度更快）
- Xcode Command Line Tools（`xcode-select --install`），提供 `swiftc` 和 `git`
- [Homebrew](https://brew.sh)，用来安装 `whisper-cpp`
- Python 3（只用到标准库）
- 可选：已登录的 [Claude Code](https://claude.com/claude-code)（`claude auth login`），用来在每份逐字稿上方生成纪要

## 安装

打开「终端」(Terminal)，运行：

```sh
git clone https://github.com/rzhao999/easy-meeting-notes.git && cd easy-meeting-notes && ./setup.sh
```

目前需要从源码安装，还没有可以直接下载的应用。`setup.sh` 会用 Homebrew 安装 `whisper-cpp`，
下载两个语音模型（约 1.6 GB），编译菜单栏应用，并在 <http://localhost:8377> 启动面板。
这个脚本可以随时重复运行，只会补上缺少的部分。想自己一步步来的话，可以直接读脚本，内容不长。

其中 `install.sh` 负责把 `MeetingTranscriber.app` 编译安装到 `~/Applications`，并设置为开机登录时启动。
首次启动时，macOS 会请求以下权限：麦克风、系统音频录制、辅助功能（用于从会议窗口读取发言人姓名）
和日历（用于给会议命名）。克隆下来的文件夹请不要移动，因为应用要从这里运行 `process_meeting.py`。
如果移动了，请重新运行 `./install.sh`。

**更新后保留权限。** 应用的签名一旦变化，macOS 就会忘掉之前授予的权限；除非用固定的身份签名，
否则每次重新编译都会这样。解决办法：打开「钥匙串访问」(Keychain Access)，选择 钥匙串访问 > 证书助理 >
创建证书（Keychain Access > Certificate Assistant > Create a Certificate），名称必须填
`MeetingTranscriber Local Signing`，证书类型选「代码签名」(Code Signing)，然后创建。
只要这个证书存在，`install.sh` 就会用它签名。

## 工作原理

1. 应用会留意是否有其他应用打开了麦克风。大约两秒内，屏幕右上角会弹出一个小面板，提示会议开始，
   并请你征得所有人同意。"Copy notice" 复制一段可以发到会议聊天里的告知文字，"All agreed: record"
   开始录音，"Don't record" 则不录这场会议。30 秒内没有操作，面板关闭，这场会议不会被录音。
2. 通话声音消失 45 秒后，录音停止。在 Zoom、Teams、Webex 和腾讯会议中，只要应用还在播放声音，
   就算通话仍在进行，所以你自己静音不会结束录音；静音期间不会录你的麦克风。
3. `process_meeting.py` 用 `whisper-cli`（large-v3-turbo 模型）转写两条音轨，按时间合并成
   逐字稿，保存到逐字稿文件夹中的 `YYYY/YYYY-MM-DD_HHMM_title.md`，再调用 `claude -p` 生成纪要放在最上面。

录音时，屏幕顶部有一条红色的条，显示已录时长，并带有 **Pause** 和 **Stop** 按钮（会请求 macOS
不在屏幕共享中显示它）。点 **×** 可以在本场会议中隐藏它；在设置里关掉 "Show the recording bar"
则永久不显示，只保留菜单栏图标。暂停的时间不会录进去。
纪要写好后，这条会变成绿色，并显示 **Open notes**。菜单栏图标在录音时也会变红（暂停时为橙色）。
它的菜单里有手动的开始/停止、暂停/继续（适合网络研讨会这类你一直不开麦的场合）、自动检测开关，
以及打开面板、逐字稿、设置和日志的快捷入口。

## 纪要保存在哪里

默认是 `~/Documents/MeetingTranscripts`（对应设置项 `transcriptsDir`）。这个文件夹特意和代码分开，
这样别人 fork 这个仓库时，永远不会带上你的会议内容。

如果想保留历史记录，把这个文件夹初始化为 git 仓库即可，之后每场新会议、每次在面板里的修改都会自动提交：

```sh
cd ~/Documents/MeetingTranscripts && git init
```

如果想备份，或者在手机上查看，可以添加一个**私有**远程仓库，并在设置中把 `pushToGitHub` 设为 `true`：

```sh
gh repo create my-meeting-notes --private --source . --push
```

## 面板

<http://localhost:8377>，只能在这台 Mac 上访问。

- **状态卡片**：就绪（Ready）、录音中（Recording，带计时）或整理中（Writing up），附有录音/停止按钮。
- **会议列表**：按月份排列，支持全文搜索（按 `/` 进入搜索框，方向键在列表中移动）。
- **会议详情**：重命名会议；把某个发言人在所有行中统一改名；复制纪要或逐字稿；为还没有纪要的会议生成纪要；
  在访达中显示文件；或者删除。
- **从这里播放**：在保留音频期间（仅当 `keepAudioDays` 大于 0 时），点击逐字稿中的某个时间点，可以听从那里开始的 30 秒。
- **待办**：汇总所有会议中尚未完成的待办事项，有截止日期的排在前面；勾选一项会直接修改对应文件。
  "Only mine" 先显示你的待办，再显示没有负责人的待办。
- **提醒**：Claude 登录即将过期或已经过期、上一次纪要没能生成，或者有修改尚未推送时，会给出提示。
- **设置**：下表中大家常改的设置项都可以在这里修改。

## 发言人姓名

**Zoom。** 录音期间，应用每秒两次通过辅助功能 API 读取会议窗口，记录每个参会者画面的静音状态和大小。
对方的一句话，在以下情况会标上名字：只有一位其他参会者没有静音；或者某位未静音参会者的画面明显最大（演讲者视图）。
否则就标为 "Others"。在画廊视图中如果有好几个人同时没静音，就无从判断，所以请使用演讲者视图。

**Google Meet、Teams 等。** 打开实时字幕，录音程序会读取字幕旁显示的发言人姓名。
只有出现在日历邀请里的名字才会被采用，所以这场会议需要在你的日历上。

事后随时可以在面板里给发言人改名。

## 日历

授予日历权限后，每段录音都会匹配同一时间的日历事件，macOS「日历」应用中的任何账户都可以。
事件标题会作为会议标题和文件名，参会者的名字会提供给 whisper 和生成纪要的模型，确保名字拼写正确。
如果没有匹配的事件，标题由摘要来拟定。

## 设置

配置文件在 `~/Library/Application Support/MeetingTranscriber/config.json`，也可以在面板的设置页面修改。

| 设置项 | 默认值 | 含义 |
| --- | --- | --- |
| `autoDetect` | `true` | 察觉其他应用正在使用麦克风 |
| `askBeforeRecording` | `true` | 录制检测到的会议之前先弹出询问 |
| `showRecordingBar` | `true` | 录音时以及纪要生成后，屏幕顶部显示的那条横条。设为 `false` 只保留菜单栏图标（菜单里有 Pause 和 Open Latest Notes） |
| `promptCountdownSeconds` | `30` | 弹窗等待回应的时间。没有回应时这场会议不录（如果关闭了 `consentPrompt`，则会录）。设为 `0` 时弹窗一直保留，直到你点击 |
| `consentPrompt` | `true` | 弹窗提醒你征得所有人同意，并提供 Copy notice；设为 `false` 则只显示简单的 Record now / Don't record |
| `consentNotice` | 一段简短的告知文字 | "Copy notice" 复制到剪贴板的内容，用来粘贴到会议聊天里 |
| `startDelaySeconds` | `1` | 麦克风被占用超过这个时长，才认为会议开始 |
| `stopGraceSeconds` | `45` | 通话声音消失超过这个时长，才停止录音 |
| `minMeetingSeconds` | `60` | 短于此时长的录音会被丢弃（仅当 `askBeforeRecording` 为 `false` 时生效） |
| `ignoreBundleIDs` | `[]` | 会用麦克风但并非会议的应用，例如听写工具。日志里会显示触发录音的应用的 bundle id |
| `language` | `"auto"` | 设为 `"en"`、`"zh"` 等可以强制指定语言 |
| `initialPrompt` | `""` | 需要正确拼写的人名和专业术语 |
| `myName`, `othersName` | `"Me"`, `"Others"` | 发言人标签 |
| `myAliases` | `""` | 待办事项中你的其他称呼，供 "Only mine" 使用 |
| `keepAudioDays` | `0` | 音频在本地保留的天数；`0` 表示逐字稿一保存就删除。音频从不上传 |
| `transcriptsDir` | `~/Documents/MeetingTranscripts` | Markdown 文件的保存位置 |
| `pushToGitHub` | `false` | 每场会议结束或每次修改后，把逐字稿文件夹的 git 仓库推送到远程 |
| `summarize` | `true` | 由 `claude` CLI 生成纪要，放在逐字稿上方。这会把逐字稿文本发送给 Anthropic |
| `summaryModel` | `"sonnet"` | 传给 `claude --model` 的模型 |
| `trustedOrigins` | `[]` | 允许通过面板读取会议、勾选待办事项的其他本地页面 |

## 命令

```sh
~/Applications/MeetingTranscriber.app/Contents/MacOS/MeetingTranscriber --start   # record now
~/Applications/MeetingTranscriber.app/Contents/MacOS/MeetingTranscriber --stop
~/Applications/MeetingTranscriber.app/Contents/MacOS/MeetingTranscriber --pause   # or --resume
python3 process_meeting.py --pending          # transcribe anything left over
python3 -m unittest discover -s tests         # tests; they use no audio, network or Claude
```

依次为：立即开始录音、停止、暂停（`--resume` 继续）、转写之前遗留的录音、运行测试（测试不使用音频、网络或 Claude）。

录音文件和 `app.log` 位于 `~/Library/Application Support/MeetingTranscriber/`。

## 卸载

```sh
./uninstall.sh
```

它会删除应用、面板服务、设置、模型和保留的音频。你的纪要文件夹不会被动到。

## 更新

```sh
cd easy-meeting-notes && git pull && ./install.sh
```

## 出问题时

除了逐字稿本身，其他每一步都是可选的：

- 缺少 `whisper-cli` 或语音模型：面板会提示，音频会保留下来，等运行过 `./setup.sh` 后再转写。
- 拿不到发言人姓名：对应的行保持为 "Others"。
- 某一条音轨读不出来：转写另一条，并在文件里注明缺了什么。
- 无法生成纪要（没有 `claude`，或登录已过期）：保存不带纪要的逐字稿；等恢复正常后，下一场会议结束时会补上纪要。
- git 或网络出错：文件留在文件夹里，跟下一场会议一起推送。
- 会议中途应用崩溃或 Mac 断电：音频每隔几秒就会写入磁盘，中断前的部分会在应用下次启动时转写。

## 局限

- Zoom 的发言人识别只在单人通话和合成数据上验证过，还没有在多人真实会议中测试。通过 Meet 和 Teams 字幕识别发言人，还没有在真实通话中试过。
- 除上述情况外，发言人只区分为"你"和"其他所有人"。
- 用外放而不是耳机时，麦克风也会录到对方的声音；这些重复的句子会通过文本匹配去掉，但做不到完美。
- 如果整场会议你的麦克风都没有被打开，就检测不到会议；这时请用 Start Recording 手动开始。
- 只在一台 Mac 上测试过（macOS 15，Apple 芯片）。

不管能不能用，都欢迎[提一个 issue](https://github.com/rzhao999/easy-meeting-notes/issues/new/choose)，每种情况都有一个简短的表单。

## 安全

面板只在这台 Mac 上监听，并拒绝来自其他网站的请求。如果你发现了绕过的方法，或者其他安全问题，请通过
[Security > Report a vulnerability](https://github.com/rzhao999/easy-meeting-notes/security/advisories/new)
私下报告，不要发在公开 issue 里。

## 许可证

MIT，见 [LICENSE](LICENSE)。
