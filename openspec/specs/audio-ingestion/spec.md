# audio-ingestion Specification（音频摄入与转写）

## Purpose
把麦克风音频送上云端转写（DashScope realtime 协议）：本地尽量少推帧、触发尽量不拆句、收尾事件不可靠时也有兜底，保证每句话完整到达闸门。

## Requirements
### Requirement: 本地能量 VAD
- MUST：本节条目为强制约束。
- RMS 低于 `VAD_THR`（默认 0.010）的帧不上云；检测到说话带 0.3s 预滚防吞句首
- 连续静音 0.6s 停推（防词间截断）；预滚缓冲按帧数封顶
- 窗口实时显示推送/拦截统计；`--no-vad` 全推（调试）

#### Scenario: 挂机省流
- **WHEN** 长时间无说话
- **THEN** 音频几乎全部本地拦截，仅人声段上云

### Requirement: 流式触发状态机
- MUST：本节条目为强制约束。
- delta 事件拼接规则：`text`(稳定前缀) + `stash`(最新增量)；completed 到达则抢先触发
- delta 流静默 `QUIET_SEC`(1.2s) 兜底触发，不赌任何单一收尾事件
- speech_started 重置句状态；speech_stopped 进入静默判定

#### Scenario: completed 不来
- **WHEN** 云端未下发 completed 事件
- **THEN** 静默 1.2s 后以累积文本触发，不丢句

### Requirement: 转写通道
- MUST：本节条目为强制约束。
- 实时 WS 端点 `wss://token-plan.../api-ws/v1/realtime?model=qwen-audio-3.0-realtime-plus`，ASR=fun-asr
- 支持中英文；`--wav` 离线测试通道按实时节奏喂帧

#### Scenario: 离线回归
- **WHEN** 用 `--wav voice_sample.wav --dry-run` 回归
- **THEN** 转写逐字完整、闸门判定与实时路径一致
