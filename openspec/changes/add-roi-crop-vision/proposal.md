# 提案：inspect ROI 裁剪省 vision token

## Why
现在每轮把 1280x800 全屏送视觉模型（~100KB JPEG）。freefall 的 `inspect` 命令已经能框区域，但下一轮仍送全屏。把「上轮 inspect 过的区域」作为下一轮 ROI 裁剪候选，视觉 token 可再降一半以上——这对长任务（8 轮）收益最大。

## What Changes
- planner 输出含 inspect 区域时，下一轮截图先裁 ROI 再送模型（保留全屏低清缩略图兜底定位）
- 连续 2 轮未命中（找不到目标）自动回退全屏
- `--roi off` 关闭；实测对比 token 消耗与任务成功率

## Impact
- 受影响规格：`task-execution`（新增 ROI 裁剪 Requirement）、`capture-config`（新增 ROI 档位）
- 风险：ROI 外信息缺失导致 planner 判断降级 → 缩略图兜底 + 自动回退
