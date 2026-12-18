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
