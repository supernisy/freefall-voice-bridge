# 任务：add-memory-carry（座舱 ↔ 个人记忆显式搬运）

## 1. mem_carry 核心（计划层）
- [x] 1.1 条目解析与比对：`entry_author/_type/_date`、`norm_text`（忽略 author/provenance）、`content_key`、`is_bg`、`matches(since/type/keyword)`
- [x] 1.2 author 规整：`to_copy_p2c`（已是 import:* 原样，否则 import:personal-copy）、`to_copy_c2p`（import:cabin + provenance 追加 cabin-carry:<原 author>）
- [x] 1.3 `build_plan("p2c"|"c2p", src, dst, update/force/since/etype/keyword)`：动作 add/update/same/outdated/conflict/filtered/only-cabin/only-personal/bg-skip + counts
- [x] 1.4 `apply_plan(plan, target_dir, rebuild=True, mem_py=...)`：全量备份 store → 写 → mem.py rebuild；备份失败不写；幂等

## 2. CLI 与输出
- [x] 2.1 `status`：两库概览（分层/作者）+ 差异 + 可搬估算；`--json`
- [x] 2.2 `personal-to-cabin`：默认 dry-run（只打印计划）；`--apply` `--update` `--since` `--type` `--keyword` `--no-rebuild` `--json`
- [x] 2.3 `cabin-to-personal`：默认 dry-run；`--apply` `--force` `--since` `--type` `--keyword` `--no-rebuild` `--json`
- [x] 2.4 首次座舱库不存在时 `--apply` 自动 `mem.py init --no-sample`；退出码（0 成功 / 1 写失败或 rebuild 失败 / 2 参数错）

## 3. 测试与文档
- [x] 3.1 `test_memory_carry.py`：纯函数 / p2c 计划 / 筛选 / c2p 计划 / apply 幂等与冲突不覆盖 / 假 mem.py rebuild / CLI --json 与 dry-run 不写盘 / 真实库只读冒烟
- [x] 3.2 真实库 dry-run 人工核对（status、两方向不带 --apply）
- [x] 3.3 README / 怎么玩 / CHANGELOG / STATUS / seed_cabin docstring 同步（含未来路线「自动同步未立项」）
- [x] 3.4 `openspec archive add-memory-carry` + 提交推送
