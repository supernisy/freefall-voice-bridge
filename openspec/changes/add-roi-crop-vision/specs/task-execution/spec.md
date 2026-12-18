# task-execution 规格增量：ROI 裁剪

## ADDED Requirements

### Requirement: ROI 裁剪送视觉
- MUST：本节条目为强制约束。
- planner 上轮输出 inspect 区域时，本轮截图裁 ROI 送模型（1280 长边）+ 320 宽全屏缩略图兜底
- 连续 2 轮未命中自动回退全屏；`--roi off` 关闭
- 默认开关以实测结论为准（token 降幅与成功率双达标才默认开启）

#### Scenario: 长任务省 token
- **WHEN** 8 轮长任务且 planner 持续框定工作区域
- **THEN** 每轮视觉输入为 ROI+缩略图，token 显著低于全屏基线且任务成功
