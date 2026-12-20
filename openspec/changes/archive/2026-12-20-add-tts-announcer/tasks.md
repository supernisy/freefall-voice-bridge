# 任务清单：add-tts-announcer

## 1. 实现
- [x] 1.1 新增 `tts_providers.py`：`TtsProvider` 契约 + 注册表（register/unregister/provider_names/available_providers/resolve/unavailable_reason）+ `normalize_rate` + `play_clip`；内置 `EdgeTtsProvider`（在线神经语音）与 `SapiTtsProvider`（Windows 离线语音）
- [x] 1.2 `harness.py`：新增 `TtsAnnouncer`（合成→播放+保留 `[播报]` 文本、提供方链失败降级、LRU 缓存、`in_speech` 回声窗、`describe`、失败仅文字）；升级播报出口注册表（`announce_names`/`register_announcer`）
- [x] 1.3 `voice_bridge.py`：`--announce tts` + `--tts-provider`/`--tts-voice`/`--tts-rate` + toml 同名键；`_announce` 异步化（audible 走工作线程）；播报期间与尾巴静音耳朵（`_mute_until`/`_ears_muted`，主循环丢 ASR 事件并复位句态）；横幅 `[TTS]` 行；配置摘要含 tts 信息
- [x] 1.4 `bridge.toml`：`announce` 注释补 tts，新增 `tts_provider = "auto"` 与 `tts_voice`/`tts_rate` 注释示例
- [x] 1.5 新增 `test_tts_announcer.py`：注册表/语速、SAPI/edge 真实合成、TtsAnnouncer 全行为、自定义播报器、配置优先级、Bridge 接入

## 2. 验证
- [x] 2.1 `test_tts_announcer.py` 全过（41/41）
- [x] 2.2 实测：文字座舱 `--announce tts --tts-provider sapi` 与 `auto`（edge 在线）真出声；`--wav-mic --asr local --announce tts` 音频链路全过
- [x] 2.3 回归：harness 89 / text 25 / session 56 / memory_policy 39 / config 32 / executor 14 / kws 30 / roi 21 / asr 53 / skydive 44 全过；`eval_harness.py` 4/4
- [x] 2.4 文档（README/怎么玩/CHANGELOG/STATUS）同步；openspec validate --all --strict 通过并归档
