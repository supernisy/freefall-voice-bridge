# 任务：add-desktop-shell（常驻桌面壳（P2-1））

## 1. 状态模型
- [ ] 1.1 `ShellState` 纯模型：idle/listening/thinking/acting/speaking → 文案/颜色；可单测
- [ ] 1.2 单实例锁

## 2. 托盘/热键/浮层
- [ ] 2.1 tkinter 浮层（置顶/半透明/点 Stop）
- [ ] 2.2 全局热键 Stop（`keyboard`/ctypes register）
- [ ] 2.3 pystray 托盘（可选依赖，缺失降级）
- [ ] 2.4 与 Bridge 状态/停止接口对接

## 3. 验证文档
- [ ] 3.1 `test_desktop_shell.py` + 真机冒烟
- [ ] 3.2 文档 + 归档推送
