# 任务：add-streaming-tts（流式播报 + 改口词表借 voice-ctl 规则）

## 1. 分句器 stream_tts.py
- [x] 1.1 借 LiveKit `_basic_sent.py`：缩写/域名/小数点/版本号/连点保护占位符
- [x] 1.2 句末标点 run（含闭合引号/括号）与换行切点；短句合并到 min_sentence_len；尾巴过短并回上一句
- [x] 1.3 max_sentence_len 超长在弱标点（括号外）切块，找不到才硬切；中文直接拼、ASCII 补空格
- [x] 1.4 非法 min/max 回退默认；空文本 []

## 2. TtsAnnouncer 流式流水线（harness.py）
- [x] 2.1 `split_sentences` 分句 → 后台 `fftts-synth` 线程顺序合成/预取 → 主线程边收边播
- [x] 2.2 `_synth_sentence` 句级 LRU 缓存（加锁线程安全）；提供方链自动降级
- [x] 2.3 每轮独立 `_stop_ev` + `_gen` 轮次号；热停/抢话立刻掐断并丢弃未播句、不等慢合成
- [x] 2.4 某句失败跳过继续、失败提示一次；全失败仍仅文字；`last_sentences/last_synth_ms/last_play_ms`
- [x] 2.5 `stream=False` 等价旧整段行为；单句等价

## 3. 接线与配置（voice_bridge.py / bridge.toml）
- [x] 3.1 `--tts-stream on|off` + toml `tts_stream`（默认 on）+ apply_settings 摘要 + 启动 `[配置]` 行
- [x] 3.2 `_init_harness` 传 `stream=`；横幅 `[TTS]` 行注明流式/整段
- [x] 3.3 bridge.toml 增加 `tts_stream = "on"` 与注释

## 4. 改口词表（command_mailbox.py，借 voice-ctl）
- [x] 4.1 CORRECTION_MARKERS / NEGATIONS / TRAILING_GLUE / 动词表 / 显式标点字符类
- [x] 4.2 `detect_correction` 两条规则（取后半句 / 整句作废；词中标记不命中）
- [x] 4.3 `steer_instruction` 替换词 → 更正标记 → 句首否定 → 原样；`is_steer` 一致；保留 STEER_BARE_NEGATIONS

## 5. 测试、文档与交付
- [x] 5.1 新增 `test_tts_stream.py`（分句/流水线/热停/缓存/失败/配置/横幅）
- [x] 5.2 `test_command_mailbox.py` 增 voice-ctl 规则用例；`test_tts_announcer.py` 适配按句合成
- [x] 5.3 测试稳定性：`test_tts_interrupt.py` 真声卡超时跳过；`test_voice_barge_in.py` 用例注入 console 播音器
- [x] 5.4 全量回归 + `eval_harness.py` 4/4
- [x] 5.5 README / 怎么玩 / CHANGELOG / STATUS / bridge.toml 更新
- [x] 5.6 openspec validate + 归档 + git commit + 推送
