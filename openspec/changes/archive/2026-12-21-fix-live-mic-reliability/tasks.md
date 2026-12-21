# 任务：fix-live-mic-reliability（真机验收修复）

## 1. 实时 ASR 自愈
- [x] 1.1 `DashScopeRealtimeChannel`：`idle_reconnect_sec`（默认 120s）、`_reconnect(reason, bad_ws)`（退避重连、并发幂等）、
      `_connect_ws/_handshake` 可注入、`reconnects` 计数
- [x] 1.2 `send` 断线重建重发；`commit` 异常吞掉；`recv(timeout)` 轮询检查空闲/deadline/关闭；`close()` 幂等置 `_closing`
- [x] 1.3 `voice_bridge.py`：`build_asr_channel` 透传 `asr_idle_reconnect`；`--asr-idle-reconnect` + `bridge.toml asr_idle_reconnect_sec`
- [x] 1.4 `run()` 事件流异常兜底（打印 + 0.5s 后继续监听）
- [x] 1.5 `test_asr_reconnect.py` 18/18

## 2. 声纹旁路缓冲与判定时机
- [x] 2.1 `cur_utt` 三处写入 `.copy()`（`_kws_flush` / VAD 新句 / 说话期追加）
- [x] 2.2 判定条件改「当前句缓冲样本数 ≥0.5s」；消费后 `cur_utt=[]`；抢话跳过时也清空
- [x] 2.3 `test_voiceprint_gate.py` 增 3 组回归（31/31）

## 3. 监测翻转打印
- [x] 3.1 `eyes_watch.event_line(kind, snap)` 抽出；`watch_cli` 与语音桥 `_start_watch(on_event=…)` 共用
- [x] 3.2 `test_eyes_watch.py` 增翻转打印与 leave 格式断言

## 4. 验收与文档
- [x] 4.1 `眼睛二期真机验收剧本.md` + `眼睛二期验收记录.md`（会话 #1~#4 逐幕结论、问题单 B1~B5）
- [x] 4.2 全量回归（vp_gate 31 / barge 54 / asr_reconnect 18 / eyes_watch / 其余既有套件）+ `openspec validate --all --strict`
- [x] 4.3 CHANGELOG / STATUS / 记忆日志同步
- [x] 4.4 `openspec archive fix-live-mic-reliability` + 提交推送
