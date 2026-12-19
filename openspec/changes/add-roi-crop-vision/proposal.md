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

## 实现口径与实测结论（2026-12-20）

- **实现方式（上层源码零改动）**：`roi_hook/sitecustomize.py` + `roi_hook/roi_patch.py` 经 `PYTHONPATH` 注入 freefall 子进程（`FREEFALL_ROI=on|off`），运行时挂钩 `Capturer.capture_once` / `Brain._inspect` / `Brain._turn` / `OpenAICompatibleProvider.stream`。
- **虚拟显示区域**：把「上轮 inspect 框定的区域」当作临时显示屏——抓该子区域原生像素，帧 `DisplayGeometry` 改写为子区域，提示词尺寸 / 命令解析 / 点击拖拽高亮 `Mapping` 全部原生按 ROI 坐标工作，无坐标换算；ROI 内再次 inspect 自动嵌套（已实测 600x400 → 300x200）。
- **像素密度口径**：ROI 与全屏基线**同像素密度**（基线 1280x720 里 inspect 600x400 → ROI 帧 600x400），长边封顶 1280、**不放大**（放大到 1280 会让 ROI token 反超全屏）；inspect 区域占全屏帧面积 > 60% 或过小（<48pt）不启用 ROI。
- **缩略图兜底**：ROI 帧每帧另抓 320 宽全屏缩略图，随请求附在 ROI 图之后；user 文本注明「Image 1 是当前视图，坐标写在 Image 1 像素空间；Image N 是 320 宽全屏缩略图仅供参考定位」。freefall 自身 inspect 的 640 放大图照常保留。
- **连续 2 轮未命中回退全屏**：未命中 = 本轮无动作（仅文字/空回复）/ 重复动作被跳过 / 回复明说找不到（中英文正则）；inspect 后同步刷新一帧 ROI 截图（清 ring + 重置变更门控，抓帧锁串行化防并发竞态）。
- **实测 token（`probe_roi_tokens.py`，同一提示词隔离图像 token）**：全屏 1280x720 ≈ **882**；ROI 600x400+缩略图320 ≈ **298（-66.2%）**；ROI 300x200+缩略图320 ≈ **140（-84.1%）**；仅 ROI 600x400 ≈ 230（-73.9%）。
- **同任务 on/off（5 轮：inspect 600x400 → wait×3 → done，dry-run）**：总输入 token off 14227 / on 12147（**-14.6%**，含每轮约 1.9k 固定文本上下文）；ROI 轮均值 2867 → 2347（**-18.1%**）；成功率均 5/5 done；总耗时 8.8s → 10.1s（输出长度不同所致，单轮 1.4–1.8s 同量级）。
- **回退实测**：两轮纯文字空转 → `未命中 1/2` → `未命中 2/2 → 回退全屏`，下一轮恢复 1280x720 并 done；大区域 inspect 1000x600（65% > 60%）不启用 ROI；嵌套 inspect 正确切到 300x200。
- **默认开启**：`bridge.toml roi = "on"`（token 降幅显著且成功率不变，满足双达标）；`--roi off` / `roi = "off"` 关闭（关闭时仍打印 `[ROI] mode=off` 用量基线）。
