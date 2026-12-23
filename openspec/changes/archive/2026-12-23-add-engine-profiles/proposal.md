# 提案：可换发动机档位（P0-0 · v0.30.0）（add-engine-profiles）

## Why
国产模型是当前的「发动机」，承认它比不过前沿模型；但**换发动机必须只改配置不改语音层**。现在换执行器/换规划模型要分别改 `executor` + `planner_model` + `planner_base_url` + `planner_key_env` + `skydive_cmd` 五处，且没有自检：换完不知道能不能跑、缺什么。用户原话：「万一以后能换掉的时候，能快速就变，把性能提上来」。

## What Changes
- `executors.py`：内置发动机档 `ENGINES`（`freefall` 默认 / `freefall-max` 强模型慢思考 / `skydive` 官方适配）；`resolve_engine(name, cfg)` 合并用户自定义 `bridge.toml [engines.<name>]`（executor / planner_model / planner_base_url / planner_key_env / skydive_cmd / note）；返回 `{name, executor, planner_model, planner_base_url, planner_key_env, skydive_cmd, note, source}`；未知档位抛 `ValueError` 列出可用档。
- `engine_report(cfg, args)` 自检：执行器是否注册、`skydive` 可执行是否存在、key 环境变量是否有值、可用档位列表（`--list-engines` 打印）。
- 优先级：**命令行显式参数 > 发动机档 > bridge.toml 顶层字段 > 内置默认**（档位只填「用户没显式指定」的字段）。
- `voice_bridge.py`：新增 `--engine NAME`、`--list-engines`；`apply_settings` 先解析档位再逐字段合并，生效摘要加 `engine`；启动打印 `[发动机] 档位=… 执行器=… 大脑=… 网关=…（可换: …）`；未知档位启动即报错退出。
- `bridge.toml`：`# engine = "freefall"` 与 `[engines.xxx]` 示例 + 注释。

## 风险与退路
没有自定义档字段校验（拼错的字段被忽略并在自检里提示）；不自动探测网关可用模型（避免启动慢/联网失败阻断）。
