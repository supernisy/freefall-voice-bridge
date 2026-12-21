# audio-ingestion Specification（音频摄入与转写）

## Purpose
把麦克风音频送上云端转写（DashScope realtime 协议）：本地尽量少推帧、触发尽量不拆句、收尾事件不可靠时也有兜底，保证每句话完整到达闸门。

## Requirements

### Requirement: 本地能量 VAD
- MUST：本节条目为强制约束。
- RMS 低于 `VAD_THR`（默认 0.010）的帧不上云；检测到说话带 0.3s 预滚防吞句首
- 连续静音 0.85s 停推（须大于云端 server_vad silence 700ms，否则 completed 不来、句末字被截断）
- 预滚缓冲按帧数封顶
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

### Requirement: 实时 WS 自愈（空闲保活 + 断线重连）
- MUST：本节条目为强制约束。
- `DashScopeRealtimeChannel(idle_reconnect_sec=…)`：最近一次收/发/建连起空闲达到 `idle_reconnect_sec`（默认 120s，
  小于服务端 180s 无响应关会话）时主动重建会话（无感，`recv` 轮询步长内检查）；`idle_reconnect_sec=0` 关闭空闲重建，
  仅断线时重连
- `recv()` 期间连接异常/已关闭 → `_reconnect()` 重建后继续等事件；`send()` 失败 → 重建后重发该帧；
  `commit()` 异常吞掉不抛出
- `_reconnect(reason, bad_ws)`：锁内幂等（`self._ws is not bad_ws` 表示他处已重建好 → 直接复用）；失败按
  `RECONNECT_BACKOFF=(0.5,1,2,4,8,10)` 退避重试直到成功或 `close()`；重建成功打印
  `[ASR] 实时连接已重建（原因；第 N 次尝试）` 并 `reconnects += 1`
- `open()` 之前或 `close()` 之后 `send()` 静默返回；`close()` 之后 `recv()` 抛 `ConnectionError("通道未打开")`（不重连）
- 配置：`--asr-idle-reconnect`（秒，默认 120，0=只断线重连）> `bridge.toml asr_idle_reconnect_sec` > 默认 120；
  非法值回落默认
- 语音桥 `run()` 事件流循环捕获单次异常（打印 `[ASR] 事件流异常（…）→ 0.5s 后继续监听`），不得因单次事件流异常
  终止监听循环或监测线程

#### Scenario: 服务端 1007 关会话后自动重连
- **WHEN** 实时通道已打开，服务端以 `1007` 关闭连接，随后 `recv()` 被调用
- **THEN** 通道自动重建会话，后续事件照常返回，`reconnects >= 1`

#### Scenario: 空闲达到阈值主动重建
- **WHEN** 通道空闲时长达到 `idle_reconnect_sec`
- **THEN** `recv()` 内触发重建并复位空闲计时，不抛出异常

#### Scenario: 发送失败重建重发
- **WHEN** `send(pcm)` 时当前连接发送抛异常
- **THEN** 重建后重新发送该帧；重建失败也不把异常抛给调用方

#### Scenario: 关闭后不重连
- **WHEN** `close()` 已调用
- **THEN** `recv()` 抛 `ConnectionError("通道未打开")`，不再尝试重连
