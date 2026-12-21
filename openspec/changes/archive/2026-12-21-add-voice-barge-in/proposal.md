# 提案：播报中抢话执行（add-voice-barge-in，v0.16.0）

## Why
v0.15.0 的热停让播报中喊「停」能立刻掐播报，但只认停词：用户想在播报说到一半时直接说新指令
（「打开计算器」「再大声点」），现在这些非停词语音会被静音窗当作回声直接丢弃，只能等它念完
（2~4 秒 + 0.7s 尾巴）再说。路线图未做项第 1 条：「播报中非停词新指令打断并执行」。
TTS 播报期间耳朵本来就是半开的（热停用的同一条通路），补上「非回声新句 → 停播报 + 转执行」
即可形成完整打断闭环：停词=只掐播报，新指令=掐播报并去做。

## What Changes
- `harness.py`：
  - 新增 `echo_residual(heard, spoken)`：从 ASR 听到的文本里剥掉自己播报的回声——纯回声/子串/模糊相似
    （≥60% 字命中）→ `""`；回声里夹着用户新话（「已停止任务打开计算器」）→ 残余「打开计算器」；
    完全不像回声 → 原文本（小写去标点形态）；单字（如「停」）不作为抢话候选（热停已处理）；新增
    `BARGE_MIN_CHARS = 2` 最小候选字数。
- `voice_bridge.py`：
  - 播报静音窗（半开耳朵）里：`delta/completed` 文本除了先交 `_hot_stop_try`（热停优先），
    在 `completed` 时（或 delta 静默超过 `QUIET_SEC` 的兜底路径）再交 `_barge_in_try(文本)`：
    - 条件：`--tts-interrupt on` 且 `--barge-in on`；可打断播音器（audible 且有 stop）；正在播报
      （`speaking`）或处于播后回声尾巴（`in_speech`）；尚未被本句打断过（`interrupted` 防重入）
    - `echo_residual(heard, _announce_text)` 剥回声；纯回声/不足 2 字 → 忽略
    - 残余命中热停词（「回声+停」混读）→ 转发热停，不执行
    - 播报中 → `ann.stop()`（置 `stop_kind="抢话"`），打印 `  [抢话] 播报中听到「…」→ 已打断播报，转执行`；
      尾巴期（已播完）→ 不打断，打印 `  [抢话] 播报间隙听到「…」→ 接续执行`
    - 清静音窗、开吞句窗（同热停 1.5s）、清 overhear 状态；返回待执行指令文本
    - 主循环拿到候选 → 清 `tainted`（抢话是任务后的新指令，不按「执行中过滤」）→ `spawn_fire(cand, "抢话")`
      走完整链路（闸门 → 记忆 → 执行 → 播报 → 落档）
    - 静默兜底：播报中 `_overhear_text` 非空时主循环短轮询，`delta` 静默 ≥ `QUIET_SEC` 未等到 `completed`
      也触发同一判定（与正文收句兜底同口径）
  - `_announce`：播音前复位 `stop_kind`；被热停/抢话打断时 broadcast 段 `note = "<文本>·热停|·抢话"`；
    `stop_kind` 兜底为「热停」保持旧行为
  - `_run_task`：启用声纹（`--vp`）且 `src == "抢话"` 时声纹段标 `skip / 抢话跳过（混播报回声）`——播报期麦克风混着 TTS 回声，
    声纹嵌入不可靠（与热停同类取舍）；其余闸门/记忆/落档不变
  - 配置：`--barge-in on|off`（默认 on）+ `bridge.toml: barge_in`（CLI > toml > 默认）；生效摘要含 `barge_in`；
    横幅 TTS 行追加「说新指令可抢话执行 / 抢话关闭」
- `bridge.toml`：新增 `barge_in = "on"` 与注释。
- 新增 `test_voice_barge_in.py`；README / 怎么玩 / CHANGELOG / STATUS 同步。

## 验证口径
- `test_voice_barge_in.py`：`echo_residual`（纯回声/子串/模糊回声「耗时十秒」/混合「已停止任务打开计算器」/
  完全无关/单字/空）；`_barge_in_try`（播报中命中→返回指令+stop+静音窗清零+吞句窗+`[抢话]` 打印；
  回声忽略；混合回声+停→转热停；未在播/已打断/barge_in=off/tts_interrupt=off→不动作；尾巴期接续不打断）；
  `_announce` 抢话打断 broadcast note `·抢话`；配置优先级与横幅；`Bridge.run()` 端到端（假 ASR 通道 +
  假播音器：首轮播报中注入 `delta/completed "打开计算器"` → 播音被掐、第二轮 `src=抢话` 执行、trace 记
  `·抢话`）；纯 delta 无 completed 的静默兜底路径
- 回归：既有全部测试套件 + `eval_harness.py` 4/4 + `regress_wav.py` PASS + `openspec validate --all --strict`

## Impact
- 受影响规格：新增能力 `voice-barge-in`；微调 `voice_bridge` 播报窗与 `broadcast` 段备注
- 代码：新增 `test_voice_barge_in.py`；改 `harness.py`、`voice_bridge.py`、`bridge.toml`
- 默认行为：`barge_in = "on"`（仅在 `--announce tts` 且 `tts_interrupt = on` 时可能生效；console/off 播报器、
  文字模式、非播报期完全不走该路径）；`--barge-in off` 只保留热停；`--tts-interrupt off` 整个半开耳朵关闭

## 不在本期
- 播报期抢话的声纹判定（混 TTS 回声，仍跳过；见 `_run_task` 说明）
- 播报中喊非停词时「先刹当前任务」——任务执行期刹车仍走原有立即刹车/层2 判定，与播报期无关
- 本地 TTS 新提供方（GPT-SoVITS/CosyVoice）、「眼睛」摄像头通道、座舱↔个人记忆显式搬运（后续路线）
