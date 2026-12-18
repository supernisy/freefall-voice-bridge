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
