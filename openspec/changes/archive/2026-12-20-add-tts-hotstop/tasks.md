# 任务清单：add-tts-hotstop

## 1. 实现
- [x] 1.1 `tts_providers.py`：`play_clip(samples, sr, stop_event=None)` 分块 `sd.OutputStream` 可中断播放 + `stop_playback()`
- [x] 1.2 `harness.py`：`hot_stop_hit` / `echo_like` / `HOT_STOP_SWALLOW_SEC`；`TtsAnnouncer.stop()`、`interrupted`、`_stop_ev`、合成期+播放期 `speaking=True`、热停后无尾巴、三参 player 兼容
- [x] 1.3 `voice_bridge.py`：播报期半开耳朵 `_hot_stop_try`、吞句窗 `_swallow_event`、`_announce` 记播报文本/返回 spoken/·热停标注、横幅提示、`--tts-interrupt` + toml `tts_interrupt`
- [x] 1.4 `bridge.toml`：`tts_interrupt = "on"` 与注释
- [x] 1.5 新增 `test_tts_interrupt.py`（词表/回声/停播/play_clip 中断/Bridge 半开耳朵/配置/横幅）

## 2. 验证
- [x] 2.1 `test_tts_interrupt.py` 56/56
- [x] 2.2 端到端：假 ASR 通道播报中注入「停」→ 热停生效、播报时长被截断、·热停入 trace、残余被吞；本地 ASR+sapi 链路全过
- [x] 2.3 回归：tts_announcer 41 / harness 89 / text 25 / session 56 / memory_policy 39 / config 32 / executor 14 / kws 30 / roi 21 / asr 53 / skydive 44 + `eval_harness.py` 4/4 + `regress_wav.py` PASS
- [x] 2.4 文档（README/怎么玩/CHANGELOG/STATUS）同步；openspec validate --all --strict 通过并归档
