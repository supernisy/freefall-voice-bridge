# 提案：执行器（手眼）钩子与契约（decouple-executor-port）

## Why
当前语音桥 = 「耳朵（云端实时 ASR）+ 闸门/声纹/刹车/记忆」 与 「手（freefall + qwen3.8-flash）」 两层，
但手通过 `voice_bridge.execute()` 里硬编码的 CLI 拼装 + stdout 关键词过滤 + freefall 专属环境（ROI hook、freefall.toml）耦合在一起。
这套手（开源 freefall + 国产模型）本质是 Skydive 的降级平替；未来若官方 Skydive 可用或出现更强的 computer-use agent，
换「手」不应动座舱层（耳朵/闸门/声纹/刹车/记忆/播报）。

## What Changes
- 新增 `executors.py` 执行器适配层，定义契约：
  - `Executor.name`（配置键）、`capabilities`（能力声明）、`run(text, bridge) -> int`（退出码；期间把 Popen 挂 `bridge.proc` 供刹车 kill）
  - 注册表 `@register` / `get_executor(name)` / `available()`；未知执行器启动时报错并列出可用项
- 现有 freefall 逻辑整体移入 `FreefallExecutor`（能力：`stdout.events`、`roi`、`screenshot.max_edge`、`dry_run`；`build_cmd()` 纯函数便于单测）
- 配置：`bridge.toml executor = "freefall"`；`--executor`（优先级 CLI > 文件 > 默认）；`Bridge.execute()` 仅委托 `get_executor(self.args.executor).run(text, self)`
- 替换指引：新执行器新增一个 `Executor` 子类并 `@register` + 配置 `executor = "<name>"`，语音层零改动；
  验收套件 = `regress_wav.py` + `--wav-mic` 端到端场景集
- 预留候选名：`skydive`（暂不实现，待升级版可用）

## Impact
- 受影响规格：`task-execution`（ADDED 执行器插拔契约）
- 代码：新增 `executors.py`；`voice_bridge.py` 的 `execute()` 改为委托、移除 FREEFFALL 常量（移入适配器）；`bridge.toml` 加 `executor`
- 回归：`test_executor.py` 14/14；既有端到端与单测不变

## 不在本期
- 具体写 `skydive` 适配器（等可用的升级版/许可条件）
- 事件流 schema 再细化（当前以 stdout 行式事件为主，足够 freefall；未来新执行器可在 adapter 内映射到相同输出）
