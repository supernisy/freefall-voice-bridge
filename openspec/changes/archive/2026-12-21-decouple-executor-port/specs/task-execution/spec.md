# task-execution 规格增量：执行器插拔契约

## ADDED Requirements

### Requirement: 执行器插拔契约
- MUST：本节条目为强制约束。
- 「手眼」执行器经 `executors.py` 契约接入，与座舱层（耳朵/闸门/声纹/刹车/记忆/播报）解耦；座舱层只调用 `Executor.run(text, bridge) -> int`
- 每个执行器声明 `name` 与 `capabilities`（如 `stdout.events`/`roi`/`screenshot.max_edge`/`dry_run`），经 `@register` 注册
- 选择优先级：`--executor` > `bridge.toml executor` > 默认 `freefall`；未知执行器启动即报错并列出可用项
- 执行期间必须把子进程句柄挂到 `bridge.proc`（刹车 kill 依赖），结束清 `None`；执行器专属依赖（ROI hook、截图档位、模型参数）收进适配器内部
- 替换路径：新增 `Executor` 子类并注册 + 配置切换即可；验收套件 = `regress_wav.py` + `--wav-mic` 端到端场景集

#### Scenario: 默认 freefall 不变
- **WHEN** 默认配置启动并执行语音任务
- **THEN** `[执行器] freefall` 生效，行为与旧版一致（ROI hook、dry-run/live 参数、流式输出、刹车可 kill）

#### Scenario: 换手零改语音层
- **WHEN** 注册新执行器（如未来的 `skydive`）并把 `executor` 配成它
- **THEN** 闸门/声纹/记忆/刹车/LMR 全链路照常，仅执行任务一段由新适配器驱动
