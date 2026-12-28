# doctor-check Specification

## Purpose
环境体检 `doctor.py`：一条只读命令查 环境/文件/依赖/配置/凭证/资产/工具/在线连通 8 组；逐项 OK/WARN/FAIL/SKIP + 汇总 + 退出码；密钥只报长度；默认不联网。

## Requirements

### Requirement: 环境体检（doctor-check）
系统 SHALL 提供只读命令 `python doctor.py`，检查环境/文件/依赖/配置/凭证/资产/工具/在线连通，并输出可操作的提示。

- MUST：默认不联网（`online` 组 skip）；`--online` 才请求 `{base_url}/models` 并 8s 超时。
- MUST：绝不在输出里打印任何密钥/令牌明文，只报「已设置（长度 N）」或未设置。
- MUST：doctor 自身不抛异常——某项检查抛异常记为该组 fail 条目，其余照跑。
- MUST：退出码 0=无 FAIL、1=有 FAIL、2=参数错（未知 `--only` 组）。
- MUST：`--json` 只输出可解析 JSON（`tool`/`elapsed_sec`/`results`/`summary`）。

#### Scenario: 全健康
- **WHEN** `python doctor.py --json`
- **THEN** `summary.healthy=true`、`summary.fail==0`，退出码 0

#### Scenario: 缺关键依赖
- **WHEN** 某个核心依赖 import 不到或 freefall 解释器不存在
- **THEN** 对应条目 status=`fail`，退出码 1，其余条目照常输出

#### Scenario: 未知检查组
- **WHEN** `python doctor.py --only zzz`
- **THEN** stderr 提示未知组，退出码 2
