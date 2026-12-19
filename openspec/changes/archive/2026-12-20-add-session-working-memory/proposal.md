# 提案：语音会话工作记忆（add-session-working-memory，v0.10.0）

## Why
车机记忆的灵魂是「刚才那几句话」的短期指代上下文：用户说完「打开计算器窗口」，
下一句说「把它再放大一点」「换一个」「刚才那个」「关掉它」时，当前实现每句都是独立任务，
这些指代句到了 planner 那里没有锚点（截图里也看不出上一句让它做了什么）。
座舱长期记忆（cabin_memory / LMR）管偏好、场景、经历，不负责这一类会话内短期上下文。

## What Changes
- 新增 `session_memory.py`：进程内 `WorkingMemory`（仅本机内存、不落盘、不跨会话）
  - 保留最近 N 轮（默认 **5** 轮，1~12）、每轮 TTL 过期即丢（默认 **300s**）
  - 每轮记：用户话语（压单行≤60 字符）+ 成功/失败 + 耗时 + 动作摘要（可选≤3 条、单条≤60 字符）
  - `build_context()` 生成 `[会话上下文]` 段（最新一轮在前：上一句 / 再上一句 / 更早，带相对时间与成败），
    UTF-8 总字节严格 **≤600B**，任何异常静默降级为空
- `voice_bridge.py`：
  - 执行前注入：`[会话上下文]` → `[相关记忆]` → `[本次任务]`（三段按需拼接，无则保持原样）
  - 执行后记录本轮（成功/失败都记）；口述「记住…」/未唤醒/刹车等未执行的不记；guest 不执行不记
  - 打印 `[工作记忆] 开：最近 N 轮 / 有效期 Ts / ≤600B…`、`[工作记忆] 携带 N 轮会话上下文（上一句：…）`、
    `[工作记忆] 已记本轮（成功/失败，动作 N 条）`
  - 配置：`--workmem on|off`（默认 on）、`--workmem-turns`、`--workmem-ttl`；`bridge.toml` 加
    `workmem = "on"` / `workmem_turns = 5` / `workmem_ttl_sec = 300`；优先级 CLI > toml > 默认
  - **独立于 `--mem`**：`--mem off` 关长期记忆时短期上下文照常；`--workmem off` 单独关短期上下文
- `executors.py`：契约增加可选输出 `bridge.last_actions`（动作摘要，list[str]，≤3 条）；
  `FreefallExecutor` 从 `cmd x.y <动作>` 事件提取（过滤 done/say）并声明能力 `actions.digest`；
  不提供动作摘要的适配器仍可用（只记文本）
- 语音模式与 `--text` 文字座舱共用同一条 `_run_task`，文字模式可直接验收指代上下文

## 验证口径
- `test_session_memory.py` 单测 + 文字座舱子进程端到端
- 真实 planner dry-run 文字座舱两轮：「打开计算器窗口」→「把它再放大一点」：
  第二轮带 `[会话上下文]（上一句：打开计算器窗口）`，planner 规划 `press win+up` →
  `已通过 Win+Up 快捷键将计算器窗口最大化`

## Impact
- 受影响规格：新增能力 `session-memory`（ADDED 会话工作记忆需求）
- 代码：新增 `session_memory.py`、`test_session_memory.py`；改 `voice_bridge.py`、`executors.py`、`bridge.toml`
- 回归：既有 39/25/14/32/30/21 单测与 `regress_wav.py`

## 不在本期
- 跨进程/重启持久化会话（短期的就是进程内会话，重启即清空；长期归座舱 LMR）
- LMR 召回查询拼接指代上下文（当前只注入 planner；若后续召回需要再立项）
- 多会话并发隔离（单进程单用户语音座舱）
