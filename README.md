# freefall-voice-bridge

语音直接控制电脑：**嘴巴说 → 云端转写 → 本地闸门 → freefall 动手**。
基于开源 computer-use agent [freefall](https://github.com/walidboulanouar/freefall)，
本仓库只做「语音进、闸门管、记忆挂」的桥接层，不改 freefall 源码。

> 读者：想在自己 Windows 机器上复刻这套「车机式语音电脑助手」的人
> 用途：安装、使用、二次开发的总入口
> 找文件/找模块/找规格：先看 [`知识地图.md`](知识地图.md)（仓库总索引：按问题跳转 + 模块/配置/规格/测试地图）

## 架构

```
麦克风 ──► 本地 KWS 唤醒门（sherpa-onnx 拼音关键词，未命中不出本地）──► 本地能量 VAD（静音本地拦截）
       ──► ASR 通道（asr_providers.py，--asr dashscope|local）：
             dashscope（默认）= Token Plan 实时 WS（qwen-audio-3.0-realtime-plus + fun-asr 云端转写）
             local = 本地 SenseVoice-Small 离线（sherpa-onnx，CPU 无 key，增量复解滚字）
       ──► 车机式闸门（唤醒词 + 跟进窗口 + 停止词 + 指令邮箱：执行中排队/改口/停止清空，纯文本规则零 token）
       ──► 执行器（executors.py 可插拔，默认 freefall：planner=qwen3.8-flash 可配置 视觉+toolcall，decider=local 规则零 token；可换 skydive 升级适配器；发动机档 --engine freefall|freefall-max|skydive 一个名字换 执行器+大脑+网关）
            └─ 截图固定 1280 长边档 + 变化门控（屏幕没变不截）+ ROI 裁剪（inspect 过哪块下轮只送哪块 + 320 缩略图）
       ──► 语音会话工作记忆（最近 5 轮任务+成败+动作摘要，进程内 ≤600B，指代锚点）
       ──► 座舱管家记忆（默认 auto）：座舱库自包含（管家 L1~L3 + 背景底库 L4，本机维护）+ 声纹身份过滤 + 预算控制
                 写入前先蒸馏（v0.20.0）：任务经历只入本地队列，满批/会话结束才蒸馏出 L1 偏好 + L2 技能 + 1 条 L3 摘要
       ──► Harness 编排（harness.py）：每句分段打点「耳朵→闸门→声纹→记忆→执行→播报→落档」
            每轮 [编排] 一行 + 会话 [编排汇总] + JSONL trace；eval_harness.py 离线评测
            播报出口可插拔（--announce console|tts|off）：tts 真说出口（tts_providers.py：edge 在线 / sapi 离线）
            流式播报（v0.21.0，--tts-stream on）：长播报分句（stream_tts.py，规则借 LiveKit 分句器），首句合成完立刻开播、边播边合成下一句
            嘴巴（v0.25.0，--mouth auto|on|off）：任务结果改由 LLM 流式生成 1~2 句口语回应（mouth.py：SSE token 流 → 增量分句）
                  → TtsAnnouncer.say_stream 边收句边合成边播；失败/无 key 回退固定文案（来源句级流式 + 合成流式两层）
            音色目录（v0.26.0，--tts-voice 云希）：tts_voices.py 内置 16 个中文音色（edge 14 / sapi 2），中文名/别名不区分大小写选音色；--list-voices 查表、voice_audition.py 生成试听页
            人机同说区分（v0.27.0，echo_guard.py）：拼音级回声防火墙——电脑刚说过的话被麦克风听回来 → 整句丢弃（防自循环），双讲只剥回声留人话（抢话/热停不被回声盖掉）
            实时语音对话（v0.28.0，--chat realtime）：realtime_chat.py 直连 qwen-audio-3.0-realtime-plus（语音进/语音出、server_vad、原生多轮、function call）；EchoGate 半双工门防自回声；AEC 全双工打断（v0.29.0，--chat-aec）：echo_cancel.py 本地回声消除 + 双讲判定，电脑说话时也能开口插话；操作电脑→desktop_task 交现有任务链
            播报热停：播报中半开耳朵，喊「停/别说了/闭嘴」短句立刻掐掉播报（--tts-interrupt on|off）
            播报抢话：播报中听到非停词新指令（自动剥掉播报回声）→ 掐播报并转执行（--barge-in on|off）
            眼睛（v0.18.0，--eyes on）：句首「看看我/看看屏幕/用眼睛看一下」→ 按需抓一帧摄像头+屏幕
                  → 本地 Haar 人脸在场 + 多模态视觉问答（eyes.py；默认 off、不常驻不落盘不污染记忆）
            眼睛二期（v0.19.0，--watch on）：后台每 2s 本地人脸检测判主人在/离开（不联网不落盘）
                  → 状态变化 + 最近一次观察摘要 [当前环境] 注入 planner（--eyes-context auto|on|off）
            人脸身份（v0.35.0，--watch on + enroll-face）：SFace ONNX 本地认出主人/陌生人（全本地）
                  → 主人回来问候（--greet on）/ 陌生人按 guest / 离开锁屏（--lock-on-away SEC）
            指令邮箱（v0.20.0，--mailbox on）：执行中说的话排队接力；含改口词→中止当前任务+新话插最前；喊「停」清空邮箱
            短指令快路径（v0.22.0，--fast-cmd on）：开/关应用、音量/静音、锁屏、显示桌面、截图 5 类短句
                  → HassIL 句子模板整句命中即本地直办（毫秒级，不调 planner/不起 freefall 子进程）；其余/失败回退 planner
            声纹门（v0.23.0，默认关：bridge.toml voiceprint="off"；--vp 开）：soft/normal/loud 多条件模板 + 灰区放行
                  → 非主人指令丢弃（vp_gate.py）；调试期默认关闭不加载档案不预热模型
            记忆写入蒸馏（v0.20.0，--mem-distill on）：任务经历不直接落库，满批（8 条）或会话结束由 LLM 蒸馏后再写
```

设计原则：**能在本地规则解决的绝不进模型**——闸门、安全确认（decider=local）、
VAD 三层全部零 token；模型调用只花在「听懂之后的动手」上。

## 安装（Windows）

```bash
# 1. 本仓库
git clone https://github.com/supernisy/freefall-voice-bridge.git
cd freefall-voice-bridge

# 2. 上游 freefall 源码（不改它的代码，只运行）
git clone https://github.com/walidboulanouar/freefall.git src-freefall
cd src-freefall
uv venv .venv -p 3.12 && uv pip install -e .        # 主链路
uv venv .venv312 -p 3.12 && uv pip install -r ../requirements.txt  # 语音桥依赖
cp ../config/freefall.toml .                         # 截图档位配置（1280x800）
cd ..

# 3. Token Plan API Key（阿里云百炼 Token Plan 套餐）
setx TOKEN_PLAN_API_KEY "sk-sp-..."                  # 或写进注册表 HKCU\Environment

# 4. 双击 VOICE-LIVE.bat
```

## 用法（车机式三层闸门）

| 动作 | 说法 | 说明 |
|------|------|------|
| 唤醒 | 「电脑，打开计算器」 | 唤醒词必须在句首 |
| 唤醒+停顿 | 「电脑」→（10 秒内）「打开记事本」 | 挂起拼接，不用一口气说完 |
| 连续指令 | 任务完成后 25 秒内直接说 | 跟进窗口，不用再喊唤醒词 |
| 刹车 | 执行中喊「停止 / 停停停 / 算了 / 取消」 | 重复字压缩匹配，立即杀进程 |
| 任务中插话 | 执行中直接说新指令 / 改口 / 「停」 | 入**指令邮箱**排队接力；含「改成/换成/不对…」判改口（中止当前+新话插最前）；v0.33 改口续做：新任务带「原任务+改口」上下文在当前屏幕基础上继续（连续改口 >3 次降级普通排队）；「停止」清空邮箱全停；`--mailbox off` 退回旧过滤 |

`VOICE-DRY.bat` 只打印会做什么不动鼠标；参数：`--wake`（换唤醒词，逗号分隔多个：`电脑,小助手`）、`--mem auto|full|off`（座舱记忆档位，默认 auto；v0.34 起主人画像 `[主人]` 段每轮必带：`python cabin_memory.py profile show|set 称呼=… 偏好=…`）、`--executor`（执行器适配，默认 freefall）、
`--followup-sec`（跟进窗口）、`--stop-words`（停止词表）、`--vad-thr`（静音阈值）、`--no-vad`（关 VAD 调试）、`--wav x.wav`（离线测试）、
`--kws on|off`（本地 KWS 唤醒门，默认 on；off 退回纯文本唤醒门）、`--kws-thr`（命中阈值，越大越严）、`--wav-mic`（离线模拟麦克风走 KWS+VAD 全链路）、
`--roi on|off`（ROI 裁剪送视觉，默认 on）、`--workmem on|off`（会话工作记忆，默认 on；`--workmem-turns` / `--workmem-ttl`）、`--text "…"`/`--text -`（文字输入模式，跳过音频层）、
`--asr dashscope|local`（输入层 ASR 通道，默认 dashscope；`--asr-model` 指定本地模型）、`--realtime-model` / `--stt-model`（云端模型名）、
`--planner-model` / `--planner-base-url` / `--planner-key-env`（规划模型切换，接新 AI 只改配置）、`--skydive-cmd`（skydive 适配器命令模板）、
`--harness on|off`（编排打点，默认 on）、`--announce console|tts|off`（播报出口，默认 console；tts=真说出口）、
`--tts-provider auto|edge|sapi` / `--tts-voice 云希` / `--tts-rate`（TTS 提供方/音色/语速；音色可写中文名，见下表 16 个内置音色；查表 `python tts_providers.py --list-voices`，试听 `python voice_audition.py`）、
`--tts-stream on|off`（流式播报，默认 on：分句逐句合成，首句合成完立刻开播、边播边合成下一句；off=整段合成后一次播放）、
`--tts-interrupt on|off`（播报热停，默认 on：播报中喊「停」立刻掐掉播报）、
`--barge-in on|off`（播报抢话，默认 on：播报中说出新指令→掐播报并执行）、`--mouth auto|on|off`（嘴巴生成侧流式：任务结果由 LLM 流式生成口语回应再播报，默认 auto；on=所有任务结果；off=固定文案）、`--trace-file`（trace JSONL 路径）、
`--mailbox on|off`（指令邮箱，默认 on）/ `--mailbox-max N`（最多排几条，默认 5）、
`--fast-cmd on|off`（短指令快路径，默认 on：开/关应用、音量/静音、锁屏、显示桌面、截图 5 类短命令本地 HassIL 模板命中即执行，不调 planner、不起 freefall 子进程；其余/失败/复杂句照旧交 planner）、
`--vp` / `--no-vp`（声纹门开关：默认读 `bridge.toml voiceprint`，仓库自带配置为 **off** 调试期关闭；`--vp` 显式开、`--no-vp` 显式关；未注册自动放行）、`--vp-thr X`（临时覆盖声纹阈值=无灰区）、
`--mem-distill on|off`（记忆写入蒸馏，默认 on）/ `--distill-batch N`（满几条蒸馏一次，默认 8）/ `--distill-queue path`（蒸馏队列 JSONL，默认 `~/.freefall-bridge/distill_queue.jsonl`）。
`--chat off|realtime`（实时语音对话模式，默认 off；realtime=qwen-audio-3.0-realtime-plus 端到端语音会话：直接开口连续聊不用喊唤醒词、语音进语音出、原生多轮上下文）；`--chat-model` / `--chat-voice`（对话模型/音色，默认 qwen-audio-3.0-realtime-plus / longanqian）；`--chat-mute`（不播放，集成测试）；`--chat-no-tools`（纯聊天不接 desktop_task）；`--chat-aec on|off`（本地 AEC 全双工打断，默认 on；`--wav`/`--chat-mute` 自动关）；`--chat-tasks async|sync`（任务模式，默认 async：`desktop_task` 立刻回执+后台执行+进展/完成口播，插话取消任务；sync=旧阻塞）；`--wav x.wav` 在此模式下当麦克风回放。

### 全链路演示：口眼嘴记忆一条龙（v0.27.0，`demo_fullchain.py` + `全链路演示.bat`）

双击 `全链路演示.bat` 自动跑 5 幕（约 65 秒，云希真声；检查项 **30/30**，完整日志 `runs/demo-fullchain.log`）：幕 1 耳+手+嘴（记住偏好 → 快路径开关画图 → 嘴巴口语 + TTS）；幕 2 记忆（跨会话偏好 → L4 背景底库 → 工作记忆指代 → 自动蒸馏）；幕 3 眼睛（看看我）；幕 4 回声防火墙（echo / mixed / human + 6 秒保护期）；幕 5 编排账单汇总。参数 `--no-tts` / `--no-eyes` / `--keep`；演示库隔离在 `runs/demo-cabin`（真实记忆库零改动）。真人互动：`全链路演示-文字互动.bat`（打字=说话）/ `全链路演示-真麦互动.bat`（真麦 + watch；演示默认 `--no-vp` 关声纹，避免自己的声音被误判「不是主人」，正式使用再加 `--vp`），先打印台词卡（`python demo_fullchain.py --card`），按 ①~⑧ 照着说。细节见 `怎么玩.md`。

### 输入层细分（v0.11.0，耳朵可换：云端 / 本地离线 + 新 AI 可切）

输入层不再和 DashScope 实时 WS 焊死：`asr_providers.py` 定义 `AsrChannel` 契约（`open / send / commit / recv / close` → 归一化事件 `delta / completed / speech_started / speech_stopped`），主循环只消费事件，闸门/刹车/记忆/执行器零改动。

| 通道 | 转写引擎 | 依赖 | 说明 |
|------|----------|------|------|
| `dashscope`（默认） | 云端 `qwen-audio-3.0-realtime-plus` + `fun-asr` | 网络 + `TOKEN_PLAN_API_KEY` | 行为与原版一致；`--realtime-model` / `--stt-model` 可换套餐内模型 |
| `local` | 本地 SenseVoice-Small int8（sherpa-onnx） | 仅 CPU，**无 key** | 说话中每 0.5s 增量复解推 `[听…]` 滚字（即时刹车可见「停」）；VAD 释放后 ~0.2s 收句；模型缺失自动回退 dashscope |

```bash
python voice_bridge.py --wav kws_wake_open.wav --wav-mic --asr local --wake 电脑 --fake-busy 1   # 本地全链路（无需 key）
python voice_bridge.py --asr local          # 真麦克风本地识别
python voice_bridge.py --asr local --asr-model D:\models\sensevoice
```

- 本地模型定位顺序：`--asr-model`（错路径明确报不可用，不偷偷换模型）> 环境变量 `FREEFALL_SENSEVOICE_MODEL` > `models/sensevoice/` > `~/.dsh/voice/sensevoice/`（需 `.onnx` + 同目录 `tokens.txt`）
- 启动打印 `[ASR] 通道=dashscope（云端实时 WS（…））` / `[ASR] 通道=local（本地 SenseVoice-Small int8…）`
- **规划模型可切换**：`--planner-model`（默认 `qwen3.8-flash`）、`--planner-base-url`（默认 Token Plan 兼容网关）、`--planner-key-env`（默认 `TOKEN_PLAN_API_KEY`）；`executors.planner_env` 统一给 freefall 与层2 语义判定注入模型/网关/key——接入新 AI 只改配置（也支持 `bridge.toml` 的 `planner_model / planner_base_url / planner_key_env`）

### skydive 升级适配器（v0.12.0，官方/更强 computer-use agent 的接入壳）

`executors.py` 注册了 `skydive` 执行器，与 freefall 走同一 `Executor` 契约（换手零改语音层）：

```bash
# 装上官方 Skydive 后：默认契约 `skydive run --text <任务>`
python voice_bridge.py --executor skydive
# 或命令行模板可配（{text} 占位；无占位自动追加 --text；--dry-run 时追加 --dry-run）
python voice_bridge.py --executor skydive --skydive-cmd "C:\Program Files\Skydive\skydive.exe run --text {text}"
```

- 事件流支持 JSONL（`{"type":"action|cmd","cmd":"click 10 20"}` / `{"type":"result","text":"…"}` / `{"type":"error",…}`）与文本前缀行（`action:` / `result:` / `error:`）；动作摘要保留最后 3 条写入 `bridge.last_actions`（会话工作记忆指代锚点自动生效）
- 环境透传 `SKYDIVE_API_KEY`（默认取规划 key）、`SKYDIVE_BASE_URL`（默认取 `planner_base_url`）；子进程挂 `bridge.proc` 供「停止」刹车 kill
- **未安装也不崩**：找不到可执行文件时打印安装/配置指引并返回 127，不污染状态；默认执行器仍是 freefall
- 配置：`bridge.toml` `skydive_cmd`（数组或字符串模板，含空格路径推荐数组）/ 命令行 `--skydive-cmd`（CLI > toml > 默认）

### 发动机档位：换发动机只改一个名字（v0.30.0，`--engine`）

「发动机」= 执行器 + 规划模型（大脑）+ 网关 + key。国产模型是现在的发动机，承认比不过前沿模型，但**换发动机必须只改配置、语音层零改动**：

```bash
python voice_bridge.py --list-engines              # 自检：每档的执行器/大脑/网关/key 就绪状态
python voice_bridge.py --engine freefall-max       # 换档：同 freefall，大脑 qwen3.8-flash → qwen4-max（慢而强）
python voice_bridge.py --engine skydive            # 换手：官方/更强 computer-use agent 适配器（未装安全 127）
```

- 内置三档：`freefall`（默认：freefall + qwen3.8-flash）/ `freefall-max`（qwen4-max，视觉+工具调用）/ `skydive`（升级适配器）
- 自定义档：`bridge.toml` 写 `[engines.名字]` 的 `executor / planner_model / planner_base_url / planner_key_env / skydive_cmd`，`engine = "名字"` 或 `--engine 名字` 即整组生效
- 优先级：**命令行显式参数（如 `--planner-model`/`--executor`）> 发动机档 > bridge.toml 顶层字段 > 内置默认**；未知档启动即报错列可用档；启动打印 `[发动机] 档位=… 执行器=… 大脑=…（可换: …）`
- 验证：`test_engine_profiles.py` 29/29；真机 `--engine freefall-max --dry-run --text "打开记事本"` → `[执行中] 执行器=freefall 大脑=qwen4-max`，规划 `press win+r → type notepad → press return → done`；`--engine skydive` 未安装安全 127 不崩

### 流式看屏执行器 pulse（v0.31.0，`--executor pulse`）

SkyDive 是「持续看着屏幕、看到变化就点」；freefall 是「截图 → 思考 → 点击」一次一轮回。`pulse` 把「看」变成后台持续帧流 + 变化门控 + 多模态 JSON 动作循环（**不依赖 freefall 子进程、零新依赖**）：

```bash
python voice_bridge.py --executor pulse --text "打开计算器，算 2×5"       # 流式看屏执行
python voice_bridge.py --executor pulse --dry-run --text "打开记事本"     # 只看计划不注入（安全试跑）
python voice_bridge.py --executor pulse --engine freefall-max --text "…"  # 换更强大脑（qwen4-max）跑 pulse
```

- `pulse_sense.py`：`FrameStream` 后台线程按 `--pulse-fps`（默认 3，0.5~10）抓屏、1280 长边 JPEG + 64×40 灰度缩略图；`frame_diff` 逐格比较——**灰度差 ≥10 的格子数 ≥ `--pulse-change-thr`（默认 1）才算画面变化**（格计数，小窗口里的计算器数字变化也能命中；底边 5% 任务栏带不计入，避免时钟跳秒误触发）；版本号只在变化时 +1，`latest()` 只保留最新帧
- `PulseLoop`：首步立即调多模态规划器（复用 `planner_env`，模型/网关/`--engine` 档位同一套）→ 严格 JSON `{"actions": ["click 556 303", "key return"], "say": "", "done": false}` → 本地注入；**画面没变就一直等，等到 `wait_timeout`（6s，冷启动应用实测 4s+）仍无变化就收口、不重复调模型**；解析失败/网关异常重试一次；`--pulse-max-turns`（默认 12，1~30）收口；每步检查取消信号 → 停止词刹车/改口立即停（`bridge.proc` 挂 `_CancelToken`，`stop_task` 原路径可用）
- 动作注入（`PulseActuator`，Windows ctypes 键鼠 + 剪贴板粘贴，中文直接 `type "中文"`）：`move X Y` / `click X Y [left|right|middle] [xN]` / `double X Y` / `drag X1 Y1 X2 Y2` / `scroll X Y DX DY` / `type "text"` / `key KEY[+KEY]`（`press` 同义）/ `wait MS`；**进程已声明 DPI 感知**（150% 缩放下 `SetCursorPos` 与截图物理像素才一致，否则点击全体打偏）；截图 1280 长边 → 真实屏幕自动按比例换算
- `pulse_prompt.py`：系统提示（JSON 协议 + 动作表 + 坐标说明 + 规则：**打开新窗口/对话框的动作单独成一步停下看截图，别在同一步里接着输入**）+ 本轮用户消息（任务 / 画面尺寸 / 最近 6 步动作史）；截图以 data URL 进 OpenAI 兼容 chat/completions
- 事件行与 freefall 同形：`cmd 1.1 click 556 303` / `result: …` → 复用 `parse_action`，动作摘要写 `bridge.last_actions`（工作记忆指代锚点照常）
- 配置：`--executor pulse`（或 `bridge.toml executor = "pulse"`）；`--pulse-fps` / `--pulse-change-thr` / `--pulse-max-turns`（CLI > `bridge.toml` > 默认）；启动摘要含 `pulse=3fps/阈值1/12轮`
- 验证：`test_pulse_sense.py` **103/103**（帧差格计数含小窗口数字变化/时钟带忽略、帧流线程不变不涨版本、8 类动作解析/注入/坐标换算、决策解析容错、循环 无变化不调模型/变化续步/上限/取消/重试一次/只回话收口/无画面、pulse 执行器接入与日志、配置合并与启动冒烟）；真机 dry-run：`qwen3.8-flash` 首步规划 `key win+r`（6.0s）；注入实测 `win+r → type "calc" → return` 真开计算器、点 `2 × 5 =` 得出 10
- **限制**：`qwen3.8-flash` 多步稳定性一般（偶发点偏/连点），换 `--engine freefall-max`（qwen4-max）更稳；真机实测时桌面上有人同时在操作（焦点被抢）会把按键打到别的窗口，**真机无人值守/用户只发指令不同步点鼠标时才是它该跑的环境**；动作注入只支持 Windows

### Harness 编排 + 分段耗时 + 离线评测（v0.13.0）

整套「耳朵→闸门→声纹→记忆→执行→播报→落档」收进 `harness.py` 编排层（不改任何业务判定），每句话一条轨迹：

```text
[原文] 电脑，记住，以后下载都放D盘  <唤醒:电脑 | 文字>
[播报] 记住啦：下载都放d盘
[编排] #1 文字 总=1757.5ms | 闸门=0.2ms(唤醒:电脑) 记忆=1757.2ms(口述记住) 播报=0.0ms(记住啦：下载都放d盘) → 已记住偏好
[编排] #2 文字 总=2276.1ms | 闸门=0.0ms(唤醒:电脑) 记忆=517.2ms(召回1条) 执行=1007.3ms(假任务1s) 播报=0.0ms(任务完成（耗时 1.0s）) 落档=751.3ms(工作记忆+L3落档) → 任务成功
[编排汇总] 2 轮（已记住偏好 / 任务成功） | 总 avg=2016.8 p95=2276.1ms | 闸门×2 0.1/0.2ms | 记忆×2 1.1s/1.8s | 执行×1 1007.3/1007.3ms | 播报×2 0.0/0.0ms | 落档×1 751.3/751.3ms
```

- 阶段固定且按发生才出现：`耳朵(ear，音频收句实测) → 闸门(gate) → 声纹(voiceprint) → 记忆(memory) → 执行(hand) → 播报(broadcast) → 落档(persist)`；每段带 `ms / status(ok|skip|drop|blocked|error) / note`
- 被闸门丢弃的句子只有 `gate` 一段（`status=drop`）；口述记住只有 `gate+memory+broadcast`；文字模式没有 `ear` 段
- 每轮打印 `[编排] #N …`，会话结束打印 `[编排汇总]`（各阶段 次数 / avg / p95）
- **播报出口可插拔**（`--announce console|off`，默认 `console` 打印 `[播报] …`）：任务结束「任务完成/失败」、口述记住「记住啦」、刹车「已停止任务」；后续接 TTS 只需注册新播报器
- **JSONL trace**：`--trace-file path.jsonl` 显式指定，否则开日志时写 `<log-dir>/traces.jsonl`（`--no-log` 不写）；每轮一行，含 `ts/turn/text/src/outcome/total_ms/stages[]`
- `--harness off` 完全关闭编排打印与 trace（任务/播报照常）；`bridge.toml` 支持 `harness` / `announce` / `trace_file`

**离线编排评测**（文字座舱 · 隔离座舱库 · `--fake-busy 1`，不碰麦克风/真实库/网络）：

```bash
python eval_harness.py                      # 4 用例：未唤醒丢弃 / 两轮指代 / 记住→召回 / 关闭编排与播报
python eval_harness.py --case gate_drop --json logs/eval.json
python eval_harness.py --list
```

读每步 trace 断言 `outcome`、阶段有无/状态/备注与耗时上限，输出用例表（墙钟 + 各段平均耗时）与通过率；任一失败非零退出；`--json` 导出完整报告。
实测耗时洞察：`gate`（闸门）≈0.1ms，`hand`（执行器）是大头；`memory`/`persist` 的本地 LMR 召回与落档各约 0.5~0.8s，是下一步优化线索。

### 真实 TTS 播报 + 可插拔语音提供方（v0.14.0，`--announce tts`）

`[播报]` 不再只是打印——加 `--announce tts`（或 `bridge.toml` `announce = "tts"`）后，任务完成/失败、口述记住、已停止任务会**真的说出口**，同时保留 `[播报]` 文本行（日志/评测照常可读）：

```text
[原文] 电脑，打开记事本  <唤醒:电脑 | 文字>
[听懂] 打开记事本
  [执行中] 假任务占位 1s（--fake-busy 测试模式）
  [播报] 任务完成（耗时 1.0s）          ← 同时扬声器念出来
[编排] #1 文字 总=6120.6ms | 闸门=0.2ms(唤醒:电脑) 记忆=0.0ms(无命中) 执行=1020.5ms(假任务1s) 播报=5099.6ms(任务完成（耗时 1.0s）) 落档=0.1ms(工作记忆) → 任务成功
```

- **TTS 提供方契约**（`tts_providers.py`）：`TtsProvider.name / available() / describe() / synthesize(text, voice, rate) -> (float32 单声道波形, sr)` + 注册表（`register / unregister / provider_names / resolve / available_providers`）；`play_clip(samples, sr)` 用 sounddevice 阻塞播完
- 内置两家，`auto` 按 **edge → sapi** 顺序自动降级：
  | 提供方 | 类型 | 说明 |
  |---|---|---|
  | `edge`（默认优先） | 在线神经语音 | edge-tts，默认 `zh-CN-XiaoxiaoNeural`，需网络 + `edge-tts`/`soundfile`；音质最好 |
  | `sapi`（离线保底） | Windows 本机 SAPI | Microsoft Huihui 中文桌面语音，无网络无 key，纯本机合成 |
- **切换/调音**：`--tts-provider auto|edge|sapi`、`--tts-voice 云希`（v0.26.0 起可直接写中文名，也支持别名/音色 id，如 `zh-CN-YunxiNeural`、`Huihui`、`Zira`；16 个音色见下「音色目录」节）、`--tts-rate +10%`；`bridge.toml` 同名键 `tts_provider` / `tts_voice` / `tts_rate`；优先级 命令行 > toml > 默认
- **失败不吭声就降级**：edge 断网/合成失败 → 自动试 sapi；全失败 → 打印 `[TTS] 播报失败…→ 仅文字播报`，绝不抛异常；同一句成功合成后 LRU 缓存（≤24 条），重复播报不再联网
- **回声防护**：TTS 播报期间 + 播完 0.7s 尾巴，耳朵丢弃 ASR 事件并复位本句状态（防麦克风听到自己的播报）——语音模式下播报结束即可继续说话
- **接新 TTS 只注册提供方**：继承 `TtsProvider` + `@register`，然后 `--tts-provider <name>`；自定义播报出口也可 `harness.register_announcer(name, factory)`
- 默认仍 `announce = "console"`（只打印不出声），不影响既有安静/测试场景

**实测**（`--fake-busy 1`）：`--announce tts --tts-provider sapi` 全链路 3.9s（合成 0.36s + 播报 ~3.2s）；默认 `auto` 走 edge 播报 5.1s（含联网合成）；本地 ASR 音频链路 `--wav-mic --asr local --announce tts --tts-provider sapi` 全链路通过。

### 流式播报：分句逐句合成，首句先出声（v0.21.0，`--tts-stream` + `stream_tts.py`）

以前 `TtsAnnouncer.say` 是「整段合成 → 整段播放」：长播报要等整段合成完才出声。现在默认流式：
**先按句切分 → 后台线程逐句合成并预取下一句 → 主线程边收边播**，首句合成完立刻开播，播放第 N 句时第 N+1 句已经在后台合成：

```text
文本： "第一句话内容足够长一点。第二句话内容也足够长一点。第三句话内容同样足够长。"
        │ split_sentences（10 字以下合并、46 字以上按逗号切）
        ▼
 后台线程  [合成 第1句] → 放队列 ──► [合成 第2句] → 放队列 ──► [合成 第3句]
 主线程                └─► 立刻播放第1句 ─────┘ └─► 播放第2句（与第3句合成重叠）──► 播放第3句
```

- **分句器 `stream_tts.py`（纯函数，规则借 LiveKit Agents `tokenize/_basic_sent.py`，不自己拍脑袋）**：
  先保护缩写（Dr./Mr.）、域名（.com）、小数点/版本号（1.25、v2.3.4）、英文连点（...）不被误切；
  句末标点 `[.!?。！？…]`（连带闭合引号/括号）与换行作切点；**短于 10 字的相邻句合并**、尾巴过短并回上一句；
  **超过 46 字**的长句在逗号/顿号/分号/冒号/空白处切块（**括号内不切**），找不到才硬切；中文直接拼、英文单词间补空格
- **流水线**：`TtsAnnouncer(stream=True)` 启动后台 `fftts-synth` 线程顺序合成（句级 LRU 缓存 ≤24 条，命中 0 耗时），
  每句合成完即入队，主线程取到就播；某句全部提供方失败只跳过该句（`[TTS] 播报失败` 每次只打一次），全失败仍仅文字兜底
- **热停/抢话照样立刻掐断**：每轮播报独立停止事件，`stop()` 置位后当前句分块播放立刻退出、`say` 不等仍在跑的慢合成、
  未播的句子全部丢弃（`interrupted=True`、无回声尾巴、耳朵立刻恢复）——多句播报不会把「停」卡在合成后面
- **开关**：`--tts-stream on|off`（默认 **on**）+ `bridge.toml: tts_stream = "on"`；`off` 或 `stream=False` 回退整段合成播放；
  横幅 `[TTS]` 行显示「流式逐句（首句合成完立刻开播、边播边合成下一句）」/「整段合成后播放（流式关闭）」
- **实测效果**（假提供方单测）：3 句文本里第 2 句合成 0.40s 时，第 1 句在 0.02s 即开播、总耗时 0.46s（不再等 0.40s 串行叠加）；
  播第 1 句时喊停 → 0.05s 返回、只播 1 句
- `test_tts_stream.py` **42/42**（分句/流水线/首句先播/热停/缓存/单句/off/失败降级/配置/横幅/接线）；既有 `test_tts_announcer.py` 41/41、`test_tts_interrupt.py` 55/55

### 嘴巴：生成侧 token 流式口语回应（v0.25.0，`--mouth auto|on|off` + `mouth.py`）

流式播报（v0.21.0）只解决了「整段文本怎么一句句播」；这一版换掉文本来源——任务结束后不再念固定模板
「任务完成（耗时 2.3s，动作 4 条）」，改由 LLM **流式生成** 1~2 句中文口语回应，**token 一到就按句切**，
立刻交给 TTS 边合成边播（首句 token 齐了就开始合成，不等整段生成完）：

```text
任务结果(JSON) ─► mouth.stream_llm（SSE，token 逐个到）─► split_deltas（遇句末标点即出一句）
   ─► TtsAnnouncer.say_stream（后台逐句合成预取 + 主线程边收边播）─► 首句先出声
   失败/空/无 key ─► 同一播报段回退固定文案（任务完成/失败（耗时…））
```

- **`mouth.py`（生成层，纯标准库）**：`build_messages`（语音管家 system：1~2 句 ≤40 字、口播顺口、
  不列步骤/不念路径与耗时数字、无 emoji、成功自然确认、失败安抚；用户文本只当数据防注入）+ JSON 用户消息
  （task≤200、actions≤6×40）；`stream_llm`（OpenAI 兼容 `stream:true` SSE，取 `delta.content`，[DONE]/
  空行/坏行容错，缺 key/请求失败抛 `MouthError`）；`split_deltas`（增量分句：`。！？!?…\n` 切；缓冲 >80 字
  在弱标点/硬切；结束吐尾巴）；`reply_sentences`（句子生成器）/`reply_text`（整段便捷，≤120 字）
- **`harness.TtsAnnouncer.say_stream(sentence_iter, on_partial)`**：与 `say` 共用流式引擎（`_speak_iter`）——
  后台线程按序拉句子 → 合成预取 → 主线程边收边播；每收一句回调 `on_partial(累计文本)` 刷新回声比对；
  热停/抢话立刻掐断并丢弃未播句；生成异常/空返回 `""`；TTS 全不可用消费整段 + `[播报]` 纯文字
- **开关三档 `--mouth`（默认读 `bridge.toml mouth = "auto"`）**：`auto` 非快路径任务用 LLM（快路径毫秒级直办、
  `--fake-busy`、`--dry-run` 保持固定文案，不拖慢）；`on` 所有任务结果都用（含快路径/测试占位）；`off` 固定文案；
  缺 key 或 `--announce off` 自动跳过；生成失败/空 → 同一播报段回退固定文案并打印 `[嘴巴] … → 回退固定播报`；
  横幅新增 `[嘴巴]` 行、`[配置]` 行加 `mouth=`
- **实测**：`--mouth on --fake-busy 1 --announce console` → `[播报] 记事本已经打开了。`（LLM 首句约 1.2s）；
  `--announce tts --tts-provider sapi` 真出声；默认 `auto` + `--fake-busy` 正确回退
  `[播报] 任务完成（耗时 1.0s）`；`test_mouth.py` **58/58**（SSE/增量分句/say_stream/配置/`_announce` 分流与回退，
  全离线）；回归 harness 89 / tts_stream 42 / tts_announcer 41 / tts_interrupt 56 / barge 54 / config 33 /
  text 25 / fast_cmd 102 / mailbox 70 / vp 147 / executor 14 / eval 4/4 全过

### 音色目录：说中文名选声音 + 试听页（v0.26.0，`--tts-voice 云希` + `tts_voices.py` + `voice_audition.py`）

不用背长串 `zh-CN-YunxiNeural`——内置 16 个中文音色目录，写中文名、别名或 id 都能选（不区分大小写，未知值原样透传，自定义音色不受影响）：

| 提供方 | 音色（中文名 · 性别 · 风格） |
|---|---|
| `edge` 在线神经语音（免费无 key，需联网） | 晓晓·女 温暖自然 / 晓伊·女 活泼俏皮 / 云健·男 激情有力 / 云希·男 阳光活力 / 云夏·男 可爱萌系 / 云扬·男 新闻稳重 |
| `edge` 方言 | 小蓓·女 东北话 / 小妮·女 陕西话 |
| `edge` 粤语 | 晓佳·女 / 晓曼·女 / 云龙·男 |
| `edge` 台湾国语 | 晓臻·女 / 晓雨·女 / 云哲·男 |
| `sapi` Windows 离线语音（无网络可用） | 慧慧·女 简体中文 / Zira·女 英文 |

```bash
python tts_providers.py --list-voices               # 列出全部 16 个音色（--provider edge|sapi 只看一家）
python tts_providers.py --preview 云希 --text "你好"  # 合成一句并播放试听
python voice_audition.py                            # 批量合成试听页 → 打开 voice_samples/index.html 逐个点播
python voice_bridge.py --announce tts --tts-voice 云希  # 直接指定（或 bridge.toml: tts_voice = "云希"）
```

- `tts_voices.py`：`resolve_voice`（支持 `云希` / `yunxi` / `YUNXI` / `云希的声音` / `东北话` / `新闻男声` / `英文女声` 等，去空格再试一次；未知返回原文不拦截）、`voice_label`（「云希（zh-CN-YunxiNeural）」）、`list_voices` / `format_catalog`；`tts_providers.py` 合成前先解析，`TtsAnnouncer` 启动横幅 `[TTS]` 会显示「音色 云希（zh-CN-YunxiNeural）」
- `voice_audition.py`：每音色一张卡（audio 播放器 + 可一键复制 `--tts-voice 云希` 与 `tts_voice = "云希"`），Zira 用英文试听句；单卡失败只标原因不中断全部（打印 `[失败]`），已有音频默认跳过（`--force` 重做）；音频与 HTML 生成在 `voice_samples/`（不进仓库）
- 实测：`voice_audition.py` **16/16** 可播；`--preview 云希` 4.61s、`--preview 慧慧` 4.41s；`test_tts_voices.py` 34/34（目录完整性/别名解析/标签/列表副本/试听页生成与转义/桥接解析/源码接线，全离线）

### 人机同说区分：别把电脑自己的话当输入（v0.27.0，`echo_guard.py`）

电脑播报从扬声器出来会回到麦克风，**用户又可能同时说话（双讲）**。这一版加一层纯文本的**拼音级回声防火墙**（不用音频 AEC，快、离线可单测）：

```text
电脑刚说过的话（账本，含流式 on_partial 增量，播完再保留 6s）：
  「已经帮你打开了记事本」
麦克风听到的（ASR 转写，允许同音错字 / 语气词 / 数字读法）：
  「已经帮你打开了记事本」        → echo  整句回声 → 丢弃 [回声拦截]（防自循环）
  「以经帮你打开啦记事本停」      → mixed 剥掉回声只剩「停」→ 转热停
  「已经帮你打开了记事本打开计算器」→ mixed 只剩「打开计算器」→ [双讲] 抢话并执行
  「打开音量」                    → human 与电脑长句只是偶然同词 → 原样放行
  「电脑，打开记事本」            → 显式唤醒词（电脑没说过这句开头）→ 放行
```

- **为什么按拼音**：ASR 常把 `已经→以经`、`记→计` 听成同音字，句尾多一个「啦」、`1.0 秒→十秒`；按无声调拼音音节序列（`pypinyin`）对齐，同音天然等价，标点/空白忽略。没有 pypinyin 时退化逐字仍能挡整句回声
- **只在连续 ≥2 音节匹配时才算回声**：单字「停」不会被当回声；听到侧回声覆盖 <0.4 或电脑那句被覆盖 <0.55 → 判 `human` **不剥**（防「打开音量」被电脑刚说的「记事本已经给你打开了」错剥成「音量」）
- **账本 `EchoGuard`**：`begin/update/finish` 跟随真实播报——流式 `on_partial` 每增量更新当前句，`finish` 在播完时刷新时间，TTL 默认 **6 秒**从播完算起、最多记 6 句；固定文案/空流回退同样入账
- **桥上的三处防线**（`voice_bridge.py`）：
  1. **播后过滤**（主循环 `delta`/`completed` 进闸门前）：`echo` → 丢弃并打印 `[回声拦截] 听到「…」≈ 电脑刚说过 → 丢弃（防自循环）`（每轮只打一次，复位本轮状态）；`mixed` 且电脑侧覆盖 ≥85% 且残余 <2 字 → 当噪声丢弃；其余 `mixed` → 打印 `[双讲] 剥掉电脑回声 → 人说的「…」`，只用残余继续走正常闸门；`human` 原样放行
  2. **抢话**：`_barge_in_try` 改用同一判定——纯回声/同音噪声不抢话；双讲只取人话当候选（覆盖不足不会误剥）；带唤醒词抢话照样保留
  3. **热停**：`_hot_stop_try` 纯回声不误掐；双讲时在剥掉回声后的残余里找停词（「…给你打开了停」仍能掐掉播报）
- **显式唤醒词豁免**：听到的话以唤醒词开头、且账本里电脑最近没说过以该唤醒词开头的话 → 一定是真人在叫它（电脑自己说过「电脑，…」时不再豁免）
- 兼容旧路径：只设 `_announce_text` 的测试桩/直设文案也参与比对；`test_echo_guard.py` **53/53**（分词/归一化、三态、防误剥、账本流式/TTL/上限、播后各分支、双讲抢话、回声+热停、`_announce` 记账、接线断言）；回归 tts_interrupt 56 / barge 54 / mouth 58 / tts_stream 42 / tts_announcer 41 / harness 89 全过

### 实时语音对话：直接开口就能连续聊；电脑说话时也能插话打断（v0.29.0，`--chat realtime` + `--chat-aec` + `echo_cancel.py`）

前面所有能力都是「唤醒词 → 听一句转文字 → planner 慢思考/执行 → TTS 播报」的任务式问答，没有闲聊/快速问答通道，也不能自然地一句接一句聊。这一版接上 Token Plan 网关的端到端实时语音对话模型 **qwen-audio-3.0-realtime-plus**（WebSocket 事件流：16k 语音进 / 24k 语音+文本出）：

```text
麦克风 16k PCM ──(半双工门：模型回答中/喇叭还在播/播后 0.25s 不推麦)──► qwen-audio-3.0-realtime-plus（WS，server_vad 600ms，
                                                                        原生多轮 ≤50 轮/300s，fun-asr 转写）
   ▲                                                                              │
   └── 扬声器 24k PCM 流式播放（PcmSpeaker，60ms 分块）◄── response.audio.delta ◄──┤ response.audio_transcript.delta
                                                                                  └─ function_call desktop_task → 现有任务链
                                                                                     （记忆召回/快路径/规划/执行/落档）→ 结果回填 → 模型口语播报
```

```bash
# 直接开聊（真麦克风）：无需喊「电脑」，说完自动接着听，Ctrl+C 退出
python voice_bridge.py --chat realtime
# 离线回放验证：把 wav 当麦克风（英文 voice_sample.wav → 中文回复；两轮中文 → 跨轮记住名字/颜色）
python voice_bridge.py --chat realtime --wav voice_sample.wav --chat-mute --no-log
# 在 bridge.toml 里设 chat = "realtime" 也可；对话模型/音色：--chat-model / --chat-voice
```

- **原生多轮 + 自动断句**：`server_vad` 由服务端判「说完了」，模型自己维护上下文（≤50 轮 / 300s，`max_history_turns` 可调 1~50）；实测两轮中文 wav（「我叫蓝鲸王子，我最喜欢的颜色是蓝色」→「我叫什么名字？我最喜欢什么颜色？」）→ 轮次 4、正确答出「您叫蓝鲸王子呀！」「您最喜欢的颜色是蓝色。」；`voice_sample.wav` 13s 英文 → 中文回复 4.24s 语音
- **防自循环（半双工回声门 `EchoGate`）**：模型回答中 / 喇叭还在播（`PcmSpeaker.busy()`）/ 播完 0.25s 尾巴内，麦克风帧在入口丢弃（`feed_mic` 返回 False，`dropped_frames` 计数），电脑自己的声音不会从扬声器回到麦克风又被当成「主人说话」；实测 4 轮对话挡掉 248~441 帧
- **聊天顺手办事（`desktop_task` 工具）**：模型判断要操作电脑时调 `desktop_task{task:"主人原话"}` → 桥的 `_chat_on_task` 走现有全链路（记忆召回 → 快路径/规划 → 执行 → 落档）→ `{"ok":…,"result":…}` 回填 → 模型用一句口语告诉主人（对话模式下 `_announce` 只捕获文案不重复 TTS，避免双声）；实测「帮我打开画图」→ 记忆命中 5 条 + 快路径 launch mspaint 97ms 真打开 → 模型说「画图已经打开了。」
- **转写显示**：`[你]` 用 `user_delta` 增量实时打印（`completed` 晚到也不会倒序）；`[电脑]` 流式文本 + 语音；退出打 `[对话小结]`（轮次 / 主人话 / 回复 / 语音秒 / 工具调用 / 挡掉帧 / 错误）
- **离线测试** `test_realtime_chat.py` **103/103**（事件解析 / session 载荷 / 假 WS 握手分片回传 / EchoGate / PcmSpeaker 播放队列 / Host 事件处理与工具去重 / Host run 全链路 / 桥接线断言）；真机实测见 `openspec/specs/realtime-chat/spec.md`
- **全双工打断（v0.29.0，`--chat-aec on` + `echo_cancel.py`，默认开）**：电脑正在说话（喇叭在播）时主人开口 → 立刻停播 + 取消这轮回答 + 转听主人。本地纯 numpy AEC：`PcmSpeaker` 每播一块（24k → 16k）把参考信号喂 `RefRing` → `EchoCanceller`（FFT 互相关延迟估计 + 128ms 时域 NLMS，合成稳态 ERLE 26.2dB）把麦克风里的喇叭声减掉 → `BargeInDetector`（残差 RMS ≥ 0.012 且 残差/麦克风 ≥ 0.42 连续 4 帧 ≈ 80ms，且 AEC 已收敛）判「主人在插话」→ `speaker.stop()` 丢未播块 + `EchoGate.on_interrupted()` 立刻放行麦克风 + `response.cancel` 取消回答 + 丢弃这轮残留音频 → 下一帧起麦克风直通服务端（主人这句话被 server_vad 接住 → 新回答）。判定全部在本地完成：AEC 未收敛/判不准时**不触发**（等价原半双工，不会把电脑自己的声音当主人）
  - 真机台架 `aec_bench.py`：扬声器播「电脑」语音 + 麦克风实录量 ERLE / 是否误触发；`--barge` 叠一段「主人」语音验打断（`python aec_bench.py` / `python aec_bench.py --barge`）
  - 离线验证：`test_echo_cancel.py` **29/29**（延迟估计 ±32 样本、ERLE 26.2dB、4s 纯回声 0 误触发、2.0s 双讲 2.06s 命中）；`test_realtime_chat.py` **124/124**（新增 AEC 打断全链路：纯回声不上云不误触 → 双讲命中 → stop 1 次 + interrupted + 下一帧放行 + `response.cancel` 1 次 + 残留 audio_delta 不进 speaker + 新回答正常）
  - 开关：`--chat-aec off`（或 `bridge.toml chat_aec = "off"`）退回半双工静音门；`--wav` 离线回放与 `--chat-mute` 自动关闭 AEC（回放没有真实声学回声，不能拿来回放触发打断）
  - 注意：AEC 需要几百毫秒~1 秒收敛，电脑刚开口的头 ~0.5s 内不判打断；本机实测外放→麦克风回声很弱（SNR 低）时 AEC 不收敛会自动退化半双工（安全，不误打断），换声学设备正常可用 `aec_bench.py` 复测
- **对话与动手一条流（v0.32.0，`--chat-tasks async` 默认）**：`desktop_task` 不再让对话干等——模型调用后立刻回 `function_call_output`（`status=started`）并后台跑任务链，模型先说一句「收到，我开始做了」；任务进展/完成经 `post_task_event` 入队，模型空闲（没在回答、喇叭没在播）时以 `[任务进展]` / `[任务完成]` / `[任务失败]` 旁白注入对话（`conversation.item.create` + `response.create`）让模型口语播报，模型忙时排队不打断；任务进行中主人 AEC 插话打断 → `on_cancel_task` 取消任务（`stop_task` 同路径：杀子进程/清邮箱/取消任务句柄）、清掉未播事件、迟到结果不再播报；`[对话小结]` 增 `任务完成 N/取消 M`。`--chat-tasks sync` 退回旧阻塞模式。在线回放实测（`runs/chat_task.wav`，dry-run）：`[做事] 任务：帮我打开画图` → 立刻「收到，我开始做了。」→ 任务 13.7s → `[做事·完]` → `[播报]` → 模型口播「画图已经打开啦。」；`test_realtime_chat.py` **165/165**
- 限制：半双工兜底（AEC 不收敛/关闭时电脑说话不收音，不能边说边插话）；模型上下文 300s/50 轮后自动忘更早的；需联网；`--chat` 默认 off，不影响原有唤醒门/ASR/planner 主循环
- 配置：`bridge.toml` 注释示例 `chat = "off"` / `chat_model` / `chat_voice`；代码默认 `qwen-audio-3.0-realtime-plus` / `longanqian`（3.0 另有 longanlingxin / longanlingxi / longanxiaoxin / longanlufeng 音色）

### 播报热停：播报中喊「停」立刻掐掉（v0.15.0，`--tts-interrupt`）

TTS 播报虽然把耳朵静音防回声，但**半开着一条缝**：播报进行中听到「停 / 停下 / 别说了 / 闭嘴 / 打住 / 安静 / stop」这类**短句**，0.1~0.25 秒内把播报掐断，不用干等它念完：

```text
[原文] 电脑打开记事本。  <唤醒:电脑 | completed>
[听懂] 打开记事本
  [执行中] 假任务占位 2s（--fake-busy 测试模式）
  [播报] 任务完成（耗时 2.0s）          ← 开始念
  [热停] 听到「停」→ 已打断播报         ← 播报中喊「停」，约 0.1-0.25s 掐断（这段实际 1.0s 结束，完整念完要 3.97s）
[编排] #1 completed 总=3006.6ms | … 播报=1015.4ms(任务完成（耗时 2.0s）·热停) …
```

- **可打断播放**：`tts_providers.play_clip(samples, sr, stop_event)` 传事件时改用分块 `sd.OutputStream`（约 60ms/块，`latency="low"`，写前查事件）；`TtsAnnouncer.stop()` 置事件 + `stop_playback()` 兜底。合成期（edge 联网 ~2s）被喊停也会在合成完直接跳过播放
- **短句才掐，长句不掐**：`hot_stop_hit` 只认 ≤10 字的停词短句（剥唤醒词、叠字压缩），「停下来看看菜单」这种长句不会打断播报
- **不误掐自己**：`echo_like` 比对「识别文本 vs 正在播报文本」——播「已停止任务」时听到自己的「停止」判回声忽略（≥2 字子串/字符重合 ≥70%）；单字「停」视为用户真喊停
- **吞句窗**：热停后 1.5 秒内把「停一下」的残余转写吞掉（遇新句 `speech_started` 提前结束），不会被耳朵恢复后回灌闸门变成一次假停止
- **立即恢复耳朵**：被掐断的播报没有 0.7s 回声尾巴，`_mute_until` 清零；trace `broadcast` 段 `note` 追加「·热停」
- 开关：`--tts-interrupt on|off`（默认 `on`）+ `bridge.toml: tts_interrupt`；`off` 回到播报期全静音（只能听完）；`--announce console|off` 时无关
- 只对喊停词生效：播报中听到其它话仍按回声丢弃（不执行），也不会打断播报

**实测对照**（sapi，「任务完成（耗时 1.0s）」）：完整播完 `播报=3973.7ms`；假耳朵时间表在播报中 0.9s 注入 `delta "停"` → `播报=1015.4ms(…·热停)`、`[热停]` 打印、残余「停一下」被吞无额外轮次。

### 播报抢话：播报中直接说新指令（v0.16.0，`--barge-in`）

热停只认停词；想边听播报边改主意（「打开计算器」「把音量调大」）现在不用等它念完——**播报中说出新指令，直接掐掉播报并执行**：

```text
  [播报] 任务完成（耗时 2.0s）                          ← 正在念
  [抢话] 播报中听到「打开计算器」→ 已打断播报，转执行   ← 播报中插话，立刻掐播报
[原文] 打开计算器。  <跟进窗口(25s内) | completed>      ← 同一句直接进正常链路执行
[编排] #1 … 播报=…ms(任务完成（耗时 2.0s）·抢话) …
[编排] #2 抢话 … 声纹=跳过(抢话跳过（混播报回声）) 执行=… → 任务成功
```

- **回声剥离 `echo_residual`**：听到的文本先剥掉自己播报的回声——纯回声 / 播报片段 / 模糊重合 ≥60%（如播「耗时 1.0s」听成「耗时十秒」）→ 忽略；「已停止任务打开计算器」→ 残余「打开计算器」；完全不像回声 → 整句当新指令
- **热停优先**：残余若是停词（「已停止任务停」）→ 转热停，不执行；纯停词短句仍走 `[热停]`
- **两种打断时机**：播报中（`speaking`）→ `ann.stop()` 打断，trace `broadcast.note` 追加「·抢话」；播后 0.7s 尾巴内（已播完）→ 不打断，`[抢话] 播报间隙听到「…」→ 接续执行`
- **静默兜底**：`completed` 事件没来时，偷听到的文本静默 ≥1.2s 也用同样的判定触发（与正文收句兜底同口径）
- **声纹跳过**：播报期麦克风混着 TTS 回声，声纹嵌入不可靠 → 抢话轮次 `voiceprint` 段标 `skip / 抢话跳过（混播报回声）`（与热停同类取舍）；闸门（跟进窗口/唤醒词）与记忆/落档照常
- 开关：`--barge-in off`（或 `bridge.toml: barge_in = "off"`）只保留热停；`--tts-interrupt off` 则热停与抢话全关；`--announce console|off` 时无关
- 只对可打断播音器（`audible` 且有 `stop`，即 tts）生效；`_announce` 收尾以当轮 trace 的打断类型为准（下一轮播报不会被上一轮收尾覆盖静音窗/备注）
- `test_voice_barge_in.py` 54/54（回声剥离 / 抢话判定 / 尾巴期 / 开关 / 配置横幅 / `Bridge.run()` 假通道端到端：completed 路径 + delta 静默兜底 + 纯回声不误触）

### 座舱 ↔ 个人记忆显式搬运（v0.17.0，`mem_carry.py`）

两库分开维护、不互通（见下「座舱管家记忆」）；需要搬动时**人工触发**，默认只出计划不写盘：

```bash
python mem_carry.py status                       # 两库概览 + 差异 + 可搬数量（只读）
python mem_carry.py personal-to-cabin            # 个人库 → 座舱库：只看计划（dry-run）
python mem_carry.py personal-to-cabin --apply    # 落盘：新增进背景底库 + 备份 + rebuild
python mem_carry.py personal-to-cabin --update --since 2026-12-01 --apply   # 刷新旧背景副本（只搬 12-01 之后更新的）
python mem_carry.py cabin-to-personal --apply    # 座舱库 → 个人库：只搬管家层（voice-bridge / user-direct）
```

- **两条方向**：个人→座舱（补新；`--update` 才刷新已存在的背景副本；**座舱管家层同名永不覆盖**）；座舱→个人（**只搬管家层**，背景副本 `import:*` 不反向搬；同名冲突**个人库优先**，`--force` 才覆盖）
- **隔离安全**：默认 dry-run 一条不写；`--apply` 写前全量备份目标 store 到 `<data-dir>/carry-backup/<时间戳>/`（备份失败一条不写），写后 `mem.py rebuild` 重建索引；幂等，重复跑只补缺
- **内容比对**：忽略 `author`/`provenance` 两行比全文——原样复制时作者被规整（p2c → `import:personal-copy`；c2p → `import:cabin` + `provenance: …|cabin-carry:<原 author>`）仍判「相同」
- **筛选**：`--since YYYY-MM-DD` / `--type episodic|semantic|procedural` / `--keyword 词`（只作用于新增/更新/冲突候选）
- **面向将来自动同步**：`--json` 输出（`status` 概览 / 计划 `{direction, counts, items, applied}`），计划与执行分离、幂等、非交互——已由 v0.36.0 `mem_sync.py` 在计划层之上接定期调度（见上「记忆定期自动同步」）；`--apply` 默认取 `<sync_dir>/.lock` 与调度层互斥（`--no-lock` 可关）
- `test_memory_carry.py` 82/82（计划/筛选/冲突/落盘幂等/备份失败不写/rebuild 参数/CLI；全用临时目录不碰真实库）

### 记忆定期自动同步（v0.36.0，`mem_sync.py`）

`mem_carry.py` 之上加了一层调度：默认只出计划 + 写审计、一个字节不写库；只有显式配置 `add-only` 才自动执行计划里的 `add`（纯新增），更新与冲突永远留给人工：

```bash
python mem_sync.py once                 # 默认 off：两方向出计划 + 写审计，不写库（--json 机器可读）
python mem_sync.py once --auto-apply add-only   # 只自动新增 add（写前备份 + rebuild）
python mem_sync.py run                  # 常驻循环，每 interval_min 分钟跑一轮 once
python mem_sync.py status               # JSON：生效配置 + 最近审计摘要 + 当前差异计数
python mem_sync.py install-task --interval-min 30   # Windows 计划任务（schtasks 每分钟调 once）
python mem_sync.py uninstall-task
```

- **配置**（`sync.toml`，或 `bridge.toml` 的 `[sync]` 表；CLI 显式参数优先）：`interval_min=30`、`directions="both"`（p2c/c2p/both）、`auto_apply="off"`（off｜add-only）、可选 `since`/`type`/`keyword`、静默时段 `quiet_start`/`quiet_end`（HH:MM，支持跨午夜）；非法值退出码 2 且不写任何东西
- **默认安全**：`off` 只报告；`add-only` 只写 `add`——`update`/`outdated`/`conflict` 永不自动执行；无新增不写盘、不建备份；写失败/rebuild 失败审计记 `error`、退出码 1、该条不写
- **锁**：`<sync_dir>/.lock` 文件锁（过期或死进程残留会自动回收），与手工 `mem_carry.py --apply` 共用同一把锁，同一时刻只有一个写入者；抢不到锁跳过写盘并记 `skipped=locked`
- **审计**：`<sync_dir>/audit.jsonl` 每方向一条（`ts/direction/counts/applied/written/error/skipped` + 冲突/待刷新条目名），超 500 条自动裁剪；冲突/待刷新/写失败/锁占用在终端用 `[!]` 高亮（`notify_fn` 留桌面通知接口）
- **sync_dir**：默认 `~/.freefall-bridge/sync`（`FREEFALL_SYNC_DIR` 可隔离，测试用临时目录）
- **退出码**：0 成功（含无变更/锁跳过）｜1 执行或写盘失败｜2 配置或参数错误
- `test_memory_auto_sync.py` **119/119**（临时两库+临时 sync 目录；off 零写入 / add-only 只写 add / 锁互斥 / 审计轮转 / 失败可追溯 / 幂等 / CLI / 计划任务命令；不碰真实库）

### 常驻桌面壳：托盘 + 全局 Stop 热键 + 置顶半透明浮层（v0.37.0，`shell.py`，`--shell on`）

给语音座舱一个能天天用的外形（对标 SkyDive 常驻 App），全部本机、不新增必装依赖：

```bash
python voice_bridge.py --shell on                 # 浮层 + 全局 Stop 热键（Ctrl+Alt+Space）+ 托盘（若装 pystray）
python voice_bridge.py --shell on --stop-hotkey ctrl+shift+s
python voice_bridge.py --text - --shell on --dry-run   # 冒烟：启动浮层/热键，空行即退出
```

- **浮层**（tkinter 内置，独立线程）：屏幕右下角置顶、半透明（alpha 0.86）、无边框可拖动；显示 圆点 + 状态（待命/在听/在想/在做/在说/已停止）+ 当前任务一行（≤24 字）+ 「■ 停」按钮（点击=喊「停」同一刹车路径）
- **全局 Stop 热键**：纯 ctypes `RegisterHotKey` + 消息轮询（不依赖 `keyboard` 等第三方库），默认 `ctrl+alt+space`；按下 → `Bridge.request_stop_threadsafe` → `stop_task`（kill 子进程 + 清空邮箱 + 浮层「已停止」保持 1.5s）；热键被占用时打印原因并降级
- **托盘**：`pystray` 可选依赖；菜单 听（回到在听）/ 停（立刻刹车）/ 状态 / 打开日志目录 / 退出座舱（等价 Ctrl+C 正常收尾）；未安装时自动降级无托盘（热键/浮层照常）
- **单实例锁**：Windows 命名 mutex `Local\FreefallCockpitShell`（非 Windows 锁文件 + pid 判活）；已有实例时只打印提示、不启动壳、主流程照常（避免双开抢麦克风）
- **状态钩子**：任务过闸门→在想（带任务文本）；进执行→在做；播报→在说；任务收尾→在听（语音/实时对话）或待命（纯文字）；刹车→已停止
- **零改动**：`--shell off`（默认）不加载 `shell.py`、不 import tkinter/pystray；`bridge.toml` 可配 `shell = "on"` / `stop_hotkey`
- 测试：`test_desktop_shell.py` **100/100**（全部假工厂不弹窗；真实命名锁 / 热键解析 / 降级路径 / 桥状态链 / run() 收尾）；真机冒烟 `--shell on --text -` 启动浮层与热键成功、退出无 Tcl 报错；ctypes 模拟 Ctrl+Alt+F12 实测热键回调命中

### 敏感操作确认闸：动手前先问一句（v0.38.0，`confirm_gate.py`，`--confirm on`）

删文件、发邮件、支付转账、关机卸载这类不可撤销动作，默认关着；开了之后命中敏感词会先暂停问一句：

```bash
python voice_bridge.py --confirm on                       # 命中「删除/清空/发送/提交/支付/转账/关机/重启/卸载…」先确认
python voice_bridge.py --confirm on --confirm-timeout 5   # 5 秒不回答自动取消（默认 8s）
python voice_bridge.py --confirm on --confirm-keywords 爆破,抹掉   # 追加自定义敏感词
python voice_bridge.py --confirm on --confirm-words 收到,执行      # 自定义确认词（覆盖默认确认词表）
python voice_bridge.py --text - --confirm on --confirm-timeout 1.0 --dry-run --no-log --wake ""  # 冒烟：输入删除句看超时取消
```

- **怎么问**：命中后暂停（不启动执行器；已在执行的动作则挂起子进程），播报「注意，任务含敏感词「删除」，要执行「…」吗？说确认继续，或说取消，8秒不回答自动取消。」；说「确认 / 好的 / 继续 / 可以…」放行；说「取消 / 算了 / 不要 / 停…」或超时自动取消，并播报「已取消，没有执行。」
- **确认期间不乱动**：语音通道只认确认词（可带唤醒词，如「电脑，确认」），期间说的其它话会被吞掉并打印忽略，不执行也不排队
- **查什么**：任务文本命中 34 个中文敏感词（删除/清空/格式化/发送/提交/支付/转账/关机/重启/卸载/退出登录/修改密码…）；执行器动作行里的英文危险动词（delete/shutdown/kill/send…）或中文敏感词（如 `type "删除"`）；关闭标题带「未保存/已修改/*」的窗口
- **普通任务不打扰**：「打开记事本」「把音量调到 20%」这类不命中，不暂停、不额外播报
- **可配**：`--confirm on|off`、`--confirm-timeout`、`--confirm-keywords`、`--confirm-words` / `--confirm-no-words`；`bridge.toml` 可配 `confirm` / `confirm_timeout` / `confirm_keywords` / `confirm_yes_words` / `confirm_no_words`
- **心跳记录**：trace 写 `确认闸` 段与结果 `确认通过 / 确认取消 / 确认超时`；`confirm_stat` 统计 asked/yes/no/timeout
- **零改动**：默认 `--confirm off`，不开完全同以前
- 测试：`test_confirm_gate.py` **157/157**（纯函数 / 任务前 通过·取消·超时 / 确认期间吞话 / 动作级挂起恢复与杀进程 / Freefall·Skydive·Pulse 三执行器接入 / 假 ASR 语音整链路 / 配置与 CLI）；真机安全冒烟用 `--dry-run` 不真删文件：删除句命中 → 1s 超时 → 自动取消、执行器未启动

### 主人动键鼠就自动让出（上游自带，live 模式一直生效；v0.42.1 起终端能看到提示）

不用另写「人碰键鼠暂停」——上游 `freefall run --live` 默认带只监听、不拦截的输入监控（`UserInputMonitor`，Windows 用低级键盘/鼠标钩子；freefall 自己的注入事件带标记会被忽略）：

- 你动键盘/鼠标 → 当前这一步被跳过、让出给你（上游原话：`your input pauses the agent`）
- 1 秒内连按两次 **Esc** → kill switch，停掉整个任务
- 我们的桥在 live 模式不传 `--no-tap`（只有 `--dry-run` 传），所以它一直开着；终端现在会显示 `input tap on: Esc twice within 1 s stops everything; your input pauses the agent` 与 `KILL SWITCH...`
- 语音侧的刹车更快：喊「停」/ 全局 Stop 热键 Ctrl+Alt+Space（v0.37.0）
- 真机只读验证：`UserInputMonitor(KillSwitch()).start()` 0.02s 就绪、`error=None`、线程存活、`stop()` 干净

### 环境体检：一条命令看清哪里没配好（v0.42.0，`doctor.py`）

换机、重装、升级后不确定环境是否就绪——不用翻文档猜，跑一次体检：

```bash
python doctor.py                 # 8 组检查 + 汇总（只读、不联网、不碰桌面）
python doctor.py --json          # 机器可读 JSON（tool/results/summary）
python doctor.py --only env,deps # 只看某几组：env/files/deps/config/keys/assets/tools/online
python doctor.py --online        # 额外试一次模型网关连通（HTTP 200/延迟）
```

- **8 组检查**：`env` Python 版本/venv → `files` 核心脚本存在且可编译 → `deps` 核心依赖（PIL/numpy/win32gui/win32api/psutil/mss 缺失算 FAIL）与可选依赖（cv2/onnxruntime/pystray/sherpa_onnx/sounddevice 缺失只 WARN）→ `config` `bridge.toml` 可解析、各开关与数值合法、`engine` 档位存在 → `keys` 只报「已设置（长度 N）」绝不打印值 → `assets` 声纹/人脸模型/KWS/记忆库/logs 可写 → `tools` git/终端工具/edge-tts 与 freefall 解释器/源码 → `online` 可选网关连通
- **退出码**：0 = 无 FAIL（可带 WARN）｜1 = 有 FAIL｜2 = 参数错（未知 `--only` 组）
- **容错**：doctor 自身永不抛异常；某项检查炸了记为 FAIL 条目，其余照跑
- **本机实测**：`doctor.py` → 42 通过 / 2 警告（pystray、edge-tts 未安装）/ 0 失败，45 项 0.13s；`--only online --online` → 模型网关可达 HTTP 200（203ms）
- **自检**：`python test_doctor.py`（45/45：假检查项/异常/临时配置坏值/keys/CLI）

### 截图隐私脱敏：密码/支付/验证码窗口先打码再送模型（v0.41.0，`roi_hook/privacy_guard.py` + `--privacy on`）

freefall 每轮把屏幕截图发给云端模型。上游只给 macOS 做了按 app 排除，Windows 没有——开着密码管理器、网银、支付页或验证码弹窗时，内容会原样上传。这一版在截图进入模型前，把标题命中敏感词的可见窗口区域打码（纯本地规则，不联网不调模型）：

```bash
python voice_bridge.py --text -             # 默认开：--privacy on
python voice_bridge.py --privacy off        # 对比实验/排查时关掉
```

- **敏感窗口**：标题含 密码/凭据（bitwarden/1password/keepass/vault/私钥/助记词/2FA…）、支付/金融（支付/转账/支付宝/微信支付/网银/银行/信用卡…）、证件/验证码（验证码/身份证/社保/征信…）三类词；同组窗口标题只在变化时打印一行 `[隐私] 已对 N 个敏感窗口区域打码：…`，不刷屏
- **怎么打码**：按 display 的坐标与帧尺寸换算（ROI 子区域同样成立），默认马赛克（24px 块），可配 `black` 纯黑；不动原图、无命中零副作用、枚举或补丁异常原图放行不阻断
- **开关**：`--privacy on|off`（默认 on）> `bridge.toml privacy`；关掉时不加载补丁，截图逐像素一致
- **自检**：`python test_privacy_guard.py`（55 项，合成图像 + 假后端 + 子进程开关；不碰真屏）

### 智能等待 + 截图减负：把「干等」和「传图」省回来（v0.40.0，`roi_hook/wait_patch.py` + `--smart-wait on`）

最近 8 次 freefall 运行 51 条 timing 均值：模型推理 1361ms（34%）、传输 1191ms（30%）、执行+等待 1281ms（32%）、观测 124ms（3%）——「慢」里只有约 1/3 是模型，另有约 2/3 是 `wait MS` 干等和截图上传。这一版先省后两块（不改上游 freefall 源码，运行时补丁）：

```bash
python voice_bridge.py --text - --smart-wait on --max-edge 1024 --jpeg-quality 60   # 默认即开：on / 1280 / 70
python voice_bridge.py --smart-wait off                                             # 关掉补丁，行为与上游完全一致
```

- **智能等待**：`wait 1500` 不再无条件睡满——每 ~100ms 抓一张 64×40 灰度缩略图与基线比较，≥4 格灰度差 ≥10 视为画面变了，变化后再稳 ~120ms 就提前继续；画面一直没变则等满（与原行为一致）；截图不可用 / 抓帧异常 / 已刹车回退原路径，不抛错不改事件顺序；日志 `[等待] wait 1500ms → 320ms（提前）`
- **截图减负**：送给模型的截图长边上限 `--max-edge`（默认 1280，320~2560）与 JPEG 质量 `--jpeg-quality`（默认 70，30~95）；降到 1024/60 约省 35% 图像 token 与 45% 流量
- **优先级与开关**：CLI > 发动机档位（`[engines.名字]` 里写 `smart_wait/max_edge/jpeg_quality`）> `bridge.toml`（`smart_wait="on"` / `max_edge=1280` / `jpeg_quality=70`）> 默认；`FREEFALL_SMART_WAIT=off` 不加载补丁
- **实测**：真机单任务 `wait 1500 → 550~680ms`、`wait 2000 → 503ms`；全量 A/B 对照待跑
- **自检**：`python test_smart_wait.py`（42 项，假抓帧/假时钟，不碰真屏）

### 换发动机基准评测：同一把尺子量谁快谁稳（v0.39.0，`bench_engine.py`）

换了模型或执行器，不想只凭「好像快了」——用固定任务集自动计时、自动判成败、出对照表：

```bash
python bench_engine.py --list                              # 看 7 个基准任务
python bench_engine.py --engine freefall --only open_notepad   # 单跑：打开记事本（本地窗口标题断言）
python bench_engine.py --compare freefall,freefall-max --only open_notepad,open_calc  # 两档对照
python bench_engine.py --engine skydive --only open_notepad --dry-run    # 空跑：只验计时/判据/落盘，不真动桌面
```

- **7 个短任务**（都能本地判成败，不靠模型自评）：打开记事本 / 打开计算器 / 计算器算 2×5 得 10 / 打开画图 / 打开文件资源管理器 / 截图保存到桌面 / 显示桌面；副作用安全可重复
- **量什么**：总耗时、**首动作耗时**（首个 `cmd` 动作行到达时刻）、轮数（`turn` 行 / pulse 步数）、是否成功、失败原因
- **怎么判**：窗口标题（win32gui）、进程名（psutil）、桌面新增图片文件、可见窗口数；探测不到就判失败，不猜
- **失败不中断整轮**：超时/执行器异常/断言未过都记 `ok=False + reason`，其余任务照跑；超时会杀掉挂着的执行器子进程
- **留档**：每轮写 `runs/bench_<时间>.json`（引擎/档位/dry_run/逐项结果/按引擎聚合 summary），不覆盖旧文件；终端打印 markdown 对照表 + 每档成功率/平均总耗时/平均首动作
- **实测**：`--engine freefall --only open_notepad` → 成功，总耗时 19.92s、首动作 3.86s、3 轮（结果见 `runs/bench_20261224-123958.json`）
- **真机 e2e**（`--engine freefall` 全量 7 项）：**6/7 通过**（86%），平均总耗时 12.24s、首动作 3.45s（`runs/bench_20261224-221905.json`）；唯一失败 `screenshot_desktop` 是模型把 ~450 字符 PowerShell 命令塞进 Win+R，超过运行框 259 字符上限被截断，且未验证仍宣称已保存
- 测试：`test_bench_suite.py` **112/112**（全部假执行器/假 check/临时目录，不碰真桌面、不联网）

### 眼睛：摄像头看人 / 看页面（v0.18.0，`eyes.py` + `--eyes on`）

给电脑装上「定点观察」的眼睛——只在显式说「看看我 / 看看屏幕 / 用眼睛看一下」时才按需抓一帧（不常驻、不录视频、不落盘、不污染记忆）：

```bash
python eyes.py check                     # 自检：摄像头抓帧 + 本地人脸检测（不联网）
python eyes.py look                      # 抓一帧摄像头 + 当前屏幕 → 多模态问答（打印回答）
python eyes.py look --question "我穿什么颜色的衣服" --json
python voice_bridge.py --eyes on         # 语音入口：说「电脑，看看我」「电脑，看看屏幕」即可
```

- **本地在场检测**：OpenCV Haar 人脸级联（纯 CPU 无云）→ 人脸数 / 最大人脸占比 / 是否在场（≥1% 画面）；`eyes.py check` 可直接看
- **看页面 + 环境**：摄像头帧（640 长边 JPEG）+ 当前屏幕截图（1280 长边）一起送多模态问答；默认复用 planner 配置（`qwen3.8-flash` / Token Plan 网关 / `TOKEN_PLAN_API_KEY`），`--model` / `--base-url` 可覆盖
- **降级**：摄像头坏只问屏幕、屏幕坏只问摄像头、都不可用报错不崩；opencv 缺失给安装提示（`opencv-python-headless`；本机可复用 cp37-abi3 wheel 4.13.0 到 venv）
- **语音入口与隐私边界**：`--eyes on`（或 `bridge.toml` `eyes = "on"`；默认 **off**）；声纹通过后才分流；只走「抓帧→在场→问答→播报」，**不召回/不落档记忆、不执行桌面操作**；`--eyes off` 时「看看我」照常交给 planner
- **触发词**：「看看我 / 看看屏幕 / 看看画面 / 看看周围 / 用眼睛看一下 / 你看到我了吗 / 你在看什么…」；「看看我的文件」「眼睛疼」不触发
- `test_eyes.py` **84/84**（触发词 / 在场阈值 / 请求体与响应解析 / 降级 / CLI / 语音桥集成全部隔离注入，不碰真摄像头不联网）；真机实测 `eyes.py check`/`look` 与 `voice_bridge.py --eyes on --text "电脑，看看我"` 均成功（本地人脸检测 + 多模态回答 + 播报 + 编排 `眼睛观察`）

### 眼睛二期：持续在场状态机 + 环境画面注入（v0.19.0，`eyes_watch.py` + `--watch on`）

> 操作说明（完整步骤 / 参数表 / 输出示例 / 排错）见 **[眼睛持续监测操作说明.md](眼睛持续监测操作说明.md)**。

让座舱「一直知道你在不在、刚才画面里是什么」——后台低频本地采样 + 状态翻转事件，不靠每轮传图/每帧调 VLM：

```bash
python eyes.py watch --duration 15        # 真机看 15 秒：本地人脸检测，状态翻转打印（--json = JSON lines）
python eyes.py watch --interval 2 --leave-sec 12 --arrive-frames 2
python voice_bridge.py --watch on         # 语音桥开启持续监测；任务前自动附 [当前环境] 给 planner
python voice_bridge.py --watch on --eyes on   # 监测 + 按需观察（「看看我/看看屏幕」观察结果会缓存进环境）
```

- **状态机**（`PresenceMachine`）：`away ↔ present`——连续 2 帧有脸 → 在场（`arrive` 事件）；在场时按最近一次有脸计时，连续 12 秒没脸 → 离开（`leave` 事件）；单帧漏检不误判离开；`seen` 区分「从未见过」与「离开」
- **采样监测**（`PresenceWatcher`）：后台线程每 2s 抓一帧摄像头 → 本地 Haar 人脸检测（纯 CPU、不联网、不落盘图像、不写记忆库）；摄像头/检测异常 → `available=False` 不崩、状态保持；`start/stop` 幂等
- **环境画面注入**（`AmbientContext` → `[当前环境]` ≤400 字）：在场状态（在场/不在+离开多久/尚未检测到/摄像头不可用）+ 120s 内状态变化 + 15 分钟内最近一次视觉观察（来源 摄像头+屏幕、年龄、回答截 ~120 字、本地在场摘要）+ 尾注「可能已过时，需要时请说看看我/看看屏幕」；无信息返回空串、零影响；**不进入记忆检索/落库入参、不写记忆库**
- **注入位置**：`_run_task` 记忆段把 `[当前环境]` 放在 `[本次任务]` 之前（顺序：环境 → 会话上下文 → 相关记忆 → 本次任务），打印 `[眼睛] 环境上下文注入 planner（N 字）`，trace 记忆段 note 记「环境注入」
- **开关**：`--watch on|off`（默认 **off**）、`--watch-interval`（默认 2.0）、`--watch-leave-sec`（默认 12.0）、`--watch-arrive-frames`（默认 2）、`--eyes-context auto|on|off`（默认 **auto** = eyes 或 watch 开时注入）；`bridge.toml` 同名键；CLI > toml > 默认；非法值回退
- **隐私/成本**：watch 默认 off；on 时仅本地检测（不联网不落盘），会周期性占用摄像头（指示灯闪）；VLM 画面理解仍只在按需 `look()` 时发生（事件驱动/拉取式，不后台每帧烧钱）；选型零新 pip 包（venv 已有 opencv 4.13 Haar；mediapipe 镜像下载实测卡住已放弃，YuNet 模型 LFS 指针失败，detector 可注入留升级口）
- `test_eyes_watch.py` **93/93**（状态机/采样/降级/线程/环境摘要/过期与截断/CLI/配置/横幅/桥注入/观察缓存/启动异常降级/翻转行实时打印；全隔离假摄像头+假 detector+假时钟）；真机 `eyes.py watch --duration 8`（本地采样 2 次无脸 → away）与 `voice_bridge.py --watch on --text - --fake-busy 1 --mem off --no-log`（注入 80 字 + trace 环境注入）通过；连续验收记录见 `眼睛二期验收记录.md`

### 人脸身份：认得主人 / 陌生人 guest / 主动问候 / 离开锁屏（v0.35.0，`face_id.py` + `eyes.py enroll-face`）

给眼睛加上「认人」：全本地（SFace ONNX + onnxruntime CPU，不联网），先录 3~5 张主人脸，之后持续在场监测就能分清主人与陌生人：

```bash
python eyes.py enroll-face --frames 3          # 真摄像头采 3 帧主人脸 → ~/.freefall-bridge/face_model.npz
python face_id.py info                         # 看模型状态（谁/几条特征/阈值/SFace ONNX 是否就绪）
python eyes.py watch --interval 2 --identify auto   # 状态变化行带身份（owner_arrive / stranger_arrive）
python voice_bridge.py --watch on --greet on   # 主人回来主动问候；陌生人按 guest
python voice_bridge.py --watch on --lock-on-away 300   # 连续离开 300s 自动锁屏（回来即取消）
```

- **模型与存储**：`<数据目录>/face_model.npz`（默认 `~/.freefall-bridge`，可用 `FREEFALL_FACE_DIR` 隔离；原子写 + 重录备份 `face_model.bak.npz`；每人 ≤30 条特征）；SFace ONNX 首次使用自动下载到同目录 `sface_2021dec.onnx`（38MB，`FREEFALL_FACE_MODEL` 可指定；不进仓库）
- **识别口径**：Haar 取最大人脸 → 外扩 25% 裁剪 → 112x112 → SFace 128 维 L2 特征 → 与登记特征最大余弦相似度；`≥ 阈值（默认 0.32）= owner`，有人脸但不够像 = `stranger`，没脸 = `unknown`；`--face-threshold` / `bridge.toml face_threshold` 可调
- **事件**：`arrive`（无身份）→ `owner_arrive`（认出主人）/ `stranger_arrive`（陌生人）/ `owner_present`（在场从陌生人换成主人）/ `leave`；状态机快照带 `identity` / `identity_score`
- **主动行为**（需 `--watch on` + 已注册人脸）：`--greet on`（默认 off）主人到达播报「欢迎回来，早上好！现在是 09:30。」10s 去抖、忙时不抢音频、陌生人不问候；陌生人当前在场时任务记忆自动按 `guest` 零注入（不读 `[主人]`/记忆、不写画像/偏好/L3），任务照常执行；`--lock-on-away SEC`（默认 0=关）离开超时调 Windows `LockWorkStation`，主人回来或退出即取消
- **降级**：未注册人脸 / 缺 onnxruntime / 缺 ONNX 模型 → 自动退回仅 Haar 在场检测（身份 unknown，不报错不崩，打印 `[身份] 人脸识别未启用（…）→ 仅在场检测`）
- **隐私**：识别全在本地 CPU，不联网、不存图；只把身份标签（owner/stranger/unknown）和分数写进内存状态/事件；开监测时摄像头会被周期占用
- `test_face_identity.py` **80/80**（假特征/假检测器/假识别器/假摄像头/隔离目录，不依赖模型文件）；真机实测：`eyes.py enroll-face --frames 3` → 新抓帧 `owner` 0.9964；`eyes.py watch --json` → `owner_arrive`；桥 `--watch on --greet on` → `[播报] 欢迎回来，夜深了！现在是 00:22。`

### 指令邮箱：执行中说的话不再只执行 A 忘了 B（v0.20.0，`command_mailbox.py` + `--mailbox on`）

对标业界语音/Agent 座舱的三种语义（Queue 排队 / Steer 改口 / Cancel 取消）——以前任务执行中听到的话一律丢弃（只有停词例外），现在分三类处理：

```text
（任务 A 执行中）「电脑，打开记事本」 → [邮箱] 已排队 #1：打开记事本（当前任务结束后接力）
（任务 A 执行中）「不对，改成打开计算器」→ [邮箱] 改口：已中止当前任务，改执行「打开计算器」（清空旧队列，新话插最前）
（任务 A 执行中）「停止」 → [刹车] 已终止当前任务 + [邮箱] 已清空 N 条排队指令（停止=全停）
```

- **Queue 排队**：执行中听到的新指令（先过声纹门，非主人丢弃）入 FIFO 队列（默认最多 5 条，`--mailbox-max`）；当前任务结束后自动接力执行队首，并打印 `[邮箱] 接着执行刚才排队的指令：…`；口述「记住…」同样走邮箱排队
- **Steer 改口**（v0.21.0 起判定词表/规则借开源项目 **voice-ctl** `voice_ctl/lexicon.py`，不再手写正则枚举）：
  更正标记（不对/不对不对/说错了/说错/口误/呸/重说/当我没说/不是这个/搞错/错了…）从最右标记起套两条规则——
  标记后面还跟着新指令（标记在句首/停顿后，或后面以开关动词开头）→ 取后半句当新指令（「打开百度，不对，打开淘宝」→「打开淘宝」、
  「打开百度不对打开淘宝」→「打开淘宝」）；标记在句尾或整句只有标记（「打开记事本，不对」「呸」「不对」）→ 整句作废只停不执行；
  标记夹在词中不误伤（「提醒我不对账」不算改口）；另有替换引导词「改成/改为/换成/换个/应该是/重来」取其后内容，
  句首否定（不要/不是/别/先别/不用…）有停顿取后段当新指令（「不要打开记事本，打开计算器」→「打开计算器」）、无停顿则只停
- **Cancel 停止**：停词照旧即时刹车，同时清空邮箱（停止就是全停）；`[继续听...]` 提示仅在邮箱为空时打印
- **接力轮声纹跳过**：邮箱里的指令在入队时已过声纹门，接力执行时不再重复判定（trace 声纹段 `skip / 邮箱跳过（排队时已判定）`）
- **开关**：`--mailbox on|off`（默认 **on**）+ `--mailbox-max` + `bridge.toml: mailbox / mailbox_max`；`off` 恢复旧行为（执行中非停词丢弃 `[过滤]`）
- **改口续做**（v0.33.0，`add-midtask-redirect`）：执行中改口不再从零重开——`amend(原任务, 改口)` 拼成「原任务：…。主人改口：…。请在当前屏幕状态基础上继续，只做改口后的要求，不要重头再来。」（超长 400 字截原任务尾部）；刹停旧任务后以此续做，trace 标 `改口续做`、打印 `[改口] 承接「原任务」→ 新要求`；同任务链连续改口 >3 次降级为普通排队（trace `改口降级`）；无原任务退化为普通改口；`--mailbox off` 不变；`test_mailbox_redirect.py` **29/29**
- `test_command_mailbox.py` **70/70**（改口判定/提取含 voice-ctl 规则：句中改口/无停顿改口/句尾作废/光杆否定/不误伤「提醒我不对账」；队列边界、入队打印/插队/满员、停止清空、`Bridge.run()` 假通道端到端：排队接力 / 改口中止 / 停止清空 / off 旧行为）

### 短指令快路径：5 类短命令本地直办，不调大模型（v0.22.0，`--fast-cmd` + `fast_cmd.py`）

以前每句「打开记事本」「静音」都要起 freefall 子进程 + 让 planner 模型多轮想按键（实测执行段 5.6 / 8.1 / 11.1 秒）；这些是确定的本地动作，不需要每句重新想。现在：

```text
[听懂] 打开记事本
  [快路径] 命中 open_app：打开记事本 → launch notepad.exe（45ms） | 已启动 记事本
  [播报] 任务完成（耗时 0.0s，动作 1 条）
[编排] #1 文字 总=48.9ms | 闸门=0.2ms(唤醒:电脑) 记忆=0.0ms(关闭) 执行=45.4ms(快路径·launch notepad.exe (45ms)) … → 任务成功
```

- **首批 5 类本地动作（白名单，不绕任何闸门）**：
  | 类 | 说法示例 | 本地怎么干 |
  |---|---|---|
  | 开应用 | 打开记事本 / 启动计算器 / 开画图 / 运行 cmd | `Popen(exe)`（DETACHED，不占管道） |
  | 关应用 | 关掉画图 / 关闭记事本 / 退出任务管理器 | `taskkill /IM <proc> /F`（本来没运行 128 视为成功） |
  | 音量/静音 | 音量调大一点 / 把音量调到 30 / 音调到百分之五十 / 静音 / 取消静音 | `pycaw`（Windows Core Audio）读标量 ±10% 或设 N%，`SetMute` |
  | 锁屏 / 显示桌面 | 锁屏 / 锁定屏幕 / 显示桌面 / 最小化全部 / 回到桌面 | `LockWorkStation()` / 模拟 Win+D |
  | 截图 | 截图 / 截个图 / 截屏 | `PIL.ImageGrab` 存 PNG 到 `~/Desktop`（无则 `~/Pictures`；`FREEFALL_FAST_SCREENSHOT_DIR` 可改）`screenshot-YYYYmmdd-HHMMSS.png`，同秒加 `-2` 防覆盖 |
  内置应用：记事本 notepad.exe、计算器 calc.exe、画图/画板 mspaint.exe、资源管理器/文件管理器 explorer.exe（**不可关闭**，避免把桌面杀了）、命令提示符/命令行/终端 cmd.exe、任务管理器 taskmgr.exe；别名（notepad/calculator/mspaint/cmd/taskmgr）也认。
- **识别借开源 HassIL（Home Assistant Intent Language，Apache-2.0，`hassil 3.13.1` 已装进 venv312）**：把中文整句写成模板（`[请|帮我|麻烦|给我]` 可选前缀、`(打开|启动|开|运行)` 必选候选、`{app_open}` / `{level}` 槽位），由 hassil 编译并**整句**匹配——不是手写 if/正则枚举。中文模板中词元间不加空格；`[...]` 在 HassIL 里是「可省略组」、必选候选用 `(...)`（踩过 `[打开|启动]` 整组可省导致「记事本」也能匹上的坑，已加用例锁住）。
- **护栏（先于模板，命中任一就不接、交回 planner）**：空文本、去标点后 > 16 字、含多步连接词/开放动作/指代词（然后 / 接着 / 并且 / 而且 / 顺便 / 同时 / 之后 / 输入 / 打字 / 搜索 / 查一下 / 下载 / 删除 / 保存 / 复制 / 粘贴 / 发给 / 移动 / 放大 / 缩小 / 最大化 / 那个 / 这个 / 刚才 / 上一 / 它 / 继续 / 网页 / 页面…）。所以「打开记事本然后输入hello」「关掉它」「帮我看看刚才那个文件夹里有什么」都不会误走快路径。
- **回退兜底（绝不比现在差）**：没命中、有歧义、护栏拦下、`--fast-cmd off`、`--dry-run`、`--fake-busy` 一律照旧走原执行器；**命中但动作失败/抛异常**（应用不存在、音量接口不可用）→ 打印 `[快路径] 动作失败(…) → 回退执行器` 并照旧交 planner，trace 记 `快路径失败→回退 · 退出码 N`。
- **其余链路原样保留**：唤醒门 / 声纹门 / 记忆召回 / 口述记住 / 眼睛分流 / 指令邮箱 / 抢话 / 热停 / 停止词 / 播报 / 工作记忆 / 落档；成功后 `last_actions` 记 `launch notepad.exe` 等（「关掉它」「再大一点」的上下文照常可用），trace 执行段 note 为 `快路径·<tag> (<ms>ms)`。
- **自定义应用（不改代码）**：同目录 `fast_commands.toml`（带注释示例已建）写 `[apps."网易云音乐"]`（TOML 裸键只认 ASCII，中文名要加引号）`exe = "C:/…/cloudmusic.exe"`、`close = true`、`aliases = ["网易云"]`；同名覆盖内置；坏配置静默回退内置表；说「打开网易云」就命中。`python fast_cmd.py "打开记事本"` 可只匹配不执行自检。
- **开关/配置**：`--fast-cmd on|off`（默认 **on**）+ `bridge.toml: fast_cmd = "on"`；横幅 `[快路径] 开：…` / `[快路径] 已关闭（--fast-cmd off）`；`[配置]` 行含 `fast_cmd=`。
- **依赖**：`hassil`（3.13.1，纯 Python，带 PyYAML + unicode-rbnf）与 `pycaw`（音量，带 comtypes/psutil）只装在项目 venv312；hassil 缺失 → `match` 恒 None（等价关闭不崩），音量接口不可用 → 动作失败回退 planner。
- **实测（本机 2026-12-21 真机冒烟）**：`打开记事本` 快路径 45ms、`音量调到10` 85ms（0.05→0.10，测完已恢复原值/原静音）、`关闭记事本` 130ms、`截图` 173ms（PNG 451KB 落盘）；对照 v0.21.0 时代同一句执行段 5.6 / 8.1 / 11.1 秒。锁屏/显示桌面为避免打断会话只走假后端单测。
- `test_fast_cmd.py` **102/102**（识别：内置/别名/自定义 toml/音量槽位/中文数词/百分之/语气词/空格容错；护栏：多步/指代/过长/光杆动词/光应用名；动作假后端：Popen/taskkill/128/音量步进夹紧/静音/锁屏/Win+D/截图命名防覆盖；失败抛错；配置优先级/非法回退/`--fast-cmd` 参数/bridge.toml/横幅两态；`Bridge._run_task` 端到端：命中不调 execute、记 `last_actions`/trace、动作失败回退、`off`/`dry-run`/`fake-busy` 跳过、match 异常回退、真实 match 全链路；CLI 自检）

### 记忆写入蒸馏：先蒸馏再记忆（v0.20.0，`mem_distill.py` + `--mem-distill on`）

以前每个任务完成都照抄一条 L3 进座舱库（流水账冲淡召回与预算）；现在对齐业界「写入前先蒸馏」：

```text
任务完成 → [记忆] 已入蒸馏队列（待蒸馏 3 条；不直接落库，满 8 条或会话结束自动蒸馏）
满 8 条 / 会话结束 → LLM 蒸馏 → 去重 → 写 L1 偏好 / L2 场景技能（一次性操作丢弃，≤5 条）+ 1 条滚动压缩 L3「语音会话摘要」
```

```bash
python mem_distill.py status            # 队列待蒸馏条数 / 旧逐任务 L3 流水条数
python mem_distill.py list              # 看队列里有哪些经历
python mem_distill.py dry-run           # 只调模型出候选（不写库、不消耗队列）
python mem_distill.py apply             # 蒸馏入座舱库（成功才清已处理前缀）
python mem_distill.py prune-l3          # 旧逐任务 L3 流水清理计划（dry-run）
python mem_distill.py prune-l3 --apply  # 先全量备份 store → 软删旧流水 → rebuild
```

- **写入节流**：`cabin_memory.record_task` 只追加进本地 JSONL 队列（`~/.freefall-bridge/distill_queue.jsonl`，最多滚动保留 200 条），不调 LLM 不写库；满 `distill_batch`（默认 8）条或会话结束自动蒸馏
- **蒸馏产出**：LLM 输出候选（`semantic` 偏好 / `procedural` 场景技能，一次性操作丢弃，最多 5 条）→ 与库内既有摘要做字符二元组 Jaccard 去重（≥0.55 视为重复跳过）→ 写 LMR（author=distill），另写 1 条 L3「语音会话摘要」（N 次任务、成功 M、任务名列表）
- **失败不丢**：模型/解析失败队列保留原样等下次；`apply` 成功才清已处理前缀
- **旧流水清理**：`prune-l3 --apply` 先把整个 store 备份到 `<data-dir>/prune-backup-<时间戳>/`，再逐条 soft-delete 旧 `author=voice-bridge` 流水并 rebuild；本机真实座舱库已执行（38 条旧流水 + 1 条测试条目清理，备份在 `data-cabin/prune-backup-20261221-204449/`）
- **开关**：`--mem-distill on|off`（默认 **on**）、`--distill-batch`、`--distill-queue` + `bridge.toml` 同名键；`off` = 任务经历不落长期库（显式「记住…」L1 口述写入不受影响）
- **附带修复**：同秒两次「记住」因 `pref-{秒}` 重名互相覆盖 → 改毫秒时间戳 + 重名重试
- `test_memory_distill.py` **59/59**（队列/解析/去重/distill 失败保留/去重跳过/前缀保留/旧流水清理/桥接线/CLI，全部临时库+假 LLM）；`test_memory_policy.py` 42/42、`test_text_mode.py` 25/25

### 语音会话工作记忆（v0.10.0，指代上下文）

车机记忆的灵魂：说完「打开计算器窗口」，再说「把它再放大一点」「换一个」「刚才那个」「关掉它」，现在 planner 能接得住了：

- 进程内保留最近 **5 轮**（可调 1~12）「用户话语 + 成功/失败 + 耗时 + 动作摘要（执行器 `cmd` 行，最多 3 条）」，每轮 **300 秒** TTL，注入段 **≤600B**；**仅本机内存、不落盘、不跨重启**
- 执行前按 `[会话上下文]` → `[相关记忆]`（LMR 命中时）→ `[本次任务]` 拼接；`[会话上下文]` 最新一轮在前（上一句/再上一句/更早），带相对时间与成败、动作摘要
- 与长期记忆独立：`--mem off` 关 LMR 时短期上下文照常；`--workmem off` 单独关；`--workmem-turns N`、`--workmem-ttl 秒` 可调，也可写 `bridge.toml` 的 `workmem` / `workmem_turns` / `workmem_ttl_sec`
- 文字座舱演示：`--text -` 逐行输入「打开计算器窗口」→「把它再放大一点」，第二句会打印 `[工作记忆] 携带 1 轮会话上下文（上一句：打开计算器窗口）`
- 执行器动作摘要为可选契约（`bridge.last_actions`，能力 `actions.digest`）；换执行器不提供时只记文本

### 文字输入模式（v0.9.0，打字=说话）

语音链路本质是「语音 → 文字」，闸门、座舱记忆、执行器本来就只吃文字。不想开麦或调记忆时可直接打字：

```bash
python voice_bridge.py --text "电脑，打开记事本"   # 单句/多行直接当一句「说的话」，跑完退出
python voice_bridge.py --text -                    # 交互式文字座舱：逐行输入，空行退出（提示符 你> ）
```

完全跳过麦克风/KWS/VAD/实时转写/声纹，走与语音相同的 `on_sentence`：唤醒门/跟进窗口 → 口述「记住…」写座舱 L1 → 召回注入 → 执行器 → 自动落档 L3。`--wake`/`--mem`/`--dry-run`/`--fake-busy`/`--executor` 照常生效；文字模式不强制 `TOKEN_PLAN_API_KEY`（口述记住/召回可无 key，真执行时由执行器使用）。

### 本地 KWS 唤醒门（唤醒词音频不出本地）

默认开启：唤醒词在本地音频层检测（`kws_gate.py`，sherpa-onnx KeywordSpotter，中文拼音单元），没喊唤醒词的闲聊/电视声/旁人说话直接本地拦截，ASR 零消耗；命中后连同 2 秒预滚（含唤醒词本身）一起上云，文本唤醒门照常二次判定。换唤醒词沿用 `wake`（`bridge.toml` 或 `--wake`），任意中文词自动转拼音（`pypinyin`），拆不出的词退回文本门。

```bash
python get_kws_model.py   # 首次：下载模型（约 32MB → models/，已 gitignore）
pip install sherpa-onnx pypinyin   # 装进 .venv312
```

降级：`--kws off`（或 `bridge.toml` 写 `kws = "off"`）退回纯文本唤醒门；模型/依赖缺失自动降级并打印提示，不阻断启动。收尾 `[KWS统计]` 单列本地拦截时长（与 VAD 拦截分开计）。

### 配置化（bridge.toml）

与 `voice_bridge.py` 同目录的 `bridge.toml` 持久化闸门参数（改完存盘下次启动生效）：

```toml
wake = ["电脑", "小助手"]   # 唤醒词表：任一词句首命中即唤醒；[] 关闭唤醒门
followup_sec = 25          # 跟进窗口
wake_join_sec = 10         # 唤醒词挂起拼接窗口
vad_thr = 0.010            # VAD 静音阈值
kws = "on"                 # 本地 KWS 唤醒门（off=退回纯文本唤醒门）
kws_thr = 0.25             # KWS 命中阈值（越大越严）
roi = "on"                 # ROI 裁剪送视觉（off=每轮全屏）
asr = "dashscope"          # 输入层 ASR 通道：dashscope（云端实时）| local（本地 SenseVoice 离线，无 key）
realtime_model = "qwen-audio-3.0-realtime-plus"  # 云端实时模型名
stt_model = "fun-asr"      # 云端转写模型名
planner_model = "qwen3.8-flash"                   # 规划模型（接新 AI 只改这里）
planner_base_url = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
planner_key_env = "TOKEN_PLAN_API_KEY"            # 规划模型 key 所在环境变量名
# asr_model = "C:\\...\\sensevoice"               # 本地模型目录（留空自动找）
# skydive_cmd = ["skydive", "run", "--text", "{text}"]  # skydive 升级适配器命令模板
harness = "on"             # Harness 编排打点（off=不打印 [编排]/[编排汇总]，不写 trace）
announce = "console"       # 播报出口（console=打印 [播报] … | tts=真说出口+打印 | off=静默）
tts_provider = "auto"      # TTS 提供方：auto=edge 在线→sapi 离线降级 | edge | sapi
# tts_voice = "云希"        # 音色（v0.26.0：可写中文名/别名/id，16 个内置音色见 --list-voices；如 云希 / 晓晓 / 慧慧 / Zira / zh-CN-YunxiNeural）
# tts_rate = "+0%"         # 语速（如 "+10%" / "-5%"）
tts_stream = "on"          # 流式播报：分句逐句合成，首句先出声、边播边合成下一句（off=整段合成后一次播放）
mouth = "auto"             # 嘴巴（v0.25.0）：任务结果由 LLM 流式生成口语回应再播报；auto=非快路径任务 | on=所有任务结果 | off=固定文案
tts_interrupt = "on"       # 播报热停：播报中喊「停/别说了/闭嘴」立刻掐播报（off=播报期全静音）
barge_in = "on"            # 播报抢话：播报中说出新指令→掐播报并转执行（off=只保留热停）
mailbox = "on"             # 指令邮箱：执行中说的话排队接力 / 改口中止 / 「停」清空（off=旧过滤）
mailbox_max = 5            # 邮箱最多排几条（1~20）
voiceprint = "off"         # 声纹门（v0.23.0）：on=开 | off=关（仓库默认调试期关；--vp 可显式开）；注册 python vp_gate.py enroll-multi
fast_cmd = "on"            # 短指令快路径（v0.22.0）：开/关应用、音量/静音、锁屏、显示桌面、截图 5 类短句 HassIL 模板命中本地直办（off=全部走原执行器/planner）
mem_distill = "on"         # 记忆写入蒸馏：任务经历入队，满批或会话结束蒸馏入 L1/L2 + 摘要 L3（off=不落库）
distill_batch = 8          # 满几条经历蒸馏一次（1~50）
# distill_queue = ""       # 蒸馏队列 JSONL 路径（留空默认 ~/.freefall-bridge/distill_queue.jsonl）
# trace_file = "logs/traces.jsonl"  # 编排 trace JSONL（留空：开日志写 <log-dir>/traces.jsonl）
# stop_words = [...]       # 可选：覆盖内置停止词表
```

优先级：**命令行参数 > bridge.toml > 内置默认**；无文件时行为与默认完全一致。启动日志 `[配置]` 行显示生效值。

### ROI 裁剪送视觉（长任务省 vision token）

planner 一旦用 `inspect X Y W H` 放大某块区域，下一轮起截图只裁这块区域送模型（与全屏同像素密度、长边封顶 1280 不放大），并附一张 320 宽全屏缩略图仅作定位；ROI 内还能继续 `inspect` 嵌套放大；连续 2 轮未命中（无动作 / 重复动作被跳过 / 回复说找不到）自动回退全屏；inspect 区域占全屏 > 60% 或过小不启用。实测图像 token 降 66%（600x400+缩略图：≈882→298），ROI 内嵌套 300x200 降 84%，5 轮任务总输入降 14.6%，成功率不变。

实现为 `roi_hook/`（`sitecustomize.py` 运行时注入 freefall 子进程，**不改上游源码**）；`--roi off` 或 `bridge.toml roi = "off"` 关闭（关闭时 `[ROI] mode=off` 仍打印用量基线）；`python probe_roi_tokens.py` 可复测图像 token。

### 声纹门（只听主人的；v0.23.0 多条件重注册 + 灰区 + 开关；v0.24.0 AS-Norm 归一化）

本地说话人识别（resemblyzer d-vector，纯 CPU）：非主人的指令在执行前被丢弃。**默认关**（仓库 `bridge.toml` 里 `voiceprint = "off"`，调试期先不开，不加载档案不预热模型）；要用时启动加 `--vp` 或把配置改 `"on"`。

**多条件重注册（推荐）**——按「轻声 / 正常 / 大声」各录 3 句，覆盖音量与距离变化（Lombard 效应），最多约 1 分钟：

```bash
python vp_gate.py enroll-multi                 # soft/normal/loud 各 3 句 → 4 模板（3 条件均值 + 全局均值）
python vp_gate.py enroll-multi --non-owner 3   # 可选：再录 3 段旁人/电视/旁白样本 → 个体校准阈值
python vp_gate.py recalibrate --wavs voiceprint_enroll/multi  # v0.24.0：用已存 wav + 多来源 TTS 旁白重算 AS-Norm（免重录）
python vp_gate.py check                        # 查看模板数/条件/三区间阈值/校准信息
python vp_gate.py test x.wav                   # 测一段音频（16k mono wav）的分数
```

语料提示：`soft` 贴近麦克风轻声说、`normal` 平时距离音量、`loud` 稍远（约 1 米）抬高音量；每句 1.5~4s 任意话（「今天天气不错」「打开记事本」），说完停 0.9s 自动进下一句；太短/没声/处理失败会提示重来；`--save-wavs DIR` 可把每句另存 wav 复核（默认不落盘）；重录前旧档自动备份为 `voiceprint.bak.npz`，新档原子写入。

**AS-Norm 归一化评分（v0.24.0，`add-voiceprint-asnorm`）**：压力测试发现纯余弦挡不住中文男声 TTS（Yunyang 0.759 / Yunjian 0.726 越过主人 LOO 0.752 会被判「主人」）。当非主人 cohort ≥10 段（`recalibrate` 自动用 **13 种 edge 中文声线 × 2 句 + SAPI 慧慧 × 3 句**，失败声线自动跳过）时，改用模板侧 AS-Norm：

- `z = max_k (cos_k − μ_k)/σ_k`（μ/σ = cohort 对第 k 个模板的余弦均值/标准差；主人 LOO 每折重建模板重算 μ/σ，非主人留一剔除自身防乐观）
- 三态语义不变，阈值在 z 域：`拦截 < threshold | 灰区放行 | 主人 ≥ gray_hi`；默认 `3.2~3.6`（灰区 0.4），校准用 安全余量 0.15 / 可分门槛 0.35 / 夹紧 `[2,8]` / 灰区上界 ≤10
- 档案 v3（`as_mu/as_sd` 可选落盘）；旧 v1/v2 档无该字段 → 完全走余弦旧路径零变化；`enroll-multi --non-owner ≥10` 也自动切 AS-Norm 落 v3
- 日志/trace 标 `z=`（余弦档仍 `sim=`）；`--vp-thr` 在 z 档忽略并提示（z 阈值由 cohort 校准）
- 真机实测（29 段 TTS 旁白 cohort）：主人 LOO z `3.607~9.180`、旁白 LOO z `-1.478~2.884`（最高 Yunyang）、阈值 `z=3.177~3.406` → **29 段旁白 29 拦截 / 0 灰区 / 0 误判主人**，主人 wav 复核均「主人」；`test_voiceprint_multi.py` 147/147

**三态判定（`sim = max(各模板余弦)`；v3 档 `sim` 换成 z 分）**：

| 分数 | 结果 |
|---|---|
| `sim < threshold` | 硬拦：非主人 → 指令丢弃并计数 |
| `threshold <= sim < gray_hi` | 灰区：**放行 + 标注 `[声纹] 灰区放行(...)` + `vp_stat.gray` 计数**（偏主人取舍：宁多听不锁死） |
| `sim >= gray_hi` | 主人 |

**真正判定线是 `gray_hi`**，`threshold` 只是硬拦下界；会话结束 `[声纹统计]` 有灰区次数时追加「灰区放行 G 次」；trace 声纹段 note 标 `灰区放行 sim=…`。

**阈值怎么来**：`enroll-multi` 自动校准——主人 9 句做留一（每折去掉该句后重建全部模板，与运行期同口径打分），取最低分 `self_min`；非主人样本取对模板集的最大分 `other_max`。默认 `0.62~0.68`（灰区 0.06）；有非主人样本且可分（`gap = self_min - other_max >= 0.10`）时：
`base = other_max + 0.03`（小样本安全余量），`threshold = base + 0.25*(self_min-base)` 夹在 `0.55~0.92`，`gray_hi = base + 0.65*(self_min-base)`（≥ threshold+0.02，≤0.95）；gap < 0.10 或夹紧后阈值越过主人分数则回退默认并告警，不崩。
默认值来自单模板经验，多模板 `max` 会略抬分：真机验收要求 **TTS/电视旁白对 4 模板 max 必须 < threshold**，不达标就加录 `--non-owner 3` 校准或收紧默认值。

**开关**：`bridge.toml voiceprint = "on"` 或 `--vp` 开启（CLI 显式 > toml > 默认 on）；`--no-vp` / `"off"` 关闭；`--vp-thr X` 临时把 `threshold` 与 `gray_hi` 同时设为 X（即无灰区，兼容旧语义；**仅余弦档生效**，v3 z 档忽略并提示）。注册后 `VOICE-LIVE.bat` 仍按配置（仓库默认关）；未注册/音频短于 0.8s/模型异常时自动放行，不会把主人锁在外面。旧 `python vp_gate.py enroll`（5 句单模板）与 v1/v2 旧档继续兼容。

**不在本期**：其它分数归一化（Z/T/S-norm）、换更强嵌入器（ECAPA-TDNN/CAM++）、防重放/合成语音检测、灰区二次验证；AS-Norm 的 cohort 为干净 TTS 合成声，现场扬声器+混响下的 z 分布仍建议 `--vp` 实测观察后再长期开启。

## 需求管理

- `openspec/` — 规格 baseline（specs/）+ 变更提案（changes/），OpenSpec CLI 工作流
- `CHANGELOG.md` — 用户可见的变更记录（Keep a Changelog）

## Roadmap

需求以 OpenSpec 提案管理，实时进度见 [STATUS.md](STATUS.md)：

- [x] `add-immediate-stop-brake` — 停止词即时刹车两层判定：正则快路（400ms 缓冲）+ 语义慢路（{STOP|CONTINUE}）✅ v0.2.0（2026-12-21 真麦实测：执行中说「停止」立即终止）
- [x] `add-voiceprint-gate` — 本地声纹门（resemblyzer）：区分说话人，只听主人的 ✅ v0.3.0（2026-12-21 真麦注册 + 实测通过）
- [x] `multi-wake-config` — 多唤醒词 + bridge.toml 配置化 ✅ v0.4.0
- [x] `add-local-kws-wake` — 本地关键词唤醒（sherpa-onnx KWS，唤醒词音频不出本地）✅ v0.5.0（2026-12-21 真麦实测：喊「电脑」本地命中）
- [x] `add-roi-crop-vision` — inspect ROI 裁剪省 vision token（实测图像 token -66.2%）✅ v0.6.0
- [x] `add-test-run-logs` — 测试过程日志留存：每次会话自动落盘完整决策链 ✅ v0.2.0
- [x] 座舱管家记忆（v0.7.0，memory-source-policy）：座舱库自包含（管家层 L1~L3 + 背景底库 L4：个人库 741 条不蒸馏副本已迁入，两库分开维护不互通）+ 声纹身份过滤 + 预算/标签/意图控制，`--mem auto`（默认）
- [x] 执行器插拔契约（v0.8.0，decouple-executor-port）：`executors.py` 钩子，默认 freefall，可换升级适配器
- [x] 文字输入模式（v0.9.0，add-text-input-mode）：`--text "…"` / `--text -` 打字=说话，记忆开发零音频依赖
- [x] 语音会话工作记忆（v0.10.0，add-session-working-memory）：进程内最近 5 轮任务+成败+动作摘要，接住「再大一点/换一个/刚才那个」
- [x] 输入层细分 + 新 AI 接入（v0.11.0，split-input-layer）：`AsrChannel` 契约、dashscope 云端 / local SenseVoice 本地通道、planner 模型/网关可配置
- [x] skydive 升级适配器（v0.12.0，add-skydive-executor-adapter）：`SkydiveExecutor` 命令模板可配、JSONL 事件/动作摘要、缺失安全降级 127
- [x] 发动机档位（v0.30.0，add-engine-profiles）：`--engine freefall|freefall-max|skydive` / `--list-engines` 自检 / `bridge.toml [engines.名字]` 自定义；CLI > 档位 > toml > 默认；`test_engine_profiles.py` 29/29
- [x] 流式看屏执行器 pulse（v0.31.0，add-pulse-sense）：`--executor pulse` 后台抓帧 + 变化门控（64×40 灰度格计数，默认阈值 1 格）+ `pulse_prompt` JSON 动作循环 + `PulseActuator` ctypes 键鼠/剪贴板/DPI 感知；`--pulse-fps` / `--pulse-change-thr` / `--pulse-max-turns`；`test_pulse_sense.py` 103/103
- [x] 本地人脸身份 + 主动行为（v0.35.0，add-face-identity）：`face_id.py` SFace ONNX（onnxruntime，本地 128 维特征，`face_model.npz` 原子写+备份）+ `eyes.py enroll-face`；`eyes_watch` 身份事件 owner_arrive/stranger_arrive/owner_present + `AmbientContext.identity_now/is_stranger`；`--greet on` 主人回来播报（10s 去抖）、陌生人在场记忆 guest 零注入不写画像/偏好/L3、`--lock-on-away SEC` 离开锁屏（可取消）；无模型降级仅在场检测；`test_face_identity.py` 80/80
- [x] 主人画像常驻槽（v0.34.0，add-owner-profile-slot）：`cabin_memory.py` L0 `owner_profile.md`（原子写 ≤600B）+ `profile_text` `[主人]` 段每轮必带（独立 200B，`--mem off`/guest 不注入）+ 口述「记住我叫…/以后叫我…/我习惯…/我喜欢…/我不吃…/我对…过敏」写画像不执行不落 L3 + CLI `profile show|edit|set`；`test_owner_profile.py` 53/53
- [x] 对话与动手一条流（v0.32.0，add-chat-act-stream）：实时对话 `desktop_task` 异步回执「收到，我开始做了」+ 后台执行 + `[任务进展]/[任务完成]/[任务失败]` 旁白口语播报（忙时排队）+ AEC 插话取消任务不再播报；`--chat-tasks async|sync`（默认 async）；`test_realtime_chat.py` 165/165
- [x] 执行中真改口·续做（v0.33.0，add-midtask-redirect）：`command_mailbox.amend` 拼「原任务+改口+当前屏幕状态继续」；`Bridge.last_task_text`/`_redirect_count`，刹停旧任务后续做、trace `改口续做`、`[改口] 承接` 日志；连续改口 >3 次降级普通排队；`test_mailbox_redirect.py` 29/29
- [ ] 对标 SkyDive 追赶路线（2026-12-23 立项，按 P0→P1→P2 执行）：P0-0 engine-profiles ✅ · P0-1 pulse-sense ✅ · P0-2 chat-act-stream ✅ · P0-3 midtask-redirect ✅；P1-1 owner-profile-slot 画像槽 ✅ · P1-2 face-identity 人脸身份 ✅ · P1-3 memory-auto-sync 自动同步 ✅；P2-1 `add-desktop-shell` 桌面壳 ✅ · P2-2 `add-confirm-gate` 确认闸 ✅ · P2-3 `add-bench-suite` 基准评测 ✅（路线 10/10 全部交付归档）；S1 加速 `add-smart-wait-speedup` 智能等待 + 截图减负 ✅；S2 隐私边界 `add-screen-privacy` 截图脱敏 ✅；S3 产品化 `add-doctor-check` 环境体检 doctor ✅
- [x] Harness 编排优化（v0.13.0，add-harness-orchestration）：分段打点（耳朵→闸门→声纹→记忆→执行→播报→落档）、`[编排]`/`[编排汇总]`、JSONL trace、可插拔播报出口、`eval_harness.py` 离线评测
- [x] 播报接真实 TTS（v0.14.0，add-tts-announcer）：`tts_providers.py` 提供方契约（edge 在线 / sapi 离线自动降级 + 缓存 + 失败兜底）、`--announce tts`、播报期间耳朵静音防回声、`register_announcer` 可插拔出口
- [x] 播报热停（v0.15.0，add-tts-hotstop）：播报中半开耳朵、短句停词立刻掐播报（分块播放 + stop 事件 ~0.1-0.25s）、回声排除、吞句窗、`--tts-interrupt on|off`
- [x] 播报抢话（v0.16.0，add-voice-barge-in）：播报中说出非停词新指令 → 剥播报回声 → 掐播报并转执行（`echo_residual` + `--barge-in on|off`）；尾巴期接续 / delta 静默兜底 / 抢话轮次声纹跳过
- [x] 座舱↔个人记忆显式搬运（v0.17.0，add-memory-carry）：`mem_carry.py`（`status` / `personal-to-cabin` / `cabin-to-personal`），默认 dry-run、`--apply` 前备份后 rebuild、`--since/--type/--keyword` 筛选、冲突保守不覆盖、`--json` 为将来定时/实时同步留口
- [x] 眼睛：摄像头看人 / 看页面（v0.18.0，add-eyes-ambient-vision）：`eyes.py`（`check`/`look`、本地 Haar 人脸在场检测、摄像头帧+屏幕帧多模态问答、降级）、触发词、`--eyes on` 语音入口（不污染记忆）、`--eyes-camera`
- [x] 眼睛二期：持续在场状态机 + 环境画面注入（v0.19.0，add-eyes-presence-watch）：`eyes_watch.py`（`PresenceMachine` away↔present / `PresenceWatcher` 后台本地采样 / `AmbientContext` `[当前环境]` ≤400 字 / `watch_cli`）、`eyes.py watch`、`--watch`/`--watch-interval`/`--watch-leave-sec`/`--watch-arrive-frames`/`--eyes-context`、`[当前环境]` 注入 planner（不改记忆入参）
- [x] 指令邮箱（v0.20.0，add-command-mailbox）：`command_mailbox.py`（Queue 排队 / Steer 改口 / Cancel 清空）+ `_mailbox_accept` / `_kick_mailbox` 接线、`--mailbox on|off`、`--mailbox-max`、接力轮声纹跳过、停止清空
- [x] 记忆写入蒸馏（v0.20.0，add-memory-distill）：`mem_distill.py`（JSONL 队列 → 满批/会话结束 LLM 蒸馏 L1/L2 + 1 条 L3 摘要 → 去重写 LMR）、`prune-l3` 旧流水备份后软删、`--mem-distill`/`--distill-batch`/`--distill-queue`
- [x] 流式播报（v0.21.0，add-streaming-tts）：`stream_tts.py` 分句器（借 LiveKit `_basic_sent.py` 规则：缩写/域名/小数点保护、短句合并、超长弱标点切块、括号保护）+ `TtsAnnouncer` 后台逐句合成预取、主线程边收边播、热停立刻掐断、句级缓存、`--tts-stream on|off`；`command_mailbox` 改口判定换 voice-ctl 规则
- [x] 短指令快路径（v0.22.0，add-fast-command-path）：`fast_cmd.py`（借 Home Assistant HassIL 句子模板整句识别：开/关应用、音量/静音、锁屏、显示桌面、截图 5 类本地动作；护栏拦多步/指代/过长；`fast_commands.toml` 自定义应用）+ `voice_bridge` hand 段分流（命中毫秒级直办不调 planner/不起 freefall 子进程；失败/未命中回退执行器；`--fast-cmd on|off` 默认 on）
- [x] 声纹多条件重注册 + 灰区 + 开关（v0.23.0，add-voiceprint-re-enroll）：`vp_gate.py` 档案 v2（soft/normal/loud 条件模板 + global 均值模板取最大余弦；v1 兼容；原子写）、`calibrate` LOO 同口径 + `_thresholds`（安全余量 0.03/可分门槛 0.10/夹紧 0.55~0.92/越界回退）、三态「硬拦 | 灰区放行并标注计数 | 主人」、`enroll-multi` 3 条件×3 句 + `--non-owner` 校准 + 自适应底噪录制 + 备份 + `--save-wavs`；开关 `bridge.toml voiceprint="off"` 调试期默认关（`--vp` 显式开 > toml > 默认 on）+ 灰区统计 `vp_stat.gray`
- [x] 声纹 AS-Norm 归一化 + 多来源旁白重校准（v0.24.0，add-voiceprint-asnorm）：`_cohort_stats/_score_z/_thresholds_z/_calibrate_asnorm`（z=max(cos−μ)/σ；主人 LOO 同口径、非主人留一去自身；z 域三态默认 3.2~3.6）、v3 档案 `as_mu/as_sd` 可选落盘（旧 v1/v2 零变化）、`check/describe/check 子命令` z 档展示、`build_tts_cohort`（13 edge 中文声线×2 句 + SAPI 慧慧×3 句）、`recalibrate --wavs`（已存 wav 免重录重算、保留注册时间、备份旧档）、`voice_bridge` z 标注 + `--vp-thr` z 档忽略提示；真机 29 段旁白 29 拦截 0 误判（阈值 z=3.177~3.406），`test_voiceprint_multi` 147/147 + 全量回归过
- [x] 嘴巴：生成侧 token 流式口语播报（v0.25.0，add-mouth-token-stream）：`mouth.py`（人设+任务 JSON → SSE token 增量 → `split_deltas` 即到即切句）+ `TtsAnnouncer.say_stream`（共用 `_speak_iter` 后台合成预取边收边播、`on_partial` 刷新回声文本、热停/抢话照旧、异常/空返回空串）+ `--mouth auto|on|off`（默认 auto：非快路径任务生成，快路径/占位保持固定文案；失败回退固定文案；横幅 `[嘴巴]`）
- [x] 音色目录：中文名选声音 + 试听页（v0.26.0，add-tts-voice-catalog）：`tts_voices.py` 16 个内置音色（edge 14 中文：普通话 6/东北/陕西/粤语 3/台湾国语 3；sapi 2：慧慧/Zira）+ `resolve_voice`（中文名/别名/口语后缀/id 不区分大小写，未知原样透传）+ `voice_label`；`tts_providers.py` 合成前解析 + `--list-voices`/`--preview 音色`；`harness` 解析与 `describe` 标签；`voice_audition.py` 生成 `voice_samples/index.html` 16 卡试听页（audio + 复制命令/配置，失败不中断）
- [x] 人机同说区分 / 防自循环回声防火墙（v0.27.0，add-echo-guard）：`echo_guard.py` 拼音级比对三态 echo/mixed/human（连续 ≥2 音节匹配块、双覆盖闸防误剥、数字刻度残余判 echo、`EchoGuard` 账本流式更新 + TTL 6s + 最多 6 句）+ `voice_bridge` 播后过滤（`[回声拦截]` drop / `[双讲]` replace / pass，唤醒词豁免）+ 双讲抢话只取人话 + 热停不误触发 + `_announce` 记账
- [x] 原生实时语音对话（v0.28.0，add-realtime-chat）：`realtime_chat.py`（`RealtimeChat` WS 会话 + `EchoGate` 半双工防回声 + `PcmSpeaker` 24k 流式播放 + `RealtimeChatHost`）+ `voice_bridge.py --chat realtime`（模型/音色/静音参数、`--wav` 离线回放）+ `desktop_task` 工具交现有任务链（记忆/快路径/规划/执行/落档）；`test_realtime_chat.py` 103/103；真机两轮中文多轮、打开画图工具链、真声模式均通过
- [x] 实时对话本地 AEC 全双工打断（v0.29.0，add-realtime-aec）：`echo_cancel.py`（RefRing 参考缓冲 + FFT互相关延迟估计 + 128ms NLMS + 双讲判定）、`realtime_chat.py`（`PcmSpeaker.on_ref` / `cancel_response` / `EchoGate.on_interrupted` / `RealtimeChatHost(aec=)` 停播+取消+放行+丢残留）、`voice_bridge.py --chat-aec`、`aec_bench.py` 真机台架；`test_echo_cancel.py` 29/29、`test_realtime_chat.py` 124/124
- [x] 记忆定期自动同步（v0.36.0，add-memory-auto-sync）：`mem_sync.py` 配置 `sync.toml`/`bridge.toml [sync]`（CLI 优先）；`once` 默认 off 只报告 + 审计，`add-only` 只写 add（update/outdated/conflict 永不自动）；`<sync_dir>/.lock` 与 `mem_carry.py --apply` 共用（死进程/过期可回收）；`audit.jsonl` 轮转 + `[!]` 提醒 + `notify_fn`；`run` 常驻循环、`install-task/uninstall-task`（schtasks）、`status` JSON；真实库只读冒烟零写入；`test_memory_auto_sync.py` 119/119

## License

MIT
