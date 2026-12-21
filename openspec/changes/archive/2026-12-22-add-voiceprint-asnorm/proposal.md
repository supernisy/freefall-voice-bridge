# add-voiceprint-asnorm — 声纹门 AS-Norm 归一化评分（v0.24.0）

## Why

v0.23.0 多条件重注册后做「不同来源旁白」压力测试：用桥自带 TTS 引擎合成 13 种 edge 中文声线
× 2 句 + SAPI 慧慧 × 3 句 = 29 段旁白打当前档案（余弦阈值 0.685~0.720）：

- **Yunyang 0.759、Yunjian 0.726 越过灰区上界 → 会被判「主人」放行**；Yunxi 0.688 落灰区放行；
- 纯余弦路线在数学上无解：主人 LOO 最低只有 0.752，低于 Yunyang 0.759；调高阈值锁死主人，
  原 `calibrate` 也因 `gap < 0.10` 回退默认 0.62（更松）。
- 语音空间中中文男声 TTS 与主人音色接近，单靠绝对余弦无法拉开；业界做法（AS-Norm / S-norm，
  Matejka INTERSPEECH 2017）是对每个模板用 impostor cohort 做归一化 `z=(cos-μ)/σ`。

## What Changes

1. **`vp_gate.py` AS-Norm 通道（v3 档案）**
   - `_cohort_stats` / `_score_z`：模板侧归一化（cohort 对每个模板的 cos 均值 μ / 标准差 σ，sd 下限 1e-6）；
   - `calibrate(embs_by, other_embs)`：`len(other_embs) >= AS_MIN_COHORT(10)` 时自动切 AS-Norm：
     主人 LOO 每折重建模板后重算该折 μ/σ；非主人留一（打分时把该段自己从 cohort 统计剔除，避免自抬均值偏乐观）；
     返回 `score_mode="asnorm"`、`as_mu/as_sd`、`templates/conditions/n_cohort`，阈值/灰区在 z 域；
   - `_thresholds_z`：z 域阈值（默认 3.2~3.6；安全余量 0.15、可分门槛 0.35、夹紧 [2,8] / 灰区上界 ≤10、灰区至少宽 0.08、越界回退默认）；
   - `save_profile(..., as_mu, as_sd, enrolled_at)` / `load_profile`：v3 字段可选落盘；旧 v1/v2 档不读 as_mu → 余弦行为与输出零变化；
   - `check()`：档案带 as_mu/as_sd 时按 z 判三态（阈值语义同三态：`<threshold` 拦 / `[threshold,gray_hi)` 灰区放行 / `≥gray_hi` 主人）；
   - `describe_profile` / `cmd_check` / `cmd_enroll_multi`：z 档显示 `阈值(z)`、`评分: AS-Norm 归一化`、LOO z 分数。
2. **`build_tts_cohort` + `recalibrate_from_wavs` + CLI `recalibrate`**
   - 用桥 `tts_providers` 合成 13 种 edge 中文声线 × 2 句 + SAPI 慧慧 × 3 句作 cohort；
   - `vp_gate.py recalibrate --wavs voiceprint_enroll/multi` 读已落盘主人 `{cond}-{i}.wav`（免重录）+
     多来源 TTS cohort 重算 AS-Norm，保留原 `enrolled_at`、覆盖前备份 `voiceprint.bak.npz`、写 v3 档。
3. **`voice_bridge.py` 展示适配**：v3 档日志/trace 标 `z=`（余弦档仍 `sim=`）；`--vp-thr` 在 z 档下忽略并提示
   （z 阈值由 cohort 校准，不适用余弦语义）。

## Impact

- 现有 v1/v2 档案与校验/回归零破坏（147/147 声纹测试、全部回归通过）；
- 真机数据重校准：主人 LOO z `3.607~9.180`，旁白 cohort LOO z `-1.478~2.884`（最高 Yunyang），
  阈值 `z=3.177~3.406`（灰区 0.229）；29 段旁白对最终档案 **29 拦截 / 0 灰区 / 0 误判主人**；主人 wav 复核均为「主人」。
- 已知边界：cohort 由 TTS 声线构成（干净合成音频），真人/现场混响下的 z 分布仍建议 `--vp` 实测观察；
  声纹开关仓库默认仍 off（调试期）。
