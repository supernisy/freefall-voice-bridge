# memory-bridge Specification（本地记忆接口，默认关闭）

## Purpose
给执行层挂本地语义记忆（letme-remember）：执行前召回注入、执行后自动落档；默认关闭，等记忆来源口径定案后再开放。

## Requirements

### Requirement: 召回注入
- MUST：本节条目为强制约束。
- 任务执行前查 LMR 常驻服务（127.0.0.1:7867，TCP 一行 JSON `{"op":"recall"}`），命中 top `MEM_LIMIT`(3) 条、按 boost 排序、字节预算 `MEM_BUDGET`(1024) 截断
- 注入格式 `[相关记忆]\n…\n\n[本次任务] <指令>`
- 服务离线自动后台拉起；不可用时降级 `mem.py inject` 关键词兜底；再失败静默无记忆，绝不卡主流程

#### Scenario: 闭环召回
- **WHEN** 任务 A 落档后，后续指令「计算器 算数」触发召回
- **THEN** A 的摘要出现在注入文本里且排位靠前

### Requirement: 执行后落档
- MUST：本节条目为强制约束。
- 任务完成后不再立即写 L3 流水：`record_task` 只把 `{ts, task, ok, sec}` 追加进本地蒸馏队列（见 `memory-distill` 规格），
  长期库写入仅由 `mem_distill.distill(apply=True)` 的蒸馏产物完成（L1/L2 + 1 条 L3 批量摘要，author=distill）
- 蒸馏值文本清洗 `[]{}` 富格式字符（LMR frontmatter 硬约束）
- 队列/蒸馏任何异常或模型失败静默降级、队列保留，绝不卡主流程

#### Scenario: 落档被拒可诊断
- **WHEN** record 返回非零或队列写入异常
- **THEN** 打印失败原因，主流程不受影响；队列原样保留不丢记录

#### Scenario: 落档进队列而非长期库
- **WHEN** 任务完成且 `--mem auto`
- **THEN** 打印 `[记忆] 已入蒸馏队列（待蒸馏 N 条…）`，座舱库不新增逐任务 L3 条目

#### Scenario: 蒸馏后写入座舱库
- **WHEN** 队列达到批量阈值或会话结束执行蒸馏
- **THEN** 蒸馏出的稳定偏好/场景技能以 author=distill 写入座舱库，并附 1 条 `语音会话摘要` L3

### Requirement: 默认关闭
- MUST：本节条目为强制约束。
- 默认档位改为 `auto`（bridge.toml `mem="auto"`）：开启座舱管家记忆（座舱库 管家层 L1~L3 召回+落档），背景底库 L4 仅主人显式记忆意图时查询
- `--mem off` 或 toml `mem="off"` 才完全关闭（零召回零落档）；旧 `--mem` 裸开关等价 `auto`
- 启动横幅明示档位与「本机独立维护、不读个人库」口径

#### Scenario: 默认启动
- **WHEN** 不带 `--mem` 启动语音桥
- **THEN** 生效档位 auto，横幅显示「[记忆] 档位=auto：座舱库 管家 L1~L3 召回+落档 / 背景底库 L4 仅显式意图查询；非主人零注入（本机独立维护，不读个人库）」

### Requirement: 座舱库自包含（管家层 + 背景底库）
- MUST：本节条目为强制约束。
- 座舱库 `~/.letme-remember/data-cabin` 是语音桥唯一读写库（本机独立维护），分层依据 = 条目 author 前缀：
  - 管家层（author 不以 `import:` 开头）：L1 偏好画像 semantic（口述「记住…」author=user-direct；蒸馏 author=distill）/
    L2 场景技能 procedural（蒸馏 author=distill）/ L3 经历 episodic（蒸馏批量摘要 author=distill；历史逐任务流水 author=voice-bridge 可 prune-l3 清理）
  - 背景底库（author 以 `import:` 开头）：L4 背景知识 = 从个人库不蒸馏原样复制的一份（`seed_cabin.py` 幂等/可重跑）
- 个人库 `~/.letme-remember/data`（人的记忆）：原样保留、独立维护，语音桥不再读取（无 7867 语义服务依赖、无个人库直读）
- 座舱库缺失自动 `mem.py init --no-sample` 初始化，失败静默降级不阻断主流程

#### Scenario: 落档进座舱库
- **WHEN** 语音任务完成并触发蒸馏
- **THEN** 座舱库新增 author=distill 的 L1 偏好/L2 场景条目与 1 条 L3 摘要，个人库文件数不增加

#### Scenario: 蒸馏产物进座舱库
- **WHEN** 语音任务完成并触发蒸馏
- **THEN** 座舱库新增 author=distill 的偏好/场景条目与 1 条 L3 摘要，个人库文件数不增加

### Requirement: 上云前注入控制
- MUST：本节条目为强制约束。
- 注入总预算 ≤1024B（管家层 ≤700B，背景底库 ≤300B），逐行带来源标签 `[记忆·偏好|场景|经历|个人背景]`
- 单次召回按层分拣：日常指令只返回管家层（不被 700+ 条背景底库的关键词噪声挤占预算）
- 身份过滤：声纹判非主人（guest）→ 记忆零注入；`--mem off` → 零注入
- 背景底库 L4 触发条件：`full` 档 或（`auto` 档 且句含显式记忆意图：之前/上次/以前/记得/我说过/我写过/关于我/我的偏好等）；普通指令不查背景底库
- 异常/超时静默降级为空注入，绝不卡主流程

#### Scenario: 普通指令只召回管家层
- **WHEN** auto 档说「打开记事本」
- **THEN** 只返回管家层（偏好/场景/经历标签），背景底库条目不出现在注入里

#### Scenario: 显式记忆意图才查背景底库
- **WHEN** auto 档说「你还记得我之前写的复盘吗」
- **THEN** 在管家层结果后追加带 `[记忆·个人背景]` 的背景底库召回，总预算不超 1024B

### Requirement: 口述记住写偏好
- MUST：本节条目为强制约束。
- 句首「记住/记一下/记下来/记下」（允许 请/帮我 前缀与逗号停顿）→ 写座舱库 L1 semantic（author=user-direct），**不执行桌面任务**，回一句窗口提示
- 仅「记住」无内容 / 「记得…」/ 普通指令不得误判；`--mem off` 时不做记忆特判
- 写入失败只提示，不中断会话

#### Scenario: 记住下载位置
- **WHEN** 说「电脑，记住，以后下载都放D盘」
- **THEN** 座舱库新增 semantic 偏好条目，窗口显示「[记忆] 已记住偏好：下载都放d盘（座舱·L1，author=user-direct）」，不启动 freefall
