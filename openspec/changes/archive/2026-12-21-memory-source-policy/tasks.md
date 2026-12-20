# 任务清单：memory-source-policy

## 1. 口径梳理（用户拍板 2026-12-20）
- [x] 1.1 枚举 LMR 记忆类型与来源，按智能座舱对标定四层：L1 偏好画像(semantic) / L2 场景技能(procedural) / L3 经历(episodic) / L4 背景知识（原个人主库 741 条）
  - 存量统计：import:workbuddy-* 734 条（L4）、user-direct 5 条、voice-bridge 2 条；L4 默认不注入
- [x] 1.2 定口径并获用户确认「按这个来做」：双库（座舱库 data-cabin=L1~L3；个人库 data=L4）、声纹身份过滤（guest 零注入）、上云前预算 1024B（座舱 700 + 个人 300）、来源标签、L4 意图触发、口述「记住」写 L1、意图转换留显式通道

## 2. 落地
- [x] 2.1 双库拆分：新增 `cabin_memory.py`（座舱库自动 init --no-sample；旧 voicebridge 活跃记录迁入座舱库）；`voice_bridge.py` 移除旧 `mem_recall/mem_record` 改走 `cabin_memory`；落档改写座舱库 L3，个人库零写入
- [x] 2.2 来源过滤注入与档位：`--mem auto|full|off`（bridge.toml `mem="auto"` 默认，旧 `--mem` 裸开关=auto）；座舱库 recall 按 type 标 `[记忆·偏好/场景/经历]`（≤700B）；个人库 7867 语义+inject 关键词兜底标 `[记忆·个人背景]`（≤300B，仅 owner 且 auto+显式意图 / full）；总 ≤1024B；guest/off 零注入；异常静默降级
- [x] 2.3 口述「记住…」→ 座舱库 L1 semantic（author=user-direct），不执行桌面任务；「记得…」不误判；空内容不写；写失败提示不中断；`--mem off` 时不启用
- [x] 2.4 实测注入质量抽查：端到端「记住下载放D盘」→「下载文件放哪」命中注入 + 落档闭环；普通指令只召回座舱库、不碰个人库
- [x] 2.5 座舱库自包含（2026-12-20 追加拍板）：新增 `seed_cabin.py`（幂等/`--dry-run`）把个人库 741 条**不蒸馏原样复制**进座舱库（跳过 2 条同名；2 条 user-direct 副本 author 规整为 `import:personal-copy`，provenance 原样；座舱库 742 条 = 管家层 3 + 背景底库 739）并 `rebuild` 索引；`cabin_memory.py` 单次召回按 author 前缀（`import:`=背景底库）分拣两层——管家层 L1~L3 默认召回 ≤700B，背景底库 L4 仅显式意图或 full 档 ≤300B、标签 `[记忆·个人背景]`；移除个人库直读（personal_recall / 7867 语义服务）；`voice_bridge.py` 横幅与 `bridge.toml` 注释同步；`regress_wav.py` 改用 `FREEFALL_CABIN_DATA` 临时库隔离

## 3. 验证
- [x] 3.1 端到端闭环：`--wav-mic --fake-busy`（临时座舱库隔离）——「电脑，记住，以后下载都放D盘」→ `[记忆] 已记住偏好`（写 L1 semantic）；「电脑，下载文件放哪」→ `命中1条(座舱1): - [记忆·偏好] 偏好：下载都放d盘` → 执行 → `已落档(座舱·L3 经历)`；「打开记事本」→ 无相关(座舱0) → 落档 L3
- [x] 3.2 边界与回归：`test_memory_policy.py` 39/39（背景底库分层/不互通/预算/身份/档位）；`test_executor.py` 14/14；`test_config_wake.py` 32/32；`test_kws_gate.py` 30/30；`test_roi.py` 21/21；`regress_wav.py` PASS；guest/off 零注入、超长截断 ≤1024B、默认档 auto
- [x] 3.3 分层召回实测（真实座舱库 742 条）：`打开记事本`→管家层 1 条（不再被 739 条背景召回的无关结果挤满 top-12）；`下载文件放哪`→座舱 0 / 背景 0（无噪声泄漏）；`你还记得我之前写的面试复盘吗`→背景 2 条带 `[记忆·个人背景]`；`A2UI 复盘`（full）→背景 2 条；座舱库 742 条、个人库 741 条不变
