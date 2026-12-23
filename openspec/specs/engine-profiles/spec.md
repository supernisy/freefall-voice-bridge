# engine-profiles Specification

## Purpose
发动机档位（engine-profiles）：把「执行器 + 规划模型（大脑）+ 网关 + key」打成一个可命名的档位，换发动机只改一个名字、语音层零改动。`executors.py` 提供内置 `freefall / freefall-max / skydive` 三档与 `resolve_engine / engine_names / engine_report`（支持 `bridge.toml [engines.<名字>]` 自定义与覆盖、就绪自检）；`voice_bridge.py` 提供 `--engine NAME`、`--list-engines`，合并优先级为「命令行显式参数 > 发动机档 > bridge.toml 顶层 > 内置默认」，未知档启动即报错退出 1。

## Requirements

### Requirement: 发动机档位（executors.py + voice_bridge.py）
- MUST：本节条目为强制约束。
  - `executors.py` 新增 `ENGINES` 内置档：`freefall`（executor=freefall，planner_model=qwen3.8-flash，默认网关，默认 key 环境变量）、`freefall-max`（executor=freefall，planner_model=qwen4-max，同网关）、`skydive`（executor=skydive）。每档字段：`executor / planner_model / planner_base_url / planner_key_env / skydive_cmd / note`。
  - `resolve_engine(name, cfg)`：`cfg` 的 `[engines.<name>]` 可新增自定义档或覆盖内置档字段；name 为空返回 None（保持旧行为）；name 未知抛 `ValueError`。
  - `voice_bridge.apply_settings`：`args.engine`（CLI）> `cfg["engine"]`；档位字段仅在该字段 CLI 未显式给出时生效；摘要 dict 增 `engine`（档位名或 ""）。
  - `voice_bridge.py main`：`--engine` 缺省 None；`--list-engines` 打印自检表后退出 0；未知档位打印错误并退出 1。
  - `engine_report(cfg, args)` 返回多行文本：每行 `name | executor | planner_model | 状态`（skydive 可执行是否存在 / key 是否已设）。

#### Scenario: 档位切换即换发动机
- **WHEN** `bridge.toml` 写 `engine = "freefall-max"` 而不改其它字段
- **THEN** 生效 `executor=freefall`、`planner_model=qwen4-max`，摘要 `engine=freefall-max`

#### Scenario: 命令行覆盖档位
- **WHEN** `bridge.toml` 写 `engine = "skydive"`，命令行带 `--planner-model qwen3.8-flash`
- **THEN** executor=skydive，planner_model 用命令行值（命令行 > 档位 > toml）

#### Scenario: 未知档位拒绝启动
- **WHEN** `--engine nope`
- **THEN** 打印可用档位列表并退出 1，不启动会话

#### Scenario: 自检列出档位状态
- **WHEN** `--list-engines`
- **THEN** 输出 freefall / freefall-max / skydive 档及 skydive 是否已安装、key 是否已设置，退出 0
