# 提案：座舱 ↔ 个人记忆显式搬运（add-memory-carry，v0.17.0）

## Why
两库已定分开维护、不互通（`memory-source-policy`：语音桥只读座舱库，不读个人库）。
现有 `seed_cabin.py` 只覆盖「个人库 → 座舱库 补缺」：同名条目直接跳过、内容更新不会刷新、
不能反向搬（座舱管家层 25 条 voice-bridge 任务记录进不了个人库）、不能按时间/类型筛。
2026-12-21 用户拍板：**调试期先做隔离，只做人工触发的显式搬运防相互污染**；但终极目标是
「电脑 = 智能座舱 + 个人管家」，记忆长期要能演进到定期同步甚至实时同步——所以工具底层
必须写成**计划与执行分离、幂等、`--json` 机器可读、非交互**，将来加个调度器即可复用，不必重写。

## What Changes
- 新增 `mem_carry.py`（唯一搬运入口；`seed_cabin.py` 保留兼容，docstring 指向它）：
  - `status`：两库概览（各多少条、管家层/背景层、作者分布）+ 差异（仅个人 / 仅座舱 / 同名相同 /
    同名不同）+ 可搬数量估算；`--json` 输出机器可读
  - `personal-to-cabin`（个人 → 座舱，升级版 seed_cabin）：
    - 个人有、座舱无 → 新增进座舱背景底库；author 规整：已是 `import:*` 原样，否则
      `import:personal-copy`（同 seed_cabin 口径）
    - 同名内容相同（忽略 `author`/`provenance` 行后全文比对）→ 跳过
    - 同名内容不同：座舱条目 author 以 `import:` 开头（背景副本）→ 默认跳过记 `outdated`，
      加 `--update` 才刷新；座舱条目 author 非 `import:`（管家层）→ 永远 `conflict`，不覆盖
  - `cabin-to-personal`（座舱 → 个人，新方向）：
    - 只处理座舱管家层（author 非 `import:`：voice-bridge / user-direct 等）；背景副本
      `import:*` 一律 `bg-skip`，不反向搬（避免把从个人库复制过去的又搬回来形成回环）
    - 个人库无同名 → 新增；author 改写 `import:cabin`，`provenance` 追加 `cabin-carry:<原 author>`
    - 同名内容相同 → 跳过；同名内容不同 → 个人库优先，默认 `conflict` 不覆盖；`--force` 才覆盖
  - 两方向通用：`--since YYYY-MM-DD`（updated 优先、created 兜底，按日期前缀 `>=`）、
    `--type episodic|semantic|procedural`、`--keyword`（全文不分大小写）筛选候选
  - **默认只读计划（dry-run）**，加 `--apply` 才落盘；落盘前把目标 `store` 全量备份到
    `<data-dir>/carry-backup/<YYYYmmdd-HHMMSS>/`（备份失败则一条不写），写后调
    `mem.py rebuild --data-dir <目标>` 重建索引（`--no-rebuild` 可跳）
  - 幂等：重复执行只补缺；已写过的条目再跑记为 `same`
  - `--json`：计划/结果/status 输出纯 JSON（不含 `new_text` 全文），面向将来调度复用
- 新增 `test_memory_carry.py`（临时目录两库，不碰真实 `~/.letme-remember`）
- README / 怎么玩 / CHANGELOG / STATUS 同步；STATUS/CHANGELOG 未来路线把「显式搬运」改为已做，
  新增「记忆自动同步（定期/实时）——未立项」

## 验证口径
- `test_memory_carry.py`：纯函数（内容比对忽略 author/provenance、日期/类型/关键词筛选、
  author 规整与 provenance 标记）；p2c 计划（新增/same/outdated/--update/管家层 conflict 永不覆盖/
  仅座舱）；c2p 计划（bg-skip 不反向搬/新增标 import:cabin/同名 same/conflict/--force）；apply
  （文件写入、author 规整、备份目录、源库不动、重复跑幂等、空计划不建备份）；rebuild 调用
  （假 mem.py 验证参数）；CLI（status --json / 默认 dry-run 不写盘 / --apply 写盘 / 再跑 0 新增）；
  真实库只读冒烟（status 不崩、条数对得上）
- 真实库 dry-run：`python mem_carry.py status` 与两方向不带 `--apply` 跑一遍，只出计划不落盘
- 回归：`openspec validate --all --strict`；既有全量测试不受影响（不改 voice_bridge/harness）

## Impact
- 代码：新增 `mem_carry.py`、`test_memory_carry.py`；`seed_cabin.py` docstring 注明兼容
- 规格：新增能力 `memory-carry`；不改 `memory-bridge` 运行时行为（语音桥仍只读座舱库）
- 默认行为：不加 `--apply` 绝不写盘；不给 `--update`/`--force` 绝不覆盖已有内容

## 不在本期
- 自动/定期/实时同步（用户明确：先隔离，未来再做；本期只把计划层做成可复用）
- 冲突的自动合并/仲裁（LMR 自带 `arbitrate` 未接入；本期冲突只报告）
- 真实库的 `--apply` 执行（先看 dry-run 计划，由用户点头后再跑）
