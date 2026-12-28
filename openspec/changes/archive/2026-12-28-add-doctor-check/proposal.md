# 提案：环境体检 doctor.py（S3 产品化第一件）（add-doctor-check）

## Why
这套座舱由 30+ 个脚本 / 外部依赖 / 模型凭证 / 本地资产（声纹模板、人脸模型、KWS 模型、记忆库、freefall 解释器）组成，换机、重装、升级后「哪里没配好」只能靠翻文档猜。需要一条只读命令把「环境 / 文件 / 依赖 / 配置 / 凭证 / 资产 / 工具 / 在线连通」一次查清，缺什么给明确提示。

## What Changes
- 新增 `doctor.py`：8 组检查，逐项 `[OK]/[WARN]/[FAIL]/[SKIP]` + 汇总 + 退出码（0 无 FAIL / 1 有 FAIL / 2 参数错）
  - `env`：Python 版本、是否 venv、平台
  - `files`：核心脚本存在且 `compile()` 可编译；`roi_hook/` 补丁文件（缺 → warn）
  - `deps`：核心依赖（PIL/numpy/win32gui/win32api/psutil/mss，缺 → fail）；可选（cv2/onnxruntime/pystray/sherpa_onnx/sounddevice，缺 → warn）
  - `config`：`bridge.toml` 可解析（语法坏 → fail、缺失 → warn）；`smart_wait/privacy/shell/confirm/roi` on/off、`max_edge` 320~2560、`jpeg_quality` 30~95、`engine` 档位是否存在 → 非法 warn
  - `keys`：按引擎档/顶层/默认取 `planner_key_env`，报「已设置（长度 N）」或 fail，绝不打印值
  - `assets`：声纹/人脸模型/KWS 模型/座舱记忆库/logs 可写 → ok/warn
  - `tools`：git / powershell / edge-tts（缺失 warn）、freefall 解释器与源码目录（缺失 fail）
  - `online`：默认 skip；`--online` 才 GET `{base_url}/models` 带 Bearer（8s 超时）→ ok/fail，无 key → skip
- CLI：`--json`（只输出 JSON：tool/elapsed_sec/results/summary）、`--only env,deps`（未知组 rc=2）、`--list`、`--online`、`--help`
- 容错：doctor 自身永不抛异常——单检查组抛异常记为 fail 条目；行格式错/非法状态归一
- 测试 `test_doctor.py`（45 项：假检查项/异常/格式错/only/summarize/format_text/临时配置坏值/keys 档位取值/online 未启用 skip/真实检查无 fail/CLI json·only·list·help）
