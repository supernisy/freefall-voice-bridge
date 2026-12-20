# 任务清单：add-harness-orchestration

## 1. 实现
- [x] 1.1 新增 `harness.py`：`TurnTrace`/`Span` 分段计时与状态、`Harness`（digest / JSONL / 汇总统计 p50/p95）、可插拔播报器（console/off）
- [x] 1.2 `voice_bridge.py` 接入编排：`on_sentence` 建 trace 并包 `gate`（含唤醒挂起/拼接/层2/刹车）；`_run_task` 包 `voiceprint/memory/hand/broadcast/persist`；音频 `ear` 段实测；`[原文]`/`[听懂]`/`[记忆]` 等既有输出口径不变
- [x] 1.3 配置：`--harness on|off`、`--announce console|off`、`--trace-file` + `bridge.toml` 同名键，命令行 > toml > 默认；启动 `[配置]` 行补 harness/announce
- [x] 1.4 新增 `eval_harness.py`：内置 4 个文字座舱用例（未唤醒丢弃 / 两轮指代 / 记住→召回 / 关闭编排与播报），读 trace JSONL 断言结果+阶段，输出用例表与通过率，支持 `--case` `--json`
- [x] 1.5 新增 `test_harness.py`：模块单测 + 配置 + Bridge 集成 + 评测入口

## 2. 验证
- [x] 2.1 `test_harness.py` 全过（模块/配置/Bridge 编排阶段/播报开关/JSONL/耳朵段/汇总）
- [x] 2.2 `eval_harness.py` 4/4 通过；`--json` 报告可读
- [x] 2.3 回归：text 25 / session 56 / memory 39 / config 32 / executor 14 / asr 53 / skydive 44 / kws 30 / roi 21 全过；`regress_wav.py` PASS
- [x] 2.4 文档：README / 怎么玩 / CHANGELOG / STATUS / bridge.toml 同步；openspec validate --all --strict 通过并归档
