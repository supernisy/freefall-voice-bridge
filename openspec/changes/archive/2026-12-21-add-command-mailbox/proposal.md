# 提案：指令邮箱——任务执行中听到的话排队/改口/停止清空（add-command-mailbox，v0.20.0）

## Why
用户反馈（2026-12-21）：说 A 指令执行中又说 B，旧逻辑一律 `[过滤] 任务期间听到的话不执行` 丢弃 B。
响应慢是客观的（云端收句+执行/播报），但「说了 A 又说 B 只剩 A」「说了停之后队列怎么算」不该丢话。
业界做法（Kiro Steer/Queue/Cancel；OpenAI Realtime/Gemini Live 把「打断播报」与「取消任务」分开）：
执行中的新话要能被排队或被识别为改口，停止则全停且清空待办。

## What Changes
- 新增 `command_mailbox.py`：
  - `is_steer(text)` / `steer_instruction(text)` / `STEER_BARE_NEGATIONS`：改口判定（不对/不是…改成/换成/应该是/说错了…）；
    提取真正要执行的新指令（「不是打开记事本，改成打开计算器」→「打开计算器」）；光杆否定（不对/重来）只停不做。
  - `CommandMailbox`：FIFO 队列，容量上限（默认 5）；`enqueue(front=True)` 支持改口插队；`pop/clear`。
- `voice_bridge.py`：
  - 参数 `--mailbox on|off`（默认 on，bridge.toml 同名键）+ `--mailbox-max`（1~20，默认 5）；横幅 `[邮箱]` 开/关说明。
  - `fire()` 污染句分支：停止词/含停字层2 照旧；否则走 `_mailbox_accept`（不再直接丢弃）；`--mailbox off` 恢复旧 `[过滤]`。
  - `_mailbox_accept`：真麦先过声纹门（非主人丢弃并计拦截，trace 声纹拦截）→ 改口则先 `stop_task`（中止当前任务+清旧队列）
    再把提取后的新指令入队 → 普通补充入队尾 → 满员丢弃并提示；trace 记 `邮箱排队/邮箱改口/邮箱改口停止/邮箱满丢弃`。
  - `_kick_mailbox`：任务结束（成功/失败/取消/改口）且空闲时取队首，按完整链路 `on_sentence(text, "邮箱")` 接力执行；
    邮箱轮声纹跳过（入队时已判定）；有排队时不再打印 `[继续听...]`，改打印 `[邮箱] 接着执行…`。
  - `stop_task`：停止词刹车/热停/层2/改口一律清空邮箱（停止=全停），打印清空条数。
  - `run()` 退出时取消邮箱接力任务；`_print_runtime_banner` 增 `[邮箱]` 行；生效摘要 `mailbox`.
- `test_command_mailbox.py`：改口判定/提取、队列边界、停止清空、声纹门、配置/横幅、主循环端到端（排队接力 / 改口中止 / 停清空 / off 旧行为）。
- 文档：README / 怎么玩 / CHANGELOG / STATUS / bridge.toml 注释。

## 验证口径
- `test_command_mailbox.py` 全过；回归 config/text/eyes/eyes_watch/voiceprint_gate/asr_reconnect/memory_distill/memory_policy 通过。
- 真机/离线测试模式：`--fake-busy` 端到端验证排队接力、改口中止、停止清空、`--mailbox off` 回退。
- `openspec validate --all --strict` 全过。

## Impact
- 代码：新增 `command_mailbox.py`、`test_command_mailbox.py`；`voice_bridge.py` 接线；`bridge.toml` 两键。
- 规格：新增能力 `command-mailbox`；修改 `voice-gate`「执行中过滤」需求（默认改为邮箱排队）。
- 行为：默认 `mailbox=on` —— 执行中听到的普通人话会被排队延后执行（不再静默丢弃）；要旧行为用 `--mailbox off`。

## 不在本期
- 播报按句流式 TTS（降首声延迟）
- 短指令单轮快路径（看看我/看看屏幕/现在几点不走 freefall 子进程）
- 语义级「改口/补充」模型判定（当前为规则判定，误判率待真麦观察）
