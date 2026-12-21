# 任务：add-voice-barge-in（播报中抢话执行）

## 1. harness：回声剥离
- [x] 1.1 新增 `BARGE_MIN_CHARS = 2` 与 `echo_residual(heard, spoken)`（纯回声/子串/模糊 ≥70% → ""；
      混合回声+用户话 → 残余；无关 → 原文本；单字 → ""）
- [x] 1.2 单测覆盖：纯回声、子串、ASR 模糊回声（耗时十秒）、混合插话、无关指令、单字、空串

## 2. voice_bridge：抢话判定与接线
- [x] 2.1 Bridge 状态：`_overhear_text/_overhear_t`、`_overhear_reset()`
- [x] 2.2 `_barge_in_on()`；`_hot_stop_try` 加 `interrupted` 防重入 + 置 `stop_kind="热停"` + 清 overhear
- [x] 2.3 `_barge_in_try(heard)`：开关/播音器/在播或尾巴/未打断校验 → `echo_residual` → 残余热停词转热停 →
      长度 ≥2 → 播报中 `ann.stop()` + `stop_kind="抢话"` + 打印 `[抢话]` + 清静音窗 + 开吞句窗 → 返回指令
- [x] 2.4 主循环静音分支：delta/completed 记 `_overhear_text`；completed 时先热停后抢话，命中 →
      清 `tainted`、`spawn_fire(cand, "抢话")`；speech_started 清 overhear
- [x] 2.5 静默兜底：播报期 `_overhear_text` 非空时短轮询；delta 静默 ≥ QUIET_SEC 未等到 completed 也判定
- [x] 2.6 `_announce`：播音前复位 `stop_kind`；打断时 note 追加 `·<stop_kind|热停>`；`_run_task` 抢话跳过声纹段
- [x] 2.7 配置：`--barge-in on|off` + `bridge.toml: barge_in` + 摘要 + 横幅（抢话/抢话关闭）

## 3. 测试与文档
- [x] 3.1 `test_voice_barge_in.py`：纯函数 / `_barge_in_try` / `_announce` note / 配置 / 横幅 /
      `Bridge.run()` 假通道端到端（含尾巴期与静默兜底）
- [x] 3.2 全量回归（既有测试 + eval_harness + regress_wav + openspec validate）
- [x] 3.3 README / 怎么玩 / CHANGELOG / STATUS / bridge.toml 同步
- [x] 3.4 `openspec archive add-voice-barge-in` + 提交推送
