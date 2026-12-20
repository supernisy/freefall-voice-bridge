# 提案：多唤醒词与唤醒词配置化

## Why
唤醒词「电脑」硬编码为默认值且只支持单个。实际使用中用户可能想换更顺口的词、或支持家庭多成员各自唤醒词（与声纹门配合 = 谁 + 什么词双因子）。

## What Changes
- 唤醒词支持列表（`--wake` 可传多个）与配置文件持久化（`bridge.toml`：wake/followup/stop-words/vad-thr 一并收进去，现在散在命令行）
- `--wake` 当前行为不变（向后兼容）；无配置文件时用现默认值

## Impact
- 受影响规格：`voice-gate`（唤醒门 Requirement MODIFIED：单词 → 词表）
- 独立可做，不依赖其他提案；与 add-voiceprint-gate 组合后支持多用户
