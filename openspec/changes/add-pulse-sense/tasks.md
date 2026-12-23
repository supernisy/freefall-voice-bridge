# 任务：add-pulse-sense（流式看屏感知执行器 pulse（P0-1））

## 1. 帧流与变化门控
- [ ] 1.1 `FrameStream`（假抓帧/假时钟可注入）：只保留最新帧、变化才 dirty、异常降级
- [ ] 1.2 变化门控纯函数 `frame_diff(a,b)` 单测

## 2. 动作执行与循环
- [ ] 2.1 `PulseActuator`（假执行器注入）动作解析/执行
- [ ] 2.2 `PulseLoop`（假 planner/假截图/假执行器）：首步动作、无变化不调模型、done 收口、max_turns 收口、取消信号即退、重试一次
- [ ] 2.3 事件行兼容 `parse_action` + `bridge.last_actions`

## 3. 接入与验证
- [ ] 3.1 CLI 参数 + 摘要 + toml + 横幅
- [ ] 3.2 真机冒烟：`--executor pulse --text "打开计算器并算 2×5"`（真开真算）；记录首动作耗时 vs freefall 单步 3~5s
- [ ] 3.3 真机冒烟：停止词刹车在 pulse 执行中生效
- [ ] 3.4 单测 `test_pulse_sense.py` + 文档 + 归档 + 推送
