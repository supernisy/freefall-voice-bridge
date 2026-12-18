# 提案：记忆来源区分与开放决策（memory-bridge 开放前置）

## Why
用户明确指示：先弄清「记忆来自对话」还是「来自背景工具」，区分没定案前 memory-bridge 保持默认关闭。本提案是开放记忆前的**决策提案**——先定口径，再谈开放。

## What Changes
- 梳理 LMR 现有数据来源分类：对话沉淀（会话里学到的偏好/事实）vs 工具背景（voice-bridge 自动落档的 episodic 任务记录）
- 落一份「记忆来源口径」文档到 openspec/changes/memory-source-policy/：哪类可注入任务、哪类只入库不注入、注入配额
- 决策通过后把 memory-bridge 默认改为开启（或加 `--mem auto` 智能档），移除关闭状态

## Impact
- 受影响规格：`memory-bridge`（MODIFIED：默认关闭 → 按口径开放）
- 用户决策点：开放时注入哪几类来源、单任务注入预算（现 1KB）是否调整
