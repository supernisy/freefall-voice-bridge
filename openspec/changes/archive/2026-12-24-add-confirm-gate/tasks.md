# 任务：add-confirm-gate（敏感操作确认闸（P2-2））

## 1. 确认规则内核
- [x] 1.1 `confirm_gate.py`：`is_sensitive(task_text, action, window_title)` / `match_confirm(text)` / `confirm_prompt(...)` 纯函数 + 单测（`test_confirm_gate.py` 157 项）
- [x] 1.2 可配词表/动作集：`configure(extra_keywords=…, yes_words=…, no_words=…)` / `reset()` + `--confirm-keywords` / `--confirm-words` / `bridge.toml confirm_*`

## 2. 执行器接入
- [x] 2.1 `FreefallExecutor.run` / `SkydiveExecutor.run` / `PulseExecutor`（`_ConfirmActor`）：命中敏感 → 可挂起执行器子进程等确认；拒绝/超时 → 杀子进程 + 退出码 130（freefall/skydive）或 `ok=False reason=确认闸已取消`（pulse）
- [x] 2.2 `--confirm on|off`（默认 off）/ `--confirm-timeout`（默认 8.0s，非法值回退）/ `--confirm-keywords` / `--confirm-words` + `[配置]`/`[确认闸]` 横幅
- [x] 2.3 确认期间语音通道只收确认词：`on_sentence` 命中 `_confirm_pending` 只认确认/取消词（可带唤醒词），其余吞掉打印忽略；`fire` 绕过 tainted 过滤送达确认词

## 3. 验证文档
- [x] 3.1 假执行器端到端：通过/拒绝/超时三路径 + trace `confirm` 段与 `确认通过/确认取消/确认超时` + `confirm_stat` + 语音整链路（确认期间其它话不执行）
- [x] 3.2 真机冒烟（不真删文件）：`--text - --confirm on --confirm-timeout 1.0 --dry-run --no-log --wake ""` 输入「帮我删除桌面的临时文件」→ 命中敏感暂停播报确认句 → 1s 超时自动取消、未启动执行器、退出码 0
- [x] 3.3 文档 + 归档推送
