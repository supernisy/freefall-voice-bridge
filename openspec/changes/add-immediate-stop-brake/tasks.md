# 任务清单：add-immediate-stop-brake

## 1. 层 1 正则即时（快路）
- [x] 1.1 busy 时 delta 累积文本极短停止词（停/停止/stop，≤3 字）前缀检测 → 启动 400ms 缓冲窗口
- [x] 1.2 缓冲期内无新 delta 内容 → stop_task()：kill 子进程、清音频队列、清该句缓冲，窗口显示 `[即时刹车]`

## 2. 层 2 语义判定（慢路，仅歧义句）
- [x] 2.1 缓冲期内新内容到达 → 取消即时刹车，句末升级语义判定（仅对含停字但非精确停止词的句子）
- [x] 2.2 qwen3.8-flash 结构化输出 {STOP|CONTINUE}：STOP 刹车、CONTINUE 丢弃不执行；超时/解析失败回退精确匹配结果

## 3. 保底与统计
- [x] 3.1 `--no-stop-instant` 一键退回纯句末判定
- [x] 3.2 误刹次数、层 2 调用次数与判定结果统计进窗口与日志（`[刹车统计]` 汇总行）

## 4. 验证
- [x] 4.1 离线端到端（TTS 语料 + --fake-busy 假任务 + 分段接力喂入）：执行中喊「停」→ 刹车成功（VAD 配合时快路 0.4-0.9s，兜底静默路径 ~1.2s，对照现状 1-3s）；真麦克风待用户日常使用复核
- [x] 4.2 离线端到端：「停下来看看菜单」→ 快路候选被后续增量取消 → 层 2 判 STOP（执行中语义确为叫停）；「不要停下，继续打开记事本」→ 层 2 判 CONTINUE 丢弃不执行，未误刹
- [x] 4.3 WAV 回归（voice_sample.wav）路径不劣化（exit 0，转写/执行链路完整）

## 实现备注（2026-12-18）
- 关键架构修正：fire() 必须后台化（asyncio.create_task）——原内联 await 在任务执行期间堵死 recv 循环，delta 全部迟到，层 1 永远看不到执行中语音
- 真刹条件 = 缓冲到期 且（服务端 VAD speech_stopped 或再宽限 1.5s）——纯 delta 静默会被长句首字「停」误刹
- 修 gate() 单字吞没问题：停止词匹配必须在「太短」守卫之前，否则快路 fire 的单字「停」被吞
- speech_started/stopped 边界事件在 wav 模式也启用；completed 后的新 delta 视为新句
- 测试基建：--fake-busy 假任务占位、--wav 分段接力喂入（--wav2 等 busy 后再喂）、run_test.py runner、TTS 语料（edge-tts + soundfile 重采样 16k）
