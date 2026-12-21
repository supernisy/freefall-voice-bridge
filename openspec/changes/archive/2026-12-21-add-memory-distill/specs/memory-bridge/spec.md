# memory-bridge 规格增量：任务完成改为入蒸馏队列（add-memory-distill）

## MODIFIED Requirements

### Requirement: 执行后落档
- MUST：本节条目为强制约束。
- 任务完成后不再立即写 L3 流水：`record_task` 只把 `{ts, task, ok, sec}` 追加进本地蒸馏队列（见 `memory-distill` 规格），
  长期库写入仅由 `mem_distill.distill(apply=True)` 的蒸馏产物完成（L1/L2 + 1 条 L3 批量摘要，author=distill）
- 蒸馏值文本清洗 `[]{}` 富格式字符（LMR frontmatter 硬约束）
- 队列/蒸馏任何异常或模型失败静默降级、队列保留，绝不卡主流程

#### Scenario: 落档被拒可诊断
- **WHEN** record 返回非零或队列写入异常
- **THEN** 打印失败原因，主流程不受影响；队列原样保留不丢记录

#### Scenario: 落档进队列而非长期库
- **WHEN** 任务完成且 `--mem auto`
- **THEN** 打印 `[记忆] 已入蒸馏队列（待蒸馏 N 条…）`，座舱库不新增逐任务 L3 条目

#### Scenario: 蒸馏后写入座舱库
- **WHEN** 队列达到批量阈值或会话结束执行蒸馏
- **THEN** 蒸馏出的稳定偏好/场景技能以 author=distill 写入座舱库，并附 1 条 `语音会话摘要` L3

### Requirement: 座舱库自包含（管家层 + 背景底库）
- MUST：本节条目为强制约束。
- 座舱库 `~/.letme-remember/data-cabin` 是语音桥唯一读写库（本机独立维护），分层依据 = 条目 author 前缀：
  - 管家层（author 不以 `import:` 开头）：L1 偏好画像 semantic（口述「记住…」author=user-direct；蒸馏 author=distill）/
    L2 场景技能 procedural（蒸馏 author=distill）/ L3 经历 episodic（蒸馏批量摘要 author=distill；历史逐任务流水 author=voice-bridge 可 prune-l3 清理）
  - 背景底库（author 以 `import:` 开头）：L4 背景知识 = 从个人库不蒸馏原样复制的一份（`seed_cabin.py` 幂等/可重跑）
- 个人库 `~/.letme-remember/data`（人的记忆）：原样保留、独立维护，语音桥不再读取（无 7867 语义服务依赖、无个人库直读）
- 座舱库缺失自动 `mem.py init --no-sample` 初始化，失败静默降级不阻断主流程

#### Scenario: 落档进座舱库
- **WHEN** 语音任务完成并触发蒸馏
- **THEN** 座舱库新增 author=distill 的 L1 偏好/L2 场景条目与 1 条 L3 摘要，个人库文件数不增加

#### Scenario: 蒸馏产物进座舱库
- **WHEN** 语音任务完成并触发蒸馏
- **THEN** 座舱库新增 author=distill 的偏好/场景条目与 1 条 L3 摘要，个人库文件数不增加
