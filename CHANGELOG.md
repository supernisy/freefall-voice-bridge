# Changelog

本仓库所有用户可见的变更。格式遵循 [Keep a Changelog](https://keepachangelog.com/)。
需求管理走 openspec：活跃提案见 `openspec/changes/`，进度速览见 [STATUS.md](STATUS.md)，归档提案见 `openspec/changes/archive/`。

## [Unreleased]

### Added
- **播报热停**（`add-tts-hotstop`，v0.15.0）：TTS 播报中耳朵半开——听到「停/停下/别说了/闭嘴/安静/打住/stop」等短句立刻掐掉播报（不会干等念完）。`tts_providers.py`：`play_clip(samples, sr, stop_event=None)` 传事件时改分块 `sd.OutputStream`（60ms/块、`latency="low"`，写前查事件，约 0.1~0.25s 止损，返回实播秒数）+ `stop_playback()` 兜底。`harness.py`：`hot_stop_hit(text, wakes=())` 短句停词判定（剥唤醒词/叠字压缩/≤10 字才掐，长句不误触）；`echo_like(heard, spoken)` 回声排除（互为子串或字符重合 ≥70% 判回声，单字「停」视为用户喊停）；`TtsAnnouncer` 增 `stop()`/`interrupted`/`_stop_ev`，`speaking` 覆盖合成+播放期（合成期被喊停则不播），热停后无回声尾巴、下一轮复位，兼容旧双参 player；`HOT_STOP_SWALLOW_SEC=1.5`。`voice_bridge.py`：播报静音窗内 `delta/completed` 先交 `_hot_stop_try`（可打断播报器在播 + 非回声 + 短句停词 → `stop()`、打印 `  [热停] 听到「…」→ 已打断播报`、清静音窗、开吞句窗），无论命中与否该事件被消费且句态复位；`_swallow_event(t)` 热停后吞掉残余转写（`speech_started` 提前结束）防回灌闸门；`_announce` 记录播报文本、返回文本、被热停时 `broadcast.note` 追加「·热停」；横幅提示「喊『停』可热停 / 热停关闭」；配置 `--tts-interrupt on|off`（默认 on）+ `bridge.toml: tts_interrupt`。`test_tts_interrupt.py` 56/56（词表/回声/播放期与合成期停播/play_clip 分块中断真声卡轻量/Bridge 半开耳朵/吞句窗/开关/配置/横幅）；端到端假 ASR 在 TTS 播报中注入「停」→ 播报 1015ms 被掐（对照完整 3973ms）、`·热停` 入 trace、残余被吞；回归 tts_announcer 41 / harness 89 / text 25 / session 56 / memory_policy 39 / config 32 / executor 14 / kws 30 / roi 21 / asr 53 / skydive 44 + `eval_harness.py` 4/4 + `regress_wav.py` PASS
- **真实 TTS 播报 + 可插拔语音提供方**（`add-tts-announcer`，v0.14.0）：新增 `tts_providers.py`：`TtsProvider` 契约（`name / available() / describe() / synthesize(text, voice, rate) -> (float32 单声道, sr)`）+ 注册表（`register/unregister/provider_names/available_providers/resolve/unavailable_reason`）+ `normalize_rate` + `play_clip`；内置 `edge`（edge-tts 在线神经语音，默认 `zh-CN-XiaoxiaoNeural`，mp3→soundfile 解码）与 `sapi`（Windows 离线 SAPI，默认中文 Huihui，无网络无 key），`auto` 链按 edge→sapi 自动降级。`harness.py` 新增 `TtsAnnouncer`（`--announce tts`）：合成→播放 + 保留 `[播报]` 文本行，提供方链逐个尝试失败降级、全失败仅文字兜底（绝不抛异常）、成功文本 LRU 缓存 ≤24、`in_speech()` 播报中+0.7s 尾巴供语音层防回声、`describe()`；播报出口注册表升级：`ANNOUNCE_NAMES` 含 tts、`announce_names()`、`register_announcer(name, factory)` 可注册自定义出口。`voice_bridge.py`：`--announce console|tts|off` + `--tts-provider auto|edge|sapi` / `--tts-voice` / `--tts-rate`（`bridge.toml` `tts_provider/tts_voice/tts_rate`，CLI > toml > 默认）；`_announce` 异步化（audible 在工作线程合成+播放），播报期间与尾巴设 `_mute_until`，主循环 `_ears_muted()` 丢弃 ASR 事件并复位句态防听到自己；`broadcast` 段计入真实合成+播放耗时；横幅 `[TTS] 播报出口=tts 提供方=…`。默认仍 `announce="console"` 不改变既有行为。`test_tts_announcer.py` 41/41（SAPI 离线真实合成 + edge 在线真实合成 + 降级/缓存/兜底/回声窗/Bridge 接入）；实测 `--announce tts --tts-provider sapi` 文字座舱与 `--wav-mic --asr local` 音频链路全过；回归 harness 89 / text 25 / session 56 / memory_policy 39 / config 32 / executor 14 / kws 30 / roi 21 / asr 53 / skydive 44 + `eval_harness.py` 4/4 全过
- **Harness 编排 + 分段耗时打点 + 离线评测**（`add-harness-orchestration`，v0.13.0）：新增编排层 `harness.py`（不改业务判定）——每句话一条 `TurnTrace`，固定阶段 `ear(耳朵) → gate(闸门) → voiceprint(声纹) → memory(记忆) → hand(执行) → broadcast(播报) → persist(落档)`，每段记 `ms/status(ok|skip|drop|blocked|error)/note`；每轮打印 `[编排] #N 来源 总=…ms | 各段=…ms(备注) → 结果`，会话结束打印 `[编排汇总] N 轮（结果分布）| 总 avg/p95 | 各阶段 次数 avg/p95 ms`。`voice_bridge.py` 接入：`on_sentence` 建轨迹、闸门/唤醒挂起拼接/层2/刹车入 `gate` 段，`_run_task` 拆 `voiceprint/memory/hand/broadcast/persist` 段（口述记住/召回/工作记忆/执行/落档/播报），音频模式由 `speech_started`/首个 delta → `fire()` 实测收句耗时入 `ear` 段；既有输出与业务判定不变。**可插拔播报出口** `get_announcer`：`console`（默认）打印 `[播报] …` 播报任务完成/失败、记住啦、已停止任务，`off` 静默；播报作为 `broadcast` 段计时，为后续 TTS 留位。可选 JSONL trace（`--trace-file`，或开日志默认 `<log-dir>/traces.jsonl`，`--no-log` 不写）。配置 `--harness on|off`（默认 on）/`--announce console|off`（默认 console）/`--trace-file` + `bridge.toml` `harness`/`announce`/`trace_file`。新增 `eval_harness.py` 离线编排评测（文字座舱 · 隔离库 · `--fake-busy`；4 用例：未唤醒丢弃 / 两轮指代 / 记住→召回 / 关闭编排与播报；读 trace 断言结果/阶段/备注/耗时上限，表格+`--json` 报告，失败非零退出）。`test_harness.py` 89/89；`eval_harness.py` 4/4；既有单测与 `regress_wav.py` 回归全过
- **Skydive 升级适配器**（`add-skydive-executor-adapter`，v0.12.0）：`executors.py` 注册 `SkydiveExecutor`（能力 `stdout.events/jsonl.events/actions.digest/dry_run`），官方/更强 computer-use agent 可用后经 `--executor skydive` 或 `bridge.toml executor="skydive"` 换手（同一 `Executor` 契约，语音层零改动）。命令模板可配：`bridge.toml skydive_cmd` / `--skydive-cmd`（list 或字符串，`{text}` 占位，无占位末端追加 `--text <任务>`，dry-run 追加 `--dry-run`；默认 `skydive run --text {text}`）；事件流支持 JSONL（`action|cmd|step|tool` → 动作摘要；`result|done|final` → 结果；`error|failed` → 错误）与文本前缀行（`action:`/`result:`/`error:`），动作摘要保留最后 3 条写 `bridge.last_actions`（会话工作记忆契约打通）；环境透传 `SKYDIVE_API_KEY`（默认取规划 key）与 `SKYDIVE_BASE_URL`（默认取 planner base_url）；子进程挂 `bridge.proc` 供刹车 kill；未安装时打印安装/配置指引并返回 127（不崩不污染状态）。`test_skydive_adapter.py` 44/44（模板/解析/fake 子进程/缺失 127/文字座舱端到端）
- **输入层细分 + 新 AI 接入**（`split-input-layer`，v0.11.0）：耳朵抽成 `asr_providers.py` 的 `AsrChannel` 契约（`open/send/commit/recv/close` → 归一化事件 `delta/completed/speech_started/speech_stopped/other` + 注册表），语音桥主循环只消费归一化事件，闸门/刹车/记忆/执行器零改动。内置通道：`dashscope`（默认，原 Token Plan 实时 WS 抽出，`--realtime-model`/`--stt-model` 可配，默认 `qwen-audio-3.0-realtime-plus`+`fun-asr`）与 `local`（sherpa-onnx SenseVoice-Small int8 离线，纯 CPU 无 key；每 0.5s 增量复解推 delta 滚字 + 即时刹车可见「停」，静音 0.2s/`commit()` 收句；模型定位 `--asr-model` > `FREEFALL_SENSEVOICE_MODEL` > `models/sensevoice` > `~/.dsh/voice/sensevoice`，显式错路径不兜底，缺失自动回退 dashscope；local 不强制 `TOKEN_PLAN_API_KEY`）。规划模型可切换：`--planner-model`（默认 `qwen3.8-flash`）/ `--planner-base-url` / `--planner-key-env` + `bridge.toml`，`planner_env` 统一注入 freefall 与层2 语义判定——接 OpenAI 兼容新 AI 只改配置。`test_asr_providers.py` 53/53；本地 ASR 无 key 端到端 `电脑打开记事本。`→`[听懂] 打开记事本`；真 planner dry-run 规划 `press win / type "notepad" / press return`；云端 `regress_wav.py` PASS
- **语音会话工作记忆**（`add-session-working-memory`，v0.10.0）：车机记忆的灵魂——进程内保留最近 N 轮「任务话语 + 成败 + 耗时 + 动作摘要」（默认 5 轮 / 300s TTL / 注入 ≤600B，仅本机内存、不落盘、不跨重启），执行前注入 `[会话上下文]`（最新在前：上一句/再上一句/更早，带相对时间与成败），让「再大一点」「换一个」「刚才那个」「关掉它」等指代句可被 planner 理解；与 LMR 长期记忆独立（`--mem off` 时短期上下文照常，`--workmem off` 单独关；`--workmem-turns`/`--workmem-ttl` + `bridge.toml` `workmem/workmem_turns/workmem_ttl_sec`）。任务拼接顺序 `[会话上下文]` → `[相关记忆]` → `[本次任务]`；口述记住/未唤醒不记录，guest 不执行不记；执行器新增可选契约 `bridge.last_actions`（`FreefallExecutor` 从 `cmd` 事件提取动作摘要，过滤 done/say，声明能力 `actions.digest`；无摘要的适配器仍可用）。新增 `session_memory.py`、`test_session_memory.py` 56/56；文字座舱真 planner dry-run 实测「打开计算器窗口」→「把它再放大一点」→ 规划 `press win+up` 最大化计算器窗口
- **文字输入模式**（`add-text-input-mode`，v0.9.0）：语音的本质是「语音→文字」，闸门/座舱记忆/执行器本来就只吃文字——新增 `--text "…"`（单句/换行多行，跑完退出）与 `--text -`（stdin 逐行 / 终端交互式「文字座舱」REPL，`你> ` 提示符，空行或 Ctrl+C 退出）。文字模式完全跳过麦克风/KWS/VAD/实时转写/声纹，直接走与语音相同的 `on_sentence(text, "文字")`：唤醒门/跟进窗口/停止词 → 口述「记住…」写 L1 → 分层召回 → 执行器 → 落档 L3；`--wake/--mem/--dry-run/--fake-busy/--executor` 照常生效，不强制 `TOKEN_PLAN_API_KEY`（记住/召回可无 key）；记忆/执行器横幅与语音共用 `_print_runtime_banner`。`test_text_mode.py` 25/25（隔离座舱库端到端）
- **座舱库自包含：个人库副本迁入背景底库**（2026-12-20 拍板，`memory-source-policy` 口径修订）：本机记忆就在本机；座舱库与个人库分开维护、不互通——`seed_cabin.py`（幂等/`--dry-run`）把个人库 741 条**不蒸馏原样复制**进座舱库（跳过 2 条同名，2 条 `user-direct` 的 author 规整为 `import:personal-copy`，provenance 原样），座舱库 742 条 = 管家层 3 + 背景底库 739；`cabin_memory.py` 单次召回按 author 前缀（`import:` = 背景底库）分拣两层：日常指令只召回管家层 L1~L3（≤700B），背景底库 L4 仅主人显式记忆意图 / `--mem full` 才召回（≤300B，标签 `[记忆·个人背景]`）——实测未分层时「打开记事本」「下载文件放哪」的召回 top-12 全是无关背景；语音桥不再读个人库（移除 7867 语义服务/个人库直读）；`regress_wav.py` 用 `FREEFALL_CABIN_DATA` 临时库隔离不碰真实座舱库；`test_memory_policy.py` 39/39
- **电脑座舱管家记忆**（`memory-source-policy`，v0.7.0）：对标智能座舱重新定口径——语音桥是电脑的专属管家，记忆分**双库四层**：座舱库 `~/.letme-remember/data-cabin`（L1 偏好画像 semantic / L2 场景技能 procedural / L3 经历 episodic）与个人库 `~/.letme-remember/data`（L4 背景知识，原 741 条，默认不注入）。上云前控制：声纹身份（guest 零注入）、预算 ≤1024B（座舱 700 + 个人 300）、来源标签 `[记忆·偏好|场景|经历|个人背景]`、L4 仅主人显式记忆意图（「之前/上次/记得…」）或 full 档才查；档位 `--mem auto|full|off`（默认 **auto**，旧 `--mem` 裸开关等价 auto）；口述「记住，以后…」→ 写座舱 L1（author=user-direct）不执行桌面任务；任务完成 → 落座舱 L3（个人库零写入）。代码新增 `cabin_memory.py`；`test_memory_policy.py` 32/32；端到端「记住下载放D盘」→「下载文件放哪」命中注入 + 落档闭环
- **执行器插拔契约**（`decouple-executor-port`，v0.8.0）：手眼执行器抽成钩子 `executors.py`（`Executor.name/capabilities/run(text, bridge)→rc` + `@register`/`get_executor`），原 freefall 逻辑整体迁入 `FreefallExecutor`（能力 `stdout.events`/`roi`/`screenshot.max_edge`/`dry_run`），`Bridge.execute()` 只委托；`bridge.toml executor="freefall"` + `--executor`（CLI > toml > 默认），未知执行器启动报错；未来升级版 Skydive / 其他 GUI agent 只需新增适配器即可换手，耳朵/闸门/声纹/刹车/记忆零改动。`test_executor.py` 14/14
- **ROI 裁剪送视觉**（`add-roi-crop-vision`，v0.6.0）：planner 上轮 `inspect` 框定的区域变成下一轮的「虚拟子显示屏」——抓该区域原生像素按全屏同密度缩放（长边封顶 1280 不放大），帧几何改写为子区域，坐标/点击/高亮 Mapping 原生按 ROI 工作，ROI 内可嵌套 inspect；另附 320 宽全屏缩略图（文本说明图序与坐标空间）+ 保留 freefall 自身 inspect 放大图；连续 2 轮未命中（无动作/重复被跳过/回复找不到）自动回退全屏；区域占全屏 >60% 或过小不启用；`--roi on|off` / `bridge.toml roi`（默认 **on**，实测图像 token -66.2%、5 轮任务总输入 -14.6%、成功率不变）。实现为 `roi_hook/`（sitecustomize 运行时注入 freefall 子进程，上游源码零改动）；`probe_roi_tokens.py` 图像 token 量测、`test_roi.py` 21/21
- **本地 KWS 唤醒门**（`add-local-kws-wake`，v0.5.0）：唤醒词在本地音频层检测（sherpa-onnx KeywordSpotter，拼音单元 `d iàn n ǎo @电脑`，Apache-2.0 无 key，36× 实时），未命中音频完全不上云（单独计 `[KWS统计]` 拦截量，与 VAD 分开）；命中后冲刷 2.0s 预滚（含唤醒词本身）再推流，文本唤醒门照常二次判定；放行开窗=执行中（听停止词）/ 任务后跟进 / 命中后拼接窗口；`--kws off` 或模型缺失自动降级回纯文本唤醒门；`bridge.toml` 新增 `kws/kws_thr/kws_score`；`get_kws_model.py` 下载模型（GitHub+镜像回退），`pypinyin` 转拼音；`--wav-mic` 离线模拟麦克风全链路测试。离线实测：唤醒词 4/4 命中、负样本 3/3 拦截、30 分钟负样本误唤醒 0 次/拦截 100%
- **停止词即时刹车两层判定**（`add-immediate-stop-brake`）：层 1 正则快路——执行中 delta 流检出句首「停/停止/stop」进入 400ms 缓冲，静默即刹（<1s，对照旧 1-3s）；层 2 语义慢路——含停字的歧义句由 qwen3.8-flash 结构化判定 {STOP|CONTINUE}，超时回退精确匹配；`--no-stop-instant` 保底；刹车统计汇总行
- **会话日志留存**（`add-test-run-logs`）：每次会话 tee 双写落盘 `logs/run-<时间戳>.log`，完整决策链（闸门判定/ASR 原文/执行轮次/刹车/层 2 判定）事后可回放；保留最近 100 个自动清理；`--no-log`/`--log-dir` 可调
- **本地声纹门**（`add-voiceprint-gate`，v0.3.0）：任务执行前用说话期间旁路累积的整段音频做说话人判定（resemblyzer d-vector，纯本地 CPU），非主人指令丢弃；`vp_gate.py enroll` 交互注册（5 句主人 + `--non-owner` 非本人样本自动校准阈值）；`--no-vp`/`--vp-thr` 可调；未注册/太短/异常自动放行不锁死主人；离线双音色验证分离度 0.32（主人 0.916 vs 旁人 max 0.595）
- **多唤醒词 + bridge.toml 配置化**（`multi-wake-config`，v0.4.0）：唤醒词改词表（`--wake "电脑,小助手"` 或 `bridge.toml` 的 `wake` 列表，最长词优先），任一词句首命中即唤醒、挂起拼接对全词表生效；`bridge.toml` 持久化 wake/followup_sec/wake_join_sec/stop_words/vad_thr；优先级 命令行 > 文件 > 默认，坏 toml 容错不阻断启动；`BRIDGE_TRACE=1` 事件 trace 开关
- 测试基建：`--fake-busy` 假任务占位、`--wav`/`--wav2` 分段接力喂入（离线复现"执行中说话"）、`run_test.py`/`regress_wav.py` 回归脚本、TTS 合成测试语料、`test_voiceprint_offline.py` 声纹分离度验证、`test_config_wake.py` 配置/词表单测 32 项

### Fixed
- VAD 静音释放 0.6s → 0.85s：须大于云端 `server_vad` silence 700ms，否则云端收不到说话结束、completed 不来且句末字被截（唤醒端到端实测「记事本」丢尾字）
- 流式 delta 延迟抖动抢跑：ASR 分片空档大于静默阈值时半句被提前触发，且续传 delta（累积前缀）因 fired 卡死被整句吞掉——静默触发后收到去标点前缀续传即撤销 fired 等整句到齐；wav 回放静默阈值 1.2→2.2s（ASR 分片实测 1.6-1.8s 空档，mic 模式仍 1.2s 且有 VAD 门控）
- fire() 内联 await 堵死 recv 循环：任务执行期间转写事件全部迟到，停止词判定被拖到任务结束后（改后台任务化，delta 执行期间持续流入）
- gate() 单字「停」被"太短"守卫吞掉：停止词匹配提前到守卫之前，即时刹车快路可触达
- 收尾挂死：服务端持续发非转写事件时 recv 永不超时，退出判定移入主循环体
- wav 模式句边界丢失：speech_started/stopped 边界事件全模式启用；completed 后新 delta 视为新句

### Planned（已立项提案，进度见 STATUS.md）
- 后续路线（未立项）：座舱↔个人记忆显式搬运（走显式复制/导入，如 `seed_cabin.py`，不做自动同步）；更多 TTS 提供方（GPT-SoVITS / CosyVoice 等，契约已留）；播报中非停词新指令直接中断并执行

## [0.1.0] - 2026-12-18

首个可用版本：语音直控电脑，从「小品级」到「车机式可用模块」。

### Added
- 实时语音桥 `voice_bridge.py`：Token Plan 实时 WS（qwen-audio-3.0-realtime-plus + fun-asr）→ freefall 执行（qwen3.8-flash 视觉+toolcall）
- 车机式唤醒门：唤醒词句首匹配 + 语气词容忍 + 跟进窗口 + 停止词精确匹配，纯文本规则零 token
- 唤醒挂起拼接：唤醒词单独成句后 10 秒内的下一句自动拼成完整指令
- 本地能量 VAD 门：静音不推帧（实测省 60-80% 音频量），0.3s 预滚防吞字、0.6s 静音释放防截断
- 执行中过滤：任务期间开始的句子一律不执行（停止词例外），杜绝随口话漏成新任务
- 自主结束循环：planner 判 done 提前退出，max-turns 8 兜底；流式逐行实时展示
- 截图档位配置 `config/freefall.toml`：固定 1280x800 档（vision token 与精度平衡）
- LMR 记忆接口（默认关闭，`--mem` 开启）：letme-remember 本地语义召回注入 + 任务落档
- 双击入口 `VOICE-LIVE.bat` / `VOICE-DRY.bat` / `TRY-THIS.bat`，命令行复用 `run-freefall.sh`
- OpenSpec 需求管理（5 个能力规格基线 + 提案流程）与本变更日志

### Fixed
- 唤醒词单独成句被丢弃导致拆句失败（「电脑」+「帮我打开计算器」必须一口气说完）
- 执行期间说的话在任务结束后漏成新任务误执行
- 「停停停」等重复词未触发刹车（重复字压缩匹配）
- 跟进窗口 90s 过宽放进闲聊 → 收紧至 25s（车机业界 10-30s 档）

### Changed
- planner 模型 qwen4-max → qwen3.8-flash（视觉+toolcall 均支持，单轮 4-6s → ~2s）
- 停止词刹车即时杀 freefall 子进程；长句带「停」字不误触发
