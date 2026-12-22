# echo-guard Specification

## Purpose
人机同说区分 / 防自循环回声防火墙（echo-guard）：`echo_guard.py` 用无声调拼音音节序列对照电脑最近播报的文本（`EchoGuard` 账本含流式增量与播完 TTL），把 ASR 听到的话判为纯回声（echo）、电脑回声+人话（mixed，返回剥掉回声的残余）或人话（human，防误剥）；`voice_bridge.py` 据此在播后丢弃自循环/只留人话再走闸门，在播中抢话与热停时不被回声盖掉，也不误剥独立短命令。

## Requirements

### Requirement: 文本回声判定 echo_guard.py
- MUST：本节条目为强制约束。
- 新增 `echo_guard.py`（独立模块，不 import 桥、不依赖网络/音频设备；pypinyin 缺失时退化逐字比对）：
  - 常量 `DEFAULT_TTL=6.0`、`DEFAULT_MAX_ENTRIES=6`、`MIN_BLOCK=2`、`ECHO_MIX_COVER=0.4`、
    `ECHO_SPOKEN_COVER=0.55`、`ECHO_PURE_COVER=0.85`；`PINYIN_AVAILABLE` 标记依赖可用性。
  - `normalize_text(text)`：小写、去空白与中英文标点。
  - `tokens(text)` → `[(key, char)]`：连续中文整段送 `lazy_pinyin` 取无声调拼音（保留多音字上下文），
    英文/数字逐字符小写；标点空白跳过；每项保留原字用于还原残余。
  - `classify_texts(heard, spoken_texts=None)` → `EchoVerdict(label, residual, coverage, matched)`：
    1. 归一化后为空 → `empty`；
    2. 无电脑播报文本或无匹配 → `human`，`residual` 为归一化原文；
    3. 用 `SequenceMatcher` 在听到/电脑文本的 key 序列上找连续 ≥`MIN_BLOCK` 的匹配块并合并，
       收集听到侧被覆盖下标集合 `matched`；
    4. 计算两侧覆盖度 `coverage=len(matched)/len(heard_tokens)` 与
       `best_spoken_cov=该匹配集/账本中覆盖比最高那句的长度`；
    5. 残余为空 → `echo`；`coverage < ECHO_MIX_COVER` 或 `best_spoken_cov < ECHO_SPOKEN_COVER`
       → `human`（不剥，防用户短指令被误剥）；残余纯数字/时间单位（`_numeric_like`）→ `echo`；
    6. 否则 `mixed`，`residual` 为被覆盖下标之外的原字拼接。
  - `EchoGuard(ttl=DEFAULT_TTL, max_entries=DEFAULT_MAX_ENTRIES, clock=None)`：
    - `begin(text="", now=None)` 入账新的一句（active）；`update(text, now=None)` 更新当前 active 句
      （无 active 则等同 begin，用于流式 on_partial）；`finish(text=None, now=None)` 定稿并把时间戳
      刷新到结束时刻（TTL 从播完起算）；`remember(text, now=None)` = begin+finish；
    - `recent_texts(now=None)` 返回 TTL 内非空文本列表（含仍在播的当前句）；
    - `classify(heard, now=None)` 对照 TTL 内全部账本做 `classify_texts`；
    - 每次操作按 `ttl` 清理过期项并保留最近 `max_entries` 句；`clear()` 清空。

#### Scenario: 同音错字与语气词仍判回声
- **WHEN** 账本播报「记事本已经给你打开了」，听到「记事本以经给你打开啦」
- **THEN** 判定非 `human`（覆盖 ≥0.85 的 `mixed` 单字残余或 `echo`），不会当作新指令执行

#### Scenario: 双讲只剥电脑部分
- **WHEN** 电脑刚说「已经帮你打开了记事本」，听到「已经帮你打开了记事本打开计算器」
- **THEN** `label == "mixed"` 且 `residual == "打开计算器"`

#### Scenario: 独立短命令不被误剥
- **WHEN** 电脑刚说「记事本已经给你打开了」，听到「打开音量」
- **THEN** `label == "human"` 且 `residual == "打开音量"`（不变成「音量」）

#### Scenario: 流式更新与 TTL
- **WHEN** `begin("")` → `update("记事本")` → `update("记事本已经给你打开了")`，`finish(now=110)` 后
  在 `now=114.9` / `now=115.1` 分别 `classify(..., now=...)`（ttl=5）
- **THEN** 账本只有一句最新文本；TTL 内判 `echo`，过期后判 `human`

#### Scenario: 上限与清空
- **WHEN** `max_entries=2` 依次记三句；随后 `clear()`
- **THEN** 仅保留最近 2 句（第一句不再命中）；清空后任何文本判 `human`

### Requirement: 桥接回声防火墙（播后拦截 / 双讲抢话 / 热停）
- MUST：本节条目为强制约束。
- `Bridge._echo_guard_obj()` 惰性创建账本；`_echo_verdict(heard)` 合并账本文本与当前
  `_announce_text`（去重）做判定；若听到文本以唤醒词开头且账本中没有任何一句以该唤醒词开头
  → 直接判 `human` 豁免（真人在叫它）；归一化后为空 → `empty`。
- `Bridge._echo_gate_text(text)` → `(action, text)`：
  - `echo` → `("drop", "")`；
  - `mixed` 且 `coverage >= ECHO_PURE_COVER` 且 `len(residual) < 2` → `("drop", "")`（单字噪声）；
  - 其余 `mixed` → `("replace", residual)`；`human`/`empty` → `("pass", 原文)`。
- 主循环对 `delta`/`completed` 文本先过 `_echo_gate_text`：
  - drop：打印 `[回声拦截] 听到「…」≈ 电脑刚说过 → 丢弃（防自循环）`，每轮只打一次，
    并复位本轮已触发/当前句/停止挂起等状态，不再进闸门执行；
  - replace：打印 `[双讲] 剥掉电脑回声 → 人说的「…」`，每轮只打一次，并以残余文本替换事件文本
    继续正常闸门流程；
  - 静音分支（`speech_started`/`completed`）复位两个日志标志。
- `_barge_in_try(heard)`：`mixed` 取 `verdict.residual` 当抢话候选并打印
  `[双讲] 剥掉电脑回声（覆盖 N%）→ 人说的「…」`；`human` 用原文；`echo`/`empty` 返回 `None`；
  候选归一化长度 ≤1 不抢话（交热停路径）；抢话后候选须命中热停词（如「停」）转热停。
- `_hot_stop_try(heard)`：`echo` 返回 `None`（不误掐）；`mixed` 用残余当热停检测目标；其余用原文。
- `Bridge._announce(trace, text, sentence_iter=None)` 记账：开始前 `begin`，流式 `on_partial`
  更新，固定文案回退/整段 `update`，`finally` 以实际播出的文本 `finish`。
- 兼容旧测试桩：只设置 `_announce_text` 未建账本时 `_echo_verdict` 仍以该文本参与判定；
  `EchoGuard` 缺失字段按默认行为容忍。

#### Scenario: 播后尾巴整句回声被丢弃
- **WHEN** 电脑刚说完「记事本已经给你打开了」（账本 TTL 内），ASR 转写出同句或同音尾字变体
- **THEN** `_echo_gate_text` 返回 `drop`，主循环打印 `[回声拦截]` 且不执行任何命令

#### Scenario: 播后双讲剥掉回声只留人话
- **WHEN** 账本含「已经帮你打开了记事本」，收到「已经帮你打开了记事本打开计算器」
- **THEN** `_echo_gate_text` 返回 `("replace", "打开计算器")`，后续闸门只看到「打开计算器」

#### Scenario: 显式唤醒词豁免
- **WHEN** 电脑没说过以「电脑」开头的句子，收到「电脑，打开记事本」
- **THEN** 判定 `human`，`_echo_gate_text` 返回原文放行；若电脑自己刚说过「电脑，记事本已经给你打开了」
  则收到「电脑记事本已经给你打开了」仍判回声被拦

#### Scenario: 双讲抢话
- **WHEN** 电脑正播报且账本含「已经帮你打开了记事本」，听到「已经帮你打开了记事本打开计算器」
- **THEN** `_barge_in_try` 打断播报并返回「打开计算器」，同时打印 `[双讲]` 与 `[抢话]`

#### Scenario: 纯回声不抢话不误停；回声夹「停」触发热停
- **WHEN** 听到整句回声或同音变体；以及「…给你打开了停」
- **THEN** 整句回声/同音变体不抢话、不热停；带「停」时返回「停」并以 `stop_kind="热停"` 打断播报
