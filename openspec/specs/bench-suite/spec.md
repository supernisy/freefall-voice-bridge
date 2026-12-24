# bench-suite Specification

## Purpose
换发动机基准评测（`bench_engine.py`）：固定 7 个本机可本地判定的短任务 + 计时（总耗时/首动作/轮数）+ 本地断言（窗口/进程/文件/可见窗口）+ `runs/bench_<ts>.json` 与 markdown 对照表，支持 `--engine`/`--compare`/`--only`/`--timeout`/`--dry-run`/`--json`。

## Requirements

### Requirement: 发动机基准评测（bench_engine.py）
- MUST：本节条目为强制约束。
  - 新增 `bench_engine.py`：`BENCH_TASKS`（≥6 个，每项含 id/描述/超时/check(bridge)->bool）；`run_one(task, engine)` 调用对应档位执行器并计 `total_sec / first_action_sec / turns / ok`；`run_bench(engine, ids, timeout)` 返回结果列表并写 `runs/bench_<ts>.json`；`format_table(results)` 输出 markdown 对照表。
  - check 只能用本地可验证判据（窗口存在/标题含子串/文件存在/进程存在），不依赖模型输出；副作用尽量幂等（结束恢复音量等）。
  - 测试注入假 executor 与假 check，不启动真桌面。

#### Scenario: 配对引擎出对照表
- **WHEN** `--compare freefall,freefall-max --only calc`
- **THEN** 输出 markdown 表含两档的 总耗时/首动作/轮数/成功，且 `runs/bench_*.json` 落盘

#### Scenario: 失败任务不中断整轮
- **WHEN** 某任务超时/check 为假
- **THEN** 该项 ok=False 并记录原因，其余任务继续

#### Scenario: 对照可复现
- **WHEN** 同一引擎连跑两次同一任务
- **THEN** 结果 JSON 结构一致、字段齐全（耗时允许波动）
