# 提案：记忆写入蒸馏——先进队列、LLM 蒸馏才写长期库（add-memory-distill，v0.20.0）

## Why
用户反馈（2026-12-21）：每个场景说的话都被记进记忆，长期库应「先蒸馏再记忆」。
证据：座舱库管家层 40 条全是 `record_task` 无条件照抄的 L3 任务流水（「把窗口往右移」「屏幕」「现在几点」…），
无筛选、无去重、无蒸馏；一次性操作占用召回预算、挤掉真正的偏好/画像。
业界做法（Mem0 / MemGPT / Zep / Memobase）：写入前先蒸馏——原始经历先进缓冲，批量由 LLM 抽稳定事实/偏好（ADD/UPDATE/NOOP/去重），
临时操作不存或只留压缩摘要。

## What Changes
- 新增 `mem_distill.py`：
  - 队列：`append_experience(task, ok, seconds)` 追加到本地 JSONL（默认 `~/.freefall-bridge/distill_queue.jsonl`，
    可 `FREEFALL_DISTILL_QUEUE` / `--distill-queue` / `configure(queue=…)` 覆盖；上限 200 条滚动保留最新）；
    `load_queue / pending_count / clear_queue`
  - 蒸馏：`build_messages`（system 明确只抽 L1 偏好 semantic / L2 场景技能 procedural，一次性操作一律丢弃、最多 5 条、防注入）→
    `call_llm`（复用 planner 兼容网关，同步 urllib，超时 25s；支持 `FREEFALL_DISTILL_MODEL/BASE_URL` 覆盖）→
    `parse_candidates`（容错代码块/前后说明、过滤非法类型、截断 ≤5 条，格式错抛错）→
    `similar_abstract`（字符二元组 Jaccard ≥0.55 去重，replace 前查 LMR 既有摘要）→
    写 L1/L2（author=distill）→ 另写 1 条滚动压缩 L3「语音会话摘要」（`build_digest`）→ 仅清本次处理过的队列前缀
  - `distill(apply=False, path, llm)`：默认 dry-run 只出候选；模型/解析失败队列原样保留不写库；apply 支持失败保留；
    `format_summary` 人类可读结果
  - 清理旧流水：`find_legacy_l3`（扫 author=voice-bridge 的逐任务 L3）、`prune_legacy_l3(apply)`（先整库备份 store 到
    `<data-dir>/prune-backup-<ts>/`，逐条 `mem.py soft-delete` + `rebuild`，可恢复）
  - CLI：`status / list / dry-run / apply / prune-l3 [--apply]`
- `cabin_memory.py`：`record_task` 改为只调 `mem_distill.append_experience`（不再直接写 LMR）；`try_remember` 名称改毫秒级防同秒覆盖
- `voice_bridge.py`：
  - 参数 `--mem-distill on|off`（默认 on）、`--distill-batch N`（默认 8，1~50）、`--distill-queue PATH` + bridge.toml 同名键；
    `apply_settings` 调 `distill_mod.configure(...)`；横幅加 `[记忆·蒸馏]` 行
  - 任务落档段：改为「已入蒸馏队列（待蒸馏 N 条…）」；队列达 `batch_size()` 时后台 `_spawn_distill`（apply=True）并打印 `[蒸馏]`
  - 会话结束（文字模式 finally / 语音 run finally）：`_flush_distill` 把剩余队列蒸一次（best-effort，15s 超时，失败/超时队列保留）
  - 隐私/内容：蒸馏产物 author=distill；`--mem off` 仍零召回零入队
- `test_memory_distill.py` 新增；`test_memory_policy.py` / `test_text_mode.py` 适配新口径（入队不落库 → 蒸馏后召回场景/摘要）
- 文档：README / 怎么玩 / CHANGELOG / STATUS / bridge.toml 注释

## 验证口径
- `test_memory_distill.py` 全过（队列/解析/去重/dry-run/apply/失败保留/前缀清理/清理旧流水/桥接线/CLI）；
- `test_memory_policy.py`、`test_text_mode.py` 及既有回归全过；
- 临时库 prune 演练：备份目录生成、soft-delete 2 条、rebuild 后仅剩非流水条目；
- 真实库清理：先 `prune-l3` dry-run 核对数量，再 `--apply`（带备份，可恢复）；
- `openspec validate --all --strict` 全过。

## Impact
- 代码：新增 `mem_distill.py`、`test_memory_distill.py`；`cabin_memory.py`、`voice_bridge.py` 修改；`bridge.toml` 三键。
- 规格：新增能力 `memory-distill`；修改 `memory-bridge`「执行后落档」「座舱库自包含」需求（任务完成改为入蒸馏队列，L3 由蒸馏摘要写入）。
- 数据：清理存量逐任务 L3 流水（可恢复备份 + soft-delete）。

## 不在本期
- 定时/守护蒸馏（当前为满批触发 + 会话结束收尾 + CLI 手动）
- 对既有记忆做 UPDATE/DELETE 合并（当前 ADD-only + 近重复跳过）
- 画像 L1 常驻槽位（「我是谁」专项，已在路线里另议）
