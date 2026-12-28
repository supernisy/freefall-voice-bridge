# Tasks: add-doctor-check

- [x] 1. `doctor.py`：8 组检查函数 + `run_checks` 容错编排 + `summarize`/`format_text`
- [x] 2. CLI：`--json` / `--only` / `--list` / `--online` / `--help`，退出码 0/1/2
- [x] 3. 密钥只报长度不打印值；online 默认不联网
- [x] 4. `test_doctor.py`（45/45）
- [x] 5. 真机只读冒烟：`doctor.py` → 42 通过 / 2 警告（pystray、edge-tts 未安装）/ 0 失败；`--only online --online` → 网关可达 HTTP 200（203ms）
