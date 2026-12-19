# 项目进度看板（STATUS）

> 实时状态速览。细看单个需求：`openspec change show <名称>`；交互式面板：`openspec view`；命令行清单：`openspec list`。
> 规则：需求一律走 openspec change 提案 → 任务清单（tasks.md 勾选即进度）→ 完成后 `openspec archive` 归档 → CHANGELOG 记一条。

## ✅ 已交付（v0.1.0，2026-12-18）

| 能力规格 | 内容 | 状态 |
|---|---|---|
| `voice-gate` | 唤醒门（句首匹配+挂起拼接10s）、跟进窗口25s、停止词重复压缩、执行中过滤 | ✅ 已交付 |
| `audio-ingestion` | 本地能量 VAD（省 60-80% 音频量）、流式触发状态机（delta 拼接+静默兜底）、实时 WS 转写 | ✅ 已交付 |
| `task-execution` | qwen3.8-flash 规划、max-turns 8 兜底、逐行流式展示、自主结束循环 | ✅ 已交付 |
| `memory-bridge` | LMR 本地语义记忆接口（召回注入+落档），**默认关闭**（`--mem` 开启） | ✅ 已交付 |
| `capture-config` | 截图档位 1280x800（freefall.toml 钉住，JPEG q70，fps 4） | ✅ 已交付 |

## 📋 待办需求（进度实时更新）

| # | 提案 | 一句话 | 规格域 | 依赖/前置 | 进度 |
|---|---|---|---|---|---|
| 1 | `add-immediate-stop-brake` | 停止词即时刹车两层判定：正则快路（400ms 缓冲）+ 语义慢路（{STOP\|CONTINUE}），**已实现+离线端到端验证 ✅，真麦克风待日常复核** | voice-gate | — | 9/9 |
| 2 | `add-voiceprint-gate` | 本地声纹门：只听主人的，非主人指令丢弃。**已实现+离线双音色验证 ✅（分离度 0.32）；待用户 `python vp_gate.py enroll` 注册后真人复核** | voice-gate | — | 8/9（剩真人实测） |
| 3 | `multi-wake-config` | 多唤醒词 + bridge.toml 配置化。**已实现+验证 ✅（32/32 单测 + 端到端挂起拼接 + 回归 PASS），附带修流式 delta 抖动抢跑 bug** | voice-gate | — | 8/8 |
| 4 | `add-local-kws-wake` | 本地 KWS 唤醒（sherpa-onnx 拼音关键词）：唤醒词音频不出本地，未命中全拦。**已实现+离线验证 ✅（30min 负样本误唤醒 0、本地拦截 100%、6 场景端到端 + 30/30 单测）；待真麦克风日常复核** | audio-ingestion | — | 7/7 |
| 5 | `add-roi-crop-vision` | inspect ROI 裁剪省 vision token（虚拟子显示区域 + 320 缩略图 + 2 轮未命中回退）。**已实现+实测 ✅（图像 token -66.2%，5 轮总输入 -14.6%，成功率不变，默认开；21/21 单测）** | task-execution | — | 5/5 |
| 6 | `add-test-run-logs` | 测试过程日志留存：每次会话自动落盘完整决策链，**已实现+验证 ✅**（tee 双写、留 100 个、--no-log 可关） | run-logging | — | 5/5 |

> #1~#6 全部实现完成，待 #1/#4 真麦克风日常复核、#2 真人注册声纹后一起走 `openspec archive` 归档。剩余：`memory-source-policy`（挂起，等用户拍板记忆注入口径）。

## ⏸️ 挂起（等用户决策）

| 事项 | 卡在哪 |
|---|---|
| `memory-source-policy`（记忆来源区分与开放） | 需用户拍板注入口径：对话记忆 vs 工具背景记忆各注入什么、预算多少。确认后才能把 memory-bridge 默认打开 |

## 常用命令

```bash
openspec list                 # 活跃提案清单
openspec view                 # 交互式面板
openspec change show add-voiceprint-gate   # 看单个提案
openspec validate --all --strict           # 全量校验（提交前跑）
```

维护纪律：做需求先改 tasks.md 勾选 → 完成 `openspec archive <name>` → CHANGELOG 加条目 → 本看板同步 → push。
