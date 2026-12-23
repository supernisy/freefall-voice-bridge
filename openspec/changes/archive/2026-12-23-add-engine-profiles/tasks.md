# 任务：add-engine-profiles（可换发动机档位（P0-0 · v0.30.0））

## 1. 发动机档位内核（executors.py）
- [x] 1.1 `ENGINES` 内置三档 + `engine_names()`
- [x] 1.2 `resolve_engine(name, cfg)`（自定义档合并、字段白名单、未知档抛错）
- [x] 1.3 `engine_report(cfg, args)`（执行器注册/可执行文件/key/可用档）

## 2. voice_bridge 接入
- [x] 2.1 `--engine` / `--list-engines` 参数
- [x] 2.2 `apply_settings` 先档位后字段合并（CLI > 发动机 > toml > 默认）
- [x] 2.3 配置摘要 `engine` + 启动 `[发动机]` 行 + 未知档报错
- [x] 2.4 bridge.toml 示例与注释

## 3. 测试与文档
- [x] 3.1 `test_engine_profiles.py`：档位切换只改配置即换 executor/planner；CLI 覆盖档位；档位覆盖 toml；自定义 [engines.x]；未知档报错；自检报告；不带 engine 时与旧行为一致
- [x] 3.2 冒烟：`--list-engines`、`--engine skydive --text …`、`--engine freefall-max --dry-run`
- [x] 3.3 README / 怎么玩 / CHANGELOG / STATUS / 知识地图 同步
- [x] 3.4 归档 + 提交推送
