# 任务：add-command-mailbox（指令邮箱）

## 1. 纯逻辑模块 command_mailbox.py
- [x] 1.1 `is_steer` / `steer_instruction` / `STEER_BARE_NEGATIONS`（改口判定 + 新指令提取 + 光杆否定）
- [x] 1.2 `CommandMailbox`（FIFO、容量上限、front 插队、pop/clear/items）

## 2. 语音桥接线
- [x] 2.1 参数 `--mailbox` / `--mailbox-max` + bridge.toml + apply_settings + 横幅/配置行
- [x] 2.2 `fire()` 污染句分支 → `_mailbox_accept`；`--mailbox off` 恢复 `[过滤]`
- [x] 2.3 `_mailbox_accept`：声纹门（入队时）→ 改口先 stop_task 再入队 / 普通排队 / 满员丢弃 / trace
- [x] 2.4 `_kick_mailbox`：任务结束接力 `on_sentence(..., "邮箱")`；邮箱轮声纹跳过；有队列时不打印 `[继续听...]`
- [x] 2.5 `stop_task` 清空邮箱；run() 退出取消接力任务

## 3. 测试与文档
- [x] 3.1 `test_command_mailbox.py`（单元 + 主循环端到端，假 ASR/假执行器/假任务）
- [x] 3.2 回归既有单测
- [x] 3.3 README / 怎么玩 / CHANGELOG / STATUS / bridge.toml 注释
- [x] 3.4 openspec validate + 归档 + 提交推送
