## ADDED Requirements

### Requirement: 桌面常驻壳（shell.py + voice_bridge.py）
- MUST：本节条目为强制约束。
  - 新增 `shell.py`：`ShellState` 状态模型、`start_shell(bridge)` 启动托盘/浮层/热键（缺失依赖优雅降级）、`stop()`；单实例用命名 mutex/锁文件。
  - `voice_bridge.py`：新增 `--shell on|off`（默认 off）、`--stop-hotkey`（默认 `ctrl+alt+space`）；Bridge 状态变化（听/想/做/说）回调 `shell.set_state(...)`；热键 → `stop_task()` 同路径。
  - `--shell off` 时零改动（不 import tkinter）。

#### Scenario: 热键即停
- **WHEN** 任务执行中按 `Ctrl+Alt+Space`
- **THEN** 与喊「停」等效：刹停子进程/任务、浮层显示 已停止

#### Scenario: 壳关闭零影响
- **WHEN** `--shell off` 或未装 tkinter
- **THEN** 启动流程与 v0.29.0 相同；仅在状态回调处跳过
