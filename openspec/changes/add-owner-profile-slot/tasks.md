# 任务：add-owner-profile-slot（主人画像常驻槽位（P1-1））

## 1. 画像槽存储与注入
- [ ] 1.1 `owner_profile.md` 读写（原子写、≤600B、缺失为空）
- [ ] 1.2 `build_memory` 固定 `[主人]` 段（优先、200B 预算）
- [ ] 1.3 CLI `cabin_memory.py profile …`

## 2. 语音写入
- [ ] 2.1 「记住我叫…/以后叫我…/我习惯…」口述识别 → profile 更新
- [ ] 2.2 测试：口述只改 profile 不进 L3；不触发执行

## 3. 文档与验收
- [ ] 3.1 `test_owner_profile.py`（含临时库隔离）
- [ ] 3.2 真实库只读冒烟：`--text "我是谁"` 召回注入含 `[主人]`
- [ ] 3.3 文档同步 + 归档推送
