# tasks — add-voiceprint-asnorm

## 1. 核心算法（vp_gate.py）
- [x] 1.1 常量：AS_MIN_COHORT=10 / Z_DEFAULT_THR=3.2 / Z_GRAY_BAND=0.4 / Z_IMPOSTOR_MARGIN=0.15 / Z_MIN_GAP=0.35 / Z_THR 夹紧 [2,8] / Z_HI_MAX=10 / Z_HI_MIN_BAND=0.08 / Z_OWNER_GUARD=0.08
- [x] 1.2 `_cohort_stats` / `_score_z`（模板侧归一化 z=max_k(cos_k-μ_k)/σ_k，sd 下限 1e-6）
- [x] 1.3 `_thresholds_z`（z 域阈值策略 + 不可分/越界回退默认 3.2~3.6）
- [x] 1.4 `_calibrate_asnorm`（主人 LOO 每折重建模板重算 μ/σ；非主人留一剔除自身；返回 score_mode/as_mu/as_sd/templates/n_cohort）
- [x] 1.5 `calibrate` 入口：cohort≥10 自动切 AS-Norm，否则维持余弦旧路径

## 2. 档案与判定（vp_gate.py）
- [x] 2.1 `save_profile(..., as_mu, as_sd, enrolled_at)` 写 v3 可选字段（长度校验；sd 下限）；`load_profile` 读 as_mu/as_sd
- [x] 2.2 `check`：带 as_mu/as_sd 时按 z 三态判定；无 as_mu 完全走余弦（v1/v2 不变）
- [x] 2.3 `describe_profile` / `cmd_check`：z 档显示 `阈值(z)`、`[z 归一化分数]`、`评分: AS-Norm 归一化`

## 3. 重校准命令（vp_gate.py）
- [x] 3.1 `build_tts_cohort`：edge 13 中文声线×2 句 + SAPI 慧慧×3 句（失败静默跳过）
- [x] 3.2 `recalibrate_from_wavs`：读 `{cond}-{i}.wav` + cohort → AS-Norm → 保留 enrolled_at / 备份旧档 / 存 v3 / 打印 `RECALIBRATE_OK`
- [x] 3.3 CLI：子命令 `recalibrate --wavs DIR`；enroll-multi cohort≥10 时同样保存 v3（meta version 3 / score_mode / n_cohort）

## 4. 桥接适配（voice_bridge.py）
- [x] 4.1 `_vp_unit()`：v3 档日志/trace 标 `z=`，余弦档仍 `sim=`
- [x] 4.2 `--vp-thr` 在 v3 档忽略并打印提示（不覆盖 z 阈值）

## 5. 测试与验收
- [x] 5.1 `test_voiceprint_multi.py` 第 10 节：_thresholds_z（默认/不可分/公式/夹紧）× check z 档（端点/灰区/拦截/sd=0 防御）× v3 存读展示 × calibrate 自动切换/不可分回退/小 cohort 走余弦 × build_tts_cohort 空可用 × recalibrate_from_wavs（正常/坏输入/备份/保留注册时间）× Bridge z 标注
- [x] 5.2 全量回归：test_voiceprint_multi 147/147、vp_gate 31、offline、config 33、text 25、harness 89、fast_cmd 102、mailbox 70、executor 14、eval 4/4
- [x] 5.3 真机重校准 `vp_gate.py recalibrate --wavs voiceprint_enroll/multi`：self_min=3.607 / other_max=2.884 / gap=0.723 / 阈值 z=3.177~3.406（cohort 29）
- [x] 5.4 旁白验收：29 段 TTS 旁白对最终档案 29 拦截 / 0 灰区 / 0 误判主人；主人 soft/normal/loud wav 复核均「主人」
- [x] 5.5 文档同步：README / 怎么玩 / CHANGELOG / STATUS / 工作日记忆
