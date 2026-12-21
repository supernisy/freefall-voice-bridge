# voice-gate 规格增量：执行中过滤 → 指令邮箱（add-command-mailbox）

## MODIFIED Requirements

### Requirement: 执行中过滤
- MUST：本节条目为强制约束。
- speech_started 发生于任务执行期间的句子打污染标（`tainted`）
- `--mailbox on`（默认）：污染句不是停止词/含停字时不再一律丢弃，而是进指令邮箱（见 `command-mailbox` 规格：普通补充排队、改口中止当前任务改做新话）
- `--mailbox off`：恢复旧行为——一律丢弃并显示 `[过滤] 任务期间听到的话不执行`
- 停止词例外：污染句命中停止词仍放行刹车，且刹车会清空邮箱（停止=全停）

#### Scenario: 执行中随口话
- **WHEN** 任务执行中用户自言自语「等人要赔偿」，转写完成事件在任务结束后到达（`mailbox=on`）
- **THEN** 该句进入邮箱排队（不立即执行，也不丢话）；任务结束后从邮箱接力时按完整闸门判定（无唤醒词且在跟进窗内才会执行）

#### Scenario: 执行中随口话（邮箱关闭）
- **WHEN** `--mailbox off` 且任务执行中用户自言自语
- **THEN** 该句被过滤显示 `[过滤]`，不执行、不入队
