# memory-bridge 规格增量：来源口径

## ADDED Requirements

### Requirement: 记忆来源区分
- MUST：本节条目为强制约束。
- 记忆分两类来源：对话沉淀（会话学到的偏好/事实）与工具背景（voice-bridge 自动落档的任务记录）
- 注入策略按来源分级：哪类可注入任务、哪类只入库不注入、注入预算
- 口径经用户确认后落档；确认前 memory-bridge 维持默认关闭

#### Scenario: 未定案不注入
- **WHEN** 来源口径未获用户确认
- **THEN** 不加 `--mem` 时零召回零落档（现状保持）
