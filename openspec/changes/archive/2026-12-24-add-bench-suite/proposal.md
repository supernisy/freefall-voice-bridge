# 提案：换发动机基准评测 bench_engine.py（P2-3）（add-bench-suite）

## Why
现在每次换模型/换执行器只能靠感觉「好像快了」；要回答「换了发动机到底提了多少、成功率多少」，需要一个可重复的本机基准：固定任务集、自动计时、自动判成败、输出对照表。

## What Changes
- 新 `bench_engine.py`：任务集 `BENCH_TASKS`（本机桌面 6~8 个可自动判定的短任务：打开记事本/计算器（算 2×5 得 10）、开画图、音量 10%、截图到桌面、显示桌面等）+ 每任务 `run（调当前引擎：freefall 或 pulse）/ check`；
-   - 计时：任务总耗时 + 首动作耗时（从首个 `cmd` 行）+ 轮数（`turn` 行计数）；
-   - 判定：进程/窗口（win32gui 枚举标题+psutil）或产物（文件存在/窗口标题含结果）——纯本地不靠 LLM 自评；
-   - 输出 `runs/bench_<ts>.json` + markdown 对照表（`--engine` 指定档位，或 `--compare a,b` 依次跑）；`--list` 看任务；`--only 名称` 单跑；
- 测试：`test_bench_suite.py` 用假执行器/假 checker 跑通计分、超时、失败判定；真机冒烟跑 `--engine freefall --only calc` 记录结果写进文档。
