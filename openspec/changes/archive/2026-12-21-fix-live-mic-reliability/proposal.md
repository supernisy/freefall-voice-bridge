# 提案：真机验收修复——实时 ASR 自愈 / 声纹旁路缓冲 / 监测翻转打印（fix-live-mic-reliability）

## Why
2026-12-21 眼睛二期真机验收（连续多次真麦会话）暴露三处会直接影响验收/演示的问题：
1. **云端实时 ASR 不自愈**：会话静置 20 分钟后服务端以 `1007 no response was generated for 180 seconds`
   关闭实时会话；下一次说话时 `channel.recv()` 抛 `ConnectionClosedError` 没有兜底，直接掀翻整个语音桥。
2. **声纹门误拦主人**：真麦连续出现 `非主人声音(sim=0.619, 低于阈值0.62)`，且不同话语得到一模一样的 0.619。
   根因是 `sounddevice` 回调缓冲被复用，声纹旁路 `cur_utt` 存了 `mono` 视图（所有块都指向最后一帧=静音尾帧）。
   同时 ASR `completed` 有时早于 VAD 静音释放（0.85s 滞后），旧条件只认 `cur_utt_ready` → 声纹门被整句跳过。
3. **语音桥监测翻转不打印**：`eyes.py watch` CLI 有 `[眼睛] HH:MM:SS 状态 → present/away` 打印，
   语音桥 `--watch on` 没有，验收/演示时看不到翻转行。

## What Changes
- `asr_providers.py`：`DashScopeRealtimeChannel` 增加空闲保活重建（`idle_reconnect_sec`，默认 120s < 服务端 180s；
  0=关闭只靠断线重连）+ `open/send/commit/recv` 断线或失败自动重建（0.5~10s 退避、并发幂等、重发中断帧）+
  `reconnects` 计数；`recv(timeout=…)` 轮询步长检查空闲与 deadline，不再让异常穿透给主循环。
- `voice_bridge.py`：`build_asr_channel` 透传 `idle_reconnect_sec`；新增 `--asr-idle-reconnect`（秒，默认 120）+
  `bridge.toml asr_idle_reconnect_sec`；`run()` 事件流任何单次异常打印后 0.5s 继续监听，不掀翻监听循环/监测线程。
- `voice_bridge.py`：声纹旁路三处 `cur_utt` 写入全部 `.copy()`；判定条件改为当前句缓冲样本数 ≥0.5s
  （不再只认 `cur_utt_ready`）；判定消费后清空 `cur_utt`；抢话跳过声纹时也清空。
- `eyes_watch.py`：抽出 `event_line(kind, snap)`；`voice_bridge._start_watch` 传 `on_event` 实时打印翻转行，
  与 `eyes.py watch` 同一格式。
- 测试：新增 `test_asr_reconnect.py`；`test_voiceprint_gate.py` 增缓冲别名/早到 completed/短缓冲回归；
  `test_eyes_watch.py` 增翻转打印断言。

## 验证口径
- `test_asr_reconnect.py` **18/18**：服务端 1007 关闭 → 自动重连后续事件照常；发送失败重建重发；
  `recv(timeout=…)` 按时到点抛 `TimeoutError`；空闲阈值触发重建后计时复位；`close()` 后不重连；重连幂等。
- `test_voiceprint_gate.py` **31/31**：新增缓冲复用别名（8 块各自保留历史值）、早到 completed 仍过声纹门并清空缓冲、
  短缓冲(<0.5s)不调判定；原有主人/非主人/待执行取消/预热/假任务刹车全过。
- `test_eyes_watch.py`：通过；`test_voice_barge_in.py` 54/54。
- 真机：会话 #2 静置 1h52m 未断（空闲重建生效）；会话 #4 声纹主人 3/3 通过（0.718/0.676/0.718），`present（arrive）`
  翻转行在启动横幅后立即打印。

## Impact
- 受影响规格：`audio-ingestion`（新增「实时 WS 自愈」）、`voice-gate`（新增「声纹旁路音频完整性与判定时机」）、
  `eyes-presence-watch`（新增「语音桥监测状态翻转实时打印」）
- 代码：`asr_providers.py`、`voice_bridge.py`、`eyes_watch.py`、`test_asr_reconnect.py`（新）、
  `test_voiceprint_gate.py`、`test_eyes_watch.py`
- 默认行为：空闲重建默认 120s 开启（可 `--asr-idle-reconnect 0` 关）；声纹门逻辑更严（早到 completed 也会判定），
  不再依赖 `cur_utt_ready` 置位时序

## 不在本期
- 记忆自动同步（`add-memory-auto-sync` 活跃提案，等稳定了再做）
- freefall 执行器侧「关闭记事本」的 `press denied` / 模型请求 `in=None out=None`（与眼睛/输入层无关，另案）
