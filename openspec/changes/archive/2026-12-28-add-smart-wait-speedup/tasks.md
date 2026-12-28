# Tasks: add-smart-wait-speedup

- [x] 1. `roi_hook/wait_patch.py`：缩略图/格差/条件等待 `smart_wait`（基于假时钟与假抓帧可测）
- [x] 2. `roi_hook/wait_patch.py`：`install()` 包装 `freefall.act.executor.Executor._post_events`（只替换 sleep 等待，事件顺序与 held 状态不变）
- [x] 3. `roi_hook/sitecustomize.py`：`FREEFALL_SMART_WAIT=on` 加载补丁（失败降级不炸）
- [x] 4. `executors.py`：build_env 透传三环境变量；日志放行 `[等待]`；档位字段与内置 `pulse` 档
- [x] 5. `voice_bridge.py`：`--smart-wait` / `--max-edge` / `--jpeg-quality`，优先级与夹紧，摘要/横幅
- [x] 6. `bench_engine.py`：make_bench_args/resolve 带三字段
- [x] 7. `bridge.toml`：默认值与注释
- [x] 8. `test_smart_wait.py`（42/42）+ 回归
- [x] 9. 真机验证补丁生效（wait 1500 → 550~680ms、wait 2000 → 503ms）
