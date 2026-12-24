# 任务：add-bench-suite（换发动机基准评测 bench_engine.py（P2-3））

## 1. 任务集与判定
- [x] 1.1 `BENCH_TASKS` 定义 7 个任务 + check 函数（窗口标题/进程/桌面新增图片/可见窗口数；截图任务 `prepare_screenshot` 记基线）+ `summarize_events` 计时解析（首动作/轮数/cmd 数）
- [x] 1.2 计时解析纯函数：`summarize_events(lines, stamps)` → `first_action_sec / turns / cmd_count`（stamps 优先、回退前缀时间戳；pulse `cmd 轮.动作` 计轮）

## 2. 执行与对照
- [x] 2.1 `run_one(task, engine)`（可注入假执行器/桥；线程超时杀 `bridge.proc`；断言/异常都记 ok=False + reason）+ `run_bench(engine, ids, timeout)` 写 `runs/bench_<ts>.json`（ts/engine/engine_spec/dry_run/results/summary）+ `format_table(results)` markdown 表 + `format_summary`
- [x] 2.2 `--compare a,b` 依次跑不同档位；`--list` / `--only` / `--timeout` / `--dry-run` / `--out-dir` / `--json`

## 3. 测试与真机
- [x] 3.1 `test_bench_suite.py`（111/111：假执行器/假 check/临时目录；任务集、计时解析、本地断言 monkeypatch、run_one 各路径、run_bench JSON/only/可复现/对照表、CLI list/help/skydive 127/compare/json/未知 rc=2）
- [x] 3.2 真机 `--engine freefall --only open_notepad --timeout 90` 冒烟：✅ 成功 总 19.92s 首动作 3.86s 3 轮，`runs/bench_20261224-123958.json` 落盘；文档 + 归档推送
