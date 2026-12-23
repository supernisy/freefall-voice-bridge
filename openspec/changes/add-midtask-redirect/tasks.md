# 任务：add-midtask-redirect（执行中真改口（P0-3））

## 1. 改口续做内核
- [ ] 1.1 `command_mailbox.amend(orig_task, steer_text)` 纯函数 + 单测
- [ ] 1.2 改口条目标记 `base_task` 与续做次数

## 2. 桥接执行
- [ ] 2.1 `Bridge.last_task_text` 记录最近任务；改口时作为 `orig_task`
- [ ] 2.2 停任务 → 续做任务文本拼装 → 走原 `_run_task`；trace 标 `改口续做`；`[改口]` 日志
- [ ] 2.3 连续改口 ≤3 次上限与降级

## 3. 验证与文档
- [ ] 3.1 `test_mailbox_redirect.py`（或并入 `test_command_mailbox.py`）：假通道端到端（`--fake-busy`/假执行器断言新任务文本）
- [ ] 3.2 README/怎么玩/CHANGELOG/STATUS/知识地图 + 归档推送
