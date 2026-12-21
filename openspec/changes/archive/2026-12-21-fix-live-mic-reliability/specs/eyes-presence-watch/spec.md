# eyes-presence-watch 规格增量：语音桥监测状态翻转实时打印

## ADDED Requirements

### Requirement: 语音桥监测状态翻转实时打印
- MUST：本节条目为强制约束。
- `eyes_watch.event_line(kind, snap)` 生成 `[眼睛] HH:MM:SS 状态 → <state>（<kind>，人脸 N）`（人脸数为 0 时不带「，人脸 N」）；
  `eyes.py watch` 与语音桥监测共用同一格式
- 语音桥 `_start_watch()` 构造 `PresenceWatcher(..., on_event=lambda kind, snap: print(event_line(kind, snap), flush=True))`：
  `--watch on` 时状态每次翻转（`arrive`/`leave`）实时打印一行，验收/演示可见

#### Scenario: 语音桥启动后有人进场
- **WHEN** `--watch on` 启动监测线程，假摄像头 + 恒有人脸 detector（`arrive_frames=1`）
- **THEN** 终端打印 `状态 → present（arrive，人脸 1）`

#### Scenario: 离开翻转格式
- **WHEN** `event_line("leave", {"state": "away", "faces": 0, "since": …})`
- **THEN** 返回 `[眼睛] HH:MM:SS 状态 → away（leave）`（不带人脸数）
