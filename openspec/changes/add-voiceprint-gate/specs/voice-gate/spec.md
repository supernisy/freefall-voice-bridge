# voice-gate 规格增量：声纹门

## ADDED Requirements

### Requirement: 声纹门
- MUST：本节条目为强制约束。
- 音频段入队前经本地声纹相似度判定（resemblyzer d-vector，CPU 纯本地）
- 低于阈值（配置 `voiceprint.threshold`）整段丢弃，不上云、不进闸门
- 注册流程 `--enroll`：录 5 句生成声纹 + 3 段非本人样本自动校准阈值
- `--voice-print off` 关闭；声纹数据不进仓库

#### Scenario: 旁人说话本地丢弃
- **WHEN** 跟进窗口内旁人说话
- **THEN** 本地声纹判定丢弃，窗口显示 `[非主人声音]`，无 ASR 消耗
