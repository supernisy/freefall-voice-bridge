# audio-ingestion 规格增量：本地 KWS

## ADDED Requirements

### Requirement: 本地关键词唤醒
- MUST：本节条目为强制约束。
- 唤醒词在本地音频层检测（KWS），未命中音频完全不外发
- KWS 命中或跟进窗口内才推流上云；`--kws off` 降级回纯文本唤醒门
- KWS 拦截量与 VAD 拦截量分开统计显示

#### Scenario: 闲聊不上云
- **WHEN** 长时间旁人闲聊且无人喊唤醒词
- **THEN** 音频全部本地拦截，ASR 零消耗
