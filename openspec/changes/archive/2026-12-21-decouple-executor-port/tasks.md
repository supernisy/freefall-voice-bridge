# 任务清单：decouple-executor-port

## 1. 实现
- [x] 1.1 定义执行器契约与注册表：`executors.py`（`Executor` 基类：name/capabilities/run；`register`/`get_executor`/`available`；未知执行器明确报错并列出可用项）
- [x] 1.2 封装 FreefallExecutor：原 `voice_bridge.execute()` 逻辑迁入（命令组装 `build_cmd()`、env 注入 ROI hook、stdout 过滤打印、Popen→bridge.proc、耗时/退出码）
- [x] 1.3 配置与入口：`bridge.toml executor="freefall"` + `--executor`（CLI > toml > 默认）；启动校验与横幅打印 `[执行器] freefall（能力: …）`；`Bridge.execute()` 委托适配器

## 2. 验证
- [x] 2.1 单测：`test_executor.py` 14/14（注册/查找/能力声明/命令组装/委托转发/未知执行器报错/配置优先级）
- [x] 2.2 回归：默认执行器端到端不变（`regress_wav.py` PASS；`--wav-mic` 端到端日志出现 `[执行器] freefall（可插拔；能力: …）`）；其余单测 32/32 + 30/30 + 21/21 + 32/32
