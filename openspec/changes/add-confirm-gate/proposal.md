# 提案：敏感操作确认闸（P2-2）（add-confirm-gate）

## Why
freefall 现在带 `--no-confirm` 直冲（不然输入类操作被拦卡住）；SkyDive 对发消息/永久删除这类敏感动作会暂停几秒等确认。管家要敢用，得有一道本地的确认闸。

## What Changes
- 新 `confirm_gate.py`：敏感动作/目标分类纯逻辑——删除文件、发送消息/邮件、提交表单/支付、关机/重启、修改密码、关闭未保存文档等（关键词 + 窗口/应用上下文）；命中 → 播报确认句并等待主人说「确认/继续/可以的」（`confirm_words` 可配）或按热键确认，超时 `--confirm-timeout`（默认 8s）自动取消；
-   - 执行器层接入：`executors.py` 的 `FreefallExecutor.run` 解析日志动作行（`cmd …` 里的 type/click 结合窗口标题无法判断→先用「任务文本关键词 + 动作类型 + 可选目标窗口标题」启发式），命中暂停子进程（挂起不杀）→ 确认通过继续、拒绝/超时杀进程收尾；`pulse` 执行器同理在执行动作前检查；
- `voice_bridge.py`：`--confirm on|off`（默认 **off**，先不改变旧流程；演示/正式使用再开）；确认期间耳朵只收确认词；trace 标 `确认闸`。
- 测试：`test_confirm_gate.py` 纯规则 + 假执行器挂起/继续/取消路径。
