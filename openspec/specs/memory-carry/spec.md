# memory-carry Specification

## Purpose
座舱库（`~/.letme-remember/data-cabin`）与个人库（`~/.letme-remember/data`）之间的人工触发、显式搬运工具
`mem_carry.py`：两库照旧分开维护不互通，只在用户跑命令时按计划搬运（默认 dry-run 不写盘，`--apply`
才备份并落盘 + rebuild）。提供 `status` 概览、`personal-to-cabin`（补新进背景底库 / `--update` 刷新副本 /
管家层永不覆盖）、`cabin-to-personal`（只搬管家层、背景副本不反向搬、个人库优先）与 `--since/--type/--keyword`
筛选；幂等且 `--json` 机器可读，为将来的定期/实时自动同步留出可被调度的计划层。

## Requirements

### Requirement: 条目解析与内容比对
- MUST：本节条目为强制约束。
- `entry_author(text)` / `entry_type(text)`：取 frontmatter 的 `author:` / `type:` 值（无则空串）；`entry_date(text)` 取 `updated` 前 10 位（`YYYY-MM-DD`），缺失或非法用 `created` 兜底，都没有返回空串
- `is_bg(text)`：`entry_author(text)` 以 `import:` 开头（背景底库 L4）
- `content_key(text)`：`\r\n → \n` 并忽略 `author:` / `provenance:` 两行后的全文 sha256 前 16 位——原样复制的非 import 个人条目在座舱被改了 author 仍判「相同」
- `matches(text, since=None, etype=None, keyword=None)`：`since` 为 `YYYY-MM-DD` 时要求 `entry_date >= since`（日期为空或非法时不匹配）；`etype` 精确匹配 `type`；`keyword` 全文包含且大小写不敏感

#### Scenario: author/provenance 改动不算内容不同
- **WHEN** 个人条目 author=dsh，座舱副本 author=import:personal-copy，正文相同
- **THEN** `content_key` 相同 → 判「相同」

### Requirement: 方向一 个人库 → 座舱库（personal-to-cabin）
- MUST：本节条目为强制约束。
- 仅个人有 → 计划动作 `add`：`new_text = to_copy_p2c(源)`，author 已是 `import:*` 原样保留，否则改写 `import:personal-copy`
- 同名内容相同 → `same`（不随筛选变化）
- 同名内容不同：
  - 座舱条目 author 非 `import:`（管家层）→ `conflict`，**任何参数下都不覆盖**
  - 座舱条目 author 以 `import:` 开头（背景副本）→ 未给 `--update` 记 `outdated`；给 `--update` 记 `update`，新文本用个人库当前版（author 规整同 add）
- 仅座舱有 → `only-cabin`（不计入写盘动作）
- 筛选（`--since/--type/--keyword`）仅作用于 `add` / `update` / `outdated` 候选：不匹配的来源条目记 `filtered`，不写盘；`same` / `conflict` 结论不因筛选改变

#### Scenario: 刷新已更新的背景副本
- **WHEN** 座舱同名条目 author=import:workbuddy-project-memory 且正文旧于个人库，带 `--update` 执行
- **THEN** 计划动作为 `update`，写盘后座舱副本与个人库当前版内容一致

#### Scenario: 管家层同名永不覆盖
- **WHEN** 座舱同名条目 author=voice-bridge，与个人库同名条目正文不同
- **THEN** 计划动作为 `conflict`，即使 `--update` 也不写

### Requirement: 方向二 座舱库 → 个人库（cabin-to-personal）
- MUST：本节条目为强制约束。
- 只处理座舱管家层（author 非 `import:`）；座舱背景副本 `import:*` → `bg-skip`，不反向搬
- 个人库无同名 → `add`：`new_text = to_copy_c2p(源)`，author 改写 `import:cabin`，`provenance` 行追加 `cabin-carry:<原 author>`（原值为空则直接写该段；文本无 provenance 行则不动）
- 同名内容相同 → `same`；同名内容不同 → 默认 `conflict`（个人库优先，不覆盖），`--force` 才 `update`
- 仅个人有 → `only-personal`（不动作）
- 筛选作用于 `add` / `update` / `conflict` 候选：不匹配记 `filtered`；`same` 不受筛选影响

#### Scenario: 只搬管家层不搬背景副本
- **WHEN** 座舱库含 author=voice-bridge 27 条、author=import:* 739 条
- **THEN** 计划只对 27 条管家层产出动作，739 条背景副本全部 `bg-skip`

#### Scenario: 同名冲突默认保个人库
- **WHEN** 座舱管家层条目与个人库同名条目正文不同，未给 `--force`
- **THEN** 计划动作为 `conflict`，个人库文件保持原样

### Requirement: 落盘安全（plan/apply 分离）
- MUST：本节条目为强制约束。
- 默认 dry-run：不带 `--apply` 不写任何文件，只打印/输出计划
- `--apply` 时仅 `add` / `update` 动作落盘；落盘前 `shutil.copytree(store → <data-dir>/carry-backup/<YYYYmmdd-HHMMSS>/)` 全量备份，备份失败则不写任何一条并报错（退出码 1）
- 写后调 `mem.py rebuild --data-dir <目标目录>` 重建索引（`--no-rebuild` 跳过）；rebuild 返回码非 0 时退出码 1
- 幂等：同一输入再跑一遍，原 `add` 条目变 `same`，不再产生写盘动作；已有文件内容不被无谓重写
- 首次座舱库 `store` 不存在且 `--apply` 时先 `mem.py init --data-dir <座舱> --no-sample`

#### Scenario: 重复执行不重复搬
- **WHEN** `personal-to-cabin --apply` 成功后立刻再跑一遍
- **THEN** 计划 `add 0`，不产生新备份、不重写文件

### Requirement: 命令行与机器可读输出
- MUST：本节条目为强制约束。
- 子命令：`status` / `personal-to-cabin` / `cabin-to-personal`；均可 `--personal <dir>` `--cabin <dir>`（默认 `~/.letme-remember/data` 与 `~/.letme-remember/data-cabin`，可用环境变量 `FREEFALL_PERSONAL_DATA` / `FREEFALL_CABIN_DATA` 覆盖）
- `--json`：stdout 输出单个 JSON 对象（`status` 为两库概览与差异；搬运命令为 `{direction, counts, items(不含 new_text), applied}`），面向将来调度器复用
- `--since` 必须匹配 `YYYY-MM-DD`，否则参数错误（退出码 2）
- 退出码：0 成功/仅计划；1 写盘、备份或 rebuild 失败；2 参数错误

#### Scenario: 调度器可读的计划输出
- **WHEN** 运行 `python mem_carry.py personal-to-cabin --json`（不带 `--apply`）
- **THEN** stdout 为合法 JSON，`counts.add` 与 `items` 中 `action=="add"` 条数一致，且不写任何文件
