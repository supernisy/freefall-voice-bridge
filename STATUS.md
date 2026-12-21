# 项目进度看板（STATUS）

> 实时状态速览。细看单个需求：`openspec change show <名称>`；交互式面板：`openspec view`；命令行清单：`openspec list`。
> 规则：需求一律走 openspec change 提案 → 任务清单（tasks.md 勾选即进度）→ 完成后 `openspec archive` 归档 → CHANGELOG 记一条。

## ✅ 已交付（v0.1.0，2026-12-18）

| 能力规格 | 内容 | 状态 |
|---|---|---|
| `voice-gate` | 唤醒门（句首匹配+挂起拼接10s）、跟进窗口25s、停止词重复压缩、执行中过滤 | ✅ 已交付 |
| `audio-ingestion` | 本地能量 VAD（省 60-80% 音频量）、流式触发状态机（delta 拼接+静默兜底）、实时 WS 转写 | ✅ 已交付 |
| `task-execution` | qwen3.8-flash 规划（模型/网关可配）、max-turns 8 兜底、逐行流式展示、自主结束循环；执行器可插拔（默认 freefall / `skydive` 升级适配器） | ✅ 已交付 |
| `memory-bridge` | 座舱管家记忆（v0.7.0）：座舱库自包含（管家层 L1~L3 + 背景底库 L4：个人库 741 条不蒸馏副本，`seed_cabin.py`）+ 声纹身份过滤 + 上云前预算/标签/意图控制；**默认 auto 开启**（`--mem auto\|full\|off`），两库分开维护不互通、语音桥不读个人库 | ✅ 已交付 |
| `capture-config` | 截图档位 1280x800（freefall.toml 钉住，JPEG q70，fps 4） | ✅ 已交付 |
| `input-layer` | 输入层 ASR 通道契约（`asr_providers.py`）：`dashscope` 云端实时 / `local` 本地 SenseVoice 离线（无 key）；规划模型/网关可切换（新 AI 接入只改配置） | ✅ 已交付 |
| `harness-orchestration` | Harness 编排（v0.13.0，`harness.py`）：每句分段打点「耳朵→闸门→声纹→记忆→执行→播报→落档」；`[编排]`/`[编排汇总]` + JSONL trace；可插拔播报出口（console/off）；`eval_harness.py` 离线评测 | ✅ 已交付 |
| `tts-announcer` | 真实 TTS 播报（v0.14.0，`tts_providers.py` + `--announce tts`）：提供方契约/注册表（edge 在线神经语音 / sapi Windows 离线语音，auto 自动降级、缓存、失败仅文字）；播报期间+0.7s 尾巴静默耳朵防回声；`register_announcer` 自定义出口 | ✅ 已交付 |
| `tts-hotstop` | 播报热停（v0.15.0，`--tts-interrupt`）：播报中半开耳朵听短句停词（停/别说了/闭嘴…）立刻掐播报（分块播放 + stop 事件 0.1~0.25s）；回声排除 `echo_like` 不误掐自己；热停后吞句窗 1.5s 防回灌；`·热停` 入 trace | ✅ 已交付 |
| `voice-barge-in` | 播报抢话（v0.16.0，`--barge-in`）：播报中听到非停词新指令（`echo_residual` 剥播报回声）→ 掐播报并转执行；静默兜底（无 completed）；尾巴期接续不打断；广播 note `·抢话`；抢话轮次声纹跳过 | ✅ 已交付 |
| `memory-carry` | 座舱 ↔ 个人记忆显式搬运（v0.17.0，`mem_carry.py`）：`status` + `personal-to-cabin` / `cabin-to-personal`；默认 dry-run，`--apply` 写前全量备份 + 写后 rebuild；`--since/--type/--keyword` 筛选；冲突保守（管家层永不覆盖 / 个人库优先）；幂等；`--json` 为将来定期/实时自动同步留调度口 | ✅ 已交付 |
| `eyes-vision` | 眼睛：摄像头看人/看页面（v0.18.0，`eyes.py` + `--eyes on`）：`Cv2Camera` 按需抓帧 640 JPEG、本地 Haar 人脸在场检测（faces/face_ratio/present）、`grab_screen_jpeg` 1280、多模态问答（摄像头帧+屏幕帧→qwen3.8-flash 网关）、`look()` 降级不崩、触发词（看看我/看看屏幕…排除看看我的文件/眼睛疼）、CLI `check`/`look`；语音入口声纹后分流、**不召回/不落档记忆**、不执行桌面操作；默认 off | ✅ 已交付 |
| `eyes-presence-watch` | 眼睛二期：持续在场状态机 + 环境画面注入（v0.19.0，`eyes_watch.py` + `--watch on`）：后台每 2s 本地 Haar 人脸检测判 `away↔present`（连续 2 帧确认 / 12s 无人离开；不联网不落盘不写记忆）；`AmbientContext` 生成 ≤400 字 `[当前环境]`（在场/离开/未见/摄像头不可用 + 120s 事件 + 15min 内最近观察）注入 planner（`--eyes-context auto|on|off`）；`eyes.py watch` CLI；异常降级不崩；默认 off | ✅ 已交付 |
| `fix-live-mic-reliability` | 真机验收修复（2026-12-21）：实时 ASR 空闲 120s 保活重建 + 断线/发送失败自动重连（`--asr-idle-reconnect` / `bridge.toml asr_idle_reconnect_sec`）+ 主循环异常兜底；声纹旁路 `cur_utt` 全部 `.copy()`（sounddevice 回调缓冲复用别名）+ 判定按缓冲样本数 ≥0.5s + 消费后清空；语音桥监测翻转 `event_line` 实时打印。**已实现+验证 ✅（asr_reconnect 18/18、vp_gate 31/31、eyes_watch 93/93、barge 54/54；真麦静置 1h52m 未断、主人声纹 0.718/0.676/0.718、`present（arrive）` 启动即打印；验收记录 `眼睛二期验收记录.md`）**；眼睛二期验收：幕 0/1/3 通过，幕 2/4/5 待按剧本复测（见验收记录） | audio-ingestion / voice-gate / eyes-presence-watch | — | 10/10 |
| `command-mailbox` | 指令邮箱（v0.20.0，`command_mailbox.py` + `--mailbox on`）：执行中听到的话不再直接丢弃——Queue 排队接力（FIFO 最多 5 条，任务完自动执行队首）、Steer 改口（v0.21.0 改用开源源码 voice-ctl 规则：句中/无停顿改口、句尾更正整句作废、标记夹词中不误判、句首否定后接新指令；光杆否定只停不做）、Cancel 停止（停词照旧即时刹车并清空邮箱，`[邮箱] 已清空 N 条`）；接力轮声纹跳过（入队时已判定）；`--mailbox off` 退回旧 `[过滤]`；`--mailbox-max` / `bridge.toml mailbox/mailbox_max` | ✅ 已交付 |
| `memory-distill` | 记忆写入蒸馏（v0.20.0，`mem_distill.py` + `--mem-distill on`）：任务经历只入本地 JSONL 队列（不调 LLM 不写库），满批（默认 8）或会话结束 → LLM 蒸馏 L1 偏好/L2 场景技能（一次性操作丢弃 ≤5 条）+ 1 条滚动压缩 L3 摘要 → 去重写座舱库（author=distill）；模型/解析失败队列保留，成功才清前缀；`prune-l3 --apply` 先整库备份再软删旧逐任务 L3 流水（本机真实库已清 38 条）；CLI `status/list/dry-run/apply/prune-l3`；`--distill-batch` / `--distill-queue` / `bridge.toml` | ✅ 已交付 |
| `tts-stream` | 流式播报（v0.21.0，`stream_tts.py` + `TtsAnnouncer` 流水线）：分句器借 LiveKit Agents `_basic_sent.py`（缩写/域名/小数点保护、短句合并、超长切块括号保护）；后台线程逐句合成预取、主线程边收边播（首句合成完立刻开播，不等整段）；每轮独立 stop 事件 + 轮次号，热停/抢话立刻掐当前句并丢弃未播句；句级 LRU 缓存（≤24）；某句失败跳过不影响后句；`--tts-stream on\|off` 默认 on（`bridge.toml tts_stream`），off 回退整段合成 | ✅ 已交付 |
| `fast-command` | 短指令快路径（v0.22.0，`fast_cmd.py` + `--fast-cmd on`）：识别借 Home Assistant HassIL 整句模板（中文可选前缀/必选候选/槽位；护栏拦空/超 16 字/多步/开放动词/指代）；5 类本地动作——开/关应用（内置表+`fast_commands.toml` 自定义；资源管理器不可关）、音量 ±10%/设 N%/静音/取消（pycaw）、锁屏、显示桌面、截图（PNG 存桌面防覆盖）；`voice_bridge` hand 段分流：命中毫秒级直办不调 planner/不起 freefall 子进程（实测 45~173ms vs 5.6~11.1s），`last_actions`/trace `快路径·tag` 照常；动作失败/异常自动回退原执行器；`--fast-cmd off`/dry-run/fake-busy 跳过；横幅 `[快路径]` | ✅ 已交付 |
| `voice-gate` (v0.23.0) | 声纹多条件重注册 + 灰区 + 开关（v0.23.0，`add-voiceprint-re-enroll`）：`vp_gate.py` 档案 v2（soft/normal/loud 条件均值模板 + global 均值模板取最大余弦；v1 兼容；原子写）；`calibrate` 主人 LOO 同口径重建全模板 + 非主人 max → `_thresholds`（安全余量 0.03、可分门槛 0.10、夹紧 0.55~0.92、越界回退；默认 0.62 + 灰区 0.06）；三态 `拦截<thr \| 灰区放行并标注+计数 \| 主人≥gray_hi`；`enroll-multi` 3 条件×3 句 + 可选 `--non-owner`（自适应底噪录音、备份 `voiceprint.bak.npz`、`--save-wavs`、`ENROLL_OK`）；开关 `bridge.toml voiceprint="off"` 调试期默认关（`--vp` 显式开 > toml > 默认 on）；灰区 `vp_stat.gray` + trace 标注 | ✅ 已交付 |

## 📋 待办需求（进度实时更新）

| # | 提案 | 一句话 | 规格域 | 依赖/前置 | 进度 |
|---|---|---|---|---|---|
| 1 | `add-immediate-stop-brake` | 停止词即时刹车两层判定：正则快路（400ms 缓冲）+ 语义慢路（{STOP\|CONTINUE}）。**已实现+离线验证+2026-12-21 真麦实测 ✅（执行中说「停止」立即终止子进程并收口任务失败）** | voice-gate | — | 9/9 |
| 2 | `add-voiceprint-gate` | 本地声纹门：只听主人的，非主人指令丢弃。**已实现+离线验证+2026-12-21 真麦注册实测 ✅（主人 sim 0.719/0.801 放行、判定 10~24ms；TTS 旁白 0.49~0.64 拦截；实测修多处见 CHANGELOG Fixed）** | voice-gate | — | 10/10 |
| 3 | `multi-wake-config` | 多唤醒词 + bridge.toml 配置化。**已实现+验证 ✅（32/32 单测 + 端到端挂起拼接 + 回归 PASS），附带修流式 delta 抖动抢跑 bug** | voice-gate | — | 8/8 |
| 4 | `add-local-kws-wake` | 本地 KWS 唤醒（sherpa-onnx 拼音关键词）：唤醒词音频不出本地，未命中全拦。**已实现+离线验证 ✅（30min 负样本误唤醒 0、本地拦截 100%、6 场景端到端 + 30/30 单测）+ 2026-12-21 真麦实测 ✅（喊「电脑」本地命中→预滚 1.98s→本地 ASR 收句）** | audio-ingestion | — | 7/7 |
| 5 | `add-roi-crop-vision` | inspect ROI 裁剪省 vision token（虚拟子显示区域 + 320 缩略图 + 2 轮未命中回退）。**已实现+实测 ✅（图像 token -66.2%，5 轮总输入 -14.6%，成功率不变，默认开；21/21 单测）** | task-execution | — | 5/5 |
| 6 | `add-test-run-logs` | 测试过程日志留存：每次会话自动落盘完整决策链，**已实现+验证 ✅**（tee 双写、留 100 个、--no-log 可关） | run-logging | — | 5/5 |
| 7 | `memory-source-policy` | 对标座舱的电脑管家记忆口径（拍板 2026-12-20）：座舱库自包含（管家层 L1 偏好/L2 场景/L3 经历 + 背景底库 L4 = 个人库 741 条不蒸馏副本已迁入，742 条）、声纹身份过滤（guest 零注入）、注入前预算 1024B+来源标签、口述「记住」写 L1、`--mem auto\|full\|off` 默认 auto；两库分开维护不互通。**已实现+实测 ✅（39/39 单测 + 真实库分层召回实测 + 回归 PASS）** | memory-bridge | — | 10/10 |
| 8 | `decouple-executor-port` | 执行器（手眼）钩子契约：`executors.py`（name/capabilities/run + 注册表）插拔，默认 freefall，未来预留 `skydive` 等升级版；语音层零改动换手。**已实现+验证 ✅（14/14 单测 + 回归 PASS）** | task-execution | — | 5/5 |
| 9 | `add-text-input-mode` | 文字输入模式（v0.9.0）：`--text "…"` / `--text -`（交互式文字座舱 REPL），打字=说话，跳过麦克风/KWS/VAD/ASR/声纹，走同一 `on_sentence` 闸门→记忆→执行器→落档；记忆开发/自测零音频依赖，无 KEY 也能记住/召回。**已实现+验证 ✅（25/25 单测 + 回归全过；已归档）** | text-input | — | 3/3 |
| 10 | `add-session-working-memory` | 语音会话工作记忆（v0.10.0）：进程内最近 5 轮任务+成败+动作摘要（TTL 300s / ≤600B / 不落盘），执行前注入 `[会话上下文]` 接住「再大一点」「换一个」「刚才那个」；独立于 LMR 长期记忆（`--workmem on\|off` / `--workmem-turns` / `--workmem-ttl` + `bridge.toml`）；执行器可选 `bridge.last_actions` 动作摘要（freefall `actions.digest`）。**已实现+验证 ✅（56/56 单测 + 文字座舱真 planner 指代实测 + 回归全过；已归档）** | session-memory | — | 4/4 |
| 11 | `split-input-layer` | 输入层细分 + 新 AI 接入（v0.11.0）：`asr_providers.py` `AsrChannel` 契约——`dashscope` 云端实时（可换 `--realtime-model`/`--stt-model`）与 `local` 本地 SenseVoice-Small 离线（CPU 无 key，增量复解滚字，缺失自动回退）；`voice_bridge` 主循环只认归一化事件；规划模型/网关/key 环境变量可切换（`--planner-model`/`--planner-base-url`/`--planner-key-env`，接新 AI 只改配置）。**已实现+验证 ✅（53/53 单测 + 无 key 本地 ASR 端到端 + 真 planner dry-run + dashscope 回归 PASS；已归档）** | input-layer | — | 6/6 |
| 12 | `add-skydive-executor-adapter` | skydive 升级适配器（v0.12.0）：`SkydiveExecutor` 注册（能力 `stdout.events/jsonl.events/actions.digest/dry_run`）；`skydive_cmd` 命令模板（`{text}` 占位/自动追加/dry-run）可配；JSONL 与文本前缀事件解析、动作摘要写 `bridge.last_actions`；环境透传 `SKYDIVE_API_KEY/SKYDIVE_BASE_URL`；子进程挂 `bridge.proc` 供刹车；未安装安全返回 127 + 指引。**已实现+验证 ✅（44/44 单测 + 假 skydive 子进程 + 文字座舱换手端到端；已归档）** | task-execution | — | 5/5 |
| 13 | `add-harness-orchestration` | Harness 编排优化（v0.13.0）：`harness.py` 分段打点/状态/备注（耳朵→闸门→声纹→记忆→执行→播报→落档），`[编排]` 每轮一行 + `[编排汇总]`（avg/p95）+ JSONL trace；可插拔播报出口 console/off；`eval_harness.py` 离线评测 4 用例。**已实现+验证 ✅（89/89 单测 + 评测 4/4 + 既有单测与回归全过；已归档）** | harness-orchestration | — | 5/5 |
| 14 | `add-tts-announcer` | 播报接真实 TTS（v0.14.0）：`tts_providers.py` 提供方契约（edge 在线 / sapi 离线自动降级 + LRU 缓存 + 失败兜底）；`TtsAnnouncer`（`--announce tts`，保留 `[播报]` 文本 + 真出声）；`--tts-provider`/`--tts-voice`/`--tts-rate` + toml；播报期间耳朵静音防回声；`register_announcer` 自定义出口。**已实现+验证 ✅（41/41 单测 + SAPI/edge 真实出声 + 本地 ASR 音频链路端到端 + 既有单测与评测全过；已归档）** | tts-announcer | — | 9/9 |
| 15 | `add-tts-hotstop` | 播报热停（v0.15.0）：播报中半开耳朵 + 短句停词立刻掐播报；`play_clip` 分块播放可被 `stop_event` 打断（0.1~0.25s）+ `TtsAnnouncer.stop()`（合成期/播放期均可掐、热停无尾巴）；`hot_stop_hit` / `echo_like` 防误触与不误掐自己；热停后 1.5s 吞句窗防残余回灌；`--tts-interrupt on|off` + toml；横幅提示。**已实现+验证 ✅（56/56 单测 + 假 ASR 端到端播报 1015ms 掐断对照 3973ms + 本地 ASR+sapi 链路 + 既有单测与评测全过；已归档）** | tts-hotstop | — | 9/9 |
| 16 | `add-voice-barge-in` | 播报中抢话执行（v0.16.0）：播报中听到非停词新指令 → 掐播报并转执行；`echo_residual` 剥播报回声（混合「已停止任务打开计算器」→ 只剩指令）；残余停词转热停；播报中 `ann.stop()` / 尾巴期接续不打断；delta 静默兜底（completed 不来）；`·抢话` 入 broadcast note；抢话轮次声纹段 skip（混回声）；`--barge-in on|off` + toml；横幅提示。**已实现+验证 ✅（54/54 单测含 `Bridge.run()` 假通道端到端；全量回归全过；已归档）** | voice-barge-in | — | 13/13 |
| 17 | `add-memory-carry` | 座舱 ↔ 个人记忆显式搬运（v0.17.0）：`mem_carry.py`——`status` 概览/差异；`personal-to-cabin`（补新进背景底库、`--update` 刷新已有副本、座舱管家层同名永不覆盖）；`cabin-to-personal`（只搬管家层、背景副本不反向搬、同名个人库优先、`--force` 才覆盖）；筛选 `--since/--type/--keyword`；默认 dry-run，`--apply` 写前全量备份 + 写后 rebuild；幂等；`--json` 留调度口。**已实现+验证 ✅（82/82 单测全用临时库；2026-12-21 真实库已双向 `--apply`：个人 757→782 / 座舱 766→782，差异 0、冲突 0，备份在两边 `carry-backup/`；已归档）** | memory-carry | — | 4/4 |
| 18 | `add-memory-auto-sync` | 记忆自动同步（**2026-12-21 正式立项，活跃提案，0/14 未开工**）：在 `mem_carry.py` 计划层之上加 `mem_sync.py` 调度——定期 `once`/`run`、`sync.toml` 配置（`auto_apply=off` 默认只报告 / `add-only` 仅自动新增）、`update`/`force`/`conflict` 永留人工、文件锁互斥、`<data-dir>/sync/audit.jsonl` 审计、`--json`、Windows 计划任务；实时同步 Phase C 另开提案 | memory-auto-sync | `add-memory-carry`（已交付） | 0/14 |
| 19 | `add-eyes-ambient-vision` | 眼睛：摄像头看人/看页面（v0.18.0）：`eyes.py`——`Cv2Camera` 按需抓帧（640 JPEG，DSHOW 优先，失败 `EyesUnavailable`）；本地 Haar 在场检测（faces/face_ratio/present，阈值 1%，detector 可注入）；屏幕截图 1280；多模态问答（`image_url` data URL 摄像头+屏幕→复用 planner `qwen3.8-flash` 网关）；`look()` 降级（摄像头坏只看屏/屏幕坏只看摄像头/双坏 ok=False）；触发词 `is_eyes_request`；CLI `check`/`look`（`--json`）；`--eyes on|off`（默认 off）+ `--eyes-camera` + toml + 横幅；语音入口声纹后分流（`_run_eyes`：打印 `[眼睛]` + 播报 + trace `眼睛观察`，不召回/不落记忆、不执行桌面操作）。**已实现+验证 ✅（84/84 全隔离单测；真机：check 640x480+Haar、look 多模态描述白毛衣/背包/屏幕窗口、`--eyes on --text "电脑，看看我"` 端到端 7.9s；全量回归全过）** | eyes-vision | — | 13/13 |
| 20 | `add-eyes-presence-watch` | 眼睛二期：持续在场状态机 + 环境画面注入（v0.19.0）：`eyes_watch.py`——`PresenceMachine`（away↔present；连续 arrive_frames=2 有脸→arrive；leave_sec=12 无脸→leave；单帧漏检滞回）；`PresenceWatcher`（后台线程每 2s 抓帧→本地 Haar→状态机；异常标 available=False 不崩；手/停幂等；camera/detector/clock 可注入）；`AmbientContext`（`remember_look` 缓存最近观察文字/来源/在场摘要；`environment_text` 生成 ≤400 字 `[当前环境]`：在场/不在/未见/摄像头不可用 + 120s 事件 + 15min 内观察 + 尾注；无信息 ""）；`watch_cli`（`eyes.py watch`，`--json`/`--duration`）；`voice_bridge.py`：`--watch on|off`（默认 off）+ `--watch-interval`/`--watch-leave-sec`/`--watch-arrive-frames`/`--eyes-context auto|on|off`（默认 auto）+ toml + 横幅 `[眼睛·监测]`/`[眼睛·环境注入]`；run()/交互文字座舱启停监测线程（异常降级不阻断）；`_run_eyes` 成功缓存 `remember_look`；`_run_task` 注入 `[当前环境]` 于 `[本次任务]` 前（不改记忆检索/落库入参、不写记忆库）。**已实现+验证 ✅（91/91 全隔离单测；真机：watch --duration 8 采样 2 次→away、`--watch on --text - --fake-busy 1 --mem off --no-log` 注入 80 字 + trace 环境注入；回归 eyes84/config33/text25/harness89/mempolicy39/session56/barge54/vp_gate25 全过；已归档）** | eyes-presence-watch | — | 14/14 |
| 21 | `add-command-mailbox` | 指令邮箱（v0.20.0）：`command_mailbox.py`——`is_steer`/`steer_instruction`/`STEER_BARE_NEGATIONS`/`CommandMailbox`（FIFO、front 插队、maxlen 1~20）；`voice_bridge.py`：`--mailbox on\|off`（默认 on）+ `--mailbox-max` + toml + 横幅；`fire()` 污染句 → `_mailbox_accept`（真麦声纹门 → 改口先 `stop_task` 再插队 / 普通入队尾 / 满员丢弃 / trace）；`_kick_mailbox` 任务完接力队首、接力轮声纹跳过；`stop_task` 清空邮箱（停止=全停）；`--mailbox off` 恢复旧 `[过滤]`；`[继续听...]` 仅邮箱空时打印。**已实现+验证 ✅（56/56 单测 + `Bridge.run()` 假通道端到端：排队接力 / 改口中止 / 停止清空 / off 旧行为；回归全过）** | command-mailbox | — | 10/10 |
| 22 | `add-memory-distill` | 记忆写入蒸馏（v0.20.0）：`mem_distill.py`——本地 JSONL 队列（≤200 条，不调 LLM 不写库）；满批（默认 8）或会话结束 LLM 蒸馏（`DISTILL_SYSTEM`/`build_messages`/`call_llm`/`parse_candidates` 容错 ≤5 条）；Jaccard 去重（≥0.55）写 LMR（author=distill）+ 1 条压缩 L3 摘要；失败保留队列、成功才清前缀；`find_legacy_l3`/`prune_legacy_l3`（先备份 → soft-delete → rebuild）；CLI `status/list/dry-run/apply/prune-l3`；`cabin_memory.record_task` 只入队、`try_remember` 名称毫秒防覆盖；`--mem-distill`/`--distill-batch`/`--distill-queue` + toml + 横幅；`_flush_distill` 会话结束收尾。**已实现+验证 ✅（59/59 全隔离单测；mempolicy 42/42、text 25/25；真实座舱库 `prune-l3 --apply` 清理 38 条旧流水，备份 `data-cabin/prune-backup-20261221-204449/`；回归全过）** | mem-distill | — | 12/12 |
| 23 | `add-streaming-tts` | 流式播报 + 改口规则借开源（v0.21.0）：①`stream_tts.py` 分句器（借 LiveKit Agents `_basic_sent.py`：缩写/域名/小数点/首字母缩写保护、短句合并、中文标点、超长切块括号保护）；②`harness.py` `TtsAnnouncer` 流式流水线（后台 `fftts-synth` 逐句合成预取 → 主线程边收边播；每轮独立 stop 事件 + `_gen` 轮次号；句级 LRU 缓存 ≤24；失败句跳过仅提示一次）；③`--tts-stream on\|off`（默认 on）+ toml + 横幅文案；④`command_mailbox.py` 改口规则换 voice-ctl `lexicon.py` 规则（`CORRECTION_MARKERS`/`detect_correction`/粘词剥离/否定开头识别）。**已实现+验证 ✅（`test_tts_stream` 42/42、`test_command_mailbox` 70/70、回归全过；文字座舱 `--announce tts` 横幅显示流式逐句并正常播报；已归档 2026-12-21-add-streaming-tts，spec 域 `tts-stream` + `command-mailbox`）** | tts-stream / command-mailbox | — | 11/11 |
| 24 | `add-fast-command-path` | 短指令快路径（v0.22.0）：`fast_cmd.py`（HassIL 模板整句识别/护栏/normalize/自定义 toml；5 类本地动作 + 可注入后端；`FastActionError`）；`voice_bridge.py` `--fast-cmd on\|off`（默认 on）+ hand 段分流 + 失败回退 planner + `[快路径]` 横幅/配置；`bridge.toml fast_cmd`、`fast_commands.toml` 示例。**已实现+验证 ✅（`test_fast_cmd` 102/102；回归 text 25/harness 89/mailbox 70/executor 14/config 33/eval 4/4；真机：打开记事本 45ms、关闭 130ms、截图 173ms、音量设 10 85ms 并恢复原值；已归档 2026-12-21-add-fast-command-path，spec 域 `fast-command`）** | fast-command | — | 12/12 |
| 25 | `add-voiceprint-re-enroll` | 声纹多条件重注册 + 灰区 + 开关（v0.23.0）：`vp_gate.py` 档案 v2（条件均值 + global 模板，v1 兼容、原子写）、`calibrate` LOO 同口径 + `_thresholds`（余量 0.03/门槛 0.10/夹紧/越界回退）、`check` 三态（硬拦/灰区放行/主人）、`enroll-multi`（3 条件×3 句 + `--non-owner` 校准 + 自适应底噪 + 备份 + `--save-wavs`）、`describe_profile`；`voice_bridge.py` `--vp` 默认 None + `apply_settings`（CLI > `bridge.toml voiceprint="off"` > on）+ 横幅三态 + 灰区 `vp_stat.gray`/trace/打印 + `_vp_stats_line`。**已实现+验证 ✅（`test_voiceprint_multi` 116/116；回归 vp_gate 31/31、vp_offline、config 33/33、text 25/25、harness 89/89、fast_cmd 102/102、mailbox 70/70、executor 14/14、eval 4/4；真机 enroll-multi 录音 + 旁白 4 模板验收待用户配合；已归档 2026-12-21-add-voiceprint-re-enroll）** | voice-gate | — | 22/22 |

> #1~#25 已交付（活跃提案：`add-memory-auto-sync` 0/14 待排期；其余全部归档）。文字座舱已就绪：后续开发可直接用 `--text` 纯文字驱动；输入层已细分（可切本地/云端通道、可接新 AI）；每句有编排耗时账单（`[编排]` / `[编排汇总]` / `eval_harness.py`）；播报可切真实 TTS（`--announce tts`，edge/sapi 自动降级）且默认流式逐句先出声（`--tts-stream on|off`），播报中喊「停」可热停（`--tts-interrupt`），播报中说新指令可抢话执行（`--barge-in`）；两库记忆可显式搬运（`mem_carry.py`，默认只看计划），任务经历先入蒸馏队列（`mem_distill.py`，满批/会话结束才蒸馏入 L1/L2+L3 摘要）；执行中说的话进指令邮箱（`command_mailbox.py`：排队接力/改口中止/停止清空）；5 类确定短命令（开/关应用、音量/静音、锁屏/显示桌面、截图）走本地快路径毫秒级直办不调 planner（`--fast-cmd on`，`fast_cmd.py`）；眼睛可按需看人/看页面（`--eyes on`，`eyes.py`），二期可后台持续在场监测 + `[当前环境]` 注入 planner（`--watch on`，`eyes_watch.py`）；声纹多条件重注册已交付 v0.23.0（soft/normal/loud 多模板 + 灰区放行 + `bridge.toml voiceprint="off"` 调试期默认关，`--vp` 开）。

## ⏳ 已立项待开发（活跃提案）

| 提案 | 一句话 | 进度 |
|---|---|---|
| `add-memory-auto-sync` | 记忆定期同步调度层（`mem_sync.py`：默认 off 只报告、add-only 仅自动新增；锁 + 审计 + 计划任务；实时同步另开） | 0/14 |

## ⏭️ 后续路线（未立项，等用户点名）

| 方向 | 说明 |
|---|---|
| **体验五项（v0.20.0 已做 ①指令邮箱 + ③写入蒸馏；v0.21.0 已做流式播报；v0.22.0 已做短指令快路径；v0.23.0 已做 ②声纹多条件重注册，仓库默认关、`--vp` 开）** | 剩余：**④主人画像 L1 常驻槽位**（「我是谁」直接进上下文，默认召回弱）、**⑤人脸识别**（SFace 认人，现在只做 Haar 在场检测）。排序由用户点名（下一项：④ → ⑤）；②真机 enroll-multi 录音 + 旁白 4 模板验收待用户配合 |
| 更多 TTS 提供方 | 契约/注册表已留（`tts_providers.py`）；接 GPT-SoVITS / CosyVoice 等只需注册提供方 + `--tts-provider` |
| **嘴巴（自然语音输出）** | 「把文字转语音反向走」做成像人的嘴：**流式播报已交付 v0.21.0**（`stream_tts.py` 分句 + 边播边合成，默认开）；剩生成侧 token 级流式（token 一到就分句合成）、多轮对话式回应/音色语气；播报中任意新话打断已由 v0.16.0 抢话执行补上；沿用 `tts_providers.py` 契约。2026-12-20 记为待办 |
| **眼睛（已交付 v0.18.0 定点观察 + v0.19.0 持续在场/环境注入）** | 已做：按需抓一帧摄像头 + 屏幕截图 → 本地 Haar 在场 + 多模态问答（`--eyes on`）；二期：后台每 2s 本地人脸检测状态机（away↔present，arrive/leave 事件）+ ≤400 字 `[当前环境]` 摘要每轮注入 planner（`--watch on`，`--eyes-context auto|on|off`）；默认 off。可继续：状态翻转自动触发一次 VLM 刷新（可选开关）、回来主动问候/离开锁屏、持久摄像头流、表情/身份/活体（声纹已有） |
| **记忆自动同步（已立项 `add-memory-auto-sync`）** | 2026-12-21 口径：调试期先隔离、只做人工显式搬运（v0.17.0 `mem_carry.py`，已真实落盘对齐 782/782）；同日正式立项 `add-memory-auto-sync`（活跃提案 0/14）：未来在计划层之上接定期或事件触发调度（默认只报告 / `add-only` 仅自动新增，update/conflict 留人工；锁 + 审计 + 计划任务；实时 Phase C 另开提案） |
| 真麦人工复核（暂缓） | #1/#2/#4 已真麦实测通过；用户 2026-12-21 暂不便录音，剩余真机长时验证（含抢话真麦）等方便时再补 |

## 常用命令

```bash
openspec list                 # 活跃提案清单
openspec view                 # 交互式面板
openspec change show add-voiceprint-gate   # 看单个提案
openspec validate --all --strict           # 全量校验（提交前跑）
```

维护纪律：做需求先改 tasks.md 勾选 → 完成 `openspec archive <name>` → CHANGELOG 加条目 → 本看板同步 → push。
