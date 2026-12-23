# midtask-redirect Specification

## Purpose
任务执行中主人改口（「不对，改成圆形」）时，刹停旧任务并把「原任务 + 主人改口」拼成续做指令交给执行器，在当前屏幕状态基础上继续，而不是从零重新开一单；同时防止连续改口死循环（>3 次降级为普通排队）。

## Requirements

### Requirement: 执行中改口续做（command_mailbox.py + voice_bridge.py）
- MUST：本节条目为强制约束。
  - `command_mailbox.py` 新增纯函数 `amend(base_task, steer_text, max_len=400) -> str`：base 为空返回 steer 原文；否则返回「原任务：…。主人改口：…。请在当前屏幕状态基础上继续，只做改口后的要求，不要重头再来。」（超长截断原文尾部）。
  - `voice_bridge.py`：维护 `Bridge.last_task_text`（每轮任务开始时写）；改口分支 `stop_task` 后把 `amend(last_task_text, steer_text)` 作为新任务执行；每任务连续改口计数 >3 时退化为原排队行为；trace note 含 `改口续做`。
  - `--mailbox off` 时旧行为不变；`--fake-busy`/`--dry-run` 照常可走。

#### Scenario: 改口续做带原任务上下文
- **WHEN** 上一任务 `帮我画一个正方形` 执行中，主人说 `不对，改成圆形`
- **THEN** 旧任务被刹停，新任务文本含「原任务：帮我画一个正方形」与「主人改口：不对，改成圆形」，并带「在当前屏幕状态基础上继续」

#### Scenario: 改口过多降级
- **WHEN** 同一任务连续改口 4 次
- **THEN** 第 4 次起按普通排队处理（不再拼原任务），trace 标 `改口降级`

#### Scenario: 无原任务退化为普通改口
- **WHEN** 首次任务前或刚完成时说改口句
- **THEN** 新任务文本 = 原话（去改口词），行为同 v0.29.0
