# desktop-shell Specification

## Purpose

为 voice_bridge 语音座舱提供常驻桌面壳（P2-1，v0.37.0，`--shell on`）：
- `shell.py`：`ShellState` 状态模型（待命/在听/在想/在做/在说/已停止）、`SingleInstanceLock` 单实例锁、
  `TkOverlay` 置顶半透明浮层（状态+当前任务一行+点 Stop 即停）、`HotkeyListener` 全局 Stop 热键
  （Windows RegisterHotKey，默认 Ctrl+Alt+Space）、可选 `TrayIcon`（pystray，缺失降级）、`ShellController`/`start_shell`。
- `voice_bridge.py`：`--shell on|off`（默认 off）、`--stop-hotkey`；桥状态钩子驱动浮层；热键/浮层 Stop 与
  喊「停」同路径（`stop_task`）；`--shell off` 不加载 shell 模块、不 import tkinter/pystray。
- 测试：`test_desktop_shell.py`（假工厂不弹窗）；真机冒烟以 `--shell on --text -` 验证启动/退出干净。

## Requirements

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
