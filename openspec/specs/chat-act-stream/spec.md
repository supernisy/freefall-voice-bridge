# chat-act-stream Specification

## Purpose
实时对话里的「聊」与「做」合成一条流：模型调 `desktop_task` 立刻回执并后台执行，任务进展/完成以旁白交给模型口语播报（忙时排队不打断），主人 AEC 插话打断即取消任务且不再播报；`--chat-tasks async|sync` 可退回旧阻塞模式。

## Requirements

### Requirement: 实时对话异步任务与进度回传（realtime_chat.py + voice_bridge.py）
- MUST：本节条目为强制约束。
  - `RealtimeChatHost` 新增 `on_task_async: Callable[[str, str], None] | None = None`（参数：call_id, 任务文本）与 `on_cancel_task: Callable[[], None] | None = None`、`post_task_event(ev: dict)`；`on_task_async` 非空时 `function_call` 的 desktop_task **立即**回 `function_call_output`（`{"status":"started"}`）并转交后台，不在收包线程阻塞。
  - `post_task_event({"type":"task_done","ok":bool,"text":str})`：入队，由 `_pump_loop` 在模型空闲时发 `conversation.item.create`（role=user，text=`[任务进展] …`，`[任务完成] …`）+ `response.create`。
  - AEC 打断命中（`_do_barge_in`）时若当前有进行中任务且 `on_cancel_task` 非空 → 调用一次。
  - `voice_bridge.py`：`--chat-tasks async|sync`（默认 async，CLI > `bridge.toml chat_tasks` > async）；sync 时保持旧阻塞行为。
  - `stats` 增 `task_done` / `task_cancelled`；对话日志打印 `[做事] …`。
  - 纯逻辑可离线测；同步旧测试不改（默认 fake `on_task` 分支不动）。

#### Scenario: 任务立即回执且不阻塞
- **WHEN** 模型发 desktop_task 调用，on_task_async 慢 2s
- **THEN** host 立刻回 function_call_output（status=started）并继续正常收后续事件；2s 后任务完成事件入队并被播报

#### Scenario: 打断取消进行中任务
- **WHEN** 任务进行中 AEC 判定主人插话
- **THEN** on_cancel_task 被调用 1 次、本轮回答被 cancel、后续不再播报该任务进展

#### Scenario: sync 旧模式不被破坏
- **WHEN** `--chat-tasks sync`
- **THEN** 行为与 v0.29.0 一致（阻塞 wait、结果作为 function_call_output）
