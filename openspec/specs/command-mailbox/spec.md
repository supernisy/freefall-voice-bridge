# command-mailbox Specification

## Purpose
指令邮箱（command-mailbox）：任务执行中听到的话不再直接丢弃，按三类语义处理——Queue 排队接力（FIFO，任务结束后执行队首）、Steer 改口（中止当前任务+清旧队列+新指令插最前）、Cancel 停止（停词即时刹车并清空邮箱）；纯逻辑模块 `command_mailbox.py` 供语音桥接线，默认开启，`--mailbox off` 恢复旧过滤行为。

## Requirements

### Requirement: 改口判定与指令提取（command_mailbox 纯函数）
- MUST：本节条目为强制约束。
- 词表/规则借自 xubochen520/voice-ctl（`voice_ctl/lexicon.py`）：
  - `CORRECTION_MARKERS`：呸呸呸/我呸/呸/说错了/我说错了/说错/讲错了/口误/不对不对/不对/重说/重新说/当我没说/
    改口/搞错了/搞错/错了/不是这个/不是那个（「算了/取消」不进更正标记——voice-ctl 实测「打开微信，算了」会误作废整句）
  - `NEGATIONS`：不要/不是/别/不用/不想/不必/不需要/无需/不许/不能/先别；`TRAILING_GLUE`：一下子/一下/好不好/好吗/好么/谢谢/吧/啊/呀/呢/哦/嘛/了
  - `OPEN_VERBS/CLOSE_VERBS/FORCE_VERBS`（voice-ctl 开/关/强杀动词表，用于判断更正标记后面是否跟着新命令）
  - 停顿分隔符 `_CLAUSE_SEP = [,，。.．;；:：!！?？~～、\s]+` 写显式字符类（不写 Unicode 区间）
- `detect_correction(text) -> (可用文本, 是否整句作废)`（voice-ctl 两条规则）：
  - 在整句里找所有 CORRECTION_MARKERS 出现位置，位置靠右优先、同位置取最长标记
  - 规则 A：标记后面还有内容，且（以开/关/强杀动词开头，或标记处于句首/停顿标点之后且后续 ≥2 字）→ 返回
    去掉尾部口头禅后的后半句（若剥完不足 2 字则不剥，如「算了」），`作废=False`
  - 规则 B：标记在句尾且前面有内容，或整句就是标记 → 返回 `("", True)`（整句作废）
  - 标记夹在词中/后面不成立（如「提醒我不对账」「不太对劲」）→ 原样返回 `(原文, False)`
- `steer_instruction(text)`：`""` 表示只停不执行；顺序：
  1) 替换引导词：取最后一个「改成/改为/换成/换个/应该是/重来」之后的内容（去首尾标点与尾部口头禅；≥2 字才采用）
  2) `detect_correction` 判作废 → `""`；判出新文本 → 返回之
  3) 句首否定（NEGATIONS 开头）：按停顿分段，≥2 段且最后一段 ≥2 字且不以否定词开头 → 返回最后一段；
     否则（整句就是否定短语，如「不是打开记事本」「不要打开记事本」）→ `""`
  4) 其余原样返回（去首尾标点）
- `is_steer(text)`：`steer_instruction(text) != 去首尾标点原文`；空串 False（普通补充/指令 False）
- `STEER_BARE_NEGATIONS` 保留并扩展为 voice-ctl 更正词 + 原光杆否定（不对/不是/错了/说错了/搞错了/改口/算了/重来/重说/呸/口误/当我没说/不要/不用/别…）

#### Scenario: 改口提取新指令
- **WHEN** `steer_instruction("不是打开记事本，改成打开计算器")`
- **THEN** 返回「打开计算器」，`is_steer` 为 True

#### Scenario: 普通补充不是改口
- **WHEN** `is_steer("把音量调大")`
- **THEN** False（应由邮箱排队而不是中止当前任务）

#### Scenario: 句中/无停顿改口取后半句
- **WHEN** `steer_instruction("打开百度，不对，打开淘宝")`；`steer_instruction("打开百度不对打开淘宝")`；`steer_instruction("不是这个，打开计算器")`
- **THEN** 均返回「打开淘宝」「打开淘宝」「打开计算器」，`is_steer` 为 True

#### Scenario: 句尾更正整句作废
- **WHEN** `steer_instruction("打开百度网盘，呸")`；`steer_instruction("打开记事本，不对")`；`steer_instruction("不对")`
- **THEN** 均返回 `""`（只停不执行），`is_steer` 为 True

#### Scenario: 标记夹在词中不误判
- **WHEN** `is_steer("提醒我不对账")`；`is_steer("不太对劲")`
- **THEN** 均为 False，`steer_instruction` 原样返回原文

#### Scenario: 句首否定后接新指令
- **WHEN** `steer_instruction("不要打开记事本，打开计算器")`；`steer_instruction("先别打开记事本，把音量调大")`；`steer_instruction("不是打开记事本")`
- **THEN** 前两条返回「打开计算器」「把音量调大」，第三条返回 `""`（只停）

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
