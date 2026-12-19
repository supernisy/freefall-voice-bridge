# memory-bridge 规格增量：座舱管家记忆口径（memory-source-policy）

## MODIFIED Requirements

### Requirement: 默认关闭
- MUST：本节条目为强制约束。
- 默认档位改为 `auto`（bridge.toml `mem="auto"`）：开启座舱管家记忆（座舱库 L1~L3 召回+落档），个人库 L4 仅主人显式记忆意图时查询
- `--mem off` 或 toml `mem="off"` 才完全关闭（零召回零落档）；旧 `--mem` 裸开关等价 `auto`
- 启动横幅明示档位与两库口径

#### Scenario: 默认启动
- **WHEN** 不带 `--mem` 启动语音桥
- **THEN** 生效档位 auto，横幅显示「[记忆] 档位=auto：座舱库 L1~L3 召回+落档；个人库 L4 仅显式意图查询；非主人零注入」

## ADDED Requirements

### Requirement: 双库四层
- MUST：本节条目为强制约束。
- 座舱库 `~/.letme-remember/data-cabin`（管家记忆，本桥读写）：L1 偏好画像 semantic / L2 场景技能 procedural / L3 经历 episodic
- 个人库 `~/.letme-remember/data`（人的记忆，原 741 条）：L4 背景知识，默认不注入；任务落档不再写入个人库
- 座舱库缺失自动 `mem.py init --no-sample` 初始化，失败静默降级不阻断主流程

#### Scenario: 落档进座舱库
- **WHEN** 语音任务执行完成
- **THEN** 一条 L3 episodic 写入座舱库（author=voice-bridge），个人库文件数不增加

### Requirement: 上云前注入控制
- MUST：本节条目为强制约束。
- 注入总预算 ≤1024B（座舱 ≤700B，个人 ≤300B），逐行带来源标签 `[记忆·偏好|场景|经历|个人背景]`
- 身份过滤：声纹判非主人（guest）→ 记忆零注入；`--mem off` → 零注入
- 个人库 L4 触发条件：`full` 档 或（`auto` 档 且句含显式记忆意图：之前/上次/以前/记得/我说过/我写过/关于我/我的偏好等）；普通指令不查个人库
- 异常/超时静默降级为空注入，绝不卡主流程

#### Scenario: 普通指令不碰个人库
- **WHEN** auto 档说「打开记事本」
- **THEN** 只召回座舱库（含偏好标签），个人库零查询、零注入

#### Scenario: 显式记忆意图才查个人库
- **WHEN** auto 档说「你还记得我之前写的复盘吗」
- **THEN** 在座舱库结果后追加带 `[记忆·个人背景]` 的个人库召回，总预算不超 1024B

### Requirement: 口述记住写偏好
- MUST：本节条目为强制约束。
- 句首「记住/记一下/记下来/记下」（允许 请/帮我 前缀与逗号停顿）→ 写座舱库 L1 semantic（author=user-direct），**不执行桌面任务**，回一句窗口提示
- 仅「记住」无内容 / 「记得…」/ 普通指令不得误判；`--mem off` 时不做记忆特判
- 写入失败只提示，不中断会话

#### Scenario: 记住下载位置
- **WHEN** 说「电脑，记住，以后下载都放D盘」
- **THEN** 座舱库新增 semantic 偏好条目，窗口显示「[记忆] 已记住偏好：下载都放d盘（座舱·L1，author=user-direct）」，不启动 freefall
