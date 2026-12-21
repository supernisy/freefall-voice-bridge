# 任务：add-memory-distill（记忆写入蒸馏）

## 1. 蒸馏模块 mem_distill.py
- [x] 1.1 队列：append_experience / load_queue / pending_count / clear_queue / MAX_QUEUE 滚动保留
- [x] 1.2 提示词与解析：build_messages / call_llm / parse_candidates（代码块容错、非法过滤、≤5 条）
- [x] 1.3 去重：similar_abstract（字符二元组 Jaccard）+ 查 LMR 既有摘要
- [x] 1.4 distill：dry-run / apply / 模型失败队列保留 / 解析失败保留 / 只清已处理前缀 / 1 条压缩 L3 摘要 / format_summary
- [x] 1.5 旧流水清理：find_legacy_l3 / prune_legacy_l3（先备份 store → soft-delete → rebuild）
- [x] 1.6 CLI：status / list / dry-run / apply / prune-l3

## 2. 接入语音桥
- [x] 2.1 `cabin_memory.record_task` 改为只入蒸馏队列；`try_remember` 名称毫秒级防覆盖
- [x] 2.2 `--mem-distill` / `--distill-batch` / `--distill-queue` + bridge.toml + apply_settings + 横幅
- [x] 2.3 `_run_task` 落档段入队 + 达阈值 `_spawn_distill`
- [x] 2.4 会话结束 `_flush_distill`（文字模式/语音模式 finally）
- [x] 2.5 `--mem-distill off` 不落库；`--mem off` 零召回零入队

## 3. 测试、数据与文档
- [x] 3.1 `test_memory_distill.py`（全隔离：临时库/临时队列/假 LLM）
- [x] 3.2 更新 `test_memory_policy.py` / `test_text_mode.py`；回归其他单测
- [x] 3.3 临时库 prune 演练通过；真实座舱库 dry-run 核对
- [x] 3.4 README / 怎么玩 / CHANGELOG / STATUS / bridge.toml 注释
- [x] 3.5 openspec validate + 归档 + 提交推送
