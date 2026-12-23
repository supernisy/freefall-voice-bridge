# owner-profile-slot Specification

## Purpose
座舱记忆的 L0 常驻槽：用独立小文件 `owner_profile.md` 保存主人称呼/身份/偏好/禁忌等画像，每轮在记忆注入文本最前固定带 `[主人]` 段（不依赖 L1~L4 召回），支持口述与 CLI 写入，`--mem off` 或 guest 身份不注入。

## Requirements

### Requirement: 主人画像常驻槽位（cabin_memory.py + voice_bridge.py）
- MUST：本节条目为强制约束。
  - `cabin_memory.py` 新增：`profile_path()`、`load_profile() -> dict`、`save_profile(data)`（原子写、总量 ≤600 字节）、`profile_text() -> str`（渲染 `[主人] …` 单段 ≤200 字）。
  - `build_memory(...)` 输出最前固定有 `[主人]` 段（来自 profile，非召回）；`--mem off` 或 guest 身份不注入。
  - 口述写入：文本命中「记住我叫 / 以后叫我 / 我叫 / 我习惯 / 我喜欢 / 我不吃 / 我对…过敏」等模式 → 更新 profile 对应槽位，不执行任务、不写 L3；`voice_bridge` 在口述记住分支之前处理。
  - CLI：`python cabin_memory.py profile show`、`profile set 称呼=… 偏好=…`。

#### Scenario: 每轮必带「我是谁」
- **WHEN** profile 有 `称呼=super；偏好=简短回答`，主人问「我是谁」
- **THEN** 任务注入文本开头含 `[主人]` 段（称呼/偏好），不依赖 L1~L4 召回命中

#### Scenario: 口述写入画像
- **WHEN** 主人说「记住我叫 super」
- **THEN** profile 更新 `称呼=super`，返回口述确认，不启动执行器、不写 L3 流水

#### Scenario: mem off 不注入
- **WHEN** `--mem off` 运行
- **THEN** 注入文本不含 `[主人]` 段，零记忆读取
