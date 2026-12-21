# audio-ingestion 规格增量：实时 WS 自愈（空闲保活重建 + 断线重连）

## ADDED Requirements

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
