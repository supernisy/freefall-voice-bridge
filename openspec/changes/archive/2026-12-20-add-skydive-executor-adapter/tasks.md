# 任务清单：add-skydive-executor-adapter

## 1. 实现
- [x] 1.1 `executors.py` 注册 `SkydiveExecutor`（name=skydive；能力 stdout.events/jsonl.events/actions.digest/dry_run）
- [x] 1.2 命令模板：`skydive_cmd`（list/字符串，`{text}` 占位，无占位追加 `--text`，dry-run 追加 `--dry-run`），默认 `skydive run --text {text}`；可执行文件探测 `resolve_executable`
- [x] 1.3 事件解析 `parse_skydive_line`（JSONL 动作/结果/错误 + 文本前缀行），动作摘要写 `bridge.last_actions`（≤3 条）；环境透传 `SKYDIVE_API_KEY/SKYDIVE_BASE_URL`；`bridge.proc` 挂子进程供刹车
- [x] 1.4 未安装安全降级：打印安装/配置指引返回 127，不崩、不污染状态
- [x] 1.5 配置：`--skydive-cmd` / `bridge.toml skydive_cmd`（CLI > toml > 默认）

## 2. 验证
- [x] 2.1 `test_skydive_adapter.py` 44/44（模板/解析/缺失/环境/fake 子进程/文字座舱端到端）
- [x] 2.2 回归：既有单测与 `regress_wav.py` 全过；默认 freefall 行为不变
- [x] 2.3 文档：README / 怎么玩 / CHANGELOG / STATUS / bridge.toml 同步
