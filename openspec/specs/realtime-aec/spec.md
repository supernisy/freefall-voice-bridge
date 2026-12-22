# realtime-aec Specification

## Purpose
实时对话的本地 AEC 全双工打断（realtime-aec）：`echo_cancel.py` 用纯 numpy 做「播放参考 → 延迟对齐（FFT 互相关）→ 时域 NLMS 消回声 → 残差双讲判定」，`realtime_chat.py` 的 `RealtimeChatHost(aec=)` 在扬声器忙时把麦克风帧送本地 AEC 而不上云，命中打断 → 停播 + `response.cancel` 取消本轮回答 + 立刻放行麦克风；`voice_bridge.py --chat-aec on|off`（默认 on）控制开关，未传 aec 时行为与 v0.28.0 半双工一致。

## Requirements

### Requirement: 本地 AEC 模块 echo_cancel.py
- MUST：本节条目为强制约束。
- 新增 `echo_cancel.py`（纯 numpy；无新增第三方依赖）：
  - 常量 `RATE=16000`、`FRAME_MS=20`、`FRAME_SAMPLES=320`；
  - `resample_linear(arr, src_rate, dst_rate)` 线性插值重采样（同采样率原样返回）；
  - `pcm16_to_float(data)`（int16 bytes/array → float32 [-1,1)）；
  - `RefRing(capacity_sec=5.0, rate=16000)`：线程安全环形缓冲；`push(arr)` 追加并累计 `total`；
    `get(end, n)` 返回 `[end-n, end)`（越界/已覆盖补 0）；`reset()` 清零；
  - `EchoCanceller(ref, taps_ms=128, mu=0.55, delay_min_ms=-40, delay_max_ms=900,
    lookahead_ms=20, warmup_frames=10)`：`feed(mic_f32)` 返回 `{residual, rms, mic_rms, ratio,
    erle_db, delay_samples, delay_ms, lag_score, converged, frames}`；
    - 延迟估计：等 `mic_pos ≥ 0.30s` 且已攒 128ms 历史后用 FFT 归一化互相关找峰（阈值 ≥0.30 锁定）；
      锁定后不随周期重估挪动，只有连续 3 次相关性 <0.22 才放开重新全局搜；
    - NLMS：参考取 `ref.get(mic_pos - delay + lookahead, frame)`，逐样本更新（功率过小不更新、
      加泄漏防发散）；收敛判据 `ratio < 0.32` 连续 5 帧；
  - `BargeInDetector(min_frames=4, ratio_thr=0.42, abs_thr=0.012, warmup_frames=10)`：
    `feed(res_rms, mic_rms, converged)`：未收敛 / warmup 内不触发；`res_rms ≥ abs_thr` 且
    `res_rms/mic_rms ≥ ratio_thr` 连续 `min_frames` 帧 → 返回 True 并清零重新计数；
  - `BargeInAec(ref=None, canceller=None, detector=None)`：`push_ref(arr, src_rate=None)`
    （与 RefRing 采样率不同则重采样）、`feed_pcm16(pcm16)`（返回判定 dict，含 `barge`）、
    `begin_epoch()`。

#### Scenario: 合成回声下延迟估计与收敛
- **WHEN** 参考为 4s 语音式信号，麦克风 = 参考经 50ms 房间 FIR + 120ms 延迟的回声 + 底噪
- **THEN** 延迟估计落在真值 ±64 样本内；后半段有声帧稳态 ERLE 中位 >15dB、残差占比中位 <0.18

#### Scenario: 纯回声不误触发 / 双讲触发
- **WHEN** 4s 只有回声（含收敛期）→ 不触发打断；第 2.0s 起叠加人声 → 2.0±0.25s 内触发；底噪不触发

### Requirement: 实时对话全双工打断（realtime_chat.py）
- MUST：本节条目为强制约束。
- `PcmSpeaker(rate=24000, write=None, block_ms=60, on_ref=None)`：每块写设备前若 `on_ref`
  非空则调用 `on_ref(arr_float32, rate)`（异常吞掉不影响播放）。
- `RealtimeChat.cancel_response()`：发送 `{"type": "response.cancel"}`。
- `EchoGate`：新增 `interrupted` 属性；`on_response_started()/on_response_done()` 复位
  `interrupted=False`；`on_interrupted()` 置 `responding=False`、`interrupted=True`、
  清尾巴计时；`allow_mic` 在 `interrupted` 时恒 True；其余逻辑不变。
- `RealtimeChatHost(chat, speaker=None, gate=None, on_task=None, on_user_text=None,
  on_assistant_text=None, log=None, aec=None)`：
  - `aec` 非空且 speaker 无 `on_ref` 时自动接 `speaker.on_ref = aec.push_ref`；
  - `stats` 增加 `barge_ins`、`aec_frames`；
  - `feed_mic(pcm16)`：`aec` 非空且 `not gate.interrupted` 且 `speaker.busy()` 时本帧送
    `aec.feed_pcm16` 不上云；不命中返回 False（计 `dropped_frames`）；命中调 `_do_barge_in`
    并丢本帧（返回 False）；下一帧起按 `allow_mic` 正常入队；AEC 异常按不命中处理；
  - `_do_barge_in(verdict)`：`barge_ins+=1`；`gate.on_interrupted()`；`speaker.stop()`；
    `_drop_audio=True`；若当时 `gate.responding` 则置 `_barge_pending=True`；打印
    `[打断] 主人开口插话 → 停止播报、这轮回答作废（延迟/ERLE/残差占比）`；
  - `_pump_loop`：每轮先消费 `_barge_pending` → `chat.cancel_response()`（缺方法则跳过）；
  - `handle_event`：`audio_delta` 在 `_drop_audio` 时丢弃；`response_started`/`response_done`
    清 `_drop_audio`。

#### Scenario: 电脑说话中纯回声不上云
- **WHEN** host.aec 非空、喇叭在播（busy）、持续喂只有回声的麦克风帧
- **THEN** `feed_mic` 全返回 False，`chat.audio` 为空，`barge_ins==0`，不调 `speaker.stop`

#### Scenario: 主人插话 → 停播/取消/放行
- **WHEN** 持续双讲（回声 + 人声）喂入命中打断
- **THEN** `barge_ins==1`、`speaker.stop` 被调 1 次、`gate.interrupted` True、下一帧 `feed_mic` True、
  pump 发 1 次 `response.cancel`、打断后残留 `audio_delta` 不进 speaker、新 `response_started`
  后音频恢复入 speaker 且 `interrupted` 复位

### Requirement: 桥接 AEC 开关（voice_bridge.py / bridge.toml）
- MUST：本节条目为强制约束。
- CLI `--chat-aec on|off`；`apply_settings`：命令行 > `bridge.toml chat_aec` > 默认 `on`（非法回退 on）；
  配置摘要 dict 含 `chat_aec`。
- `_run_realtime_chat`：当未 `--chat-mute`、未指定 `--wav` 且 `chat_aec != off` 时建
  `aec_mod.BargeInAec()` 并传 `aec=` 给 `RealtimeChatHost`，横幅打印 AEC 全双工说明；否则打印原
  半双工说明且 `aec=None`；`[对话小结]` 增加 `打断 N 次(AEC 监听 M 帧)`。
- `bridge.toml`：注释示例 `chat_aec = "on"` 及 on/off 说明。

#### Scenario: 离线回放自动关 AEC
- **WHEN** `--chat realtime --wav some.wav`
- **THEN** 不创建 AEC、走半双工静音门（回放没有真实声学回声，不能用回放触发打断）
