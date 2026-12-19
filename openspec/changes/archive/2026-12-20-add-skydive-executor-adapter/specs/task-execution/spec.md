# task-execution 规格增量：Skydive 升级适配器

## ADDED Requirements

### Requirement: Skydive 升级适配器
- MUST：本节条目为强制约束。
- `executors.py` 注册 `skydive` 执行器（`SkydiveExecutor`，能力 `stdout.events/jsonl.events/actions.digest/dry_run`），通过 `--executor skydive` 或 `bridge.toml executor = "skydive"` 启用
- 命令模板可配：`skydive_cmd`（数组或字符串，`{text}` 占位；无占位则末尾追加 `--text <任务>`；dry-run 追加 `--dry-run`），默认 `skydive run --text {text}`
- 事件流：JSON 行（`type=action|cmd|step|tool` → 动作摘要；`result|done|final` → 结果；`error|failed` → 错误）或文本前缀行（`action:` / `result:` / `error:`），其余滚动打印；动作摘要保留最后 3 条写入 `bridge.last_actions`（会话工作记忆契约）
- 环境透传：`SKYDIVE_API_KEY`（默认取规划 key）、`SKYDIVE_BASE_URL`（默认取 planner base_url）；子进程挂 `bridge.proc` 供刹车 kill，退出码原样返回
- 未安装安全降级：找不到可执行文件时打印安装/配置指引并返回 127，不崩溃、不污染 `bridge.proc`/`bridge.last_actions`

#### Scenario: 未安装时不崩
- **WHEN** `--executor skydive` 且本机无 `skydive` 可执行文件
- **THEN** 启动横幅正常显示 `[执行器] skydive`；执行任务时打印 `[skydive] 未找到可执行文件…` 并返回 127

#### Scenario: 换手零改语音层
- **WHEN** `--executor skydive --skydive-cmd "<python> fake_skydive.py run --text {text}"` 经文字座舱执行「电脑，帮我看下」
- **THEN** 闸门剥唤醒词后任务文本进 argv，JSON 动作/结果事件流式输出，`bridge.last_actions` 取最后 3 条动作并由工作记忆记录 `已记本轮（成功，动作 3 条）`
