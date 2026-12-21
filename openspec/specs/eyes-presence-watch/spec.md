# eyes-presence-watch Specification

## Purpose
眼睛二期（`eyes_watch.py`，v0.19.0）：持续在场状态机 + 环境画面注入。`PresenceWatcher` 后台低频（默认 2s）
抓帧做本地 OpenCV Haar 人脸检测（纯 CPU、不联网、不落盘图像、不写记忆库），`PresenceMachine` 用
连续帧确认（`arrive_frames`）与离开滞回（`leave_sec`）维护 `away/present`；只有状态翻转产出 `arrive/leave`
事件。`AmbientContext` 把在场状态 + 120s 内状态变化 + 15 分钟内最近一次视觉观察（文字/来源/年龄/本地摘要）
压成 ≤400 字的 `[当前环境]` 文本，由语音桥在任务组装时注入 planner（不进入记忆检索/落库入参；默认
`eyes_context=auto`，仅 eyes 或 watch 开时注入；`--watch` 默认 off）；VLM 画面理解仍只在按需 `look()` 时发生
（事件驱动、不后台每帧烧钱）。摄像头/检测异常降级标记 `available=False` 不崩、状态保持。

## Requirements

### Requirement: 在场状态机（PresenceMachine）
- MUST：本节条目为强制约束。
- 状态只有 `away` / `present` 两态；初始 `away`，`seen=False`
- `away` 下连续 `arrive_frames` 帧 `present=True` → 转 `present`、`seen=True`、返回事件 `arrive`（单帧或不足帧数不触发）
- `present` 下任一 `present=True` 帧刷新 `last_seen` 与 `faces/face_ratio`；`present=False` 帧仅在 `now - last_seen >= leave_sec` 时转 `away` 并返回事件 `leave`（单帧漏检不离开）
- 离开后 `seen` 保持 `True`；再次满足确认条件可再次 `arrive`
- `snapshot()` 输出 `state/seen/since/last_seen/last_face_ts/faces/face_ratio`

#### Scenario: 连续确认与滞回
- **WHEN** `arrive_frames=2, leave_sec=10`，t=100 与 t=102 连续有脸，t=106 漏检一帧，t=114 仍无脸
- **THEN** t=102 返回 `arrive`；t=106 不离开；t=114 返回 `leave`

#### Scenario: 人脸过小不算在场
- **WHEN** `present=False`（检出人脸但占比 < 阈值）
- **THEN** 不推进确认计数，状态不变

### Requirement: 采样监测器（PresenceWatcher）
- MUST：本节条目为强制约束。
- 后台线程每 `interval` 秒（下限 0.2s，默认 2.0s）抓一帧摄像头（默认复用 `eyes.make_camera`，每轮按需打开抓完释放）→ `eyes.analyze_frame` → `PresenceMachine.feed`；`camera/detector/clock/on_event` 可注入
- 抓帧或检测异常（`EyesUnavailable`/检测异常等）不得抛出：标记 `available=False`、`error=中文原因`、`checks+=1`，状态保持（不伪造离开）；恢复后 `available=True`、`error=""` 正常判定
- `start()` 启动线程、重复调用幂等返回 False；`stop(timeout=2.0)` 停止线程并返回是否已停；`is_running` 反映线程存活
- 状态翻转时记录事件 `{ts, kind, faces, face_ratio}`（保留≤200 条，最近 10 条进快照）并回调 `on_event(kind, snapshot)`
- `snapshot(now)` 输出状态机字段 + `available/error/interval/checks/last_check/events`

#### Scenario: 摄像头失败不崩
- **WHEN** 摄像头每轮抛 `EyesUnavailable`
- **THEN** 线程继续存活，`snapshot()["available"] is False` 且 `error` 非空，状态保持原值

### Requirement: 环境画面摘要（AmbientContext）
- MUST：本节条目为强制约束。
- `attach_watcher(watcher)` 挂接监测器并监听其状态翻转记为 `last_event{ts, kind}`；`remember_look(answer, frames, presence, ts)` 缓存最近一次视觉观察（空回答返回 None 不覆盖；只存文字/来源帧/在场摘要/时间戳，**不存图像、不落盘**）
- `environment_text(now)` 生成 `[当前环境]` 文本，按行列出：
  - 在场状态：`present` → `主人在电脑前（N 前检测到人脸）`（`faces>=2` 追加「旁边可能还有别人」）；`away` 且 `seen` → `主人不在电脑前（已离开约 …）`；未见过 → `尚未检测到主人在电脑前（本地监测中）`；`available=False` → `摄像头不可用（原因）；主人在不在电脑前未知`
  - 状态变化：`now - last_event.ts <= 120s` 时写 `状态变化：HH:MM:SS 检测到主人回到电脑前 / 主人离开电脑前`
  - 最近一次观察：`now - last_look.ts <= 900s` 时写 `最近一次画面观察（年龄前，来源）：回答（本地检测：在场摘要）`；回答压单行并截到 ~120 字
  - 尾注固定含「可能已过时」与「看看我/看看屏幕」；无任何信息返回 `""`
- 总长 ≤ `max_chars`（默认 400），超出截断并以 `…` 结尾

#### Scenario: 过期观察不注入
- **WHEN** 最近观察时间戳距今 > 900s
- **THEN** `environment_text` 不含该观察回答

#### Scenario: 无 watcher 无观察
- **WHEN** 未挂监测器且无观察缓存
- **THEN** `environment_text` 返回 `""`

### Requirement: 独立 CLI（eyes.py watch / eyes_watch.watch_cli）
- MUST：本节条目为强制约束。
- `python eyes.py watch [--camera N] [--interval S] [--leave-sec S] [--arrive-frames N] [--duration S] [--json] [--max-edge N]`：阻塞运行监测器；状态翻转时打印 `[眼睛] HH:MM:SS 状态 → present（arrive，人脸 N）` 或 `--json` 输出一行一个 JSON（`event/ts/state/faces/face_ratio`）；结束打印 `[眼睛] watch 结束：检测 N 次，状态事件 M 个，当前状态 …`；`duration>0` 秒后自动停；Ctrl+C 正常退出
- 摄像头不可用不崩溃，结束行带「摄像头不可用（原因）」

#### Scenario: 有人来
- **WHEN** 假摄像头 + 恒有人脸 detector，`arrive_frames=1`，`duration=0.15`
- **THEN** 返回 1 个 `arrive` 事件并打印对应行

### Requirement: 语音桥集成（watch / 环境注入）
- MUST：本节条目为强制约束。
- 配置：`--watch on|off`（默认 off）、`--watch-interval`（默认 2.0，下限 0.5）、`--watch-leave-sec`（默认 12.0，不小于 interval）、`--watch-arrive-frames`（默认 2，≥1）、`--eyes-context auto|on|off`（默认 auto）；CLI > `bridge.toml`（`watch/watch_interval_sec/watch_leave_sec/watch_arrive_frames/eyes_context`）> 默认；非法值回落默认
- 开关：`eyes_context=on` 总是注入；`off` 永不注入；`auto` 仅当 `eyes=on` 或 `watch=on` 时注入
- 语音模式 `run()` 与交互式文字座舱（`--text -`）启动 `_start_watch()`；`run()` finally / 交互结束 `_stop_watch()`；`_start_watch` 异常打印失败并降级，不阻断语音；单句 `--text` 不启动
- `_run_task` 记忆段：`_ambient_text()` 非空 → `task_text` 最前追加 `[当前环境]` 段（顺序：`[当前环境]` → `[会话上下文]` → `[相关记忆]` → `[本次任务]`），打印 `[眼睛] 环境上下文注入 planner（N 字）`，trace 记忆段 note 含「环境注入」
- 注入不得改变记忆检索/落库入参（`mem_build` 仍收原始任务文本），不写记忆库；未开启或无信息时 `task_text` 与旧版一致
- `_run_eyes` 成功且回答非空 → `remember_look` 缓存（失败不写），后续任务可注入「最近一次画面观察」
- 启动横幅：`watch=on` 打印 `[眼睛·监测] 开：…`；环境注入生效时打印 `[眼睛·环境注入] 开：…`；配置行含 `watch=` 与 `ctx=`

#### Scenario: 默认不改变既有行为
- **WHEN** 未配置 watch/eyes（默认 off）且无观察
- **THEN** 任务文本不含 `[当前环境]`，与既有链路一致

#### Scenario: 注入不污染记忆检索
- **WHEN** `--mem auto --eyes-context on` 且有环境信息
- **THEN** `task_text` 带 `[当前环境]`，但 `mem_build` 收到的仍是原始句文本

#### Scenario: 眼睛观察后注入最近观察
- **WHEN** `--eyes on` 下「看看我」成功返回回答，随后执行下一任务
- **THEN** 下一任务 `task_text` 含 `[当前环境]` 与该回答摘要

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
