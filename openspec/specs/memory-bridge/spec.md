# memory-bridge Specification（本地记忆接口，默认关闭）

## Purpose
给执行层挂本地语义记忆（letme-remember）：执行前召回注入、执行后自动落档；默认关闭，等记忆来源口径定案后再开放。

## Requirements
### Requirement: 召回注入
- MUST：本节条目为强制约束。
- 任务执行前查 LMR 常驻服务（127.0.0.1:7867，TCP 一行 JSON `{"op":"recall"}`），命中 top `MEM_LIMIT`(3) 条、按 boost 排序、字节预算 `MEM_BUDGET`(1024) 截断
- 注入格式 `[相关记忆]\n…\n\n[本次任务] <指令>`
- 服务离线自动后台拉起；不可用时降级 `mem.py inject` 关键词兜底；再失败静默无记忆，绝不卡主流程

#### Scenario: 闭环召回
- **WHEN** 任务 A 落档后，后续指令「计算器 算数」触发召回
- **THEN** A 的摘要出现在注入文本里且排位靠前

### Requirement: 执行后落档
- MUST：本节条目为强制约束。
- 任务完成写一条 episodic 候选记忆（author=voice-bridge，name=voicebridge-<unix 时间戳>）
- 文本禁用 `[]{}` 富格式字符（LMR frontmatter 硬约束），时间用中文格式

#### Scenario: 落档被拒可诊断
- **WHEN** record 返回非零
- **THEN** 打印 stderr 前 120 字符，主流程不受影响

### Requirement: 默认关闭
- MUST：本节条目为强制约束。
- 不加 `--mem` 时零 LMR 调用、零子进程

#### Scenario: 默认启动
- **WHEN** 不带 `--mem` 启动语音桥
- **THEN** 启动横幅显示「[记忆] 已关闭」，执行路径无任何记忆调用
