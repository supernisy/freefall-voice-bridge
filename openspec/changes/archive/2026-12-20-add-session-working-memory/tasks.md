# 任务清单：add-session-working-memory

## 1. 实现
- [x] 1.1 新增 `session_memory.py`：`WorkingMemory(max_turns=5, ttl_sec=300)`——进程内内存环，`add(text, ok, elapsed, actions, now)`、`recent(now)`、`build_context(now, budget=600)`、`clear()`；话语压单行≤60 字符、动作≤3 条/条≤60 字符、相对时间标注（秒/分钟/小时前）、最新在前（上一句/再上一句/更早）、UTF-8 字节严格 ≤600B、TTL 过期丢弃、异常静默
- [x] 1.2 `executors.py`：契约新增可选 `bridge.last_actions`；`FreefallExecutor` 从 `cmd x.y` 行提取动作摘要（过滤 done/say，最多 3 条）写 `bridge.last_actions`，声明能力 `actions.digest`
- [x] 1.3 `voice_bridge.py`：`Bridge.__init__` 建 `WorkingMemory`；`_run_task` 执行前拼 `[会话上下文]` + `[相关记忆]` + `[本次任务]`，打印携带摘要；执行后（finally）记本轮（成败+耗时+动作摘要）；口述记住/未唤醒不记
- [x] 1.4 配置：`--workmem on|off`（默认 on）、`--workmem-turns`（1~12 钳制）、`--workmem-ttl`（≥5s 钳制）；`bridge.toml` 新增 `workmem/workmem_turns/workmem_ttl_sec`；CLI > toml > 默认；横幅 `[工作记忆]` 状态

## 2. 验证
- [x] 2.1 `test_session_memory.py` 56/56：纯模块（轮数上限/TTL/预算/标签/净化/动作摘要）、`parse_action`、配置优先级与钳制、Bridge 注入与记录（成败/组合 LMR 三段顺序/关闭开关）、文字座舱子进程端到端
- [x] 2.2 端到端实跑（文字座舱 + 真 planner `--dry-run`，临时库）：第 1 轮「打开计算器窗口」→ 第 2 轮「把它再放大一点」命中 `[工作记忆] 携带 1 轮会话上下文（上一句：打开计算器窗口）`，planner 规划 `press win+up` → 「已通过 Win+Up 快捷键将计算器窗口最大化」
- [x] 2.3 回归：`test_text_mode.py` 25/25、`test_memory_policy.py` 39/39、`test_executor.py` 14/14、`test_config_wake.py` 32/32、`test_kws_gate.py` 30/30、`test_roi.py` 21/21
- [x] 2.4 文档同步：README / 怎么玩 / CHANGELOG / STATUS / openspec 校验归档
