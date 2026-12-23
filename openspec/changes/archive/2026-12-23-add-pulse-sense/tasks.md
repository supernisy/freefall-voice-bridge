# 任务：add-pulse-sense（流式看屏感知执行器 pulse（P0-1））

## 1. 帧流与变化门控
- [x] 1.1 `FrameStream`（假抓帧可注入）：只保留最新帧、变化才涨版本号、异常降级不崩（真 PIL 图后台线程单测）
- [x] 1.2 变化门控纯函数 `frame_diff(prev, cur, thr, cell_thr)`（格计数，含小窗口数字变化与时钟带忽略单测）

## 2. 动作执行与循环
- [x] 2.1 `PulseActuator`（假后端注入）动作解析/注入/坐标换算；`_WinBackend` ctypes 键鼠 + 剪贴板粘贴 + DPI 感知
- [x] 2.2 `PulseLoop`（假 planner/假帧/假执行器）：首步动作、无变化不调模型、变化续步、done 收口、max_turns 收口、取消信号即退、重试一次
- [x] 2.3 事件行兼容 `parse_action` + `bridge.last_actions`

## 3. 接入与验证
- [x] 3.1 CLI 参数 + 摘要 + toml + 横幅
- [x] 3.2 真机冒烟：dry-run 首步 `key win+r` 6.0s 规划正确；注入实测真开计算器并点出 10（完整 done 一轮受测试桌面被占用/焦点被抢干扰未闭环）
- [x] 3.3 取消链路：`_CancelToken` 接 `bridge.proc` 契约 + 取消即停单测（真机停止词实跑未做）
- [x] 3.4 单测 `test_pulse_sense.py` 103/103 + 文档 + 归档 + 推送
