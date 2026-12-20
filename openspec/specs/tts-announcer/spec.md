# tts-announcer Specification

## Purpose
语音/文字座舱的播报出口接入真实 TTS：`--announce tts` 把结果说出口（同时保留 `[播报]` 文本），提供方经 `tts_providers.py` 契约可插拔（内置 edge 在线神经语音与 sapi Windows 离线语音，失败自动降级/缓存/退回纯文字），播报期间与尾巴静默耳朵防回声；默认仍 `announce="console"`，不改变既有行为。

## Requirements

### Requirement: TTS 提供方契约与注册表
- MUST：本节条目为强制约束。
- 提供方继承 `TtsProvider`：`name / available() -> (ok, why) / describe() / synthesize(text, voice=None, rate=None) -> (samples float32 单声道 ndarray, sr int)`；失败抛异常
- 注册表：`register(cls)` / `unregister(name)` / `provider_names()`（首项 `auto`）/ `available_providers()` / `resolve(name)` / `unavailable_reason(name)`
- `resolve("auto")` 返回可用提供方实例链，偏好顺序 `edge → sapi`；显式名只返回该提供方（不可用或未注册返回空列表）
- `normalize_rate` 统一语速语法为 `+10%` 形式（合法范围截断 -90%~+200%，非法返回 None）
- `play_clip(samples, sr)` 阻塞播放至播完；缺依赖/设备失败抛异常

#### Scenario: auto 链与未知提供方
- **WHEN** `resolve("auto")` 且本机依赖齐全；`resolve("no-such")`
- **THEN** auto 链含 `edge` 与 `sapi`（顺序 edge 在前）；未知提供方返回 `[]` 且 `unavailable_reason` 含「未注册」

#### Scenario: 注册自定义提供方
- **WHEN** `register(FakeProvider)`（name="fakeunit"）
- **THEN** `provider_names()`/`available_providers()` 含 `fakeunit`，`resolve("fakeunit")` 返回该实例；`unregister` 后消失

### Requirement: 内置提供方（edge 在线 / sapi 离线）
- MUST：本节条目为强制约束。
- `edge`：依赖 `edge_tts` 与 `soundfile`（mp3 解码）；默认音色 `zh-CN-XiaoxiaoNeural`；`synthesize` 产出非空 float32 单声道波形与正确采样率；15s 超时；临时文件用后删除
- `sapi`：仅 Windows 且装有 pywin32 与 SAPI 语音时可用；默认选中文语音（Huihui/Yaoyao/含 Chinese 描述），`voice` 为描述子串匹配；`rate` 百分比换算到 SAPI -10..10 档；文本经 XML 转义后合成；WAV 读取为 float32 单声道
- 两者 `synthesize` 均在工作线程中可重入（COM 初始化/反初始化成对）

#### Scenario: 离线真实合成
- **WHEN** Windows 机器 `SapiTtsProvider().synthesize("完成。")`
- **THEN** 返回 dtype=float32、一维、非空、含有效幅度的波形与采样率，不依赖网络

### Requirement: 真实 TTS 播报器（--announce tts）
- MUST：本节条目为强制约束。
- `TtsAnnouncer`（`name="tts"`，`audible=True`）：`say(text)` 先打印/保留 `  [播报] <文本>`（≤120 字符截断）并返回文本，再合成+播放
- 提供方按 `resolve(provider)` 链依次尝试，失败自动降级下一个；全部失败打印 `[TTS] 播报失败（…）→ 仅文字播报` 并仅返回文本，不抛异常
- 播放失败打印 `[TTS] 播放失败…→ 仅文字播报`，不抛异常；无可用提供方时每次会话只提示一次 `[TTS] 不可用`
- 同一文本成功合成后缓存（LRU ≤24），再次播报直接复用波形但仍播放
- `in_speech()`：播放期间与其后 `tail_sec`（默认 0.7s）内为 True
- `describe()` 返回提供方链描述；`get_announcer("tts", provider, voice, rate)` 透传配置
- 播报出口注册表：`announce_names()` 含 `console/tts/off` 与已注册项；`register_announcer(name, factory)` 注册自定义出口；未知/空仍回退 `console`

#### Scenario: 降级链
- **WHEN** 链为 `[bad, good]`，`say("任务完成")`
- **THEN** bad 抛错后自动用 good 合成并播放一次，`last_provider="good"`，返回值与 `[播报]` 文本为「任务完成」

#### Scenario: 全失败仅文字
- **WHEN** 链中全部提供方 `synthesize` 抛错
- **THEN** 不播放、不抛异常，打印 `[TTS] 播报失败`，返回截断文本且 `[播报]` 行仍在

### Requirement: 播报回声静音（语音层）
- MUST：本节条目为强制约束。
- `_announce` 为异步：`audible` 播报器在工作线程执行 `say`，期间 `_mute_until` 置为 30s 上限保护，结束后置为 `time.time()+ECHO_TAIL_SEC`
- 主循环在 `_ears_muted()` 为 True 时丢弃 `delta/completed/speech_started/speech_stopped` 事件并复位本句状态（`fired/current/instant_t/ear_start/after_completed` 等）；`_ears_muted` = 静音窗未过 或 播报器 `in_speech()` 为 True
- 非 audible 播报器（console/off）不设静音窗；播报异常时 `broadcast` 段 `status="error"`、`note="播报异常:<类型>"`
- 横幅在 audible 模式下打印 `[TTS] 播报出口=tts 提供方=…`

#### Scenario: 播报后耳朵恢复
- **WHEN** `--announce tts` 完成一轮任务
- **THEN** 播报结束瞬间 `_ears_muted()` 为 True（尾巴窗），窗口过后为 False；播报期间 ASR 事件不入闸门

### Requirement: 配置与默认值
- MUST：本节条目为强制约束。
- CLI：`--announce console|tts|off`、`--tts-provider auto|edge|sapi`、`--tts-voice`、`--tts-rate`；`bridge.toml`：`announce`、`tts_provider`、`tts_voice`、`tts_rate`；优先级 命令行 > toml > 默认
- 默认：`announce="console"`、`tts_provider="auto"`、`tts_voice=None`、`tts_rate=None`（仓库 bridge.toml 默认仍 console，不改变既有行为）
- 非法 `announce` 落回 `console`，非法 `tts_provider` 落回 `auto`，非法 `tts_rate` 归一为 None
- `apply_settings` 摘要含 `tts_provider/tts_voice/tts_rate`；开日志时的 `[配置]` 行在 `announce=tts` 时附 `(tts=<provider>)`

#### Scenario: 配置优先级
- **WHEN** toml 写 `announce="tts", tts_provider="sapi", tts_voice="Huihui", tts_rate="10"`，CLI 不传
- **THEN** 生效值 `announce="tts"`、`tts_provider="sapi"`、`tts_voice="Huihui"`、`tts_rate="+10%"`；CLI 传值时覆盖 toml
