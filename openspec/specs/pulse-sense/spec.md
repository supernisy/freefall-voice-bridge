# pulse-sense Specification

## Purpose
定义流式看屏执行器 `pulse`：后台持续抓屏 + 格计数变化门控（画面没变不调模型）+ 多模态 JSON 动作循环 + 本地键鼠注入，作为「截图→思考→点击」轮询式执行器（freefall）之外的第二条手眼路径，追 SkyDive 的实时感知体感；与引擎档位（`--engine`）解耦，换大脑只改配置。

## Requirements

### Requirement: 流式看屏执行器 pulse（pulse_sense.py + executors.py）
- MUST：本节条目为强制约束。
  - 新增 `pulse_sense.py`（纯本地模块，异常不抛到主流程）：`frame_diff(prev, cur, thr=1.0, cell_thr=10.0)` 变化判定（64×40 灰度缩略图逐格比，灰度差≥10 的格子数≥阈值才算变化；去底边 5% 任务栏带）；`FrameStream(grab=None, fps=3.0, change_thr=1.0)` 后台线程持续抓帧、`latest()` 返回 (jpeg_bytes, version, changed)；`PulseLoop(planner, actor, frames, max_turns=12, cancel=None)` 返回 `{ok, turns, actions, say, elapsed_ms, reason, planner_calls}`。
  - 执行器 `pulse` 注册进 `executors.py`（`capabilities` 含 `stream.sense / actions.digest / dry_run`）；`Executor.run` 输出 `cmd N.N …` 行并写 `bridge.last_actions`；订阅 `bridge` 取消（`bridge.stop_flag`/`bridge.proc` 兼容）。
  - `voice_bridge.py` 新增 `--pulse-fps`（默认 3.0）、`--pulse-max-turns`（默认 12）、`--pulse-change-thr`（默认 1.0 格）；摘要加 `pulse`；bridge.toml 注释。
  - planner 复用 `planner_env` 的模型/网关/key；默认 `qwen3.8-flash`，可被 `--engine` 档位覆盖。

#### Scenario: 无变化不调模型
- **WHEN** 帧流 5 帧内画面未变，dirty 版本号不变
- **THEN** planner 调用次数不增加；步进只在帧变化或首步时发生

#### Scenario: 冒烟能真开计算器
- **WHEN** `--executor pulse --text "打开计算器，算 2×5"`（live）
- **THEN** 10 步内 done=True、`bridge.last_actions` 非空、计算器窗口出现且结果 10；首动作耗时明显低于 freefall 单步 3~5s 并记录实测

#### Scenario: 取消即停
- **WHEN** 执行中触发取消（停止词/改口）
- **THEN** 当前步结束后不再注入任何动作，循环返回 ok=False，退出码非 0
