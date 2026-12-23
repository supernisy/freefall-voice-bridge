# 提案：常驻桌面壳（P2-1）（add-desktop-shell）

## Why
现在只能双击 bat、看黑框控制台；SkyDive 是常驻 App（快捷键启动、Stop 按钮、屏幕上叠加提示）。目标是给语音座舱一个能天天用的外形：托盘说话/闭嘴状态、全局热键随时 Stop、置顶半透明状态浮层。

## What Changes
- 新 `shell.py`（tkinter 内置；托盘 `pystray` 可选，缺失降级为无托盘 + 控制台）：
-   - 托盘图标：菜单「听/停/状态/打开日志/退出」；
-   - 全局 Stop 热键（默认 `Ctrl+Alt+Space`，可配 `--stop-hotkey`）：触发与停止词同一刹车路径（`bridge.stop_task` 语义）；
-   - 半透明置顶状态浮层（tkinter `-topmost -alpha`）：显示 状态（听/想/做/说）+ 当前任务一行 + 点击 Stop；可 `--shell off` 关；
-   - 单实例锁（避免双开抢麦克风）；`--shell on|off`（默认 off），启动 bat 可加 `--shell on`。
- 测试：状态模型纯函数（状态迁移/文本截断）；壳启动冒烟用 `--shell on --text -`（不依赖显示环境时跳过 GUI 断言）。
