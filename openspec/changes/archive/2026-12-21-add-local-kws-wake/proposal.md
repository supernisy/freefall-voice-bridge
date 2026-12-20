# 提案：本地 KWS 唤醒（唤醒词音频不出本地）

## Why
唤醒门在文本层：所有音频（含旁人闲聊、电视声）都要上云转写才判唤醒，ASR token 持续烧。车机级方案是本地 KWS（关键词唤醒）在音频层先卡一道——唤醒词出现才推流上云。

## What Changes
- 评估 openWakeWord（纯本地、无注册 key）vs Porcupine（精度高、需注册 key），选型落档后实现
- 唤醒词「电脑」本地检测命中才开推 ASR；KWS 未命中音频完全不外发
- 跟进窗口语义不变：任务后 25s 内 KWS 放行
- 保留 `--kws off` 退回纯文本唤醒门（兼容/降级）

## Impact
- 受影响规格：`audio-ingestion`（新增本地 KWS Requirement）
- 前置：无硬依赖，但建议在 `add-voiceprint-gate` 之后做（声纹门已挡住非主人，KWS 再省一半）
- 风险：openWakeWord 中文唤醒词支持弱，需实测误唤醒率；不达标则 Porcupine 注册 key 路线

## 选型结论（2026-12-19，任务 1.1/1.2 实测落档）

| 方案 | 中文「电脑」 | 许可/Key | 结论 |
|---|---|---|---|
| openWakeWord | 仅英文预训练模型，中文需自训（Colab 训练流程） | Apache-2.0，无 key | ❌ 不可即用 |
| Porcupine | 支持中文，但自定义 .ppn 需 Picovoice Console + AccessKey | 需注册 key | 备选（未采用） |
| **sherpa-onnx KeywordSpotter** | 拼音建模单元，任意中文词转拼音即可检（`d iàn n ǎo @电脑`） | Apache-2.0，无 key，纯本地 CPU | ✅ 采用 |

- 模型：`sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01`（int8，约 5MB，解码 36× 实时）
- 唤醒词映射：pypinyin 带调拼音 → 声母/韵母拆分（电脑/小助手/小爱同学 等已验证可拆）；拆不出的词自动退回文本唤醒门
- 离线实测（TTS 语料）：唤醒词 4/4 命中（「电脑」单独 / 「电脑，打开记事本」/「电脑…打开记事本」/「小助手，打开记事本」）；负样本 3/3 全拦（打开记事本 / 闲聊 / 单词表外的词）
- 30 分钟负样本循环压测：误唤醒 0 次，本地拦截 100%，处理耗时 49.6s（36× 实时）
- 已知边界：「小电脑」这类含唤醒词子串的短语会触发一次本地命中（音频上云后被文本唤醒门以「未唤醒」丢弃，不执行）
- 附带修复：VAD 静音释放 0.6s → 0.85s（须 > 云端 server_vad silence 700ms，否则 completed 不来、句末字被截）
