# 任务清单：add-roi-crop-vision

## 1. 实现
- [x] 1.1 解析 planner 上轮 inspect 坐标 → 本轮截图裁 ROI（ROI 内保持 1280 长边）
  - `roi_hook/roi_patch.py`（经 `PYTHONPATH`+`sitecustomize` 注入，上游源码零改动）：`Brain._inspect` 挂钩解析 inspect 矩形（当前帧坐标 → 全局 pt，支持 ROI 内嵌套/越界裁剪），改为虚拟子显示区域 `DisplayGeometry(x,y,w,h)`；`Capturer.capture_once` 挂钩按 ROI 抓帧（与全屏基线同像素密度、长边封顶 1280 不放大；`roi_plan` 面积比 >60% 或 <48pt 不启用）；inspect 后同步刷新一帧（抓帧锁 + 代次校验丢弃陈旧帧 + 重置变更门控）
- [x] 1.2 ROI 图 + 全屏低清缩略图（320 宽）双图送模型，缩略图仅用于定位
  - ROI 帧每帧另抓 320 宽全屏缩略图；`OpenAICompatibleProvider.stream` 挂钩在 ROI 图（及 freefall 自身 inspect 放大图）后附缩略图，并在 user 文本注明「Image 1 是当前视图（坐标写 Image 1 像素空间），Image N 是 320 宽缩略图仅供定位」
- [x] 1.3 连续 2 轮未命中自动回退全屏；`--roi off` 开关
  - `is_miss()`：本轮无动作 / 重复动作被跳过 / 回复找不到目标（中英文正则）；`Brain._turn` 挂钩累计，连续 2 轮未命中 → `apply_roi(None)` 同步刷新回全屏
  - `--roi on|off` + `bridge.toml roi`（优先级 命令行 > 文件 > 默认 on）；`execute()` 注入 `roi_hook` 环境（PYTHONPATH + FREEFALL_ROI）；关闭时仍打印 `[ROI] mode=off` 用量基线

## 2. 验证
- [x] 2.1 实测同任务 ROI on/off 对比：token 降幅、任务成功率、轮耗时
  - 图像 token 隔离实测（`probe_roi_tokens.py`）：全屏 1280x720≈882 → ROI 600x400+缩略图≈298（**-66.2%**）/ ROI 300x200+缩略图≈140（**-84.1%**）/ 仅 ROI≈230（-73.9%）
  - 同任务 5 轮（inspect 600x400 → wait×3 → done，dry-run）：输入 token off 14227 / on 12147（**-14.6%**，含固定文本上下文）；ROI 轮均值 2867→2347（-18.1%）；成功率均 done 5/5；耗时 8.8s→10.1s（输出长度差异，单轮 1.4-1.8s 同量级）
  - 行为实测：inspect 600x400 → 下一轮 600x400+缩略图且内容描述准确；嵌套 inspect 600x400→300x200 正确；大区域 1000x600（65%>60%）不启用；两轮空转 → `未命中 1/2 → 2/2 → 回退全屏` → 下一轮 1280x720 done
  - 回归：`test_roi.py` 21/21；`test_config_wake.py` 32/32；`test_kws_gate.py` 30/30；语音桥端到端 `--wav-mic --dry-run`（默认 roi=on）exit=0
- [x] 2.2 结论记入 CHANGELOG（达标才默认开启）
  - 双达标（图像 token -66.2%、成功率不变）→ `bridge.toml roi = "on"` 默认开启，CHANGELOG 已记
