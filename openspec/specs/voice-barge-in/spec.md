# voice-barge-in Specification

## Purpose
播报中抢话执行：TTS 播报期间收到非停词、非回声的新指令时，打断播报并把该指令送入正常链路执行（回声剥离 / 抢话判定 / 静默兜底 / 编排与配置）。

## Requirements

### Requirement: 播报回声剥离（harness 纯函数）
- MUST：本节条目为强制约束。
- `echo_residual(heard, spoken)`：输入 ASR 听到文本与当前播报文本，返回 `(剥回声后的残余用户话)`（小写去标点形态）：
  - 纯回声（相同 / 听到是播报子串 / 模糊字符命中 ≥60% 的「大体是回声」）→ `""`
  - 播报文本完整出现在听到文本里且带额外内容（「已停止任务打开计算器」）→ 去掉播报部分后的残余
  - 听到与播报部分模糊重叠 (≥60% 命中) → `""`；重叠但残余 ≥ `BARGE_MIN_CHARS(2)` 字 → 残余
  - 完全不像回声 → 原 heard；播报文本为空 → 原 heard
  - 单字（`len ≤ 1`，「停」等热停词已在前置处理）→ `""`（不当新指令，也不当残余）
- `BARGE_MIN_CHARS = 2`：抢话候选最短有效字数（剥回声、去标点空白后）

#### Scenario: 自己念的话不触发抢话
- **WHEN** 播报「任务完成（耗时 1.0s）」，ASR 回声听到「任务完成耗时十秒」或「任务完成」
- **THEN** `echo_residual` 返回 `""` → 不触发抢话

#### Scenario: 回声夹着用户新指令
- **WHEN** 播报「已停止任务」，ASR 听到「已停止任务打开计算器」
- **THEN** `echo_residual` 返回「打开计算器」→ 可触发抢话

### Requirement: 抢话判定（voice_bridge）
- MUST：本节条目为强制约束。
- `_barge_in_try(heard)` 仅在以下全部满足时返回待执行文本（候选指令）：
  - `--tts-interrupt on` 且 `--barge-in on`
  - 播音器可打断（`audible` 且有 `stop`），未被本句打断过（`interrupted` 为假）
  - 播音器正在播报（`speaking`），或处于播后回声尾巴（`in_speech()` 为真）
  - `echo_residual(heard, _announce_text)` 残余非空、去首尾标点后长度 ≥ 2
  - 残余不命中 `hot_stop_hit`（命中则转发 `_hot_stop_try` 走热停，不返回指令）
- 播报中命中：`ann.stop()` 成功 → `stop_kind="抢话"`、`_mute_until=0`、
  `_swallow_until = now + HOT_STOP_SWALLOW_SEC`、清 overhear 状态、打印 `  [抢话] 播报中听到「<指令>」→ 已打断播报，转执行`，
  返回候选指令；`stop()` 返回 False → 不返回指令
- 尾巴期命中（已播完、仅在 `in_speech()` 尾巴内）：不调 `stop()`、不置打断，打印
  `  [抢话] 播报间隙听到「<指令>」→ 接续执行`，仍清静音窗/开吞句窗并返回候选指令
- 任一条件不满足（未在播、纯回声、不足 2 字、开关关闭、已被热停/抢话打断）→ 返回 None，不打断播音

#### Scenario: 播报中说出新指令
- **WHEN** 正在播报「任务完成（耗时 1.0s）」，ASR 听到「打开计算器」
- **THEN** `_barge_in_try("打开计算器")` 返回「打开计算器」，播音被停、静音窗清零、吞句窗开启

### Requirement: 主循环接线与静默兜底（voice_bridge.run）
- MUST：本节条目为强制约束。
- 播报静音窗内：`delta/completed` 文本更新 `_overhear_text`（当前句累积文本）与 `_overhear_t`；
  先交 `_hot_stop_try`（热停优先）；`completed` 且热停未命中时交 `_barge_in_try`；
  命中候选 → 清 `self.tainted`（抢话是任务后的新指令）→ `spawn_fire(候选, "抢话")` 走完整闸门/执行链路
- 静默兜底：`_overhear_text` 非空且处于静音窗时主循环短轮询（≤0.2s）；`delta` 静默 ≥ `QUIET_SEC`
  仍无 `completed` → 对 `_overhear_text` 先热停后抢话判定一次并清空
- `speech_started` 且处于静音窗 → 清 `_overhear_text`
- 热停/抢话后的吞句窗照旧吞掉残余事件（`speech_started` 提前结束），不产生多余轮次

#### Scenario: 播报中被新指令打断后执行
- **WHEN** 首轮任务播报中，ASR 送来 `delta/completed "打开计算器"`
- **THEN** 播报被掐断，出现 `[抢话]` 行，新一轮以 `src=抢话` 进入闸门并执行（trace 中播报段 note 追加 `·抢话`）

#### Scenario: 纯回声不误触发
- **WHEN** 播报中 ASR 只送来播报文本自身的回声
- **THEN** `_barge_in_try` 返回 None，播报不被打断，不产生新轮次

### Requirement: 编排与配置（voice_bridge / harness）
- MUST：本节条目为强制约束。
- `_announce`：播音前复位播音器 `stop_kind`；被热停/抢话打断时 broadcast 段 `note = "<播报文本>·<stop_kind 或 热停>"`，
  清静音窗；`spoken` 返回值不变
- `_hot_stop_try`：若播音器已 `interrupted` → 返回 None（防同一打断重复触发）；成功时置 `stop_kind="热停"`、清 overhear 状态
- `_run_task`：启用声纹（`args.vp`）且 `src == "抢话"` 时声纹段 `status="skip"`、`note="抢话跳过（混播报回声）"`，
  不执行声纹判定；其余流程不变
- 配置：`--barge-in on|off`（默认 on）、`bridge.toml: barge_in`（CLI > toml > 默认，非法值落回 on）；
  `apply_settings` 摘要含 `barge_in`；横幅 TTS 行含「说新指令可抢话执行」或「抢话关闭」
- 既有行为不变：`--tts-interrupt off` 时热停与抢话均不生效；`barge_in` 与 `tts_interrupt` 独立配置但抢话以
  `tts_interrupt on` 为前提

#### Scenario: 配置优先级
- **WHEN** `bridge.toml` 写 `barge_in = "off"`，命令行显式 `--barge-in on`
- **THEN** 生效值为 on；仅 toml 为 off 时生效值为 off；非法值 → on
