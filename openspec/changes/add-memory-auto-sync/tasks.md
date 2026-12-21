# 任务：add-memory-auto-sync（记忆自动同步 · 立项未开工）

## 0. 说明
本提案 2026-12-21 正式立项，仅在 openspec 登记待排期；以下任务全部未勾选，开工时逐项完成。

## 1. 调度内核 mem_sync.py
- [ ] 1.1 配置合并（`sync.toml` / `bridge.toml [sync]`）：interval_min、directions、auto_apply(off|add-only)、过滤白名单、静默时段；优先级 CLI > 配置 > 默认
- [ ] 1.2 `once`：两方向 `mem_carry.build_plan` → 审计日志 → `off` 只报告 / `add-only` 仅执行 add 动作
- [ ] 1.3 `run`：后台循环调度；`status` / `once --json` 机器可读输出
- [ ] 1.4 文件锁：与手工 `mem_carry.py --apply` 共用 `<data-dir>/sync/.lock`，单实例互斥，第二实例直接退出不写
- [ ] 1.5 写盘复用 `mem_carry.apply_plan`（写前全量备份 + rebuild）；失败不写并记 audit error；无变更不建备份、不重复写

## 2. 定时与提醒
- [ ] 2.1 Windows 计划任务安装/卸载脚本（`schtasks` 模板），或 `run` 常驻方式文档
- [ ] 2.2 冲突 / 待刷新 / 写入失败的终端高亮；桌面通知出口留接口
- [ ] 2.3 审计文件 `<data-dir>/sync/audit.jsonl` 轮转/保留策略（不无限膨胀）

## 3. 测试与文档
- [ ] 3.1 `test_memory_auto_sync.py`：临时两库 + 假时钟；off 不写、add-only 只写 add、不碰 update/conflict、锁互斥、审计逐条、失败不写、幂等
- [ ] 3.2 真实库只读冒烟（默认 off 只出计划，零写入；哈希校验不变）
- [ ] 3.3 README / 怎么玩 / CHANGELOG / STATUS / bridge.toml 注释同步
- [ ] 3.4 `openspec archive add-memory-auto-sync` + 提交推送

## 4. 后续阶段（不在本期实现，另开提案）
- [ ] 4.1 Phase C：实时同步（LMR 写入事件 / 文件 watcher 增量搬运）
- [ ] 4.2 自动更新/冲突仲裁规则（如未来开放，必须显式声明破坏性变更并加测试）
