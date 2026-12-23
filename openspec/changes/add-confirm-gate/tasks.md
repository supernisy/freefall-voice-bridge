# 任务：add-confirm-gate（敏感操作确认闸（P2-2））

## 1. 确认规则内核
- [ ] 1.1 `confirm_gate.py`：`is_sensitive(task_text, action)` / `needs_confirm(...)` / `match_confirm_word(text)` 纯函数 + 单测
- [ ] 1.2 可配词表/动作集

## 2. 执行器接入
- [ ] 2.1 `FreefallExecutor.run`：命中敏感 → 暂停子进程等确认/拒绝杀进程
- [ ] 2.2 `--confirm on|off` / `--confirm-timeout` + 摘要 + 横幅
- [ ] 2.3 确认期间语音通道只收确认词

## 3. 验证文档
- [ ] 3.1 假执行器端到端：通过/拒绝/超时三路径 + trace
- [ ] 3.2 真机冒烟（不真删文件：用「关闭未保存文档」类提示或 dry-run）
- [ ] 3.3 文档 + 归档推送
