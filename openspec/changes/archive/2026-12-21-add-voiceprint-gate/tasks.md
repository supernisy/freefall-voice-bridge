# 任务清单：add-voiceprint-gate

## 1. 依赖与注册流程
- [x] 1.1 `.venv312` 安装 resemblyzer，验证 CPU 推理可用（冷加载 3.7s 含 torch import；模型本体 0.02s）
  - 安装坑：torch wheel 250MB 阿里云直连会挂死（pip 静默卡 45 分钟）——用镜像索引页直链 + curl 续传；webrtcvad 无 py312 Windows wheel，改装 `webrtcvad-wheels` 预编译包 + resemblyzer `--no-deps`
- [x] 1.2 实现 `enroll` 注册子命令：引导录 5 句 → 生成 `voiceprint.npz`（存 `~/.freefall-bridge/`，不进仓库）
- [x] 1.3 注册时 `--non-owner N` 追加录"非本人"样本，取主人 min 与非主人 max 的中点自动校准阈值

## 2. 桥接层接入
- [x] 2.1 任务执行前（_run_task 入口）用说话期间旁路累积的整段音频跑声纹（与转写并行，零延迟），低于阈值丢弃并计数；**设计决策：只挡执行不挡转写**（推翻原"入队前判定省 ASR"方案——流式架构下需攒 1s 音频给每句加延迟，与体验优先冲突）
- [x] 2.2 窗口显示 `[声纹] 主人(sim=…)` / `[声纹] 非主人声音 → 丢弃`，收尾统计 `[声纹统计]`；`--no-vp` 一键关闭
- [x] 2.3 阈值存注册档案 `voiceprint.npz`，`--vp-thr` 临时覆盖
- [x] 降级链：未注册/音频太短(<0.8s)/模型异常 → 放行（宁可多听不锁死主人）；wav 模式自动跳过

## 3. 验证
- [x] 3.1 离线验证（test_voiceprint_offline.py，TTS 双音色）：主人注册内 0.93-0.95、主人新句 0.916 放行；旁人 0.49-0.595 全部拦截，分离度 0.32
- [x] 3.2 WAV 回归（voice_sample.wav）exit=0 路径无劣化
- [x] 3.3 真人实测：主人 `python vp_gate.py enroll` 注册（需真人在场）后日常使用验证
  - 2026-12-21 真麦通过：注册 5 句（句内相似度 0.743~0.929，阈值 0.62）→ 真麦指令「电脑，打开记事本」判主人 sim=0.719/0.801 放行（预热后 10~24ms）；合成旁白声线 0.49~0.643 拦截。实测中修：`cur_utt_ready` 按样本数判、`vp_check(audio, profile=…)` 关键字传参、启动预热、待执行阶段可取消；`test_voiceprint_gate.py` 25/25
