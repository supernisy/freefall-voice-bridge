# 提案：对话与动手一条流（P0-2）（add-chat-act-stream）

## Why
`--chat realtime` 已经能语音进语音出、原生多轮、AEC 全双工打断，但「聊」和「做」还是两套：主人说「帮我打开画图」，模型调 `desktop_task` 只能同步等任务链跑完再回话（期间主人听不到进展、也没法改口）；说「边看边做」还差一步。SkyDive 的体感是：话没说完就开始动手、做到一半可以插话。

## What Changes
- `realtime_chat.py`：`desktop_task` 支持异步任务句柄——`RealtimeChatHost(..., on_task_async=None)`：模型调用后**立刻**回一个 `function_call_output`（「收到，我开始做了」）并起后台线程跑现有任务链；任务进度/完成经 `host.post_task_event({type:'task_progress'|'task_done', text, ok})` 注入；
-   - `_pump_loop` 消费任务事件：用 `conversation.item.create`（role=user，`[任务进展] …`）+ `response.create` 让模型口头播报进展/结果（模型忙时排队，不打断）；
-   - 任务进行中主人 AEC 插话 → 停播 + `cancel_response` + `on_cancel_task` 回调（语音桥侧 stop_task 语义）→ 这轮任务作废、下一句听主人的；
- `voice_bridge.py`：`--chat-tasks async|sync`（默认 async；sync 为旧同步行为）；配置摘要 `chat_tasks`；对话模式里打 `[做事] 任务…` / `[做事·完] …` 行。
- 测试：`test_realtime_chat.py` 新增假 `on_task_async` 分支：立即回执不阻塞收包、进度事件被播报、打断触发 cancel 回调、任务完成后新一轮正常。
