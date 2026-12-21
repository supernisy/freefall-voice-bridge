# tts-stream Specification

## Purpose
流式播报（tts-stream）：把播报文本按句切分（`stream_tts.split_sentences`，规则借 LiveKit `_basic_sent.py`：保护缩写/域名/小数点/版本号、句末标点与换行切点、短句合并、超长在弱标点切块且括号保护），`TtsAnnouncer` 后台线程逐句合成预取、主线程边收边播（首句合成完立刻出声），热停/抢话立刻掐断并丢弃未播句；`--tts-stream on|off`（默认 on）与 `bridge.toml tts_stream` 控制，关闭回退整段合成播放。

## Requirements

### Requirement: 播报分句器（stream_tts.split_sentences）
- MUST：本节条目为强制约束。
- 新增纯函数模块 `stream_tts.py`（无 I/O、无外部依赖），对外暴露 `split_sentences(text, min_len=MIN_SENTENCE_LEN, max_len=MAX_SENTENCE_LEN)`、`MIN_SENTENCE_LEN=10`、`MAX_SENTENCE_LEN=46`；
  规则借鉴 LiveKit Agents `tokenize/_basic_sent.py`（规则式分句）：
  - 先保护非句末的「.」：英文缩写（Mr/St/Mrs/Ms/Dr）、域名后缀（.com/.net/.org/.io/.gov/.edu/.me）、
    小数点/版本号（数字+点+数字，如 1.25 / v2.3.4）、英文连点（...）、首字母缩写，替换为占位符，不被当句末
  - 句末标点 run `[.!?。！？…]+`（连带紧随的闭合引号/括号 ”’"'』」））与换行作为切点；句末标点保留在句子里
  - 相邻短句合并：累计长度 > `min_len` 才成句；末尾过短残句并回上一句（`min_len=1` 时不合并）
  - 超过 `max_len` 的片段在弱标点（，,、；;：:、空白）处切块（切块长度 ≥ `min_len`、不在括号（（）()【】[]《》「」『』）内切），
    找不到弱标点才在 `max_len` 处硬切；切完仍按原顺序拼回原文（不丢字）
  - 拼接：中文等直接拼；两侧都是 ASCII 字母数字（或左侧为英文标点）时补一个空格
  - 空/空白文本返回 `[]`；非法 `min_len`/`max_len` 回退默认值；返回值均已去首尾空白

#### Scenario: 小数点/域名/版本号不误切
- **WHEN** `split_sentences("价格是 1.25 元。版本 v2.3.4 已发布。访问 example.com 下载。")`
- **THEN** 返回 3 句：`["价格是 1.25 元。", "版本 v2.3.4 已发布。", "访问 example.com 下载。"]`

#### Scenario: 短句合并与英文补空格
- **WHEN** `split_sentences("好。任务完成。")`；`split_sentences("Hi. This is a test of merging short sentences.")`
- **THEN** 前者合并为 1 句 `["好。任务完成。"]`（< min_len 的碎片不单独成句）；后者合并为 1 句且 `"Hi."` 与 `"This"` 之间保留一个空格（不黏成 `Hi.This`）

#### Scenario: 超长句按弱标点切块且括号保护
- **WHEN** `split_sentences("长" * 120)`；或长句含括号内逗号（如 20 字 + 含逗号括号 + 10 字，总长 > max_len）
- **THEN** 前者切成 ≥3 句且每句 ≤ `MAX_SENTENCE_LEN`、拼回等于原文；后者不会在括号内的逗号处切开（首块不以「，」结尾）

### Requirement: TtsAnnouncer 流式播报流水线
- MUST：本节条目为强制约束。
- `TtsAnnouncer`（`harness.py`）新增参数 `stream=True`（默认开启）与字段 `last_sentences`（最近一次 `say` 的句数）；
  `stream=False` 时不切句——整段一次合成、一次播放（与旧行为一致）
- `say(text)` 流程（`stream=True`）：
  1) `msg = _short(text, MSG_MAX)` 后 `split_sentences(msg)` 得句子列表（空则 `[msg]`）
  2) 启动后台 daemon 线程 `fftts-synth` 按句序调用 `_synth_sentence`（提供方链逐个尝试、失败降级下一个、
     成功结果按句写入线程安全 LRU 缓存 ≤24 条；缓存命中合成耗时 0）并把 `(clip|None, errs, synth_ms)` 放入队列
  3) 调用线程（主线程）阻塞取队列（超时 0.05s 轮询停止事件）：首句合成完立刻 `_play`，
     播放第 N 句时后台线程已在合成第 N+1 句；按句序依次播放
  4) 每轮 `say` 生成独立的 `threading.Event` 作为 `_stop_ev` 并递增轮次号 `_gen`；`stop()`（热停/抢话）
     置位该事件：当前句播放（分块播放）立刻退出、`say` 立即返回截断文本（不等正在进行的慢合成）、
     后续未播句全部丢弃、`interrupted=True`、无回声尾巴（`speak_until=0`）
  5) 某句全部提供方失败：跳过该句继续播其余句，`[TTS] 播报失败（…）→ 仅文字播报` 每次 `say` 只打印一次，
     `last_error` 记失败原因（后续成功句会清空，末句失败则保留）；全部句失败时保持「仅文字」不抛异常
  6) `last_synth_ms` 为本次各句合成耗时之和（全缓存命中为 0.0）；`last_play_ms` 为本次各句播放耗时之和；
     `last_provider` 为最后一次成功合成使用的提供方
  7) 收尾：`finally` 置位本轮停止事件（让预取线程退出）；仅当 `_gen` 仍是本轮才复位 `speaking/in_speech`
     与设置回声尾巴（新轮播报已接管时不覆盖新轮状态）；`in_speech()` 语义不变（播放期+尾巴）

#### Scenario: 首句先播、边播边合成下一句
- **WHEN** 3 句文本中第 1 句合成 0.02s、第 2 句合成 0.40s，调用 `ann.say(文本)`
- **THEN** 第 1 句在 0.03s 前后即开播（早于第 2 句合成完成至少 0.1s），3 句按序播放，`last_sentences=3`

#### Scenario: 多句播报中热停只播已出的句子并立刻返回
- **WHEN** 3 句播报正在播第 1 句时调用 `ann.stop()`（第 2 句仍在后台合成 0.5s）
- **THEN** `stop()` 返回 True、`interrupted=True`、`say` 在 0.3s 内返回且仍返回播报文本；只播放了第 1 句、后续句不播；`in_speech()` 立即为 False

#### Scenario: 某句合成失败跳过该句其余照播
- **WHEN** 3 句文本中第 2 句的全部提供方抛错
- **THEN** 只播放第 1、3 句，打印一次 `[TTS] 播报失败（…）→ 仅文字播报`，不抛异常、`say` 仍返回完整文本

#### Scenario: stream=False 回退整段合成
- **WHEN** `TtsAnnouncer(..., stream=False).say(3 句文本)`
- **THEN** 合成只调用 1 次且入参为整段文本，播放 1 次，`last_sentences=1`

### Requirement: 流式播报配置与横幅（--tts-stream）
- MUST：本节条目为强制约束。
- CLI 新增 `--tts-stream on|off`（默认 None → `bridge.toml` `tts_stream` → 代码默认 `"on"`）；
  `bridge.toml` 增加 `tts_stream = "on"` 与注释；优先级 命令行 > toml > 默认；非法值落回 `"on"`
- `apply_settings` 解析后写入 `args.tts_stream` 并进入返回摘要（键 `tts_stream`）；
  开日志的 `[配置]` 行在 `announce=tts` 时附 `tts=<provider>,stream=<on|off>`
- `Bridge._init_harness` 构建 `TtsAnnouncer` 时传 `stream=(tts_stream != "off")`
- 海报横幅 `[TTS]` 行（audible）：流式开时含「流式逐句（首句合成完立刻开播、边播边合成下一句）」；
  流式关时含「整段合成后播放（流式关闭）」

#### Scenario: 配置优先级与落回默认
- **WHEN** 无配置 / toml 写 `tts_stream="off"` / CLI 传 `--tts-stream on` 且 toml 为 off / toml 写非法值 `"bogus"`
- **THEN** 生效值依次为 `"on"` / `"off"` / `"on"` / `"on"`；`apply_settings` 摘要含 `tts_stream`

#### Scenario: 横幅与桥接线
- **WHEN** `Bridge` 以 `announce="tts", tts_stream="on"` 构建并打印横幅；或 `tts_stream="off"` 构建
- **THEN** 前者 `announcer.stream is True` 且横幅含「流式逐句」；后者 `announcer.stream is False` 且横幅含「整段合成后播放（流式关闭）」
