# harness-orchestration Specification

## Purpose
语音/文字座舱的 Harness 编排层：把「耳朵→闸门→声纹→记忆→执行→播报→落档」组织为带分段耗时/状态/备注的统一轨迹（每轮 `[编排]` + 会话 `[编排汇总]` + 可选 JSONL trace），提供可插拔播报出口，并用 `eval_harness.py` 对文字座舱场景做离线编排评测；只做观测与编排，不改任何业务判定。

## Requirements

### Requirement: 分段编排与耗时打点
- MUST：本节条目为强制约束。
- 每句话（语音或文字）经统一编排上下文 `TurnTrace` 流过固定阶段：`ear(耳朵) → gate(闸门) → voiceprint(声纹) → memory(记忆) → hand(执行) → broadcast(播报) → persist(落档)`；未发生的阶段不出现，整句被闸门丢弃时只应有 `gate`
- 每段记录耗时 `ms`、状态（`ok`/`skip`/`drop`/`blocked`/`error`）与简短备注；异常阶段状态为 `error` 且不吞异常
- 每轮结束打印一行 `[编排] #N 来源 总=…ms | 阶段=…ms … → 结果`；会话结束打印 `[编排汇总] N 轮（结果分布）| 总 avg/p95 | 各阶段 ×次数 avg/p95 ms`
- `ear` 段在音频模式下为「句首（`speech_started`/首个 delta）→ 收句 fire」实测耗时；文字模式无 `ear` 段
- 编排不得改变既有业务判定（闸门/唤醒挂起拼接/层2 判定/刹车/声纹/记忆召回/执行器/落档）与既有打印口径

#### Scenario: 文字座舱一轮任务
- **WHEN** `--text "电脑，打开记事本" --fake-busy 1 --trace-file out.jsonl`
- **THEN** stdout 出现 `[编排] #1 文字 … → 任务成功`、`[播报] 任务完成…` 与 `[编排汇总] 1 轮`；`out.jsonl` 一行记录含 `gate/memory/hand/broadcast/persist` 各段 `ms/status/note`，`outcome="任务成功"`

#### Scenario: 未唤醒丢弃
- **WHEN** `--text "打开记事本" --fake-busy 1`（默认唤醒门）
- **THEN** 该轮 trace 仅有 `gate` 段（`status="drop"`），`outcome` 为「丢弃·未唤醒」，不出现 `hand`/`broadcast`，不执行不落档

#### Scenario: 口述记住
- **WHEN** `--text "电脑，记住，以后下载都放D盘" --mem auto`
- **THEN** trace 含 `gate/memory/broadcast`（无 `hand`），`broadcast.note` 含「记住啦」，`outcome="已记住偏好"`，座舱库落 1 条 L1

### Requirement: 会话汇总与 JSONL trace
- MUST：本节条目为强制约束。
- 会话级汇总统计每阶段出现轮数、avg、p95、max（毫秒）；无有效轮次不打印汇总
- 可选 JSONL trace：每轮一行，字段至少含 `ts/turn/text/src/outcome/total_ms/stages[]`（每段 `name/label/ms/status/note`）；文本压单行截断 ≤80 字符
- trace 路径：`--trace-file` 显式指定优先；否则默认 `--log-dir` 下 `traces.jsonl`（`--no-log` 时不写）；写失败静默降级不阻断主流程

#### Scenario: JSONL 落盘与事务
- **WHEN** 文字座舱连续处理 2 行输入并传入 `--trace-file t.jsonl`
- **THEN** 文件为 2 行合法 JSON，顺序对应两轮；每行 `stages` 为数组且字段齐全

### Requirement: 可插拔播报出口
- MUST：本节条目为强制约束。
- 播报出口经 `get_announcer(name)` 获取：`console`（默认）打印 `[播报] …` 并返回播报文本；`off` 静默返回空串；未知名称回退 `console`
- 播报时机：任务结束（`任务完成（耗时…，动作 N 条）` / `任务失败（退出码…）`）、口述记住（`记住啦：…` / `没记住：…`）、刹车命中（`已停止任务`，仅确有任务被终止时）
- 播报作为 `broadcast` 阶段计时；`--announce off` 时该段 `status="skip"`、无 `[播报]` 输出

#### Scenario: 关闭播报
- **WHEN** `--announce off` 执行一轮任务
- **THEN** stdout 无 `[播报]`；trace 中 `broadcast.status="skip"`

### Requirement: 配置与开关
- MUST：本节条目为强制约束。
- `--harness on|off`（默认 on）、`--announce console|off`（默认 console）、`--trace-file PATH`；`bridge.toml` 同名键 `harness`/`announce`/`trace_file`；优先级 命令行 > toml > 默认；未知值落回默认
- `--harness off`：不打印 `[编排]`/`[编排汇总]`、不写 trace 文件、不统计（播报仍按 `--announce` 生效）
- `--harness on` 只增加编排行，不改变其他既有输出契约

#### Scenario: 关闭编排
- **WHEN** `--text "电脑，打开记事本" --fake-busy 1 --harness off --trace-file x.jsonl`
- **THEN** stdout 无 `[编排]` 与 `[编排汇总]`，`x.jsonl` 不生成；任务照常执行

### Requirement: 离线编排评测（eval_harness.py）
- MUST：本节条目为强制约束。
- `python eval_harness.py` 内置文字模式用例，使用隔离座舱库（临时目录）与 `--fake-busy`，不碰真实库/麦克风/网络，读每步 trace JSONL 断言结果、阶段、关键输出与耗时上限
- 用例至少覆盖：未唤醒丢弃、两轮指代（跟进窗口 + 工作记忆注入）、口述记住→召回、关闭编排与播报
- 输出每个用例的 PASS/FAIL、墙钟耗时与阶段耗时表，末尾打印 `N/M 通过`；任一失败非零退出；支持 `--case NAME` 过滤与 `--json PATH` 导出报告

#### Scenario: 全量评测通过
- **WHEN** `python eval_harness.py`
- **THEN** 4/4 通过、退出码 0，报告含每用例 checks 明细与聚合阶段耗时
