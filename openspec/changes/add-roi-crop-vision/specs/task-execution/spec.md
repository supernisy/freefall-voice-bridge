# task-execution 规格增量：ROI 裁剪

## ADDED Requirements

### Requirement: ROI 裁剪送视觉
- MUST：本节条目为强制约束。
- planner 上轮输出 inspect 区域时，本轮截图裁 ROI 送模型（与全屏基线同像素密度、长边封顶 1280 不放大）+ 320 宽全屏缩略图兜底（user 文本说明图序与坐标空间）
- ROI 以虚拟子显示区域接入（帧几何改为 inspect 子区域），命令坐标/点击映射原生按 ROI 坐标工作；ROI 内 inspect 可嵌套；inspect 区域面积占全屏 > 60% 或过小不启用
- 连续 2 轮未命中（本轮无动作 / 重复动作被跳过 / 回复找不到目标）自动回退全屏；`--roi off` 关闭（`bridge.toml roi`）
- 默认开关以实测结论为准（token 降幅与成功率双达标才默认开启）：实测图像 token -66.2%（ROI 600x400+缩略图，全屏≈882→298）、5 轮任务总输入 -14.6%、成功率 5/5 不变 → 默认开启

#### Scenario: 长任务省 token
- **WHEN** 8 轮长任务且 planner 持续框定工作区域
- **THEN** 每轮视觉输入为 ROI+缩略图，token 显著低于全屏基线且任务成功

#### Scenario: 未命中自动回退
- **WHEN** ROI 视图下 planner 连续 2 轮未产出有效动作（找不到目标/空转/重复被跳过）
- **THEN** 自动回退全屏，下一轮按 1280 长边截图继续任务

#### Scenario: 关闭开关
- **WHEN** 启动参数 `--roi off` 或 `bridge.toml roi = "off"`
- **THEN** 每轮全屏截图送视觉（与旧版一致），仅打印用量基线日志
