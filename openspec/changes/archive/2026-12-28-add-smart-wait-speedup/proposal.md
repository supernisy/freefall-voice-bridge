# 提案：S1 加速——智能等待 + 截图减负（add-smart-wait-speedup）

## Why
最近 8 次 freefall 运行的 51 条 timing 均值：模型推理 1361ms（34%）、传输 1191ms（30%）、执行+等待 1281ms（32%）、观测 124ms（3%）。也就是说「模型只占约 1/3」，约 62% 花在 `wait MS` 无条件干等和截图上传上——这两块是 harness 能治的，不依赖模型升级：
- planner 经常写 `wait 1500/2000` 干等满，实际上界面 300~600ms 就画好了；
- 截图按 1280 长边 / JPEG 70 传，降到 1024/60 可省约 35% 图像 token 与 45% 流量，肉眼与模型都够用。

## What Changes
- 新增 `roi_hook/wait_patch.py`：运行时条件等待补丁（不改上游 freefall 源码）——`wait MS` 时每 ~100ms 抓 64×40 灰度缩略图与基线比较，≥4 格变化 ≥10 灰度级视为「画面变了」，变化后连续 ~120ms 不再变则提前继续，最多等满 MS；截图不可用/异常/killswitch 回退；日志 `[等待] wait 1500 → 320ms（提前）`
- `roi_hook/sitecustomize.py`：`FREEFALL_SMART_WAIT=on` 时自动加载 `wait_patch.install()`（与 ROI 补丁互不影响，失败降级原行为）
- `executors.py`：`FreefallExecutor.build_env` 透传 `FREEFALL_SMART_WAIT` / `FREEFALL_MAX_EDGE` / `FREEFALL_JPEG_QUALITY`；输出过滤加 `[等待]`；`_ENGINE_FIELDS` 增加 `smart_wait` / `max_edge` / `jpeg_quality`；`DEFAULT_ENGINES` 补上 `pulse` 内置档（便于 bench 直接 `--engine pulse` 对照）
- `voice_bridge.py`：`--smart-wait on|off`、`--max-edge 320~2560`、`--jpeg-quality 30~95`；优先级 CLI > 发动机档位 > bridge.toml > 默认（on / 1280 / 70）；`apply_settings` 摘要与启动横幅显示 `smart_wait=… shot=…x…`
- `bench_engine.py`：`make_bench_args` 与档位解析带三字段（默认 on/1280/70）
- `bridge.toml`：`smart_wait = "on"`、`max_edge = 1280`、`jpeg_quality = 70`
- 测试：`test_smart_wait.py`（42 项：纯函数缩略图/差异/日志、条件等待各分支（变化稳定/始终不变等满/持续变化到上限/噪声忽略/截图不可用回退/已停止/0ms/抓帧异常）、真实 `Executor._post_events` 打补丁后事件顺序与 killswitch、sitecustomize 开关、build_env 透传、档位字段与内置 pulse、apply_settings 优先级与夹紧、CLI `--help`）
