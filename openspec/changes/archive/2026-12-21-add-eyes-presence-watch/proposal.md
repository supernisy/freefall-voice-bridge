# 提案：眼睛二期——持续在场状态机 + 环境画面注入（add-eyes-presence-watch，已实现 v0.19.0）

## Why
v0.18.0 的眼睛是「定点观察」：只有显式说「看看我/看看屏幕」才抓一帧、问一次 VLM，问完就忘。
planner 每轮执行任务时对「现在谁在电脑前、刚才画面里是什么」一无所知，座舱还做不到「一直知道你在不在」。
用户 2026-12-21 要求推进眼睛二期：持续状态机 + 环境画面注入，并要求技术选型先调查、结合业界风向、
涉及 pip 安装的东西先看镜像不要死磕。

## 技术选型调查结论（2026-12-21 实测）
- **不新增 pip 包**：venv（cp312）已有 opencv-python-headless 4.13（Haar 级联 + `FaceDetectorYN`）、PIL、numpy、requests。
  pip 已配阿里云镜像，但 `pip download mediapipe` 实测 2 分钟无输出（已终止）→ 不选 MediaPipe；
  YuNet 模型在 GitHub raw 上返回 Git LFS 指针（gh-proxy 也失败）→ 不死磕，默认继续用已在真机验证的 Haar，
  detector 可注入，后续要换 YuNet / SCRFD 只替换函数。
- **业界风向**：NightWatch（2026，轻量 System-1 持续监看界面 + 主模型决策时取当前状态）、
  连续视觉「视网膜」方案（三频率解耦：捕获便宜常跑 / 变化检测常跑 / VLM 理解只在事件或查询时花钱；
  信息拉取式不推式；带出处压缩）。→ 我们只让本地 Haar 常跑（不联网），VLM 理解仅在按需 look 时发生，
  注入 planner 的是带时间与出处的文字摘要，不是每帧传图。

## What Changes
- 新增 `eyes_watch.py`：
  - `PresenceMachine`：`away <-> present` 状态机——连续 `arrive_frames`（默认 2）帧有脸 → `present`（事件 `arrive`）；
    present 下按 `last_seen` 计时，持续 `leave_sec`（默认 12s）无脸 → `away`（事件 `leave`），单帧漏检不误判离开；
    保留 `seen` 区分「从未见过」与「离开」。
  - `PresenceWatcher`：后台线程每 `interval`（默认 2.0s，下限 0.2）抓一帧摄像头（复用 `eyes.make_camera`，
    按需打开抓完释放）→ `analyze_frame` 本地人脸 → 喂状态机；摄像头/检测异常标 `available=False + error`
    不崩不退出线程、状态保持（不伪造离开）；`snapshot()` 给状态/人脸/检查次数/事件；`start/stop` 幂等；
    camera/detector/clock 全可注入。
  - `AmbientContext`：环境账本——`attach_watcher` 监听状态翻转（`last_event`）、`remember_look` 缓存最近一次
    视觉观察（只存文字/来源帧/在场摘要/时间，不存图像不落盘）；`environment_text()` 生成 `[当前环境]` 文本：
    在场状态（在场/不在电脑前（离开多久）/尚未检测到/摄像头不可用）、120s 内状态变化、15 分钟内的最近观察
    （来源：摄像头/屏幕、年龄、回答截到 ~120 字、本地在场摘要）、尾注提示可能过时并引导说「看看我/看看屏幕」；
    总长 ≤400 字限量截断；无任何信息返回 `""`；多行回答压单行。
  - `watch_cli`：阻塞运行 watcher，状态翻转打印（或 `--json` 输出 JSON lines），结束打印汇总；`duration` 秒后自动停。
- `eyes.py`：新增 `watch` 子命令（`--camera/--interval/--leave-sec/--arrive-frames/--duration/--json/--max-edge`）。
- `voice_bridge.py`：
  - 新参数 `--watch on|off`（默认 off）、`--watch-interval`、`--watch-leave-sec`、`--watch-arrive-frames`、
    `--eyes-context auto|on|off`（默认 auto=eyes 或 watch 开时注入）；`bridge.toml` 同名键（`watch_interval_sec` 等）；
    `apply_settings` 合并与非法值回退（interval 下限 0.5、leave ≥ interval、arrive ≥1）；启动配置行/横幅加
    `[眼睛·监测]` / `[眼睛·环境注入]` 行。
  - 语音模式 run()（非文字单句）与交互式文字座舱（`--text -`）启动 `_start_watch()`，退出/finally `_stop_watch()`；
    启动失败自动降级不阻断。单句 `--text` 不占摄像头。
  - `_run_eyes` 成功后 `remember_look` 缓存回答（失败不写）。
  - `_run_task`：记忆段内取 `_ambient_text()`，非空则 `parts` 最前加 `[当前环境]`（顺序 `[当前环境]` → `[会话上下文]`
    → `[相关记忆]` → `[本次任务]`），打印 `[眼睛] 环境上下文注入 planner（N 字）`，trace 记忆段 note 记「环境注入」；
    **不进入记忆检索/落库入参**（`mem_build` 仍收原始句）；未开启或无信息时 task_text 与旧版逐字节一致。
- `test_eyes_watch.py` 91/91（全隔离：假摄像头/假 detector/假时钟/假视觉/假执行器；含 apply_settings、横幅、线程、
  注入不改记忆入参、观察后缓存注入、watch 启停、异常降级）。
- 文档：README / 怎么玩 / CHANGELOG / STATUS / bridge.toml 注释。

## 验证口径
- 单测 91/91；既有 `test_eyes.py` 84/84、`test_config_wake.py` 33/33、`test_text_mode.py` 25/25 等回归通过。
- 真机：`eyes.py watch --duration 8`（摄像头 0 本地采样 2 次、无脸 → away，无联网）；
  `voice_bridge.py --watch on --text - --fake-busy 1 --mem off --no-log` → 监测线程启动 + 任务前注入
  「尚未检测到主人在电脑前（本地监测中）80 字」+ trace note 环境注入 + 任务成功。
- `openspec validate --all --strict` 全过。

## Impact
- 代码：新增 `eyes_watch.py`、`test_eyes_watch.py`；`eyes.py` 加 watch 子命令；`voice_bridge.py` 集成。
- 规格：新增能力 `eyes-presence-watch`（不改 `eyes-vision` 既定义）。
- 隐私/成本：watch 默认 off；on 时仅本地人脸检测（不联网、不落盘图像、不写记忆库），会周期占用摄像头；
  VLM 理解仍只在按需 look 时发生（不后台每帧烧钱）。

## 不在本期
- 状态翻转自动触发一次 VLM 观察（arrive 自动 refresh，需要时的可选开关，另开提案）
- 主人在场时主动播报问候 / 离开自动锁屏等动作
- 持久摄像头流（当前每轮按需打开抓帧释放，采样实际周期≈抓帧耗时+interval）
- 表情/活体/身份识别（声纹已有；表情另立）
