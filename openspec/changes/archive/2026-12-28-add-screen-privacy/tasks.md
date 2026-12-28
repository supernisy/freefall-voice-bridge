# Tasks: add-screen-privacy

- [x] 1. `roi_hook/privacy_guard.py`：词表/判定/配置/统计
- [x] 2. `roi_hook/privacy_guard.py`：窗口枚举 + 坐标映射 + 图像脱敏（mosaic/black）
- [x] 3. `roi_hook/privacy_patch.py`：包装 MSSBackend.grab（幂等/异常放行）
- [x] 4. `roi_hook/sitecustomize.py`：`FREEFALL_PRIVACY=on` 加载
- [x] 5. `executors.py`：build_env 透传 + 日志放行
- [x] 6. `voice_bridge.py`：`--privacy on|off` + 摘要/横幅
- [x] 7. `bench_engine.py` / `bridge.toml`
- [x] 8. `test_privacy_guard.py`（55/55）+ 回归
- [x] 9. 真机只读冒烟（真实抓屏 1280×800、9 个窗口枚举、补丁已安装、无敏感窗口时原样放行）
