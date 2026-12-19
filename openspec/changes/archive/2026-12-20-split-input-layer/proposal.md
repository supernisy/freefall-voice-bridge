# 提案：输入层细分 + 本地 ASR + 模型可切换（split-input-layer，v0.11.0）

## Why
语音桥的输入层原来把音频管道与 DashScope 实时 WS 协议焊死在一个 `run()` 里：
- 想换转写通道（换模型 / 换 provider / 换成本与延迟档位）必须改主循环
- 云端实时转写依赖网络与 `TOKEN_PLAN_API_KEY`；断网 / 想零 key 本地试跑不可行
- planner 模型（`qwen3.8-flash`）与网关硬编码，接入新 AI 要改代码

用户路线（STATUS 后续路线）：「输入层细分 + 新 AI 接入：耳朵/ASR 响应延迟优化，多 realtime/ASR provider、多 planner 模型可切换」。

## What Changes
- 新增 `asr_providers.py`：输入层 ASR 通道契约 `AsrChannel`（`open / send / commit / recv / close`
  → 归一化事件 `delta / completed / speech_started / speech_stopped / other`）+ 注册表
  `register / get_channel_class / create / available`
- 通道 1 `dashscope`（默认）：把原 `voice_bridge` 内联的 Token Plan 实时 WS 逻辑原样抽出
  （`session.update` / pcm16 append / 事件字段拼解为纯函数 `parse_dashscope_event`），
  `realtime_model`（默认 `qwen-audio-3.0-realtime-plus`）与 `stt_model`（默认 `fun-asr`）可配置
- 通道 2 `local`：sherpa-onnx SenseVoice-Small int8 离线本地（纯 CPU、无 key、~17-35× 实时）；
  模型自动定位（`--asr-model` > `FREEFALL_SENSEVOICE_MODEL` > `models/sensevoice` > `~/.dsh/voice/sensevoice`）；
  增量复解（每 0.5s 复解累积音频）推 `delta` 做流式滚字/即时刹车；静音 0.2s 或 `commit()` 收句发 `completed`；
  模型/依赖缺失打印原因并自动回退 `dashscope`
- `voice_bridge.py`：主循环改为只消费归一化事件（状态机/刹车/闸门/记忆逻辑不变）；`pump` / `_feed_wavs`
  经通道契约；配置 `--asr dashscope|local`、`--asr-model`、`--realtime-model`、`--stt-model` +
  `bridge.toml` 同名字段；local 通道不强制 `TOKEN_PLAN_API_KEY`
- **规划模型可切换（新 AI 接入）**：`--planner-model`（默认 `qwen3.8-flash`）、`--planner-base-url`
  （默认 Token Plan 兼容网关）、`--planner-key-env`（默认 `TOKEN_PLAN_API_KEY`）+ `bridge.toml`；
  `executors.planner_env` / `FreefallExecutor.build_cmd/build_env` 读取配置，换 OpenAI 兼容新 AI 只改配置；
  层2 语义判定 `SEM_MODEL/SEM_URL` 跟随同一套配置
- 文档/配置/openspec 同步；新增 `test_asr_providers.py`

## 验证口径
- `test_asr_providers.py` 53/53：注册、dashscope delta 拼接/事件归一化、模型定位（含显式错路径不兜底）、
  真实 local 识别事件流（`kws_wake_open.wav` → `电脑打开记事本。`，delta 先于 completed）、
  配置优先级（CLI > toml > 默认）、`planner_env/build_env`、回退与端到端
- 本地 ASR 无 key 端到端：`--wav-mic --asr local --fake-busy 1 --mem off --no-vp` →
  KWS 命中 → VAD → 本地转写 → `[听懂] 打开记事本` → 执行 → 工作记忆记录
- 真 planner dry-run 串联：local ASR `电脑打开记事本。` → freefall `--dry-run` 规划
  `press win` / `type "notepad"` / `press return` → done
- 回归：dashscope 云端 `regress_wav.py` PASS；既有单测 14/32/39/25/56/30/21 全过

## Impact
- 受影响规格：新增能力 `input-layer`（ADDED）；`task-execution` 增补规划模型可配置需求
- 代码：新增 `asr_providers.py`、`test_asr_providers.py`；改 `voice_bridge.py`、`executors.py`、`bridge.toml`
- 默认行为不变（`asr=dashscope` / `planner=qwen3.8-flash`）；`--text` / 语音路径回归通过

## 不在本期
- 更多云端实时 provider（其他厂商 WS 协议）——注册表已留，后续按需加适配器
- 本地 chunk 级流式模型（SenseVoice 离线+增量复解已够日常；延迟实测 ~1s 收句）
- 输入层耗时打点看板（列入 Harness 编排优化方向）
