# 提案：流式看屏感知执行器 pulse（P0-1）（add-pulse-sense）

## Why
SkyDive 把桌面实时视频流推给模型（30fps 推、有效感知 3~5fps），看着变化就点；本机 `freefall` 是「截图→思考→点击」轮询：1280 长边 JPEG + planner qwen3.8-flash 约 2.9s + 网关往返，单步 3~5s，差距是量级。要追体感，先把「看」从一次性轮询变成持续帧流 + 变化驱动。

## What Changes
- 新增 `pulse_sense.py` + 注册执行器 `pulse`（`executors.py`）——**不改上游 freefall 源码**：
-   - `FrameStream`：后台线程按 `pulse_fps`（默认 3）抓屏（复用 `eyes.grab_screen_jpeg`，1280 长边）；帧差变化门控（降采样灰度差阈值 `pulse_change_thr`，默认 6.0）→ 只保留最新帧 + dirty 版本号；异常降级不崩；
-   - `PulseActuator`：本地注入动作（click x y / double / right、move、scroll、type、key、hotkey、wait），优先 pyautogui，缺失时给出清晰报错（不静默）；
-   - `PulseLoop`：planner（复用 `planner_env`，多模态 OpenAI 兼容网关，图片 data URL）每步读**最新帧**（不等待截图往返）+ 最近 6 步动作史 + 任务文本 → 要求严格 JSON `{"action":..., "done":bool, "say":...}`；无变化不调模型（省 token）；解析失败/超时重试一次；done 或达到 `pulse_max_turns`（默认 12）结束；
-   - 事件行输出与 freefall 同形（`cmd N.N …` / `result: …`）→ 复用 `parse_action` 写 `bridge.last_actions`；每步检查 `bridge` 的取消信号（停止词刹车/改口 → 立刻退出循环、不再注入动作）；
- `voice_bridge.py`：`--executor pulse` 生效；`--pulse-fps` / `--pulse-max-turns` / `--pulse-change-thr`；配置摘要加 `pulse=...`；`bridge.toml` 注释示例。
- prompt 模板放 `pulse_prompt.py`（人设/动作集/屏幕坐标说明/示例），可单测拼装。

## 风险与退路
真机动作注入依赖 pyautogui（requirements 已有 pyautogui 可选装）；若模型多步稳定性不如 freefall，`--executor freefall` 一键退回（发动机档可切）。
