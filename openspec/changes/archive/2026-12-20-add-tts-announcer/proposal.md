# 提案：播报接真实 TTS（add-tts-announcer，v0.14.0）

## Why
v0.13.0 的 Harness 编排把结果播报收进了可插拔出口（`console` / `off`），但 `[播报] 任务完成…` 还只是打印文字——
用户干完活/刹完车必须盯着屏幕才知道结果，离「电脑专属管家」的语音闭环还差最后一口气（说话→听→做→**说回来**）。

本轮路线（STATUS 后续路线）：「播报接真实 TTS（播报器插口已留）」——让 `[播报]` 真的说出口，同时把 TTS 提供方做成
和 ASR 通道 / 执行器同样的可插拔契约（换音色/换云/换本地只改配置，接新 TTS 只注册提供方）。

## What Changes
- 新增 `tts_providers.py`：TTS 提供方契约 `TtsProvider`（`name / available() / describe() / synthesize(text, voice, rate) -> (float32 单声道, sr)`）
  + 注册表 `register / unregister / provider_names / available_providers / resolve / unavailable_reason` + `play_clip(samples, sr)`（sounddevice 阻塞播放）
  - 内置 `edge`（默认云端）：edge-tts 在线神经语音（默认 `zh-CN-XiaoxiaoNeural`），mp3 → soundfile 解码，需要网络/可选依赖
  - 内置 `sapi`（离线保底）：Windows SAPI 桌面语音（默认中文 Huihui），纯本机无网络无 key，WAV 直读
  - `resolve("auto")` 按偏好返回可用链 `edge → sapi`；显式名只用该提供方；`normalize_rate` 统一 `+10%` 语速语法
- `harness.py`：新增 `TtsAnnouncer`（`name="tts"`, `audible=True`）——合成→播放 + 保留 `[播报]` 文本行；
  提供方链逐个尝试失败自动降级；文本 LRU 缓存（≤24）；`in_speech()` 播报中/尾巴窗（`ECHO_TAIL_SEC=0.7s`）供语音层静音耳朵；
  全失败退回纯文字并提示 `[TTS] 播报失败/不可用`（绝不抛异常）。播报出口注册表升级：`ANNOUNCE_NAMES=("console","tts","off")`、
  `announce_names()`、`register_announcer(name, factory)`（可注册自定义播报器）
- `voice_bridge.py`：`--announce tts`（+`--tts-provider auto|edge|sapi`、`--tts-voice`、`--tts-rate`，`bridge.toml` 同名键 `tts_provider/tts_voice/tts_rate`）；
  `_announce` 改异步：audible 播报在工作线程合成+播放，期间与尾巴设置 `_mute_until` 静音窗，主循环 `_ears_muted()` 丢弃 ASR 事件并复位本句状态（防听到自己）；`broadcast` 段耗时含真实合成+播放；横幅打印 `[TTS] 播报出口=tts 提供方=…`
- `bridge.toml`：`announce` 注释补 `tts`；新增 `tts_provider = "auto"` 与 `tts_voice`/`tts_rate` 注释示例（默认仍 `announce="console"`，不改变现有行为）
- 新增 `test_tts_announcer.py`；README / 怎么玩 / CHANGELOG / STATUS 同步

## 验证口径
- `test_tts_announcer.py`：注册表/语速、SAPI 离线真实合成（波形/音色/语速/XML 转义）、edge 在线真实合成（离线跳过）、
  TtsAnnouncer 合成播放/降级/缓存/截断/失败兜底/回声窗/describe、自定义播报器注册、配置优先级、Bridge 接入（audible 播报、静音窗、异常标 error、横幅、按配置构建）
- 实测：文字座舱 `--announce tts --tts-provider sapi` 与默认 `auto`（edge 在线）均真出声，trace `broadcast` 段含合成+播放耗时；
  本地 ASR 音频链路 `--wav-mic --asr local --announce tts --tts-provider sapi` 全链路通过（耳朵→闸门→执行→TTS 播报→落档）
- 回归：既有单测（harness 89 / text 25 / session 56 / memory_policy 39 / config 32 / executor 14 / kws 30 / roi 21 / asr 53 / skydive 44）与 `eval_harness.py` 4/4 全过

## Impact
- 受影响规格：新增能力 `tts-announcer`
- 代码：新增 `tts_providers.py`、`test_tts_announcer.py`；改 `harness.py`、`voice_bridge.py`、`bridge.toml`
- 默认行为：`announce` 默认仍 `console`（只多一行 `tts_provider = "auto"` 配置项，不影响任何既有输出/耗时）；
  显式 `--announce tts` 才出声；播报期间耳朵静默（语音命令在播报结束+0.7s 后恢复）

## 不在本期
- 语音唤醒「打断播报」（当前播报 ~2-4s 期间丢弃输入；后续可做播放热停）
- 更多 TTS 提供方（GPT-SoVITS / CosyVoice 等本地或云端服务）——契约与注册表已就位，新增只需注册并提供 `--tts-provider`
- 座舱 ↔ 个人记忆显式搬运（另一条未立项路线）
