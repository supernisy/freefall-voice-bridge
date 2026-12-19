# input-layer Specification

## Purpose
输入层「耳朵」按通道契约细分：统一 `AsrChannel` 事件流（delta/completed/speech_started/speech_stopped），内置云端 DashScope 实时（dashscope）与本地 SenseVoice 离线（local，无 key）两条通道，并让规划模型/网关可配置切换（接入新 AI 只改配置）。

## Requirements

### Requirement: ASR 通道契约
- MUST：本节条目为强制约束。
- 输入层「耳朵」以 `AsrChannel` 契约接入（`asr_providers.py`）：`open / send(pcm) / commit / recv(timeout) / close`，经 `@register` 注册、`get_channel_class/create/available` 查找
- 归一化事件与 provider 无关：`delta`（累积全句）、`completed`（整句）、`speech_started`、`speech_stopped`、`other`；`recv` 超时抛 `asyncio.TimeoutError`
- 语音桥主循环只消费归一化事件；`pump` 与 `_feed_wavs` 经通道发送音频；切换 provider 不改闸门/刹车/记忆/执行器
- 配置优先级 命令行 > `bridge.toml` > 默认；默认 `asr = "dashscope"`；未知值落回默认

#### Scenario: 默认云端通道不变
- **WHEN** 默认配置启动语音桥
- **THEN** 打印 `[ASR] 通道=dashscope（云端实时 WS（qwen-audio-3.0-realtime-plus + fun-asr））`，`--wav voice_sample.wav --wake "" --dry-run` 回归转写与闸门行为与旧版一致

#### Scenario: 切换通道零改主循环
- **WHEN** `--asr local` 且本机有 SenseVoice 模型
- **THEN** 启动横幅显示 `[ASR] 通道=local（本地 SenseVoice-Small int8…）`，转写事件流经同一 `completed` 路径进入唤醒门

### Requirement: 本地 SenseVoice 通道（离线无 key）
- MUST：本节条目为强制约束。
- `local` 通道使用 sherpa-onnx `OfflineRecognizer.from_sense_voice`（SenseVoice-Small int8，纯 CPU、无 key），能力声明含 `streaming/local/cpu/auto_vad/streaming_partials`
- 模型定位顺序：`--asr-model`（显式错路径明确不可用，不偷偷换模型）> `FREEFALL_SENSEVOICE_MODEL` > `models/sensevoice` > `~/.dsh/voice/sensevoice`；需 `.onnx` 与同目录 `tokens.txt`
- 增量复解：说话期间每 0.5s 复解累积音频推 `delta`（流式滚字、即时刹车可见「停」）；VAD 释放后静默 0.2s 或 `commit()` 收句发 `speech_stopped` + `completed`；单句超过 12s 先收后继续
- 模型/依赖缺失：自动打印原因并回退 `dashscope`，不阻断启动；`local` 通道不强制 `TOKEN_PLAN_API_KEY`

#### Scenario: 本地转写端到端
- **WHEN** 无 `TOKEN_PLAN_API_KEY` 执行 `--wav kws_wake_open.wav --wav-mic --asr local --wake 电脑 --fake-busy 1 --mem off --no-vp`
- **THEN** 本地 KWS 命中「电脑」→ VAD 推帧 → 本地转写 `电脑打开记事本。` → `[原文] 电脑打开记事本。 <唤醒:电脑 | completed>` → `[听懂] 打开记事本` → 执行并记入工作记忆

#### Scenario: 缺失自动回退
- **WHEN** `--asr local --asr-model Z:/not/exist`
- **THEN** 打印 `[ASR] local 不可用（显式模型路径不可用…）→ 回退 dashscope`，继续用云端通道

### Requirement: 规划模型可切换（新 AI 接入）
- MUST：本节条目为强制约束。
- 规划模型配置：`--planner-model` / `--planner-base-url` / `--planner-key-env` 与 `bridge.toml` 同名字段；默认 `qwen3.8-flash` / Token Plan 兼容网关 / `TOKEN_PLAN_API_KEY`
- `FreefallExecutor` 按配置组装 `openai-compatible:<model>` 命令并注入 `OPENAI_COMPATIBLE_API_KEY`、`FREEFALL_OPENAI_COMPATIBLE_BASE_URL`；`planner_env` 纯函数解析配置（key 优先读 `planner_key_env` 指定变量，回退 `TOKEN_PLAN_API_KEY`）
- 层2 语义判定（STOP|CONTINUE）的模型与 URL 跟随同一套 planner 配置
- 换新 AI（OpenAI 兼容网关）只改配置，不改代码

#### Scenario: 切换到新 AI 网关
- **WHEN** `--planner-model new-ai-v2 --planner-base-url https://new.ai/v1 --planner-key-env NEW_AI_KEY`
- **THEN** freefall 命令含 `openai-compatible:new-ai-v2`，环境 `FREEFALL_OPENAI_COMPATIBLE_BASE_URL=https://new.ai/v1`、key 读 `NEW_AI_KEY`；语义判定模型=`new-ai-v2`、URL=`https://new.ai/v1/chat/completions`
