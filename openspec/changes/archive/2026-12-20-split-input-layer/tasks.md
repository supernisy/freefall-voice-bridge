# 任务清单：split-input-layer

## 1. 实现
- [x] 1.1 新增 `asr_providers.py`：`AsrChannel` 契约 + 归一化事件 + 注册表；`dashscope` 通道抽出（事件解析纯函数 `parse_dashscope_event`，realtime/stt 模型可配）
- [x] 1.2 新增 `local` 通道：sherpa-onnx SenseVoice-Small int8（CPU 无 key），模型定位/显式路径不兜底；增量复解流式 delta + 静音收句 + `commit()` 立即收句 + 连续流 12s 兜底
- [x] 1.3 `voice_bridge.py` 改走通道契约（`build_asr_channel` / `pump(channel)` / `_feed_wavs(channel)` / `channel.recv`），状态机/闸门/刹车/记忆逻辑不变；local 不可用自动回退 dashscope
- [x] 1.4 配置：`--asr` / `--asr-model` / `--realtime-model` / `--stt-model` + `bridge.toml`；启动 `[ASR] 通道=…` 口径
- [x] 1.5 规划模型可切换（新 AI 接入）：`--planner-model` / `--planner-base-url` / `--planner-key-env` + `bridge.toml`；`planner_env` 注入 freefall 与层2 语义判定；默认值不变
- [x] 1.6 local 通道不强制 `TOKEN_PLAN_API_KEY`（无 key 可启动/本地转写）

## 2. 验证
- [x] 2.1 `test_asr_providers.py` 53/53（注册/归一化/模型定位/local 真实事件流/配置优先级/env 注入/端到端）
- [x] 2.2 端到端：`--wav-mic --asr local` 无 key 全链路（KWS+VAD+本地 ASR → 唤醒门 → 假执行 → 工作记忆）；真 planner dry-run 规划 `press win/type notepad/press return` done
- [x] 2.3 回归：`regress_wav.py`（dashscope 云端）PASS；既有单测 14/32/39/25/56/30/21 全过
- [x] 2.4 文档：README / 怎么玩 / CHANGELOG / STATUS / bridge.toml 同步
