# 任务：add-voiceprint-re-enroll（声纹多条件重注册 + 灰区 + 开关 · v0.23.0）

## 1. 档案 v2 与多模板判定（vp_gate.py）
- [x] 1.1 `load_profile()` 兼容 v1/v2：v2 读 `templates`（逐行归一化）/`conditions`/`gray_hi`/`meta`（坏 JSON 容错）；v1 视为单模板 + 无灰区 + `conditions=["global"]`；坏档/缺档 None
- [x] 1.2 `save_profile(emb, threshold, *, templates=None, gray_hi=None, conditions=None, meta=None)`：旧两参调用仍写 v1；带模板写 v2；原子写（tmp + `os.replace`）+ 失败清理
- [x] 1.3 `check()`：多模板取最大余弦 + 三态（`sim<threshold` 拦 / `[threshold,gray_hi)` 灰区放行 / `>=gray_hi` 主人，端点归属）；裸 dict 兼容；太短/异常/无档照旧放行；`--vp-thr` 语义（外置覆盖 threshold+gray_hi）
- [x] 1.4 `describe_profile(prof, thr_override=None)` 横幅文本纯函数；常量 `CONDITIONS/PER_CONDITION/IMPOSTOR_MARGIN/MIN_GAP/THR_MIN/THR_MAX/HI_MIN_BAND/HI_MAX/GRAY_PREFIX/NOISE_SEC/TAIL_SEC/SPEAK_MAX_SEC/PEAK_THR`

## 2. 模板与阈值校准（纯函数）
- [x] 2.1 `_l2`/`_l2_rows`/`build_templates`：各条件均值 + 全局均值归一化；空/维度不一致 ValueError
- [x] 2.2 `_thresholds(self_min, other_max)`：默认 0.62/0.68；gap≥0.10 → base=other_max+0.03、0.25/0.65 插值 + 夹紧 [0.55,0.92]/≤0.95/带宽≥0.02；gap<0.10 → 回退；越界（thr≥self_min-0.02）→ 回退
- [x] 2.3 `calibrate()`：三条件齐备各≥2 句否则 ValueError；LOO 每折重建全部模板再取 max（与运行期同口径）→ `self_min`；非主人 → `other_max`；返回完整 dict
- [x] 2.4 单测覆盖：默认/可分具体数值/gap 边界/上下夹紧/越界回退/不可分回退/缺条件/样本不足/LOO 手工对照

## 3. 重注册 `vp_gate.py enroll-multi`
- [x] 3.1 `_record_sentence()` 升级：0.4s 底噪中位数 floor、`speak_thr=max(0.003,floor*3+0.0008)`、`peak_thr=max(0.012,floor*4+0.002)`、0.9s 静音停、8s 上限、底噪段不进音频
- [x] 3.2 `cmd_enroll_multi()`：参数校验前置（条件全集/per_condition≥2）、条件提示 + 蜂鸣 + 每句重录（None/<0.8s/嵌入失败）、`--save-wavs`、可选非主人样本（可重来）
- [x] 3.3 结果打印（各条件 LOO、self_min/other_max/gap、三区间阈值、校准状态、未校准提示、旧档备份路径、`ENROLL_OK`）；旧档备份 `voiceprint.bak.npz`；返回结果 dict
- [x] 3.4 流程可注入 `record_fn/input_fn/beep_fn/embed_fn`；`_beep`/`_save_wav`；`check` 子命令展示模板/条件/三区间/校准信息
- [x] 3.5 CLI：子命令 `enroll-multi` + `--conditions/--per-condition/--non-owner/--save-wavs`；非法参数退出码 2 且不写档；旧 `enroll` 保留、关闭提示改为 `--no-vp / bridge.toml voiceprint="off"`

## 4. 声纹开关（voice_bridge.py / bridge.toml）
- [x] 4.1 `bridge.toml` 新增 `voiceprint = "off"` + 注释（开法/注册命令/关闭说明）
- [x] 4.2 `--vp` 改 `BooleanOptionalAction(default=None)`；`apply_settings`：CLI 显式 > toml `voiceprint`（off/false/0/no/关 → off，其余 on）> 默认 on；写回 `args.vp`；摘要 `"vp"`；`[配置]` 行加 `vp=`
- [x] 4.3 横幅：开+已注册 → `describe_profile`（`--vp-thr` 同时覆盖 threshold 与 gray_hi）；开+未注册提示 enroll-multi；关不加载档案/不预热
- [x] 4.4 灰区统计：`vp_stat["gray"]`；`_run_task` 与 `_mailbox_accept` 识别 `GRAY_PREFIX` → 计数 + trace 声纹段 note `灰区放行 sim=…` + 打印；`_vp_stats_line(v)` 供 `[声纹统计]` 行（gray=0 保持旧输出）

## 5. 测试、真机与文档
- [x] 5.1 新增 `test_voiceprint_multi.py`（模板/阈值/校准/兼容/三态/端点/裸 dict/describe_profile/cmd_check/CLI help 与非法参数/enroll-multi 假注入流程含重录与备份与 wav/Bridge 灰区两端/统计行/apply_settings 优先级）
- [x] 5.2 既有回归：`test_voiceprint_gate.py` 31/31、`test_voiceprint_offline.py`、`test_config_wake.py` 33、`test_text_mode.py` 25、`test_harness.py` 89、`test_fast_cmd.py` 102
- [x] 5.3 真机（需用户配合）：`vp_gate.py enroll-multi` 3 条件×3 句（可选 `--non-owner 3`）→ 看 self_min/other_max/阈值；默认配置启动关闭、`--vp` 开启门已开；主人 soft/normal/loud 实测；**TTS/旁白对 4 模板 max 必须 < threshold**（不达标则收紧默认或加录非主人样本）
- [x] 5.4 README / 怎么玩 / CHANGELOG / STATUS 同步（#2、体验五项、活跃提案、Roadmap）
- [x] 5.5 `openspec validate add-voiceprint-re-enroll --strict` → 归档（补 `voice-gate` Purpose）→ `--all --strict` → commit + push
