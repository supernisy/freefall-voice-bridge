# audio-ingestion 规格增量：本地 KWS

## ADDED Requirements

### Requirement: 本地关键词唤醒
- MUST：本节条目为强制约束。
- 唤醒词在本地音频层检测（sherpa-onnx KeywordSpotter，pinyin 单元），未命中音频完全不外发
- 命中后冲刷 2.0s 预滚缓冲（含唤醒词本身）再推流上云，文本唤醒门照常二次判定
- 放行开窗三处：执行中（听停止词）、任务后跟进窗口、命中后本地拼接窗口（wake_join_sec）；启动冷窗不误开
- `--kws off` 或 `bridge.toml` `kws = "off"` 降级回纯文本唤醒门；模型/依赖缺失自动降级不阻断启动
- KWS 拦截量（kws_stat.blocked_sec）与 VAD 拦截量（skipped_sec）分开统计，收尾单独 `[KWS统计]`

#### Scenario: 闲聊不上云
- **WHEN** 长时间旁人闲聊且无人喊唤醒词
- **THEN** 音频全部本地拦截，ASR 零消耗

#### Scenario: 唤醒词命中即推
- **WHEN** 用户说「电脑，打开记事本」
- **THEN** 本地命中「电脑」后连同预滚音频推流上云，转写完整并由 `唤醒:电脑` 执行「打开记事本」

#### Scenario: 降级回文本门
- **WHEN** `--kws off` 或 KWS 模型缺失
- **THEN** 音频经 VAD 照常上云，由文本唤醒门判定，行为与旧版一致

## MODIFIED Requirements

### Requirement: 本地能量 VAD
- MUST：本节条目为强制约束。
- RMS 低于 `VAD_THR`（默认 0.010）的帧不上云；检测到说话带 0.3s 预滚防吞句首
- 连续静音 0.85s 停推（须大于云端 server_vad silence 700ms，否则 completed 不来、句末字被截断）
- 预滚缓冲按帧数封顶
- 窗口实时显示推送/拦截统计；`--no-vad` 全推（调试）

#### Scenario: 挂机省流
- **WHEN** 长时间无说话
- **THEN** 音频几乎全部本地拦截，仅人声段上云
