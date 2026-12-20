# tts-hotstop Specification

## Purpose
播报期间的热停能力（`--announce tts`）：播报中耳朵半开，听到「停/别说了/闭嘴」等短句立刻掐掉 TTS 播报（分块播放 + stop 事件，约 0.1~0.25s 生效）；自带播报回声排除（不会把自己念的「已停止任务」掐了）与热停后吞句窗（残余转写不回灌闸门）；`--tts-interrupt on|off` 可关，`echo_like` 也用于播报期的回声判定。

## Requirements

### Requirement: 可中断播放（tts_providers）
- MUST：本节条目为强制约束。
- `play_clip(samples, sr, stop_event=None, block_sec=0.06)`：`stop_event=None` 保持 `sd.play+sd.wait` 整段播放；
  传入 `threading.Event` 时改用分块 `sd.OutputStream`（约 60ms 一块、写前检查事件、`latency="low"`），
  事件置位后尽快退出并返回实际播出时长秒；返回秒数与实际写入样本一致；已置位事件直接返回 0.0
- `stop_playback()` 调 `sd.stop()` 兜底停播，任何异常吞掉不抛

#### Scenario: 分块被打断
- **WHEN** `play_clip(1s 波形, 16000, ev)` 且 50ms 后 `ev.set()`
- **THEN** 返回值明显小于 1.0 且远早于播完全长返回

### Requirement: 热停词判定与回声排除（harness 纯函数）
- MUST：本节条目为强制约束。
- `hot_stop_hit(text, wakes=())`：去空白标点、剥唤醒词前缀、叠字压缩后，短句（≤10 字）命中
  「停/停止/停下/停下来/停一下/别说了/别念了/别播了/不用说了/闭上嘴/闭嘴/安静/打住/stop/shut up」或句首「停」+短尾音 → 返回命中词；
  长句（如「停下来看看菜单」）、普通指令、空串 → `None`
- `echo_like(heard, spoken)`：识别文本与播报文本去标点小写后，互为子串或字符重合 ≥70%（且 heard 长度合理）判回声；
  单字输入（「停」）仅当播报文本 ≤2 字或完全相同时判回声（否则视为用户喊停）

#### Scenario: 播「已停止任务」不被自己的声音掐断
- **WHEN** 正在播报「已停止任务」，ASR 听到「已停止任务」或「停止」
- **THEN** `echo_like` 为真 → 不触发热停；同场景听到单字「停」→ 不算回声，热停生效

### Requirement: TtsAnnouncer 热停（stop / 合成期 / 状态）
- MUST：本节条目为强制约束。
- `speaking=True` 覆盖合成期与播放期；`stop()` 仅当 `speaking` 时返回 True 并置 `interrupted=True`、`_stop_ev`、调 `stop_playback()`
- 播放期 `stop()` → 播放循环尽快退出、`say` 返回截断文本、`last_play_ms` 为实际播放耗时
- 合成期 `stop()` → 合成完成后不再播放（player 不被调用）、`interrupted=True`
- 热停后 `in_speech()` 立即 False（`speak_until=0`，无回声尾巴）；下一次 `say` 复位 `interrupted/_stop_ev` 正常播放/正常有尾巴
- `_play` 向三参 player 传 `(samples, sr, stop_event)`；旧双参 player 仍以 `(samples, sr)` 调用兼容

#### Scenario: 播放期热停
- **WHEN** 1.0s 波形开始播放，0.15s 后调用 `ann.stop()`
- **THEN** `say` 在 0.2s 内返回、`interrupted=True`、`in_speech()=False`

### Requirement: 播报期半开耳朵与吞句窗（voice_bridge）
- MUST：本节条目为强制约束。
- 播报静音窗内 `delta/completed` 文本先交 `_hot_stop_try(text)`：仅当可打断（`audible` 且有 `stop`）且 `speaking=True`、
  文本非回声、`hot_stop_hit` 命中、`stop()` 成功 → 打印 `  [热停] 听到「<词>」→ 已打断播报`、`_mute_until=0`、
  置 `_swallow_until = now + HOT_STOP_SWALLOW_SEC(1.5s)`、返回命中词；否则返回 None
- 热停/静音窗内该类事件一律被消费并复位句态（不进入闸门）；`_swallow_event(t)` 在吞句窗内吞掉残余事件，
  `speech_started` 吞本次并结束吞句窗
- `_announce`：audible 时记录当前播报文本（`_announce_text`）；被热停时 `broadcast` 段 `note = "<文本>·热停"` 且清静音窗；
  返回播报文本
- 非播报期、不可打断播报器（console/off）、`--tts-interrupt off` 时热停不生效

#### Scenario: 播报中喊「停」
- **WHEN** `--announce tts` 任务播报进行中 ASR 收到 `delta "停"`
- **THEN** 播报被掐断；trace 的 `broadcast.note` 以「·热停」结尾；耳朵立刻恢复；随后 1.5s 内残余「停一下」被吞掉不产生新轮次

### Requirement: 配置（--tts-interrupt）
- MUST：本节条目为强制约束。
- CLI `--tts-interrupt on|off`、`bridge.toml` `tts_interrupt`，默认 `"on"`（仓库 bridge.toml 显式写 `on`）；
  优先级 命令行 > toml > 默认；非法值落回 `"on"`；`apply_settings` 摘要含 `tts_interrupt`
- 横幅（audible）在 on 时含「喊「停」可热停」，off 时含「热停关闭」

#### Scenario: 配置优先级与关闭热停
- **WHEN** toml 写 `tts_interrupt="off"` 且 CLI 不传；或 CLI 传 `--tts-interrupt on`；或 `--tts-interrupt off` 播报中喊「停」
- **THEN** 生效值依次为 `off` / `on` / `off`；关闭时 `_hot_stop_try` 返回 None、播报不被掐断
