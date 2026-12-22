# 提案：人机同说区分 / 防自循环回声防火墙（add-echo-guard · v0.27.0）

## Why
电脑播报从扬声器出来会回到麦克风，ASR 把它转成文字后，在老逻辑里可能被当成用户新指令
（自循环：电脑自己触发自己）；用户和电脑同时说话（双讲）时，又容易把「电脑回声 + 人说的话」
整句丢掉，导致抢话失效或剥不干净。只按字符重合比对挡不住同音错字（已经→以经、记→计）、
句尾语气词、数字读法（1.0 秒→十秒），也容易把用户独立短指令误剥成残句。
这一版加一层纯文本、离线可单测的拼音级回声防火墙：对照电脑刚说过的句子判定听到的话
是纯回声、混着人话、还是人话，播后拦自循环、播中抢话只取人话、热停不被回声盖掉。

## What Changes（v0.27.0）
- 新增 `echo_guard.py`（独立模块，不依赖桥）：
  - `normalize_text` / `tokens`（中文整段送 pypinyin 取无声调拼音保多音字，英文数字逐字符小写，
    标点空白跳过，保留原字以还原残余）/ `_numeric_like`；
  - 常量 `DEFAULT_TTL=6.0`、`DEFAULT_MAX_ENTRIES=6`、`MIN_BLOCK=2`、`ECHO_MIX_COVER=0.4`、
    `ECHO_SPOKEN_COVER=0.55`、`ECHO_PURE_COVER=0.85`；
  - `classify_texts(heard, spoken_texts)` → `EchoVerdict(label, residual, coverage, matched)`：
    `SequenceMatcher` 找连续 ≥2 音节匹配块；无匹配 → `human`；覆盖不足（听到侧 <0.4 或
    电脑那侧 <0.55）→ `human` 不剥；残余为空或纯数字刻度 → `echo`；否则 `mixed` 且
    `residual` 为人说的原文片段；
  - `EchoGuard(ttl, max_entries, clock)` 账本：`begin/update/finish/remember/recent_texts/classify/clear`；
    流式 on_partial 更新当前句，`finish` 刷新时间戳（TTL 从播完起算），自动清理过期与超上限。
- `voice_bridge.py`：
  - `_echo_guard_obj()` 惰性建账本；`_echo_verdict(heard)` 合并账本 + 当前 `_announce_text`，
    显式唤醒词前缀且电脑最近没说过以它开头的话 → `human` 豁免；
  - `_echo_gate_text(text)` → `(pass|replace|drop, 文本)`：`echo` → drop；`mixed` 且覆盖 ≥0.85
    残余 <2 字 → drop（当噪声），否则 replace 只留人话；`human` → pass 原文；
  - 主循环在 `delta/completed` 文本进入闸门前调 `_echo_gate_text`：drop 打印一次
    `[回声拦截] … ≈ 电脑刚说过 → 丢弃（防自循环）` 并复位本轮状态；replace 打印
    `[双讲] 剥掉电脑回声 → 人说的「…」` 并以剥离后的文本继续走正常闸门；
  - `_barge_in_try` 与 `_hot_stop_try` 改用 `_echo_verdict`：纯回声不抢话/不误停；双讲只取
    残余的人话（抢话打印 `[双讲] 剥掉电脑回声（覆盖 N%）…`，单字残余不进抢话路径由热停处理）；
  - `_announce` 在开头 `begin`、流式 `on_partial` 与固定文案回退/整段 `update`、`finally` 里
    `finish` 记账（实际说出的文本）。
- 新增 `test_echo_guard.py`（53 项）：分词/归一化、分类三态与防误剥、账本流式/TTL/上限、
  桥 `_echo_gate_text` 各分支、双讲抢话、回声+热停、`_announce` 记账、接线源码断言。
- 文档：README / 怎么玩 / CHANGELOG / STATUS / 知识地图；OpenSpec 归档。

## Out of Scope
- 声学回声消除（AEC）/ 波形级指纹比对（本层纯文本，不依赖音频设备）；
- 多变体/多说话人分离（只分「电脑刚说过的回声」与「其余人话」）。
