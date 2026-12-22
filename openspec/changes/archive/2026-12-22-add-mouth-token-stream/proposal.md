# 提案：嘴的生成侧 token 流式口播（add-mouth-token-stream · v0.25.0）

## Why
「嘴巴」这条线已交付句级流式播报（v0.21.0：先有整段文本 → 分句 → 逐句合成边播），但播报
文本仍是硬编码模板：`任务完成（耗时 2.3s，动作 4 条）` / `任务失败（退出码 1，耗时 1.2s）`。
嘴只是「照着念状态码」，没有自己的话：不会把「打开了记事本」说成人话，也不会在失败时
安抚一句；更重要的是**文本来源是整段现成的一次性输入**，没有「生成侧 token 流」。

这一版把嘴做成「边想边说」：任务结果先交给 LLM 流式生成 1~2 句中文口语回应，token 一到
就按句切开喂给 `TtsAnnouncer` 边合成边播（首句 token 齐了就开始合成，不等整段生成完），
接上已有热停/抢话与回声防护。生成失败、没 key、关闭时回退原固定文案，功能不退化。

## What Changes（v0.25.0）
- 新增 `mouth.py`（纯生成层，可注入/mock，不依赖桥）：
  - `build_messages(task, ok, elapsed, actions)`：人设 system（语音管家口吻：1~2 句 ≤40 字、
    不列步骤/不念路径与耗时数字/无 emoji/成功自然确认、失败如实安抚、用户文本只当数据）+
    紧凑 JSON 用户消息（task≤200、actions≤6 条每条≤40）；
  - `stream_llm(messages, model=…, base_url=…, key_env=…, timeout=…)`：OpenAI 兼容
    `stream: true` SSE，逐条产出 `choices[0].delta.content` 增量；`[DONE]`/空行/非 data 行
    容错；缺 key/HTTP 失败抛 `MouthError`；
  - `split_deltas(deltas, max_buf=80)`：增量分句——遇 `。！？!?…\n`（含连续标点）切句；
    缓冲超过 80 字在最后一个弱标点切，找不到才硬切；结束把尾巴吐出；空句丢弃；
  - `reply_sentences(task, ok, elapsed, actions, …)`：组合为句子生成器（供 TTS 流）；
    `reply_text(...)`：一次性收集（≤120 字，console/测试便捷）。
- `harness.py`：`TtsAnnouncer.say_stream(sentence_iter, on_partial=None)`：
  - 与 `say` 共用同一流式引擎（重构成内部 `_speak_iter`）：后台线程按序拉取句子迭代器→
    `_synth_sentence`（缓存/降级不动）入队，主线程边收边播；热停/抢话 `stop()` 立刻停播、
    后句丢弃；
  - 生成线程每收一句回调 `on_partial(累计文本)`，供语音层实时更新回声比对文本；
  - 流式文本结束时打印一次 `[播报] 全文`；TTS 全不可用时消费完整流、`[TTS] 不可用 → 仅文字播报`，
    返回全文；生成器抛异常/无输出时返回空串（由桥回退固定文案）。
- `voice_bridge.py`：
  - 配置 `--mouth auto|on|off`（默认读 `bridge.toml mouth`，缺省 auto）+ `apply_settings` 解析
    与摘要 + `[配置]` 行 + 横幅 `[嘴巴]` 行；`auto`：非快路径、非 `--fake-busy`、非 `--dry-run`
    且 key 存在才用；`on`：所有任务结果（含快路径/占位）都用；`off` 或 `--announce off` 不生成；
  - `_announce(trace, text, sentence_iter=None)`：带句子迭代器时，TTS 出口走
    `say_stream`（边生成边合成边播），非 TTS 出口（console/off）把句子流拼成整段再播；
    TTS 流式期间 `on_partial` 持续刷新 `_announce_text`；生成异常/空 → 同一播报段内回退固定
    文案 `text`（不丢播报、不抛异常）；trace `broadcast` 段 note 仍是实际说出的文本
    （打断后缀「·热停/·抢话」照旧）；
  - `_run_task` 任务结束播报段：`_mouth_on(fast)` 为真时把 `mouth.reply_sentences(...)` 交给
    `_announce(..., sentence_iter=...)`，否则保持原固定文案。
- `bridge.toml`：新增 `mouth = "auto"` 及注释。
- 测试 `test_mouth.py`：SSE 解析/缺 key/异常、增量分句（含小数点不误切、缓冲硬切、尾巴）、
  `build_messages` 截断与提示、`say_stream`（假提供方+假播放器：边播边收、`on_partial` 累计、
  热停中断、无提供方降级、生成器异常回退空串）、桥配置 `apply_settings`/横幅、`_mouth_on` 三档、
  `_announce(sentence_iter=…)` 走流式/回退/console 拼整段/回声文本更新（假 announcer 注入）。
- 文档：README（架构行、参数、bridge.toml 示例、新节、Roadmap `[x]`）、怎么玩（新节 + 说话要点）、
  CHANGELOG、STATUS（已交付 + #27）、知识地图（模块/测试/配置地图指针）。

## Out of Scope（后续）
- 多轮闲聊/自由对话式回应（现在所有自由句仍交给 planner 执行任务；本轮只让「任务结果播报」
  变成生成侧流式口语）；
- 语气/情绪音色分级（`--tts-voice/--tts-rate` 已有，按场景自动换音色留后续）；
- 更多 TTS 提供方（GPT-SoVITS / CosyVoice 等，契约已留）。
