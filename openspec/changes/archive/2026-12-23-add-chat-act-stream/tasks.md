# 任务：add-chat-act-stream（对话与动手一条流（P0-2））

## 1. 异步任务回执
- [x] 1.1 `on_task_async` 注入与后台线程包装
- [x] 1.2 立即 `function_call_output` 回执 + `[做事]` 日志
- [x] 1.3 任务进度/完成事件入队，`_pump_loop` 用 `conversation.item.create`+`response.create` 让模型口播
- [x] 1.4 忙时事件排队、不抢当前回答

## 2. 打断即取消任务
- [x] 2.1 `RealtimeChatHost(on_cancel_task=...)`：AEC 打断命中时调用
- [x] 2.2 语音桥把 `_chat_on_task` 的异步任务句柄登记到可取消表，`stop_task()` 兼容
- [x] 2.3 测试：打断 → cancel 回调 1 次；旧 sync 模式行为不变

## 3. 桥与文档
- [x] 3.1 `--chat-tasks async|sync` + 摘要 + 横幅
- [x] 3.2 真机/回放验证：`--wav` 对话要求打开记事本，观察 [做事] 行与播报顺序
- [x] 3.3 README/怎么玩/CHANGELOG/STATUS/知识地图 + 归档推送
