# 提案：主人画像常驻槽位（P1-1）（add-owner-profile-slot）

## Why
用户实测「问我是谁、我的偏好，答得不好」：画像信息散在 L1/L4，靠召回碰运气。管家应有固定「我是谁」槽位，每轮必在、最高优先级、可手工编辑也可口述写入。

## What Changes
- `cabin_memory.py`：新增 L0 主人画像槽 `owner_profile`（独立文件 `<数据目录>/owner_profile.md`，frontmatter title/updated；≤600B）：称呼、身份、长期偏好、禁忌；`load_profile()` / `save_profile(fields)` / `update_profile_from_utterance(text)`（「记住我叫…」「以后叫我…」「我习惯…」）；
- 召回注入：`build_memory` 在管家层之前固定注入 `[主人] …` 段（优先于 L1~L4，预算独立 200B）；`--mem off` 时不注入；
- CLI：`python cabin_memory.py profile show/edit/set`；语音口述「记住我叫 X」走 `try_remember` 识别为 profile 更新（不执行桌面任务）；
- 测试：临时库 profile 读写/注入顺序/预算截断/`--mem off` 不注入；假通道口述写入不落 L3。
