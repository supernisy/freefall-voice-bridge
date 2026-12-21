# voice-gate 规格增量：声纹旁路音频完整性与判定时机

## ADDED Requirements

### Requirement: 声纹旁路音频完整性
- MUST：本节条目为强制约束。
- `mic_cb` 收到的 `indata` 是 sounddevice 复用缓冲的视图；声纹旁路 `cur_utt` 写入的每一帧必须 `.copy()`
  （`_kws_flush` 冲刷的当前帧、VAD 新句重置的首帧、说话期逐帧追加），不得存视图或引用
- 累积封顶 10s；VAD 静音释放时 `cur_utt_ready = 样本数 >= 0.5s`
- 短于 0.5s 的音频不调声纹判定（放行走后续闸门）

#### Scenario: 复用缓冲不串帧
- **WHEN** 同一个数组缓冲逐帧写不同值并连续喂给 `mic_cb` 8 次
- **THEN** `cur_utt` 各块保留各自当时的值，不共享内存、不被后续帧覆盖

### Requirement: 声纹判定时机与缓冲清空
- MUST：本节条目为强制约束。
- `_run_task` 声纹门条件：`vp on` 且非 wav 模式且当前句缓冲样本数 ≥ 0.5s（不再只认 VAD 静音释放置的 `cur_utt_ready`；
  ASR `completed` 早于 VAD 释放时仍必须判定）
- 判定消费音频后清空 `cur_utt = []` 且 `cur_utt_ready = False`；抢话（`src == "抢话"`）跳过声纹判定时同样清空
- 声纹判定传参必须 `profile=` 关键字；判定异常按原放行策略处理不阻塞主流程

#### Scenario: completed 早于 VAD 释放
- **WHEN** 当前句 `cur_utt` 已有 ≥0.5s 音频但 `cur_utt_ready` 仍为 False，`_run_task` 被触发
- **THEN** 仍调用声纹判定（拿到整段音频），判定后缓冲清空

#### Scenario: 短缓冲不判
- **WHEN** 当前句 `cur_utt` 缓冲不足 0.5s 且 `cur_utt_ready` 为 False
- **THEN** 不调用声纹判定，任务继续走后续闸门
