# confirm-gate Specification

## Purpose
敏感操作确认闸（`confirm_gate.py` + `voice_bridge.py` + `executors.py`）：`--confirm on` 时任务文本、执行器动作或关闭未保存窗口命中敏感规则 → 暂停并播报确认句，说「确认」继续、说「取消」或超时自动取消；确认期间语音只收确认词，其它话吞掉不执行。默认 off 零改动。

## Requirements

### Requirement: 敏感操作确认闸（confirm_gate.py + executors.py + voice_bridge.py）
- MUST：本节条目为强制约束。
  - 新增 `confirm_gate.py`：`DANGER_KEYWORDS`（删除/清空/格式化/发送/提交/支付/转账/关机/重启/卸载/退出登录等）、`is_sensitive(task_text, action=None) -> (bool, reason)`、`match_confirm(text) -> 'yes'|'no'|None`（确认词：确认/继续/好的/可以/执行/取消/算了/不要）。
  - `voice_bridge`：`--confirm on|off`（默认 off）、`--confirm-timeout`（默认 8.0s）；命中 `is_sensitive` 时暂停执行器并等待确认/拒绝/超时；结果写 trace `确认闸`。
  - 确认期间听到的非确认词不执行（吞掉/排队），避免未确认就动手。

#### Scenario: 命中敏感需确认
- **WHEN** `--confirm on`，任务文本含「删除」且动作是输入/点击
- **THEN** 执行器暂停，播报确认句；主人说「确认」后继续；说「取消」或 8s 无回应则终止并提示已取消

#### Scenario: 普通任务不打扰
- **WHEN** `--confirm on`，任务「打开记事本」
- **THEN** 不暂停、不额外播报，流程同 v0.29.0

#### Scenario: 默认关闭
- **WHEN** 不传 `--confirm` 且 toml 未开
- **THEN** 行为与 v0.29.0 完全一致
