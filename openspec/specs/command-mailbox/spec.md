# command-mailbox Specification

## Purpose
指令邮箱（command-mailbox）：任务执行中听到的话不再直接丢弃，按三类语义处理——Queue 排队接力（FIFO，任务结束后执行队首）、Steer 改口（中止当前任务+清旧队列+新指令插最前）、Cancel 停止（停词即时刹车并清空邮箱）；纯逻辑模块 `command_mailbox.py` 供语音桥接线，默认开启，`--mailbox off` 恢复旧过滤行为。

## Requirements

### Requirement: 改口判定与指令提取（command_mailbox 纯函数）
- MUST：本节条目为强制约束。
- `is_steer(text)`：句首命中「不对/不是…/说错了/搞错了/改口/应该是/重来/换个/换成/改成/改为」或句中命中
  「改成/改为/换成/换个/说错了/搞错了/改口/不是要…/不是打开…/不要这个/先别」→ True；普通指令（含带唤醒词的）→ False；空串 → False
- `steer_instruction(text)`：把改口句收敛为真正要执行的指令——取最后一个「改成/改为/换成/换个/应该是」之后的内容；
  否则句首否定 + 标点/逗号后内容；否则句首「不要/别/不是/不对/先别/不用」且含逗号时取最后一个逗号后内容；其余原样（去首尾标点）
- `STEER_BARE_NEGATIONS`：光杆否定集合（不对/不是/错了/说错了/搞错了/改口/算了/重来/重说/不是这个…）

#### Scenario: 改口提取新指令
- **WHEN** `steer_instruction("不是打开记事本，改成打开计算器")`
- **THEN** 返回「打开计算器」，`is_steer` 为 True

#### Scenario: 普通补充不是改口
- **WHEN** `is_steer("把音量调大")`
- **THEN** False（应由邮箱排队而不是中止当前任务）

### Requirement: 邮箱队列（CommandMailbox）
- MUST：本节条目为强制约束。
- FIFO 队列，容量 `maxlen`（默认 5，非法值回退 5，下限 1）；`enqueue(text, src, front, ts)` 满员返回 None 不挤掉旧项，
  成功返回当前排队序号（1 起）；`front=True` 插到最前；空白文本不入队；`pop()` 空队列返回 None；`clear()` 返回清掉条数并幂等

#### Scenario: 满员不挤掉旧指令
- **WHEN** 容量 2 的邮箱已有 2 条再入队第 3 条
- **THEN** `enqueue` 返回 None，原 2 条保持不变

#### Scenario: 改口插队
- **WHEN** 队列有旧指令后 `enqueue("打开计算器", front=True)`
- **THEN** 新指令位于队首（随后 pop 先取到它）

### Requirement: 语音桥邮箱接线（voice_bridge）
- MUST：本节条目为强制约束。
- 配置：`--mailbox on|off`（默认 on，toml `mailbox`），`--mailbox-max`（1~20，默认 5，toml `mailbox_max`）；`--mailbox off` 时执行中听到的话恢复旧 `[过滤]` 丢弃；横幅打印 `[邮箱]` 开/关说明
- 执行中听到的话（`fire()` 污染句，非停止词/非含停字层2）交给 `_mailbox_accept`：
  - 真麦先过声纹门（`cur_utt` 样本数 ≥0.5s）：非主人 → 不入队、计入拦截、打印「非主人声音…丢弃（执行中听到）」、trace 声纹拦截
  - 改口（`is_steer` 为真）：若提取结果属 `STEER_BARE_NEGATIONS` 或不足 2 字 → 只 `stop_task` 中止当前任务并清空队列（不入队，trace `邮箱改口停止`）；
    否则**先** `stop_task("邮箱改口")`（中止当前任务并清空旧队列），**再**把提取后的新指令插到队首（trace `邮箱改口`）
  - 普通补充 → 入队尾（trace `邮箱排队`）；满员 → 丢弃并打印「队列已满（N 条）→ 丢弃」，trace `邮箱满丢弃`
  - 入队/改口打印 `[邮箱]` 行；若当前空闲立即 `_kick_mailbox`
- `_kick_mailbox`：仅在非 busy 且邮箱非空时取队首，打印 `[邮箱] 接着执行刚才排队的指令：…`，创建后台任务走完整链路 `on_sentence(text, "邮箱")`；
  `_run_task` 外层 finally 调用（任务成功/失败/取消/改口后都会接力）；有排队时不打印 `[继续听...]`
- 邮箱轮（`src=="邮箱"`）声纹段 `skip`（note 邮箱跳过·排队时已判定），不重复判
- `stop_task`：无论有无任务可刹，一律 `mailbox.clear()` 并打印 `[邮箱] 已清空 N 条排队指令（停止即全停）`
- `run()` 退出 finally 取消邮箱接力任务

#### Scenario: 执行中补充指令排队接力
- **WHEN** 执行「打开记事本」期间用户说「打开计算器」（`mailbox=on`）
- **THEN** 打印 `[邮箱] 任务执行中听到「打开计算器」→ 已排队（第 1 条…）`；任务结束后自动以 `src=邮箱` 执行「打开计算器」，不再出现 `过滤·任务期间`

#### Scenario: 执行中改口中止旧任务
- **WHEN** 执行「打开记事本」期间用户说「不是打开记事本，改成打开计算器」
- **THEN** 当前任务被 `stop_task("邮箱改口")` 中止（记任务失败），队列只保留提取后的「打开计算器」并以 `src=邮箱` 执行成功

#### Scenario: 停止清空邮箱
- **WHEN** 执行中已排队 1 条指令后用户说「停」
- **THEN** 停止词刹车并清空邮箱（打印已清空 1 条），排队的指令不再执行

#### Scenario: 关闭邮箱恢复旧行为
- **WHEN** `--mailbox off` 且执行中用户说「打开计算器」
- **THEN** 打印 `[过滤] 任务期间听到的话不执行`，不入队、不执行
