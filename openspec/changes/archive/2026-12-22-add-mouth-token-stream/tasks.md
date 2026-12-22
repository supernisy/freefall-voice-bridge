# 任务：add-mouth-token-stream（嘴巴生成侧 token 流式口播 · v0.25.0）

## 1. 生成层 mouth.py
- [x] 1.1 `build_messages(task, ok, elapsed, actions)`：人设 system + JSON 用户消息（task≤200/actions≤6×40）
- [x] 1.2 `stream_llm(...)`：OpenAI 兼容 SSE 流解析（delta.content 逐条、[DONE]/空行/坏行容错、缺 key/HTTP 抛 `MouthError`）
- [x] 1.3 `split_deltas(deltas, max_buf=80)`：增量按句切（。！？!?…换行含连标点；超缓冲按弱标点/硬切；尾巴吐出）
- [x] 1.4 `reply_sentences(...)` 句子生成器 + `reply_text(...)` 便捷收集（≤120 字）

## 2. TtsAnnouncer 流式引擎（harness.py）
- [x] 2.1 抽出 `_speak_iter(sents_iter, on_partial=None, echo_done=False)`：后台逐句合成预取 + 主线程边收边播 + 热停/缓存/降级与 `say` 完全一致
- [x] 2.2 `say_stream(sentence_iter, on_partial=None)`：生成侧句子流直接播；每收一句回调累计文本；结束打印一次 `[播报]`
- [x] 2.3 生成异常/空返回空串；TTS 全不可用消费整段并返回全文；打断后不消费后句

## 3. 桥接线（voice_bridge.py / bridge.toml）
- [x] 3.1 `--mouth auto|on|off` + `bridge.toml mouth="auto"` + `apply_settings` 解析/摘要 + `[配置]` 行 + 横幅 `[嘴巴]`
- [x] 3.2 `_mouth_on(fast)`：off / `--announce off` 否；auto 排除快路径/fake-busy/dry-run 且需 key；on 全用
- [x] 3.3 `_announce(..., sentence_iter=…)`：TTS 出口 `say_stream` + `on_partial` 刷新 `_announce_text`；console 拼整段；异常/空回退固定文案；trace note 照旧
- [x] 3.4 `_run_task` 播报段按 `_mouth_on(fast_hit is not None)` 选择生成流或固定文案

## 4. 测试与验收
- [x] 4.1 `test_mouth.py`：生成层/流式引擎/桥配置与 `_announce` 各分支（假提供方、假播放器、假 announcer，离线）
- [x] 4.2 全量回归（text 25 / harness 89 / tts_stream 42 / tts_interrupt / barge 54 / config 33 / mailbox 70 / fast_cmd 102 / vp 147 / executor 14 / eval 4）
- [x] 4.3 真机冒烟：`--mouth on --fake-busy 1` 看生成文本 + TTS 边播边出；`--mouth off` 回退固定文案

## 5. 文档与归档
- [x] 5.1 README / 怎么玩 / CHANGELOG / STATUS（#27）/ 知识地图（新模块 + 测试 + 配置键）
- [x] 5.2 `openspec validate --all --strict` → `openspec archive add-mouth-token-stream`
- [x] 5.3 git commit + push，工作日志
