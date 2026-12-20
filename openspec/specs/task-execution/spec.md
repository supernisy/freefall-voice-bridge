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

### Requirement: ROI 裁剪送视觉
- MUST：本节条目为强制约束。
- planner 上轮输出 inspect 区域时，本轮截图裁 ROI 送模型（与全屏基线同像素密度、长边封顶 1280 不放大）+ 320 宽全屏缩略图兜底（user 文本说明图序与坐标空间）
- ROI 以虚拟子显示区域接入（帧几何改为 inspect 子区域），命令坐标/点击映射原生按 ROI 坐标工作；ROI 内 inspect 可嵌套；inspect 区域面积占全屏 > 60% 或过小不启用
- 连续 2 轮未命中（本轮无动作 / 重复动作被跳过 / 回复找不到目标）自动回退全屏；`--roi off` 关闭（`bridge.toml roi`）
- 默认开关以实测结论为准（token 降幅与成功率双达标才默认开启）：实测图像 token -66.2%（ROI 600x400+缩略图，全屏≈882→298）、5 轮任务总输入 -14.6%、成功率 5/5 不变 → 默认开启

#### Scenario: 长任务省 token
- **WHEN** 8 轮长任务且 planner 持续框定工作区域
- **THEN** 每轮视觉输入为 ROI+缩略图，token 显著低于全屏基线且任务成功

#### Scenario: 未命中自动回退
- **WHEN** ROI 视图下 planner 连续 2 轮未产出有效动作（找不到目标/空转/重复被跳过）
- **THEN** 自动回退全屏，下一轮按 1280 长边截图继续任务

#### Scenario: 关闭开关
- **WHEN** 启动参数 `--roi off` 或 `bridge.toml roi = "off"`
- **THEN** 每轮全屏截图送视觉（与旧版一致），仅打印用量基线日志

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
