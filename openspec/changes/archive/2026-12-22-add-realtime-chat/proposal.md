# 提案：原生实时语音对话（add-realtime-chat · v0.28.0）

## Why
现在桥只有「唤醒词 → ASR 转文字 → planner 慢思考/Freefall 任务 → TTS 播报」一条问答式链路：
每句都当一个任务丢给规划执行器，没有闲聊/知识问答的快速回答通道，也不能自然地一句接一句
继续聊（每轮靠 25 秒跟进窗口勉强续上，还要被当任务处理）。
而 Token Plan 网关里已有端到端实时语音对话模型 `qwen-audio-3.0-realtime-plus`（全项目 ASR 也在用它
的转写）：WebSocket 事件流，原生维护多轮上下文（≤50 轮 / 300s）、自动 VAD 判轮次、直接吐 24k
语音 + 文本转写、支持 Function Calling。这一版把它接成「实时语音对话模式」：
直接开口、语音进语音出、模型自带上下文多轮聊；要操作电脑时模型调 `desktop_task` 工具把任务
交回现有电脑座舱任务链（记忆召回/快路径/规划/执行/落档）；半双工静音门防电脑自己的声音被
麦克风收回去当成主人（自循环）。

## What Changes（v0.28.0）
- 新增 `realtime_chat.py`（纯标准库，音频库懒加载）：
  - `parse_chat_event(ev)` → 统一小 dict（user_delta/user_text/assistant_delta/assistant_text/
    response_started/audio_delta/response_done/function_call/error）；纯函数离线可测；
  - `session_update_payload(...)`：`modalities=["text","audio"]`、`voice` 默认 `longanqian`、
    `input_audio_transcription={"model":"fun-asr"}`、`turn_detection={"type":"server_vad",
    "silence_duration_ms":600}`、`output_audio_format="pcm16"`、`tools`/`max_history_turns` 可选；
  - `DEFAULT_MODEL="qwen-audio-3.0-realtime-plus"`、`RATE_IN=16000`、`RATE_OUT=24000`、
    `DEFAULT_TAIL_SEC=0.25`、`DESKTOP_TOOL`（desktop_task，required: task）与管家 `DEFAULT_INSTRUCTIONS`；
  - `RealtimeChat` WS 客户端：`connect()`（发 session.update 等到 session.updated，被拒抛
    RealtimeChatError）/ `send_audio(pcm16)`（按 100ms 分片 append）/ `recv(timeout)`（解析事件）/
    `send_function_result(call_id, output)`（conversation.item.create + response.create）/ `close()`；
    `connector` 可注入，离线测试不联网；
  - `EchoGate`：半双工防回声门——`on_response_started/on_response_done` + `allow_mic(busy, now)`；
    模型回答中 / 喇叭还在播 / 播后尾巴 0.25s 内不把麦克风音频推给模型（防止电脑自己的声音从
    扬声器回到麦克风又被模型当「主人在说」→ 自循环）；
  - `PcmSpeaker`：24kHz int16 PCM 流式播放（队列 + 后台线程 60ms 分块写 sounddevice OutputStream；
    `write` 可注入；`busy()/stop()/close()`）；
  - `RealtimeChatHost`：喂麦 `feed_mic(pcm16)`（门控在入口就丢）、`_pump_loop` 推音频、
    `_recv_loop` 收事件、`handle_event`——`[你]` 用 `user_delta` 增量实时打印（completed 晚到不倒序）、
    `[电脑]` 回复前缀 + 流式文本、`audio_delta` 送播放器、`function_call` 去重后调 `on_task` 回填结果；
    `stats` 统计（turns/user_texts/reply_texts/audio_bytes/task_calls/errors/dropped_frames）。
- `voice_bridge.py`：
  - 新参数 `--chat off|realtime`（默认 bridge.toml `chat` 或 off）、`--chat-model`、`--chat-voice`、
    `--chat-mute`（不播音，集成测试）、`--chat-no-tools`；`apply_settings` 合并（命令行 > toml > 默认），
    配置摘要加入 `chat/chat_model/chat_voice`；
  - `run()` 顶部：`--chat realtime` 直接进 `_run_realtime_chat()`（不走唤醒门/KWS/ASR/planner 主循环）；
  - `_run_realtime_chat`：横幅（模型/音色/半双工门/多轮说明）→ 建 `RealtimeChat`（带 `DESKTOP_TOOL`）
    + `PcmSpeaker` + `RealtimeChatHost`（on_task=`_chat_on_task`）；真麦 `sd.InputStream(16k, mono)` 20ms
    帧 float32→int16 喂 host；`--wav` 时用 `_feed_chat_wav` 原速回放（播完持续推静音尾巴让服务端 VAD
    收句；统计连续 8s 不变自动停）；退出打印 `[对话小结]`；
  - `_chat_on_task(name, args)`：`desktop_task` → 从 `args.task` 取原话 → `_invoke_run_task(task, "对话", trace)`
    走现有全链路（记忆召回/快路径/规划/执行/落档）→ 用被拦截的 `_announce` 捕获结果文案回填
    `{"ok":…, "result":…}` 给模型，由模型口语播报（对话模式下 `_announce` 临时替换为只记文案，
    不重复 TTS 发声）。
- `bridge.toml`：注释示例 `chat = "off"` / `chat_model` / `chat_voice`（默认值同代码）。
- 测试 `test_realtime_chat.py`（离线 **103/103**）：事件解析、session 载荷、假 WS 握手/发音频分片/回传工具、
  EchoGate 半双工、PcmSpeaker 播放队列、Host 事件处理/打印/工具去重/门控、Host 全链路 run、桥接线断言。
- 真机验证：
  - `--chat realtime --wav voice_sample.wav --chat-mute`：英文长语音 → 中文中文回复 4.24s 语音，轮次 1；
  - 两轮中文 wav（SAPI 合成 `runs/chat_2turn.wav`：「我叫蓝鲸王子，我最喜欢的颜色是蓝色」→「我叫什么名字？我最喜欢什么颜色？」）：
    轮次 4 / 主人话 4 / 回复 4 / 语音 7.36s；模型正确答出「您叫蓝鲸王子呀！」「您最喜欢的颜色是蓝色」
    （原生多轮上下文生效）；半双工挡掉麦克风帧 248；
  - 工具链：SAPI「帮我打开画图」→ 模型 `desktop_task` → `_chat_on_task` → 记忆命中 5 条 + 快路径
    launch mspaint 97ms 真打开 → 回填 → 模型说「画图已经打开了。」；进程 mspaint 在运行（随后清理）；
  - 真声模式（不 mute）`--wav runs/chat_short.wav`：2 轮，语音 5.04s，无错误。

## 设计取舍
- 「多轮」拍板先做半双工（模型回答/喇叭播放/尾巴 0.25s 不推麦），可靠防自回声；真全双工打断需声学
  AEC，留待后续（模型侧本身支持 server_vad/smart_turn_v2 与随时插话，客户端门放开即可）。
- 聊天模式优先原生模型上下文（50 轮/300s），不走 planner 慢思考；要动手的活全部由 `desktop_task`
  工具交回现有电脑座舱链路（保留记忆/执行/落档全套），模型只负责聊与播报。
- 不新增依赖、不改原有主循环行为（`--chat` 默认 off）。
