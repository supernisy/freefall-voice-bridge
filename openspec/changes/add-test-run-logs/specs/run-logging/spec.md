# run-logging 规格增量：测试过程日志留存

## ADDED Requirements

### Requirement: 会话日志自动留存
- MUST：本节条目为强制约束。
- 每次语音桥会话自动创建日志文件（logs/run-<时间戳>.log），stdout 关键输出 tee 双写落盘
- 日志覆盖完整决策链：闸门判定（原文与原因）、ASR 转写、VAD 统计、freefall 轮次与结果、任务耗时/退出码、刹车事件、层 2 语义判定
- 日志目录不进仓库（.gitignore）；默认保留最近 100 个自动清理；`--log-dir` / `--no-log` 可调
- 日志写入失败静默降级，绝不影响主流程

#### Scenario: 事后调试回放
- **WHEN** 一次实测后出现误执行/漏刹车
- **THEN** 打开当次日志可完整回放每句话的判定原因与执行过程
