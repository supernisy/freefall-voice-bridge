# memory-auto-sync 规格增量：记忆定期自动同步（默认安全、可审计、仅纯新增自动）

## ADDED Requirements

### Requirement: 调度配置与默认安全
- MUST：本节条目为强制约束。
- `mem_sync.py` 从 `sync.toml`（或 `bridge.toml` 的 `[sync]`）读取：`interval_min`（正整数，默认 30）、`directions`（`p2c` / `c2p` / `both`，默认 `both`）、`auto_apply`（`off` 默认 | `add-only`）；命令行显式参数优先于配置文件优先于默认
- `auto_apply = "off"` 时调度只生成各方向计划与审计记录，**不写任何库文件**
- `auto_apply = "add-only"` 时只执行计划中动作为 `add` 的条目；`update`、`outdated`、`conflict`、`--force` 永不自动执行
- 配置值非法（interval ≤0、未知方向/模式）时启动前报错退出码 2，不做任何写入

#### Scenario: 默认配置不写盘
- **WHEN** 用默认配置运行 `mem_sync.py once`
- **THEN** 输出两方向差异计数与 `[dry-run]` 提示，目标库 store 文件与运行前一致

#### Scenario: add-only 不碰更新与冲突
- **WHEN** `auto_apply = "add-only"`，计划中同时存在 add、outdated、conflict
- **THEN** 只有 add 条目写入；outdated 与 conflict 原样保留并在审计/输出中列出

### Requirement: 审计与可观测
- MUST：本节条目为强制约束。
- 每个周期向 `<data-dir>/sync/audit.jsonl` 追加一条 JSON 记录：`ts`、`direction`、`counts`（add/update/outdated/conflict/...）、`applied`（是否写盘）、`written`（写入条数/文件名列表）、`error`（无错误为空）
- `mem_sync.py status` 与 `mem_sync.py once --json` 输出机器可读 JSON（含最近一次审计摘要与当前差异计数）
- 无变更（所有方向 add=0 且 update=0）时 `add-only` 不写盘、不建备份
- 存在冲突 / 待刷新 / 写入失败时终端必须有显眼提示；写入失败时审计记录 `error`，该周期不落盘任何条目

#### Scenario: 重复周期零写入
- **WHEN** 两库已对齐后再次运行 `mem_sync.py once`（`add-only`）
- **THEN** `written` 为空、未创建新的备份目录、审计追加一条 counts 全为零的记录

#### Scenario: 写入失败可追溯
- **WHEN** `apply_plan` 返回错误（如备份失败）
- **THEN** 周期退出码非 0、审计行 `error` 非空且 `written` 为空

### Requirement: 锁与互斥
- MUST：本节条目为强制约束。
- 调度写盘前须获取 `<data-dir>/sync/.lock` 文件锁；获取失败（已有实例或手工 `mem_carry.py --apply` 在跑）时本次周期跳过写盘并记录原因
- 手工 `mem_carry.py --apply` 实现阶段须复用同一把锁，保证同一时刻只有一个写入者
- 进程异常退出后残留锁不得永久阻塞后续周期（过期/可回收策略在实现阶段定义并测试）

#### Scenario: 并发第二实例不写入
- **WHEN** 锁已被另一实例持有，此时启动第二个 `mem_sync.py once`
- **THEN** 第二个实例立即跳过写盘并写入审计（或打印）跳过原因，不修改 store

### Requirement: 定时调度方式
- MUST：本节条目为强制约束。
- 提供 `mem_sync.py run`（按 `interval_min` 循环执行 `once`）与一次执行 `mem_sync.py once`；Windows 下可用 `schtasks` 定时调用 `once`
- 退出码：0 成功（含无变更）、1 执行/写盘失败、2 配置或参数错误

#### Scenario: 单次执行供计划任务调用
- **WHEN** `schtasks` 触发 `mem_sync.py once`
- **THEN** 进程退出并返回约定退出码，审计目录留下当次记录

## 不在本期规格
- 实时同步（文件系统事件 / LMR 写入钩子）与自动 update / 冲突仲裁：需另立提案，若未来开放自动覆盖必须显式声明破坏性变更并补测试
