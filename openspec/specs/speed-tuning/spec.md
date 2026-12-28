# speed-tuning Specification

## Purpose
S1 加速：`wait MS` 条件等待（画面变化并稳定即提前继续，最多等满 MS；运行时补丁不改上游源码）+ 截图长边/JPEG 质量可配置（默认 1280/70）；开关 `--smart-wait on|off`，无副作用降级。

## Requirements

### Requirement: 智能等待与截图减负（speed-tuning）
系统 SHALL 在不改上游 freefall 源码的前提下，通过运行时补丁把 `wait MS` 干等改为条件等待，并支持截图长边/JPEG 质量可配置。

- MUST：`wait MS` 最多等满 MS，画面变化并稳定后可提前返回；截图不可用/抓帧异常/已刹车时回退原行为（等满或立即返回），不得抛异常或改变事件顺序。
- MUST：`smart_wait` 默认 on、`max_edge` 默认 1280（夹紧 320~2560）、`jpeg_quality` 默认 70（夹紧 30~95）；优先级 CLI > 发动机档位 > `bridge.toml` > 默认。
- MUST：`FREEFALL_SMART_WAIT=off` 时不加载补丁、行为与原始完全一致。
- MUST：仅通过环境变量（`FREEFALL_SMART_WAIT` / `FREEFALL_MAX_EDGE` / `FREEFALL_JPEG_QUALITY`）传递，`--shell off` 等零加载约束不受影响。

#### Scenario: wait 提前结束
- **WHEN** 任务执行 `wait 1500`，300ms 后界面变化并在 ~120ms 内稳定
- **THEN** 等待在约 500~700ms 内结束并打印 `[等待]` 行，后续动作照常执行

#### Scenario: 画面始终没变
- **WHEN** 任务执行 `wait 800`，期间画面没有 ≥4 格变化
- **THEN** 等满 800ms 后继续（与原行为一致）

#### Scenario: 关闭开关零改变
- **WHEN** `--smart-wait off` 或 `FREEFALL_SMART_WAIT=off`
- **THEN** 不加载 `wait_patch`，`wait` 行为与上游一致

#### Scenario: 截图减负可配置
- **WHEN** `--max-edge 1024 --jpeg-quality 60` 或 `bridge.toml` 同值
- **THEN** 子进程环境含 `FREEFALL_MAX_EDGE=1024`、`FREEFALL_JPEG_QUALITY=60`，横幅显示 `shot=1024x60`
