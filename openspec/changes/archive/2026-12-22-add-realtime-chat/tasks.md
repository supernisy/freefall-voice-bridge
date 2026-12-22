# 任务：add-realtime-chat（原生实时语音对话 · v0.28.0）

## 1. 对话模块 realtime_chat.py
- [x] 1.1 `parse_chat_event` 统一事件解析（user_delta/user_text/assistant_delta/assistant_text/
      audio_delta/response_started/response_done/function_call/error/session）
- [x] 1.2 `session_update_payload`（modalities text+audio、voice longanqian、fun-asr 转写、server_vad 600ms、tools）
- [x] 1.3 `RealtimeChat`：connect 握手等 session.updated / send_audio 100ms 分片 / recv / send_function_result / close
- [x] 1.4 `EchoGate` 半双工门（回答中/喇叭播放/尾巴 0.25s 不推麦）
- [x] 1.5 `PcmSpeaker` 24k PCM 流式播放（队列+线程 60ms 块、write 可注入、busy/stop/close）
- [x] 1.6 `RealtimeChatHost`：feed_mic 门控、pump/recv 循环、`[你]` 增量打印、`[电脑]` 流式、audio 播放、
      function_call 去重调 on_task 回填、stats

## 2. 桥接线 voice_bridge.py + bridge.toml
- [x] 2.1 `--chat off|realtime` / `--chat-model` / `--chat-voice` / `--chat-mute` / `--chat-no-tools` + apply_settings 合并
- [x] 2.2 `run()` 顶部进 `_run_realtime_chat()`（独立音频通道，不动原主循环）
- [x] 2.3 `_run_realtime_chat`：横幅/真麦帧喂入/`--wav` 离线回放（静音尾巴+8s 稳定自动停）/`[对话小结]`
- [x] 2.4 `_chat_on_task`：desktop_task → `_invoke_run_task` 现有任务链（记忆/快路径/规划/执行/落档）→ 结果回填模型
- [x] 2.5 对话模式拦截 `_announce` 只记文案不重复发声（模型自己语音播报）

## 3. 测试与验收
- [x] 3.1 `test_realtime_chat.py` 103 项全过（离线）
- [x] 3.2 回归：test_config_wake 33 / test_text_mode 25 / test_echo_guard 53 / test_mouth 58 /
      test_harness 89 / test_asr_providers 53 全过，其余 test_*.py 批量跑无失败
- [x] 3.3 真机：`--wav voice_sample.wav --chat-mute` 英文语音→中文回复（4.24s 语音）
- [x] 3.4 真机多轮：两轮中文 wav → 4 轮、正确复述名字「蓝鲸王子」与颜色「蓝色」（原生上下文）
- [x] 3.5 真机工具： 「帮我打开画图」→ desktop_task → 记忆 5 条 + 快路径 97ms 真开 mspaint → 模型口播「画图已经打开了。」
- [x] 3.6 真声：`--wav runs/chat_short.wav`（不 mute）2 轮语音 5.04s 无错误
