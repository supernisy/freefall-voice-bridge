# 任务：add-bench-suite（换发动机基准评测 bench_engine.py（P2-3））

## 1. 任务集与判定
- [ ] 1.1 `BENCH_TASKS` 定义 + check 函数（窗口/文件断言）
- [ ] 1.2 计时（总耗时/首动作/轮数）解析

## 2. 执行与对照
- [ ] 2.1 `run_bench(engine, task_ids)` + JSON 落盘 + markdown 表
- [ ] 2.2 `--compare a,b` 依次跑不同档位；`--list`/`--only`/`--timeout`

## 3. 测试与真机
- [ ] 3.1 `test_bench_suite.py`（假执行器/假 check）
- [ ] 3.2 真机 `--engine freefall --only …` 冒烟 + 文档 + 归档推送
