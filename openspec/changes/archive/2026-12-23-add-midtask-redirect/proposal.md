# 提案：执行中真改口（P0-3）（add-midtask-redirect）

## Why
现在执行中说「不对，换成圆角」只会停掉当前任务、把新话排队——相当于重新开一单，前面做到一半的屏幕状态丢了；SkyDive 的体感是**随时改方向、它接着做到一半的活往下改**。

## What Changes
- `command_mailbox.py`：改口（Steer）条目新增 `redirect` 语义字段与 `amend(orig_task, steer_text)` 纯函数：把「原任务 + 主人改口」拼成续做指令（模板：`原任务：{orig}。主人改口：{steer}。请在当前屏幕状态基础上继续，只做改口后的要求，不要重头再来。`），保留可追溯的 `base_task`；
- `voice_bridge.py`：`_mailbox_accept` 的改口分支与 `_kick_mailbox` 串起来 → 停当前任务（`stop_task`）→ 不丢 `last_task_text` → 续做任务注入 `[会话上下文]`/`[当前环境]` 照旧；trace 标 `改口续做`；打印 `[改口] 承接「原任务」→ 新要求`；
- 防循环：同一任务连续改口 ≤3 次，超过退化为普通排队；空原任务时按普通改口；
- 测试：邮箱 amend 纯函数、端到端假通道（任务执行中注入改口句 → 停旧任务 → 新任务文本含原任务+改口要求 → 落档一次）、关掉 mailbox 旧行为不变。
