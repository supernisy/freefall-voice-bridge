# command-mailbox 规格增量：改口判定改为 voice-ctl 规则（不再手写正则枚举）

## MODIFIED Requirements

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
