# 提案：本地 AEC 全双工打断（add-realtime-aec · v0.29.0）

## Why
v0.28.0 的 `--chat realtime` 靠 `EchoGate` 半双工静音门防自回声：模型回答中 / 喇叭还在播 /
播后 0.25s 尾巴内，麦克风整段丢弃。安全，但主人不能在电脑说话时插话（想改口、想停、想追问
都得等它把整段说完，长回答要等十几秒），体验上不是真对话。

真全双工的关键是**分清麦克风里哪部分是电脑自己从喇叭回来的声音**。本机没有可直接安装的
AEC 库（`webrtc-audio-processing` 老包构建失败、`speexdsp` 缺 Windows SDK 编不过），所以用
纯 numpy 做最小 AEC：播放参考信号 → 延迟对齐（FFT 互相关）→ 时域 NLMS 自适应滤波学走
「参考→麦克风」的回声路径 → 看**残差**（减掉回声后剩下的东西）里是否冒出足够强、持续
60~80ms 的人声（双讲）→ 判定主人打断：立即停播 + 取消这一轮回答 + 转去听主人。

## What Changes

（v0.29.0）
- 新增 `echo_cancel.py`（纯 numpy，无新依赖）：
  - `resample_linear` / `pcm16_to_float` 工具；
  - `RefRing`：播放参考信号环形缓冲（线程安全；24k 播放块 → 16k 参考由 `BargeInAec.push_ref` 重采样）；
  - `EchoCanceller`：延迟估计（FFT 归一化互相关，等麦克风攒够 0.3s 回声才估、锁定后不频繁挪动、
    估不准 3 次才放开重搜）+ 时域 NLMS（默认 128ms taps、μ=0.55、20ms 前瞻 lookahead 吸收延迟误差）；
    输出残差 / 残差占比 ratio / ERLE / 收敛标记；收敛判据 ratio<0.32 连续 5 帧；
  - `BargeInDetector`：残差 RMS ≥ abs_thr(0.012) 且 残差/麦克风 ≥ ratio_thr(0.42) 连续 4 帧
    （≈80ms）且 AEC 已收敛、过 warmup 才判打断；
  - `BargeInAec`：把三者拼一起，`push_ref(arr, src_rate)` 进参考，`feed_pcm16(pcm16)` → 判定 dict。
- `realtime_chat.py`：
  - `PcmSpeaker(..., on_ref=)`：播每块前回调 `on_ref(arr_float32, rate)` 给 AEC 当参考；
  - `RealtimeChat.cancel_response()`：发 `response.cancel` 取消进行中的回答；
  - `EchoGate`：新增 `interrupted` 状态 + `on_interrupted()`（打断后不等尾巴立刻放行麦克风）；
  - `RealtimeChatHost(..., aec=)`：`feed_mic` 在「AEC 开 + 未打断 + 扬声器正在播」时把帧送本地 AEC
    而不上云；命中打断 → `_do_barge_in`（`speaker.stop()` 丢未播块、`gate.on_interrupted()`、
    标记 `_drop_audio` 丢弃这轮残留 audio_delta、置 `_barge_pending` 由 `_pump_loop` 发
    `response.cancel`、打印 `[打断] …`），下一帧起恢复推麦克风给服务端；`stats` 加
    `barge_ins` / `aec_frames`；`AEC` 分支异常不影响原链路（退回半双工）。
  - 未传 `aec`（默认 None）时行为与 v0.28.0 完全一致（老测试不动）。
- `voice_bridge.py` / `bridge.toml`：
  - `--chat-aec on|off`（默认 `bridge.toml chat_aec` 或 on；`apply_settings` 合并 + 摘要 `chat_aec`）；
  - `_run_realtime_chat`：真实麦克风且非 mute 且非 `--wav` 时建 `BargeInAec()` 交给 host，
    `--wav` 离线回放 / `--chat-mute` 自动关闭（无真实回声，不能拿回放去触发打断）；
  - 横幅按 AEC 开/关分别打印；`[对话小结]` 加 `打断 N 次(AEC 监听 M 帧)`。
- 新增 `aec_bench.py` 真机台架（扬声器放「电脑」语音 + 麦克风实录量 ERLE / 误触发；`--barge`
  叠一段「主人」语音验打断）与 `test_echo_cancel.py`（29 项）。

## 验证
- `test_echo_cancel.py` 29/29：合成房间 FIR + 120ms 延迟下延迟估计准（误差 ≤32 样本）、稳态
  ERLE 26.2dB、残差占比 0.049；4s 纯回声 0 误触发；2.0s 双讲 2.06s 触发（延迟 ~60ms）；
  底噪不触发。
- `test_realtime_chat.py` 124/124（原 103 + AEC 打断 21）：纯回声不上云不误触发；双讲第 103 帧
  （2.06s）命中 → stop 1 次 + interrupted + 下一帧恢复放行 + 发 1 次 `response.cancel` +
  残留 audio_delta 不进 speaker + 新回答恢复正常。
- 真机台架 `aec_bench.py`（本机）：麦克风能录到外放回声但极弱（峰值 ~0.02，SNR 低），AEC 未收敛
  → 0 次打断（安全降级，不误打断）；换到扬声器/麦克风正常的机器上可直接用台架复测 ERLE。
- 在线 `response.cancel` 是否被网关接受：待配额重置后以 `runs/probe_cancel.py` 复验（不阻塞
  本地交付；服务端若不支持则退回「只停播 + 丢弃残留音频」，主人新话仍会被 server_vad 接住）。

## 已知限制
- 打断依赖 AEC 收敛（约 0.6~1.2s）：电脑刚开口的头 ~0.5s 内不判定打断（防误触）。
- 本机实测外放-麦克风 SNR 太低，AEC 无法收敛 → 自动退化为半双工（不会误打断，但也没有打断）；
  需在正常声学设备上用 `aec_bench.py` 复测；可用 `--chat-aec off` 明确关闭。
- 线性 NLMS 不建模扬声器非线性失真；靠 `ratio_thr` 与「已收敛」双门槛兜底，宁可不打断不误打断。
