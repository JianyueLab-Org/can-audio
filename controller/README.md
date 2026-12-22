# Python 语音引擎

C# 客户端负责界面、设置、PTT 输入（键盘 / 鼠标侧键 / 摇杆）、席位数据和电台栈规则。现在有两个 C# 客户端用同一个引擎：
[can-audio-client](https://github.com/JianyueLab-Org/can-audio-client)（`ui/src/ControllerClient`，独立的管制语音客户端）和
[can-controller-client](https://github.com/JianyueLab-Org/can-controller-client)（雷达管制客户端，`src/RadarClient/Voice`，打包时放在程序目录的 `Voice/` 下）；
本目录只负责**语音**：Mumble 连接、音频设备、收发、混音、降噪、麦克风增益。两边通过标准输入输出上的 JSON Lines 通信，
入口是 `bridge.py`（发行时用 PyInstaller 打成 `can-voice.exe`，放在 C# 发行包的 `controller/` 下）。

这个目录由 C# 客户端与 Python 开发共同维护：改 `bridge.py` 的命令或事件前先对齐下面的协议。

## 文件

| 文件 | 作用 |
| --- | --- |
| `bridge.py` | 协议入口：读 stdin 命令、写 stdout 回复和事件；日志只写 stderr（C# 写入 `logs/voice-*.log`） |
| `voice.py` | `VoiceClient`：Mumble 连接、重连上限、被踢判断、频道 / 监听 / VoiceTarget、收发线程 |
| `syncplan.py` | C# 推来的同步计划（`SyncPlan`）和频道命名约定 `FREQ_118000` |
| `connectionstatus.py` | 每秒上报的连接快照（传输方式、Ping RTT） |
| `rxmix.py` / `denoise.py` / `micgain.py` | 多路接收混音、RNNoise 降噪、增益与限幅 |
| `calibration.py` | 麦克风音量自动校准（静音 1 秒测底噪 + 朗读 8 秒） |
| `landline.py` | 内话（地对地电话）：信令格式和线路表，见下文“内话” |
| `mumblecompat.py` | pymumble 兼容补丁（TLS、证书钉扎、发送重试） |
| `i18n.py` | `voice.*` / `reject.*` / `denied.*` / `line.*` 状态和错误文字（中 / 英） |

## 协议

每行一个 JSON 对象，UTF-8。stdout 只能写协议，`print` 会被重定向到 stderr。

### 命令（C# → Python）

`{"id": 7, "command": "<名字>", "data": {...}}`，每条必须回 `{"id": 7, "result": ...}` 或 `{"id": 7, "error": "说明"}`。
C# 对每条命令等 90 秒。

| 命令 | data | result | 说明 |
| --- | --- | --- | --- |
| `devices` | 无 | `[{"index", "name", "host_api", "input", "output"}]` | PortAudio 设备表，只含默认 host API（Windows 上是 MME）的设备，所以同一个设备不会以 WASAPI / WDM-KS 等身份重复出现；C# 用 `index` 回传设备。MME 的设备名最长 31 个字符 |
| `connect` | `host`, `port`, `cid`, `password`, `input`, `output`（设备 index 或 null），可选 `ip_family`（`auto` / `ipv4` / `ipv6`，缺省 `auto`） | `true` / `false` | 阻塞到连上或失败；失败原因走 `state` 事件。`ip_family` 指定优先用的地址族，连不上或没有该族的解析记录时自动改用另一个，见下 |
| `audio` | `mic`, `speaker`（0–200 %），`denoise`（bool），`input`, `output`，可选 `baseline`（校准基准 dB，-12 ~ +20），可选 `line`（内话音量 0–100） | `null` | 未连接时报错 |
| `calibrate` | `input`（设备 index 或 null），`denoise`（bool） | `null` | 立即返回，开始一次麦克风校准，不需要连着；再发一次会取消上一次。进度和结果走 `calibration` 事件 |
| `calibrate_cancel` | 无 | `null` | 取消正在进行的校准 |
| `sync` | 见下 | `null` | 立即返回，频道同步在后台线程做 |
| `range_audio` | `{ "CID": true/false }` | `{"entries": n}` | 替换范围通话策略；未出现的 CID 默认允许 |
| `ptt` | `active`（bool），可选 `target`（`radio` / `line`，缺省 `radio`） | `null` | 开始 / 停止发话；未连接时忽略。`radio` 发到电台栈里开了 TX 的频率，`line` 发到所有接通的内话线路。C# 已经过滤掉"未上席位"和"设置窗口打开"的情况 |
| `line` | `op`（`call` / `answer` / `hangup`），`id`（线路编号），`call` 时还有 `cid`（对方 CAN ID）和 `kind`（`hot` / `cold`），可选 `callsign`（本人席位呼号，给对方显示） | `call`：对方不在语音服务器上为 `false`；`answer`：线路不在响铃为 `false`；其余 `true` | 内话，见下。未连接时报错 |
| `disconnect` | 无 | `null` | |
| `quit` | 无 | `null` | 收尾后退出进程；stdin 关闭也会退出 |

`sync` 的 data 是 C# `RadioStack` 已经算好的结果，Python 只照做：

```json
{"rx": [118000, 121700], "tx": [118000], "xc": [],
 "selected": 118000, "locked": [118000], "volumes": {"118000": 100, "121700": 80}}
```

- 频率都是千赫整数，按频率升序；`tx` ⊆ `rx`，`xc` ⊆ `tx`。
- `selected` 是主频率（真正进入的频道），可为 `null`；`locked` 是本人在数据源上值守的频率，进不去主频率时按它回退。
- `volumes` 的键是频率字符串，值 0–100（静音已折算为 0）。
- `tx` 为空时必须立刻停止发话（未上席位或全部关了 TX）。

`range_audio` 的完整约定见仓库根目录的
[`range_audio_protocol.md`](../range_audio_protocol.md)。C# 客户端应定时发送完整的
CID 策略快照，例如 `{"1003": true, "10013": false}`；Python 只在收到声音时按
Mumble 用户名（当前即 CID）查询该快照，明确为 `false` 的来源不会进入本地混音或
交叉耦合，未列出的来源放行。

### 事件（Python → C#）

| 事件 | 字段 | 说明 |
| --- | --- | --- |
| `ready` | | 进程启动完成 |
| `state` | `state`, `message` | `connecting` / `online` / `reconnecting` / `offline` / `denied` / `error` / `stopped`；`error`、`stopped` 会让界面回到未连接 |
| `connection` | `connected`, `running`, `transport`（`UDP`/`TCP`/null）, `latency_ms`（无 Ping 样本为 null）, `ip_family`（`IPv4`/`IPv6`/null）, `ip_fallback`（没回退为 null） | 每秒一次 |
| `rx` | `khz`, `active`, `callsign`（CAN ID） | 某频率开始 / 停止收到话音 |
| `tx` | `active` | 真正开始 / 停止发话 |
| `fatal` | `message` | 引擎崩溃 |
| `calibration` | `stage` 及其字段，见下 | 麦克风校准进度和结果 |
| `line` | `op`, `id`, `cid`, `kind`, `callsign`, `reason` | 对方的内话信令或线路断开：`call`（来电）、`answer`（对方接了）、`hangup`（`reason`：`remote` 对方挂断、`offline` 对方下线、`reconnect` 本端重连） |

`ip_fallback` 是 `{"reason", "wanted", "used"}`：`reason` 为 `missing`（服务器没有 `wanted` 那个族的解析记录）
或 `unreachable`（`wanted` 那个族连不上），`wanted` / `used` 为 `IPv4` / `IPv6`。`auto` 时 `wanted` 是系统排在前面的那个族。
指纹校验不随地址族变化：引擎始终按主机名连接，只限定地址族（can-issues#26）。

`calibration` 事件按 `stage` 区分：

- `quiet` / `read`：`progress`（0–1），`level`（这一帧的 RMS，dBFS）。约每 60 ms 一条；进入朗读阶段时必有一条 `read`。
- `done`：`gain_db`（基准增益 dB，失败时为 null），`reason`（`clipping` / `too_short` / `too_noisy`，成功时为 null），
  `speech_dbfs`, `noise_dbfs`, `speech_seconds`, `clip_ratio`, `denoise`（实际是否用了降噪）。
- `error`：`message`（打不开麦克风等）；`cancelled`：被取消。

C# 把 `gain_db` 按设备名和降噪状态存下来，之后在 `audio` 命令里作为 `baseline` 发送；发送链路为
降噪 → × 10^(baseline/20) × mic% → 限幅。

### 内话

管制员之间的点对点电话，走已经登录的同一条 Mumble 连接，不需要额外的服务器或频道：

- **信令**是发给对方会话的 Mumble 私聊文字（发到频道的一律忽略），一行 `CANLINE/1 {"op": …, "id": …, "kind": …, "callsign": …}`（`landline.py`）。
  对方是谁以 Mumble 用户名（CID）为准，`callsign` 只用于显示；接听、挂断必须来自线路对端的会话，别人伪造的忽略。
  需要账号有 TextMessage 权限（Murmur 默认就有）。
- **话音**是 VoiceTarget（编号 2）的会话目标，只发给接通线路的对方本人；收到时按送达方式
  （`Audio.context` 为 WHISPER）和电台话音区分，对方按电台 PTT 仍按频率处理。内话话音单独混音播放，
  不点亮任何频率、不进交叉耦合、不受距离静音影响。
- 规则都在 C#：热线是否自动接听、来电响铃、按哪个 PTT 发到内话。引擎只照做。
- 对方下线、本端重连时，线路自动断开并发 `hangup` 事件；`disconnect` 时静默清空。

改协议时要同时改两个 C# 客户端：can-audio-client 的 `Services/VoiceBridge.cs` 与 `ViewModels/MainWindowViewModel.Backend.cs`，
can-controller-client 的 `src/RadarClient/Voice/`。

## 开发与测试

### 接收缓冲与丢包隐藏

新版 `pymumble-udp` 提供可选的 `set_receive_buffer(True)`，引擎在连接前自动启用。
每位说话人的 Opus 编码包按 10 ms 序号重排，在播放期限到达后才解码；短时缺包使用
同一个 Opus 解码器的 PLC 合成音频，而不是直接补静音。首尾使用短淡入淡出。
现有声卡回调继续只消费就绪的 PCM，不做网络等待或 Opus 解码。

这是 Python 实现的有界缓冲，不是 Speex jitter buffer 的移植，也没有启用 Opus FEC。
每轮发话默认增加约 40 ms 缓冲，根据已观察到的到包间隔波动，在下一轮发话时调整，
最高 100 ms；句中不变速、不动态拉长播放时间。持续缺包最多合成 80 ms，随后淡出停止。
迟到包和重复包丢弃，停话标记终止补偿；断线重连随 Mumble 用户表重建缓冲。
PLC 合成音只用于本地播放，不参与交叉耦合。范围通话过滤与 ATIS 禁止交叉耦合的规则不变。

旧版依赖没有该接口时，仍可连接，但会记录 `receive buffering unavailable` 警告，
继续使用原来的立即解码方式。发布时需要先提交 `pymumble_udp`，再更新根目录依赖文件中的提交哈希。
无需新增 DLL，也没有更改 C# JSON Lines 协议。

测试工作区内尚未发布的依赖时，在仓库根目录设置：

```powershell
$env:PYTHONPATH = "$PWD\pymumble_udp"
.\.venv\Scripts\python.exe -m unittest pymumble_py3.test_soundqueue -v
.\.venv\Scripts\python.exe -m unittest discover -s controller -v
```

这些测试覆盖真实 Opus PLC、乱序、迟到、重复、可变包长、连续缺包上限、停话、多人隔离和
交叉耦合隔离，但不代表真实声卡及弱网环境下的听感验证。对于长时间网络中断，PLC 无法恢复语音内容。

### 环境与打包

Python 3.12 x64（3.11 也能跑测试）：

```powershell
py -3.12 -m venv .venv
$env:PYTHONUTF8 = 1   # requirements 文件里有中文注释，pip 默认按 GBK 读会失败
.\.venv\Scripts\python.exe -m pip install -r requirements-voice.txt
.\.venv\Scripts\python.exe -m unittest discover -s controller -v
```

打包成单文件 `can-voice.exe`（在仓库根目录，先装 `requirements-build.txt`）：

```powershell
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --name can-voice `
    --paths controller --collect-all pymumble_py3 --add-binary "controller/opus.dll;." controller/bridge.py
```

有 `controller/rnnoise.dll`（见 `native/rnnoise`）时再加 `--add-binary "controller/rnnoise.dll;."`。
产物 `dist/can-voice.exe` 放到 C# 发行包的 `controller/` 目录。

C# 客户端从源码运行时默认用它自己仓库里的 `.venv/Scripts/python.exe` 启动 `bridge.py`，
设置环境变量 `CAN_PYTHON` 可换解释器。
