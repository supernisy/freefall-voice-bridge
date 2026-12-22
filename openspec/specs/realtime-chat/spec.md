# realtime-chat Specification

## Purpose
原生实时语音对话（realtime-chat）：`realtime_chat.py` 直连 qwen-audio-3.0-realtime-plus 的 WebSocket 会话（16k 语音进 / 24k 语音+文本出、server_vad 600ms、原生多轮上下文 ≤50 轮/300s、desktop_task 工具）；`EchoGate` 半双工静音门在模型回答/喇叭播放/播后 0.25s 内不推麦克风，防电脑自己的声音被当成主人（自循环）；`voice_bridge.py --chat realtime` 接入（`--wav` 可离线回放），模型要操作电脑时经 `desktop_task` 回调现有任务链（记忆/快路径/规划/执行/落档）并用模型语音播报结果。

## Requirements

### Requirement: 实时语音对话客户端 realtime_chat.py
- MUST：本节条目为强制约束。
- 新增 `realtime_chat.py`（纯标准库；numpy/sounddevice/websockets 在方法内懒加载）：
  - 常量 `DEFAULT_MODEL="qwen-audio-3.0-realtime-plus"`、`DEFAULT_VOICE="longanqian"`、
    `DEFAULT_STT_MODEL="fun-asr"`、`DEFAULT_SILENCE_MS=600`、`DEFAULT_TAIL_SEC=0.25`、`RATE_IN=16000`、
    `RATE_OUT=24000`、`CHUNK_BYTES=3200`、`DEFAULT_INSTRUCTIONS`（中文语音管家多轮口语人设）、
    `DESKTOP_TOOL`（`desktop_task`，parameters.required 含 `task`）。
  - `parse_chat_event(ev)` 纯函数：`input_audio_buffer.speech_started/stopped` → speech_started/stopped；
    `conversation.item.input_audio_transcription.delta/completed` → user_delta/user_text；
    `response.created` → response_started；`response.audio_transcript.delta/done` → assistant_delta/assistant_text；
    `response.audio.delta` → audio_delta（base64 解码 bytes）；`response.done` → response_done；
    `response.function_call_arguments.done` 与 `response.output_item.done`(item.type=function_call) →
    function_call(call_id,name,arguments)；`session.created/updated` → session；`error` → error；其余 → other；
    非 dict 输入不抛。
  - `session_update_payload(...)`：type=session.update；session 含 `modalities=["text","audio"]`、`voice`、
    `input_audio_format="pcm16"`、`output_audio_format="pcm16"`、`input_audio_transcription={"model": stt}`、
    `turn_detection={"type": vad, "silence_duration_ms": n}`、`instructions`；`tools`/`max_history_turns` 有才带。
  - `RealtimeChat`：`key` 缺省读 `TOKEN_PLAN_API_KEY`；`connect()` 缺 key 抛 RealtimeChatError、
    发 session.update 后等到 `session.updated`（期间忽略 session.created；收到 error 抛错并关闭 WS）；
    `send_audio(pcm16)` 按 `CHUNK_BYTES` 分片发 `input_audio_buffer.append`（空音频不发）；
    `recv(timeout=None)` 返回 `parse_chat_event` 结果；`send_function_result(call_id, output, trigger_response=True)`
    发 `conversation.item.create`（item.type=function_call_output）+ 可选 `response.create`；
    `close()` 关闭并置空连接；未连接时发送/接收抛 RealtimeChatError；`connector` 可注入（测试）。

#### Scenario: 握手等到 session.updated
- **WHEN** 假 WS 先回 `session.created` 再回 `session.updated`
- **THEN** `connect()` 返回 session.updated，不把 session.created 当成完成

#### Scenario: 音频按 100ms 分片
- **WHEN** `send_audio(7000 字节 PCM16@16k)`
- **THEN** 发出 3 条 `input_audio_buffer.append`（3200+3200+600），空 bytes 不发

### Requirement: 半双工防回声门 EchoGate 与流式播放 PcmSpeaker
- MUST：本节条目为强制约束。
- `EchoGate(tail_sec=DEFAULT_TAIL_SEC)`：`on_response_started()` 置 `responding=True`；`on_response_done()`
  置 False；`allow_mic(busy=False, now=None)`：`responding or busy` 时刷新内部最近忙时间并返回 False；
  否则仅当距最近忙时间 ≥ `tail_sec` 才返回 True（`tail_sec=0` 时结束即允许）。
- `PcmSpeaker(rate=24000, write=None, block_ms=60)`：`push(pcm16)` 按块入队并计 pending；
  `busy()` = 还有块未写完；后台线程用 sounddevice OutputStream（或注入 `write(arr, rate)`）逐块写；
  `stop()` 丢弃未播块；`close()` 停线程；空/关闭后 `push` 不抛。
- `RealtimeChatHost(chat, speaker, gate, on_task, ...)`：
  - `feed_mic(pcm16, now=None)`：停止/门不允许/队列满时丢帧（计 `dropped_frames`）返回 False；
  - `run()`：起播放器 → `chat.connect()` → 并行 `_recv_loop`（0.5s 超时轮询）与 `_pump_loop`（取 mic 队列发
    `send_audio`）→ `stop()` 后收尾关闭播放器与连接；
  - `handle_event(ev)`：`user_delta` 流式打 `[你]`（completed 时补整句/不重复）、`user_text` 计
    `user_texts` 并回调 `on_user_text`；`response_started` 关回声门并清回复缓冲；`assistant_delta` 首次打
    `[电脑] ` 前缀并累计；`audio_delta` 计 `audio_bytes` 并 `speaker.push`；`response_done` 开回声门、
    `turns+=1`、回调 `on_assistant_text` 整句；`function_call` 按 call_id 去重后调用 `on_task(name, args)`，
    结果为 str 直接回填、None 回调返回 `{"ok": false, "error": "任务工具未接入（纯聊天模式）"}`，
    异常回 `{"ok": false, "error": …}`，并 `send_function_result`；`error` 计 `errors` 并打印。

#### Scenario: 回答中不推麦克风
- **WHEN** `on_response_started()` 后调用 `allow_mic(False, now)` 或 `feed_mic`
- **THEN** 返回 False，帧被丢弃并计 `dropped_frames`；`on_response_done()` 且过尾巴后恢复

### Requirement: 桥接实时对话模式（voice_bridge.py）
- MUST：本节条目为强制约束。
- CLI：`--chat off|realtime`（默认读 bridge.toml `chat` 或 off）、`--chat-model`、`--chat-voice`、
  `--chat-mute`（不播放，集成测试）、`--chat-no-tools`；`apply_settings` 合并写入 `args.chat*`
  （命令行 > bridge.toml > 默认 qwen-audio-3.0-realtime-plus / longanqian），配置摘要含 `chat/chat_model/chat_voice`。
- `Bridge.run()` 顶部：`args.chat == "realtime"` → `await _run_realtime_chat()` 后返回（不走唤醒门/KWS/ASR/planner 主循环）。
- `_run_realtime_chat()`：横幅（模型/音色/半双工门/多轮/Ctrl+C）；建 `RealtimeChat`（tools=[DESKTOP_TOOL] 除非
  `--chat-no-tools`）+ `PcmSpeaker`（`--chat-mute` 用空 write）+ `RealtimeChatHost(on_task=_chat_on_task)`；
  真麦 `sd.InputStream(16000, mono, float32)` 回调转 int16 喂 `feed_mic`；`--wav` 时 `_feed_chat_wav` 原速推 wav
  并在播完后持续推静音尾巴（让服务端 VAD 收句），统计连续 8s 不变则 `host.stop()`；退出时恢复 `_announce`
  并打印 `[对话小结]`（轮次/主人话/回复/语音秒/工具调用/挡掉帧/错误）。
- `_chat_on_task(name, args)`：仅接受 `desktop_task` 且 `task` 非空，否则返回 `{"ok": false, "error": …}`；
  调用 `_invoke_run_task(task, "对话", trace)` 走现有任务链（记忆召回/快路径/规划/执行/落档），
  对话模式 `_announce` 被替换为只捕获文案不发 TTS，返回 `{"ok": …, "result": …}`（≤240 字）。
- `bridge.toml` 增加注释示例 `chat = "off"` / `chat_model` / `chat_voice`。

#### Scenario: 聊天中操作电脑
- **WHEN** 用户语音「帮我打开画图」
- **THEN** 模型发 `desktop_task{task:"帮我打开画图"}` → `_chat_on_task` 走现有任务链（记忆/快路径）打开画图 →
  结果回填 → 模型语音回复「画图已经打开了。」（且不重复 TTS 播报）

#### Scenario: 多轮上下文
- **WHEN** 第一轮说「我叫蓝鲸王子，我最喜欢的颜色是蓝色」，后续问「我叫什么名字？我最喜欢什么颜色？」
- **THEN** 模型基于原生上下文回答出「蓝鲸王子」「蓝色」（同一 WS 会话内）
