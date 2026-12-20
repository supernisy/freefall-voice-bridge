# 提案：播报热停（add-tts-hotstop，v0.15.0）

## Why
v0.14.0 把播报接上真实 TTS 后，播报期间为了防回声把耳朵整个静音（播报中 + 0.7s 尾巴，2~4 秒）。
用户想中途叫停只能干等它念完——「任务完成（耗时 1.0 秒）」念到一半想插话/让它闭嘴没有任何办法。
路线图剩余项之一：「语音打断播报（播报热停：播报时喊『停』立刻掐掉播报）」。

## What Changes
- `tts_providers.py`：
  - `play_clip(samples, sr, stop_event=None)`：传 `stop_event`（threading.Event）时改用分块
    `sd.OutputStream`（约 60ms 一块，写前查事件，`latency="low"`），热停延迟约 0.1~0.25s；
    返回实际播出时长秒。不传事件保持旧 `sd.play+sd.wait` 行为。
  - `stop_playback()`：设备侧 `sd.stop()` 兜底，不抛异常。
- `harness.py`：
  - `hot_stop_hit(text, wakes=())`：短句停词判定（「停/停下/别说了/闭上嘴/闭嘴/安静/打住/stop」等；
    剥唤醒词与标点、叠字压缩；只认 ≤10 字短句，长句「停下来看看菜单」不打断）。
  - `echo_like(heard, spoken)`：自己播报回声排除（识别文本是播报文本子串/字符重合 ≥70% 判回声；
    单字「停」只在播报文本本身 ≤2 字时才当回声，宁掐播报不漏停）。
  - `TtsAnnouncer`：`speaking=True` 覆盖「合成期 + 播放期」；新增 `stop()`（置 `_stop_ev` + `interrupted=True`
    + `stop_playback()`，返回是否确实打断）；合成期被喊停则合成完不再播放；`_play` 把 `stop_event`
    传给三参 player（兼容旧双参假 player）；热停后 `speak_until=0`（无尾巴、耳朵立刻恢复）；下一次播报复位状态。
  - 常量 `HOT_STOP_SWALLOW_SEC = 1.5`（热停后吞句窗）。
- `voice_bridge.py`：
  - 播报期间「半开耳朵」：主循环静音分支不再无条件丢弃 `delta/completed`——先交 `_hot_stop_try(文本)`：
    可打断播报器在播 + 非回声 + 短句停词命中 → `ann.stop()`、打印 `  [热停] 听到「…」→ 已打断播报`、
    清静音窗、开吞句窗；无论是否命中该事件都被消费（不进闸门），句态复位。
  - 吞句窗：`_swallow_event(t)` 在热停后 1.5s 内吞掉「停一下」残余 `delta/completed/speech_stopped`，
    遇 `speech_started` 提前结束——防耳朵恢复后残句回灌闸门变成一次假停止轮次。
  - `_announce`：记录当前播报文本供回声比对；广播段 `aggregate` 返回 `spoken`；被热停时 `broadcast`
    段 `note` 追加「·热停」、清静音窗；横幅提示「喊『停』可热停 / 热停关闭」。
  - 配置：`--tts-interrupt on|off`（默认 on）+ `bridge.toml: tts_interrupt`，CLI > toml > 默认；
    `apply_settings` 摘要含 `tts_interrupt`。
- `bridge.toml`：新增 `tts_interrupt = "on"` 与注释。
- 新增 `test_tts_interrupt.py`；README / 怎么玩 / CHANGELOG / STATUS 同步。

## 验证口径
- `test_tts_interrupt.py`：`hot_stop_hit`（短词/剥唤醒词/叠字/强打断词/长句不误触）、`echo_like`
  （「已停止任务」听到「停止」判回声、单字「停」判用户喊停）、`TtsAnnouncer.stop()`（播放期/合成期/状态复位/双参兼容）、
  `play_clip` 分块事件中断（假 OutputStream + 真声卡轻量）、Bridge 集成（`_announce` 线程中喊停→·热停/静音清零/吞句窗、
  回声不误掐、开关关闭、配置优先级、横幅）
- 端到端：假 ASR 通道按时间表在 TTS 播报中注入 `delta "停"` → `[热停]` 打印、播报段 ~1.0s 被掐断（对照完整播完 3.97s）、
  `·热停` 进 trace、残余「停一下」被吞句窗吞掉不产生额外轮次；本地 ASR + sapi TTS 音频链路全过；`regress_wav.py` PASS
- 回归：tts_announcer 41 / harness 89 / text 25 / session 56 / memory_policy 39 / config 32 / executor 14 /
  kws 30 / roi 21 / asr 53 / skydive 44 + `eval_harness.py` 4/4 全过

## Impact
- 受影响规格：新增能力 `tts-hotstop`
- 代码：新增 `test_tts_interrupt.py`；改 `tts_providers.py`、`harness.py`、`voice_bridge.py`、`bridge.toml`
- 默认行为：`tts_interrupt = "on"`；仅 `--announce tts` 且播报进行中才生效；`console/off` 播报器不受影响；
  非播报期热停路径完全不走（原闸门/刹车逻辑不变）；`--tts-interrupt off` 恢复播报期全静音

## 不在本期
- 播报中听到非停词的新指令直接中断并执行（当前非停词仍被丢弃，只认停词）
- 播报期间任务执行中刹车（任务执行期本来就有停止词即时刹车 + 层2，不受影响）
- 座舱 ↔ 个人记忆显式搬运（另一条未立项路线）
