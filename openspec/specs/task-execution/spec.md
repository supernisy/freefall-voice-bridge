# task-execution Specification（任务执行）

## Purpose
把闸门放行的指令交给 freefall 执行：参数固定、过程逐行流式实时可见、结束由 planner 自主判断，长任务不假死不腰斩。

## Requirements

### Requirement: 执行参数
- MUST：本节条目为强制约束。
- provider = `openai-compatible:qwen3.8-flash`（视觉+toolcall，~2s/轮），decider = local（零 token）
- LIVE 必须 `--live --yes-live --no-confirm`；DRY 走 `--dry-run --no-tap`
- `--max-turns 8` 兜底（Steam 级长任务 3 轮会被腰斩；planner 判 done 提前退出）

#### Scenario: 简单任务不兜底
- **WHEN** 「打开计算器并算 2×3」planner 第 2 轮判 done
- **THEN** 提前退出，不耗满 8 轮

### Requirement: 流式展示
- MUST：本节条目为强制约束。
- 子进程 Popen 逐行流式输出（禁 capture_output 憋日志），剥 ANSI，只显示 task/cmd/turn/result/error 关键行
- 显示任务耗时与退出码

#### Scenario: 长任务不假死
- **WHEN** 执行 4 轮以上的长任务
- **THEN** 每轮 cmd/turn 实时滚出，用户能看到进度

### Requirement: 触发命令协议
- MUST：本节条目为强制约束。
- 执行命令、环境变量注入（key 从 `TOKEN_PLAN_API_KEY`）、cwd 指向 src-freefall
- 执行前清空音频队列，防跨任务串音

#### Scenario: 停止词刹车
- **WHEN** 任务执行中命中停止词
- **THEN** 子进程被 kill，音频队列清空后回到聆听状态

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
