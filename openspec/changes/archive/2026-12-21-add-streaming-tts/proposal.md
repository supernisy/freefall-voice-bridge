# 提案：流式播报 + 改口词表借业界现成规则（add-streaming-tts，v0.21.0）

## Why
用户反馈（2026-12-21）两条：
1. 「语音输入的特定词语/关键字是靠枚举和正则做的吧？看看业界或 GitHub 上现成的，不要自己去枚举，
   看一下他们的源码取需要的部分」——`command_mailbox.py` 的改口判定是手写 `_STEER_START_RE/_STEER_ANY_RE`，
   已出现误伤（「提醒我不对账」被句中「不对」判成改口）。
   已读源码：xubochen520/voice-ctl 的 `voice_ctl/lexicon.py`（CORRECTION_MARKERS / NEGATIONS /
   TRAILING_GLUE / `detect_correction` 两条规则及注释里的实测教训）与 `normalize.py`（NFKC/填充词）；
   LiveKit Agents 的 `livekit/agents/tokenize/_basic_sent.py`（规则式分句：占位符保护缩写/域名/小数点、
   句末标点 run + 换行切分、短句合并到 min_sentence_len）。
2. 「下一步先做流式播报」——现在 `TtsAnnouncer.say` 是「整段合成 → 整段播放」：长播报要等整段合成完才出声；
   `harness.py` 里 `TtsAnnouncer` 已具备 stop/热停事件基础。

## What Changes
- 新增 `stream_tts.py`（纯函数分句器，借 LiveKit `_basic_sent.py` 规则 + 中文补充）：
  - `split_sentences(text, min_len=10, max_len=46)`：
    1) `_protect` 把非句末的「.」换占位符（缩写 Dr./域名 .com/小数点 1.2/版本 2.3.4/英文连点/首字母缩写）
    2) 句末标点 run `[.!?。！？…]+`（连带闭合引号/括号）与换行标切点
    3) 相邻短句合并，超过 `min_len` 才成句（LiveKit 规则）；尾巴太短并回上一句
    4) 超过 `max_len` 的片段在弱标点（，、；：空白）处切块且 **括号内不切**；找不到弱标点才硬切
    5) 中文直接拼；ASCII 字母数字相邻补一个空格；非法 min/max 回退默认
- `harness.py` `TtsAnnouncer` 流式化（`--tts-stream on|off`，默认 on）：
  - `__init__` 新增 `stream=True`、`_cache_lock`、`_gen`（轮次号）、`last_sentences`
  - `say(text)`：`split_sentences(msg)` → 后台 daemon 线程 `fftts-synth` 顺序合成（`_synth_sentence`：句级 LRU 缓存
    线程安全、失败按提供方链降级）→ 主线程 `queue.get(timeout=0.05)` 边收边 `_play`：
    首句合成完立刻开播，播第 N 句时后台已在合成第 N+1 句
  - 每轮独立 `threading.Event` 作为 `_stop_ev`；热停/抢话 `stop()` 立刻掐当前句、丢弃未播句，`say` 不等慢合成
  - 某句合成失败跳过该句其余照播（失败提示只打一次）；全失败保持仅文字兜底；`last_synth_ms/last_play_ms` 按句累加
  - `stream=False` 或只有一句时等价旧行为（整段一次合成播放）；旧轮 finally 用 `_gen` 防覆盖新轮状态
- `voice_bridge.py` / `bridge.toml`：
  - 新增 `--tts-stream on|off`（默认 on；CLI > toml `tts_stream` > 默认）、进 `apply_settings` 摘要；
    `_init_harness` 把它传给 `get_announcer("tts", …, stream=…)`；`[配置]` 行 `announce=tts(tts=…,stream=…)`；
    横幅 `[TTS]` 行注明「流式逐句（首句合成完立刻开播、边播边合成下一句）」/「整段合成后播放（流式关闭）」
- `command_mailbox.py` 改口判定改为 voice-ctl 规则（去掉手写正则枚举）：
  - `CORRECTION_MARKERS`（呸呸呸/我呸/呸/说错了/我说错了/说错/讲错了/口误/不对不对/不对/重说/重新说/当我没说/
    改口/搞错了/搞错/错了/不是这个/不是那个）、`NEGATIONS`、`TRAILING_GLUE`、`OPEN_VERBS/CLOSE_VERBS/FORCE_VERBS`
  - `detect_correction(text) -> (可用文本, 是否整句作废)`（voice-ctl 两条规则：最右标记后还有新指令→取后半句；
    标记在句尾/整句只有标记→作废；标记夹在词中不命中）+ `_CLAUSE_SEP` 显式字符类（不用区间）
  - `steer_instruction`：替换引导词（改成/改为/换成/换个/应该是/重来）→ detect_correction → 句首否定（无停顿只停、
    有停顿取后段）→ 原样；`is_steer` 由 `steer_instruction != 原句` 判定；保留 `STEER_BARE_NEGATIONS` 导出
- 测试：新增 `test_tts_stream.py`；`test_command_mailbox.py` 增 voice-ctl 规则用例；`test_tts_announcer.py`
  适配流式按句合成；`test_tts_interrupt.py` 真声卡用例加超时兜底（设备无响应时跳过，不卡回归）；
  `test_voice_barge_in.py` 声纹用例注入 console 播音器（不依赖真声卡）
- 文档：README / 怎么玩 / CHANGELOG（v0.21.0）/ STATUS / bridge.toml 注释

## 验证口径
- `test_tts_stream.py`：分句（小数点/域名/缩写不误切、短句合并、超长切块、括号保护、英文补空格）+ 流水线
  （首句开播早于第二句合成完成、句序播放、句级缓存、单句等价、stream=False 整段、多句热停只播首句且立刻返回、
  句失败跳过/全失败兜底）+ 配置/横幅/接线
- `test_command_mailbox.py`（含 voice-ctl 规则：句中/无标点改口、句尾「呸/不对」作废、光杆否定、不误伤「提醒我不对账」）
- 既有全部单测回归；`eval_harness.py` 4/4；`openspec validate --all --strict`

## Impact
- 代码：新增 `stream_tts.py`、`test_tts_stream.py`；`harness.py`（TtsAnnouncer）、`voice_bridge.py`、`command_mailbox.py`、
  `bridge.toml`、`test_command_mailbox.py`、`test_tts_announcer.py`、`test_tts_interrupt.py`、`test_voice_barge_in.py`
- 规格：新增能力 `tts-stream`；修改 `command-mailbox`「改口判定与指令提取」需求
- 行为变化：`--announce tts` 时长播报分句逐句合成播放（`--tts-stream off` 可回退整段）；改口判定更保守（不再误伤句中词）

## 不在本期
- 生成侧 token 流式（边生成边播报）：当前播报文本来自固定模板/整句答案；接入流式 LLM 输出时需要把
  token 流直接喂 `stream_tts` 的增量缓冲版（LiveKit `BufferedSentenceStream` 思路），届时另开提案
- `edge-tts` 音频块级流式（mp3 增量解码）：当前为句级流水线（每句一次合成），首字延迟已由「首句先合成」主导
- 语音识别热词/同音纠错（voice-ctl `DEFAULT_SUBSTITUTIONS` / `Normalizer` 可另行接入）
