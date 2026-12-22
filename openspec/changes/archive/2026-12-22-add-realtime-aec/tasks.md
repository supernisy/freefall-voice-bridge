# 任务：add-realtime-aec（本地 AEC 全双工打断 · v0.29.0）

## 1. 回声消除模块 echo_cancel.py
- [x] 1.1 `resample_linear` / `pcm16_to_float`
- [x] 1.2 `RefRing` 参考信号环形缓冲（线程安全 push/get/reset/越界补零/回绕）
- [x] 1.3 `EchoCanceller`：FFT 互相关延迟估计（0.3s 后估、锁定不挪、估不准 3 次重搜）+ 时域 NLMS
      （128ms taps / μ0.55 / 20ms lookahead）+ 残差占比 / ERLE / 收敛标记
- [x] 1.4 `BargeInDetector`：残差 RMS + 占比 + 连续 4 帧 + 已收敛 + warmup
- [x] 1.5 `BargeInAec`：`push_ref(arr, src_rate)`（24k→16k）与 `feed_pcm16`

## 2. 实时对话集成 realtime_chat.py
- [x] 2.1 `PcmSpeaker(on_ref=)`：每块播放前回调参考信号
- [x] 2.2 `RealtimeChat.cancel_response()`：发 `response.cancel`
- [x] 2.3 `EchoGate`：`interrupted` / `on_interrupted()` / 打断后 allow_mic 立即放行
- [x] 2.4 `RealtimeChatHost(aec=)`：feed_mic AEC 分支、`_do_barge_in`（stop/放行/丢残留/cancel 标记）、
      pump 消费 cancel、stats `barge_ins`/`aec_frames`、`[打断]` 日志；无 aec 时行为不变

## 3. 桥接与配置 voice_bridge.py / bridge.toml
- [x] 3.1 `--chat-aec on|off` + `apply_settings` 合并 + 摘要 `chat_aec` + toml 注释
- [x] 3.2 `_run_realtime_chat`：非 wav/非 mute 建 `BargeInAec` 交 host；横幅/小结更新
- [x] 3.3 `--wav` 与 `--chat-mute` 自动关闭 AEC（无真实回声）

## 4. 测试与验收
- [x] 4.1 `test_echo_cancel.py` 29/29（延迟估计/ERLE 26.2dB/纯回声 0 误触/双讲 60ms 命中/底噪）
- [x] 4.2 `test_realtime_chat.py` 124/124（原 103 + §8 AEC 打断 21 + §9 cancel 事件）
- [x] 4.3 回归：test_config_wake 33 / test_echo_guard 53 / test_text_mode 25 /
      test_tts_interrupt 56 / test_voice_barge_in 54 全过
- [x] 4.4 真机台架 `aec_bench.py` 跑通：本机回声极弱 → 不收敛不误打断（安全降级）
- [x] 4.5 在线 `response.cancel` 探测脚本 `runs/probe_cancel.py`（等配额重置后复验）
- [x] 4.6 文档：STATUS/CHANGELOG/README/怎么玩/知识地图/openspec 归档
