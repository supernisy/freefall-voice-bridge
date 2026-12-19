# 提案：Skydive 升级执行器适配器（add-skydive-executor-adapter，v0.12.0）

## Why
当前执行器 freefall（开源平替 + 国产模型）本质是官方 Skydive 的降级版；官方/更强 computer-use agent
可用后，按 `decouple-executor-port` 的契约新增一个适配器即可换手。用户点名「skydive 升级适配器也一起做」。
本机当前没有 Skydive，因此适配器做成配置驱动的接入壳：装上或有可用 CLI 后只改配置。

## What Changes
- `executors.py` 新增并注册 `SkydiveExecutor`（`name=skydive`，能力 `stdout.events / jsonl.events /
  actions.digest / dry_run`）
  - 命令模板 `bridge.toml skydive_cmd` / `--skydive-cmd`（list 或字符串；`{text}` 占位，无占位追加
    `--text <任务>`，dry-run 追加 `--dry-run`）；默认 `skydive run --text {text}`
  - 事件解析 `parse_skydive_line`：JSONL（`type=action|cmd|step|tool` → 动作摘要；`result|done|final` → 结果；
    `error|failed` → 错误）与文本前缀行（`action:` / `result:` / `error:`）；其余行滚动打印；
    动作摘要保留最后 3 条写 `bridge.last_actions`
  - 环境透传 `SKYDIVE_API_KEY`（默认取规划 key）、`SKYDIVE_BASE_URL`（默认取 planner base_url）
  - 子进程挂 `bridge.proc` 供停止词刹车 kill；退出码原样返回；缺失可执行文件打印安装/配置指引并返回 127
- 文档/配置/openspec 同步；新增 `test_skydive_adapter.py`

## 验证口径
- `test_skydive_adapter.py` 44/44：注册与能力、模板字符串含空格路径、JSONL/文本事件解析、
  fake skydive 子进程 run（动作摘要保留最后 3 条、环境透传、dry-run）、缺失 127 指引、
  文字座舱 `--executor skydive` 端到端（工作记忆收到动作 3 条）

## Impact
- 受影响规格：`task-execution`（ADDED Skydive 升级适配器需求）
- 代码：`executors.py`、`voice_bridge.py`（`--skydive-cmd` + `skydive_cmd` 配置）、`bridge.toml`、`test_skydive_adapter.py`
- 默认执行器仍为 freefall，既有行为不变

## 不在本期
- 官方 Skydive 真实账号/协议细节适配（待可用版本拿到后按其 CLI/API 校准模板或事件解析）
- 执行中多步审批/确认闸门（以 Skydive 自身安全策略为准，适配器只透传输出）
