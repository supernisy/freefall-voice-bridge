# 提案：记忆自动同步（add-memory-auto-sync，立项 · 未实现）

## Why
v0.17.0 的 `mem_carry.py` 已经把「座舱 ↔ 个人记忆」的人工显式搬运做成了
**计划与执行分离、幂等、写前备份、冲突不覆盖、`--json` 机器可读**的内核，
并在 2026-12-21 完成了首轮手工搬运（个人库 782 条 / 座舱库 782 条对齐）。

用户 2026-12-21 明确长期目标：「把电脑变成智能座舱，同时也是我的个人管家，能记住我平时在
电脑上的一些操作，能跟我交互」；调试期先隔离、手动搬运防污染，**之后要演进成定期同步，
甚至实时同步**。现在每次都要人记忆去跑两条命令，无法持续；需要一个不打扰人、可审计、
默认安全的调度层，复用 `mem_carry.py` 的搬运内核，而不是重写一份同步逻辑。

## What Changes（规划，本期只立项不开发）
- 新增调度层 `mem_sync.py`（独立进程，不改语音桥运行期行为；搬运内核仍用 `mem_carry.py`）：
  - 配置：`sync.toml`（或 `bridge.toml` 的 `[sync]`）：`interval_min`（默认 30）、
    `directions`（p2c / c2p / both）、`auto_apply`（`off` 默认 | `add-only`）、
    可选过滤（`--type` 等白名单）与静默时段
  - 周期执行 `once`（单轮：两方向 `build_plan` → 审计日志 → 视 `auto_apply` 决定是否落盘）；
    `run`（后台循环 / 可交给 Windows 计划任务 `schtasks`）
  - **默认安全边界**：`auto_apply = "off"` 时只生成差异报告与审计日志，不写盘；
    `auto_apply = "add-only"` 时**只执行计划中的 `add`（纯新增）**——`update` / `--force` /
    任何 `conflict` 永远留给人工，不静默改动或覆盖已有条目
  - 互斥与可靠性：文件锁（`<data-dir>/sync/.lock`，与手工 `mem_carry.py --apply` 共用），
    同一时刻只允许一个写入者；写盘沿用 `mem_carry.apply_plan` 的写前全量备份 + `mem.py rebuild`；
    失败不写、记录错误并可下轮重试；幂等（重复周期无新增时 0 写入、不建备份）
  - 审计：`<data-dir>/sync/audit.jsonl` 每周期追加一条（时间、方向、counts、是否落盘、
    写了几条、错误），`status` / `once --json` 可查；冲突与待刷新条数在日志中显式列出
  - 提醒：检测到冲突 / 待刷新 / 写入失败时在终端高亮（可选桌面通知留接口）
- 阶段划分（供后续实现）：
  - Phase A（本期提案覆盖）：定期 `once` / `run` + 审计 + 锁 + add-only 自动新增
  - Phase B：定时任务安装脚本（`schtasks`）+ 通知出口 + 状态查询
  - Phase C（另开提案）：实时同步（LMR 写入事件 / 文件 watcher 增量搬运）与冲突仲裁规则
- 新增 `test_memory_auto_sync.py`：临时两库 + 假时钟，不碰真实 `~/.letme-remember`
- 文档：README / 怎么玩 / CHANGELOG / STATUS / bridge.toml 注释同步；`assets` 无

## 验证口径（实现阶段）
- 单测：默认 `auto_apply=off` 一个字节不写；`add-only` 只写 add，不写 update、不碰 conflict；
  审计日志逐条正确、无变更不建备份、不重复写入；锁互斥（并发第二个实例直接退出不写）；
  写失败不落盘且审计记录 error；幂等；
- 真实库只读冒烟：`once`（默认 off）只打印计划与计数；
- 回归：`openspec validate --all --strict`；既有 `test_memory_carry.py` 82/82 不受影响

## Impact
- 代码（实现阶段）：新增 `mem_sync.py`、`test_memory_auto_sync.py`、`sync.toml` 示例；
  `mem_carry.py` 仅新增可选文件锁参数（向后兼容，不改默认行为）；语音桥不改
- 规格：新增能力 `memory-auto-sync`
- 数据：`auto_apply` 默认 off；仅在显式配置 `add-only` 时自动新增条目；真实库仍保持可手工搬运

## 不在本期
- 实时同步（Phase C，另开提案）
- 自动 update / 覆盖 / 冲突仲裁（永远留给人工或另立规则）
- 本次实现（本提案只是正式立项，tasks 全部未勾选，待排期开发）
