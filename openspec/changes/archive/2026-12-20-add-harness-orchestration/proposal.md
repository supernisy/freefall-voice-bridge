# 提案：Harness 编排优化（add-harness-orchestration，v0.13.0）

## Why
语音桥的流程已经齐了「耳朵（ASR 通道）→ 闸门（唤醒/跟进/刹车）→ 声纹 → 记忆（LMR + 工作记忆）→ 执行器 → 播报/落档」，
但编排逻辑散在 `voice_bridge.py` 的 `run()` / `on_sentence()` / `_run_task()` 里：
- 每段耗时只有个别零散打印（执行耗时、刹车耗时），没有统一的分段打点，延迟瓶颈说不清
- 验收靠单测与肉眼看日志，缺一套可重复的「跑场景 → 看结果 + 各段耗时」的离线评测
- 「播报」出口不存在，只有散落的 `print`，将来接 TTS 也没有挂载点

用户路线（STATUS 后续路线）：「Harness 编排优化：用 Harness 方式组织整套「耳朵→闸门→记忆→手→播报」流程与各段耗时打点/评测」。

## What Changes
- 新增 `harness.py`：编排观测层（不改任何业务判定）
  - `Harness`（会话级）+ `TurnTrace` / `Span`（每轮）：固定阶段 `ear(耳朵) → gate(闸门) → voiceprint(声纹) → memory(记忆) → hand(执行) → broadcast(播报) → persist(落档)`
  - 每段记录 `ms / status(ok|skip|drop|blocked|error) / note`；每轮结束打印一行 `[编排] #N 来源 总=…ms | 闸门=…ms 记忆=…ms 执行=…ms 播报=…ms 落档=…ms → 结果`
  - 会话结束打印 `[编排汇总] N 轮（结果分布）| 总 avg/p95 | 各阶段 ×次数 avg/p95 ms`
  - 可选 JSONL trace 落盘（`logs/traces.jsonl`，`--trace-file` 可指定；`--no-log` 默认不写），每轮一行供评测消费
  - 播报出口可插拔：`Announcer`（`console` 默认打印 `[播报] …` / `off` 静默），为后续 TTS 留位
- `voice_bridge.py` 接入编排：
  - `on_sentence` 每句建 `TurnTrace`，闸门判定/唤醒挂起/拼接/层2 判定/刹车 都在 `gate` 段内并标结果
  - `_run_task` 分段：`voiceprint`（声纹）、`memory`（口述记住/召回/工作记忆）、`hand`（执行器）、`broadcast`（结果播报）、`persist`（工作记忆 + 落档 L3）
  - 耳朵段：音频模式由 `speech_started`/首个 delta → `fire()` 实测收句耗时写入 `ear`
  - 配置：`--harness on|off`（默认 on）、`--announce console|off`（默认 console）、`--trace-file`，`bridge.toml` 同名键；优先级 命令行 > toml > 默认
- 新增 `eval_harness.py`：离线编排评测（文字模式子进程 + trace JSONL，不碰麦克风/真实座舱库）
  - 内置用例：未唤醒丢弃、两轮指代（跟进窗口 + 工作记忆）、口述记住→召回、关闭编排/播报；可选 `--case` / `--json` 报告
  - 输出用例表（结果、总耗时、各阶段耗时）与通过率；异常/超预算/断言不满足即非零退出
- 新增 `test_harness.py`；文档/规格/CHANGELOG/STATUS/bridge.toml 同步

## 验证口径
- `test_harness.py`：Harness 纯模块（span 计时/异常标 error/digest/汇总 p95/JSONL/flush/关闭）、播报器（console/off/未知回退）、配置优先级、Bridge 接入（文字座舱 trace 阶段齐全、丢弃句只有 gate、口述记住无 hand、announce off 无播报、harness off 无编排输出不写文件、会话汇总）、`on_sentence` 耳朵段记录
- `eval_harness.py` 全量用例通过（4/4）
- 回归：既有单测（text 25 / session 56 / memory 39 / config 32 / executor 14 / asr 53 / skydive 44 / kws 30 / roi 21）+ `regress_wav.py` PASS
- 实测一次带 `--text` 的真实编排输出（含 `[编排]` / `[播报]` / `[编排汇总]`）与 trace JSONL

## Impact
- 受影响规格：新增能力 `harness-orchestration`
- 代码：新增 `harness.py`、`eval_harness.py`、`test_harness.py`；改 `voice_bridge.py`、`bridge.toml`
- 默认行为：只多两行输出（`[编排]` 每轮一行、`[播报]` 结果一句、会话结束 `[编排汇总]` 一行）；`--harness off --announce off` 可完全恢复旧输出；业务判定/记忆/执行逻辑不变

## 不在本期
- 真实 TTS 语音播报（播报器已留插件口，后续注册 `tts` 即可）
- 音频完整链路（麦克风/wav）的自动化耗时评测面板（`ear` 段已打点，`eval_harness.py` 先覆盖文字模式确定场景）
- 座舱 ↔ 个人记忆显式搬运（另一条未立项路线）
