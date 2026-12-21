"""
voiceprint gate — 本地声纹门（提案 add-voiceprint-gate / add-voiceprint-re-enroll，规格域 voice-gate）。
只听主人的：句子触发前用本地声纹嵌入比对，非主人语音直接丢弃，不执行任务。

原理：resemblyzer(VoxCeleb 预训练 d-vector, CPU ~几十ms/句) 把整段语音编码成
256 维嵌入。v2 档案：按条件（soft/normal/loud）各录多句 → 条件均值模板 + 全局均值模板；
运行期 sim = max(各模板余弦)，三态判定：
  sim < threshold            硬拦（非主人）
  threshold <= sim < gray_hi 灰区放行并标注（偏主人取舍：宁多听不锁死）
  sim >= gray_hi             主人
阈值可由非主人样本校准（主人 LOO 最低分 / 非主人最高分之间按隔距插值，带小样本安全余量）；
未校准用默认 0.62 + 灰区 0.06。真正判定线是 gray_hi，threshold 只是硬拦下界。
v3 档案（add-voiceprint-asnorm）：非主人 cohort（≥10 段，如多来源 TTS 旁白）存在时改走
AS-Norm 模板侧归一化：z = max_k (cos_k - mu_k)/sd_k（mu/sd 为 cohort 对第 k 模板的相似度均值/标准差），
阈值存 z 域（默认 3.2~3.6）；解决「中文男声 TTS 余弦 0.76 越过主人 LOO 0.75」不可分问题。
z 模式判定/阈值全在 z 域，`check` 第二返回值即 z 分（不再是 0~1 余弦）。

用法：
  python vp_gate.py enroll-multi                 # 多条件重注册：soft/normal/loud 各 3 句 → 4 模板
  python vp_gate.py enroll-multi --non-owner 3   # 追加录 3 段旁人/电视/旁白样本 → 校准阈值
  python vp_gate.py recalibrate --wavs voiceprint_enroll/multi  # 用已存 wav + 多来源 TTS 旁白 cohort 重算 AS-Norm（v3）
  python vp_gate.py enroll                       # 旧版 5 句单模板注册（保留兼容，写 v1 档）
  python vp_gate.py test x.wav                   # 测一段音频（16k mono wav）与档案的相似度
  python vp_gate.py check                        # 查看当前声纹状态（模板/条件/阈值区间/校准信息）

存储：~/.freefall-bridge/voiceprint.npz（v1/v2/v3 兼容读；不进仓库）；重录前备份 voiceprint.bak.npz。
"""
import json
import os
import shutil
import sys
import time
import wave

import numpy as np

VP_DIR = os.path.join(os.path.expanduser("~"), ".freefall-bridge")
VP_FILE = os.path.join(VP_DIR, "voiceprint.npz")
BACKUP_FILE = os.path.join(VP_DIR, "voiceprint.bak.npz")
SR = 16000
MIN_SEC = 0.8           # 少于 0.8s 的段不判（太短嵌入不可靠）→ 放行走文本闸门
DEFAULT_THR = 0.62      # resemblyzer 经验值（单模板）：同人 ~0.75+，异人 ~0.35-0.55
GRAY_BAND = 0.06        # 未校准时的灰区宽度（threshold ~ threshold+0.06）
CONDITIONS = ("soft", "normal", "loud")
PER_CONDITION = 3
IMPOSTOR_MARGIN = 0.03  # 小样本安全余量：几段非主人样本的 max 低估旁人尾部 → 上抬
MIN_GAP = 0.10          # 可分门槛：self_min - other_max 小于此值 → 回退默认（不拿噪声当校准）
THR_MIN, THR_MAX = 0.55, 0.92
HI_MIN_BAND, HI_MAX = 0.02, 0.95
GRAY_PREFIX = "灰区"
# ---- AS-Norm 归一化评分（add-voiceprint-asnorm）：z=(cos-mu)/sd 取最大 ----
# 背景：纯余弦多模板对中文男声 TTS 不可分（旁白 0.759 > 主人 LOO 0.752）→ 用多来源 TTS cohort
# 做模板侧归一化，z 域同样三态。数值为 z 的自然尺度（旁白通常 0~2.9，主人 3.6+）。
AS_MIN_COHORT = 10      # cohort 少于 10 段不做 z 校准（均值/方差不可靠，仍走余弦）
Z_DEFAULT_THR = 3.2     # z 域默认（未校准/回退）：3.2~3.6
Z_GRAY_BAND = 0.4
Z_IMPOSTOR_MARGIN = 0.15
Z_MIN_GAP = 0.35
Z_THR_MIN, Z_THR_MAX = 2.0, 8.0
Z_HI_MIN_BAND, Z_HI_MAX = 0.08, 10.0
Z_OWNER_GUARD = 0.08    # 阈值若离主人最低分不足此值 → 回退默认（不拿噪声当校准）
NOISE_SEC = 0.4         # 录前测底噪时长
TAIL_SEC = 0.9          # 说完静音多久结束
SPEAK_MAX_SEC = 8.0     # 单句语音上限
PEAK_THR = 0.012        # 峰值触发下限（高噪时按底噪自适应抬高）

_ENCODER = None  # 懒加载单例


def _l2(v):
    """防御性 L2 归一化（零向量保持原样）。"""
    a = np.asarray(v, dtype=np.float32).reshape(-1)
    n = float(np.linalg.norm(a))
    return a / n if n > 1e-9 else a


def _l2_rows(m):
    """把 (K,D) 模板逐行 L2 归一化（1 维自动升成 1 行）。"""
    a = np.asarray(m, dtype=np.float32)
    if a.ndim == 1:
        a = a[None, :]
    n = np.linalg.norm(a, axis=1, keepdims=True)
    n = np.where(n > 1e-9, n, 1.0)
    return (a / n).astype(np.float32)


def _get_encoder():
    global _ENCODER
    if _ENCODER is None:
        from resemblyzer import VoiceEncoder
        _ENCODER = VoiceEncoder("cpu")
    return _ENCODER


# ---------------- 档案读写（v1 兼容 / v2 多模板） ----------------

def load_profile():
    """读注册档案（v2 多模板 或 旧 v1 单模板）。返回 dict 或 None。
    返回键：emb(全局均值模板,已归一化) / threshold / gray_hi / templates(K,256,已归一化) /
            conditions / meta / enrolled_at。
    v1 旧档：templates=emb[None,:]、gray_hi=threshold、conditions=["global"]、meta={}。"""
    if not os.path.isfile(VP_FILE):
        return None
    try:
        with np.load(VP_FILE, allow_pickle=True) as d:
            emb = _l2(d["emb"])
            thr = float(d["threshold"])
            enrolled_at = str(d.get("enrolled_at", "?"))
            gray_hi = float(d["gray_hi"]) if "gray_hi" in d.files else thr
            if "templates" in d.files:
                tpl = _l2_rows(d["templates"])
                cond = [str(x) for x in d["conditions"]] if "conditions" in d.files else []
                if len(cond) != len(tpl):
                    cond = ["global"] * len(tpl)
            else:
                tpl = emb[None, :].copy()
                cond = ["global"]
            meta = {}
            if "meta" in d.files:
                try:
                    m = json.loads(str(d["meta"]))
                    if isinstance(m, dict):
                        meta = m
                except Exception:
                    meta = {}
            as_mu = np.asarray(d["as_mu"], dtype=np.float32) if "as_mu" in d.files else None
            as_sd = np.asarray(d["as_sd"], dtype=np.float32) if "as_sd" in d.files else None
    except Exception:
        return None
    return {"emb": emb, "threshold": thr, "gray_hi": gray_hi, "templates": tpl,
            "conditions": cond, "meta": meta, "enrolled_at": enrolled_at,
            "as_mu": as_mu, "as_sd": as_sd}


def save_profile(emb, threshold, *, templates=None, gray_hi=None, conditions=None, meta=None,
                 as_mu=None, as_sd=None, enrolled_at=None):
    """保存档案。旧两参调用写 v1（仅 emb/threshold/enrolled_at）；带 templates 写 v2；
    另带 as_mu/as_sd 写 v3（AS-Norm 归一化评分 + z 域阈值）。
    原子写：先写临时 .npz 再 os.replace，失败清理临时文件、旧档不受损。"""
    os.makedirs(VP_DIR, exist_ok=True)
    fields = {"emb": np.asarray(emb, dtype=np.float32).reshape(-1),
              "threshold": float(threshold),
              "enrolled_at": enrolled_at or time.strftime("%Y-%m-%d %H:%M")}
    if templates is not None:
        tpl = np.asarray(templates, dtype=np.float32)
        if tpl.ndim == 1:
            tpl = tpl[None, :]
        fields["templates"] = tpl
        fields["gray_hi"] = float(threshold if gray_hi is None else gray_hi)
        fields["conditions"] = np.array(list(conditions or ["global"]), dtype=str)
        fields["meta"] = meta if isinstance(meta, str) else json.dumps(meta or {}, ensure_ascii=False)
        if as_mu is not None and as_sd is not None:
            mu = np.asarray(as_mu, dtype=np.float32).reshape(-1)
            sd = np.asarray(as_sd, dtype=np.float32).reshape(-1)
            if len(mu) != len(tpl) or len(sd) != len(tpl):
                raise ValueError(f"as_mu/as_sd 长度({len(mu)}/{len(sd)}) 须等于模板数 {len(tpl)}")
            fields["as_mu"] = mu
            fields["as_sd"] = np.where(np.abs(sd) > 1e-6, sd, 1e-6).astype(np.float32)
    elif gray_hi is not None:
        fields["gray_hi"] = float(gray_hi)
    tmp = VP_FILE + ".tmp.npz"
    try:
        np.savez(tmp, **fields)
        os.replace(tmp, VP_FILE)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def describe_profile(prof, thr_override=None):
    """启动横幅/状态文本（纯函数）。thr_override 非 None 时按单阈值显示（同 --vp-thr 语义）。"""
    if prof is None:
        return "未注册"
    thr = float(prof["threshold"])
    hi = float(prof.get("gray_hi", thr))
    if thr_override is not None:
        thr = hi = float(thr_override)
    tpls = prof.get("templates")
    k = len(tpls) if tpls is not None else 1
    conds = "/".join([str(c) for c in (prof.get("conditions") or ["global"]) if str(c) != "global"]) or "global"
    o = "；--vp-thr 覆盖" if thr_override is not None else ""
    if prof.get("as_mu") is not None and prof.get("as_sd") is not None:
        if hi > thr + 1e-9:
            return (f"阈值(z)={thr:.2f}~{hi:.2f}（AS-Norm 归一化；拦截<{thr:.2f} | 灰区放行 | 主人≥{hi:.2f}；"
                    f"灰区 {hi - thr:.2f}；{k} 模板/{conds}{o}）")
        return f"阈值(z)={thr:.2f}（AS-Norm 归一化；{k} 模板/{conds}{o}）"
    if hi > thr + 1e-9:
        return (f"阈值={thr:.2f}~{hi:.2f}（拦截<{thr:.2f} | 灰区放行 | 主人≥{hi:.2f}；"
                f"灰区 {hi - thr:.2f}；{k} 模板/{conds}{o}）")
    return f"阈值={thr:.2f}（{k} 模板/{conds}{o}）"


# ---------------- 嵌入与判定 ----------------

def embed(audio_f32, sr=SR):
    """float32 单声道音频 → 256 维嵌入（内部裁剪静音）。"""
    from resemblyzer import preprocess_wav
    a = np.asarray(audio_f32, dtype=np.float32)
    if sr != SR:
        idx = (np.arange(int(len(a) * SR / sr)) * sr / SR).astype(int)
        a = a[np.clip(idx, 0, len(a) - 1)]
    return _get_encoder().embed_utterance(preprocess_wav(a))


def warmup():
    """预热：提前做掉 torch/librosa 导入 + 模型加载 + 首次 embed 的一次性开销
    （真麦实测冷启动首次声纹判定要 5~10s，会把「说指令→马上说停」拖成误判无任务）。
    在桥启动时后台线程调用一次；失败静默（check 仍会走放行）。返回是否成功。"""
    try:
        from resemblyzer import preprocess_wav
        rng = np.random.default_rng(0)
        dummy = (rng.standard_normal(SR) * 0.05).astype(np.float32)  # 非静音，走完整预处理
        _get_encoder().embed_utterance(preprocess_wav(dummy))
        return True
    except Exception:
        return False


def check(audio_f32, sr=SR, profile=None):
    """声纹判定。返回 (pass: bool, sim: float, reason: str)。
    多模板：sim = max(模板余弦)；三态：sim<threshold 拦 / [threshold,gray_hi) 灰区放行并标注 / >=gray_hi 主人。
    模型不可用/段太短/无档案/缺模板 → 放行（宁可多听，不能把主人锁死）。"""
    prof = profile or load_profile()
    if prof is None:
        return True, 0.0, "未注册声纹"
    a = np.asarray(audio_f32, dtype=np.float32)
    if len(a) < int(MIN_SEC * SR):
        return True, 0.0, f"太短({len(a)/SR:.1f}s)不判"
    try:
        e = embed(a, sr)
    except Exception as ex:
        return True, 0.0, f"嵌入失败放行: {type(ex).__name__}"
    tpl = prof.get("templates")
    if tpl is None:
        emb = prof.get("emb")
        if emb is None:
            return True, 0.0, "档案缺少模板"
        tpl = emb
    tpl = _l2_rows(tpl)
    if tpl.size == 0:
        return True, 0.0, "档案缺少模板"
    sims = tpl @ _l2(e)
    mu = prof.get("as_mu")
    sd = prof.get("as_sd")
    if mu is not None and sd is not None and len(mu) == len(tpl) and len(sd) == len(tpl):
        mu_a = np.asarray(mu, dtype=np.float32)
        sd_a = np.asarray(sd, dtype=np.float32)
        sd_a = np.where(np.abs(sd_a) > 1e-6, sd_a, 1e-6)
        sim = float(np.max((sims - mu_a) / sd_a))  # AS-Norm z 分
    else:
        sim = float(np.max(sims))
    thr = float(prof.get("threshold", DEFAULT_THR))
    hi = float(prof.get("gray_hi", thr))
    if sim < thr:
        return False, sim, f"低于阈值{thr:.2f}"
    if sim < hi:
        return True, sim, f"{GRAY_PREFIX}放行({thr:.2f}~{hi:.2f})"
    return True, sim, "主人"


# ---------------- 模板构建与阈值校准（纯函数，可单测） ----------------

def build_templates(embs_by_condition):
    """各条件嵌入均值归一化 + 全部样本均值归一化（global）。返回 (templates (K,D), names)。"""
    names, rows, all_e = [], [], []
    for cond, embs in embs_by_condition.items():
        vs = [_l2(e) for e in embs]
        if not vs:
            continue
        d = len(vs[0])
        if any(len(v) != d for v in vs):
            raise ValueError(f"条件 {cond} 内嵌入维度不一致")
        rows.append(_l2(np.mean(vs, axis=0)))
        names.append(str(cond))
        all_e.extend(vs)
    if not rows:
        raise ValueError("没有可用的声纹样本")
    rows.append(_l2(np.mean(all_e, axis=0)))
    names.append("global")
    return np.stack(rows).astype(np.float32), names


def _thresholds(self_min, other_max):
    """阈值策略唯一实现 → (threshold, gray_hi, calibrated, note)。"""
    if other_max is None:
        return (DEFAULT_THR, round(DEFAULT_THR + GRAY_BAND, 3), False,
                f"默认{DEFAULT_THR}（无非主人样本，未校准）")
    self_min, other_max = float(self_min), float(other_max)
    gap = round(self_min - other_max, 4)  # 先四舍五入，避免 0.30-0.20=0.0999… 误判
    if gap < MIN_GAP:
        return (DEFAULT_THR, round(DEFAULT_THR + GRAY_BAND, 3), False,
                f"不可分: 主人min={self_min:.3f} 非主人max={other_max:.3f} "
                f"gap={gap:.3f} < {MIN_GAP} → 回退默认{DEFAULT_THR}+灰区{GRAY_BAND}")
    base = other_max + IMPOSTOR_MARGIN
    span = self_min - base
    thr = min(THR_MAX, max(THR_MIN, round(base + 0.25 * span, 3)))
    hi = round(base + 0.65 * span, 3)
    hi = max(hi, round(thr + HI_MIN_BAND, 3))
    hi = min(HI_MAX, hi)
    if thr >= self_min - 0.02:
        return (DEFAULT_THR, round(DEFAULT_THR + GRAY_BAND, 3), False,
                f"校准越界: 阈值{thr:.3f} ≥ 主人min{self_min:.3f}-0.02 → "
                f"回退默认{DEFAULT_THR}+灰区{GRAY_BAND}")
    note = (f"校准: 主人min={self_min:.3f} 非主人max={other_max:.3f} gap={gap:.3f}"
            f"（余量{IMPOSTOR_MARGIN}/可分门槛{MIN_GAP}）")
    return thr, hi, True, note


def _thresholds_z(self_min, other_max):
    """AS-Norm z 域阈值策略 → (threshold, gray_hi, calibrated, note)。
    与余弦版同一套思路，但 z 的自然尺度不同：安全余量 0.15 / 可分门槛 0.35 / 夹紧 [2,8]，
    灰区上界 ≤10 且至少宽 0.08；阈值离主人最低分不足 0.08 视为越界回退默认 z=3.2+0.4。"""
    fb = (Z_DEFAULT_THR, round(Z_DEFAULT_THR + Z_GRAY_BAND, 3), False)
    if other_max is None:
        return fb + (f"默认 z={Z_DEFAULT_THR}（无非主人 cohort，未校准）",)
    self_min, other_max = float(self_min), float(other_max)
    gap = round(self_min - other_max, 4)
    if gap < Z_MIN_GAP:
        return fb + (f"不可分: 主人min={self_min:.3f} 非主人max={other_max:.3f} gap={gap:.3f} < {Z_MIN_GAP} "
                     f"→ 回退默认 z={Z_DEFAULT_THR}+灰区{Z_GRAY_BAND}",)
    base = other_max + Z_IMPOSTOR_MARGIN
    span = self_min - base
    thr = min(Z_THR_MAX, max(Z_THR_MIN, round(base + 0.25 * span, 3)))
    hi = round(base + 0.65 * span, 3)
    hi = max(hi, round(thr + Z_HI_MIN_BAND, 3))
    hi = min(Z_HI_MAX, hi)
    if thr >= self_min - Z_OWNER_GUARD:
        return fb + (f"校准越界: z阈值{thr:.3f} ≥ 主人min{self_min:.3f}-{Z_OWNER_GUARD} → "
                     f"回退默认 z={Z_DEFAULT_THR}+灰区{Z_GRAY_BAND}",)
    note = (f"AS-Norm 校准: 主人min={self_min:.3f} 非主人max={other_max:.3f} gap={gap:.3f}"
            f"（余量{Z_IMPOSTOR_MARGIN}/可分门槛{Z_MIN_GAP}）")
    return thr, hi, True, note


def _cohort_stats(templates, cohort):
    """模板侧 cohort 统计：(mu, sd) 各 (K,)；cohort 为 (N,D) 已 L2。sd 下限 1e-6。"""
    tpl = _l2_rows(templates)
    cm = _l2_rows(cohort)
    S = tpl @ cm.T
    mu = S.mean(axis=1).astype(np.float32)
    sd = S.std(axis=1).astype(np.float32)
    sd = np.where(sd > 1e-6, sd, 1e-6).astype(np.float32)
    return mu, sd


def _score_z(templates, emb, mu, sd):
    """z = max_k (cos_k - mu_k)/sd_k。"""
    s = _l2_rows(templates) @ _l2(emb)
    mu_a = np.asarray(mu, dtype=np.float32)
    sd_a = np.asarray(sd, dtype=np.float32)
    sd_a = np.where(np.abs(sd_a) > 1e-6, sd_a, 1e-6)
    return float(np.max((s - mu_a) / sd_a))


def _calibrate_asnorm(groups, others):
    """AS-Norm 校准（模板侧归一化；cohort=非主人嵌入列表，≥AS_MIN_COHORT 才进来）。
    主人 LOO：每折重建全部模板后再用该折模板对 cohort 算 mu/sd → 与运行期同口径；
    非主人 LOO：给第 j 段打分时把 j 自己从 cohort 统计里剔除（避免自抬均值、偏乐观）。"""
    C = _l2_rows(np.stack([_l2(e) for e in others], axis=0))
    templates, names = build_templates(groups)
    mu, sd = _cohort_stats(templates, C)
    self_scores, self_by = [], {}
    for c, vs in groups.items():
        for i in range(len(vs)):
            rest = {k: [v for j, v in enumerate(vs2) if not (k == c and j == i)]
                    for k, vs2 in groups.items()}
            t_loo, _ = build_templates(rest)
            mu_l, sd_l = _cohort_stats(t_loo, C)
            s = _score_z(t_loo, vs[i], mu_l, sd_l)
            self_scores.append(s)
            self_by.setdefault(c, []).append(s)
    self_min = round(float(min(self_scores)), 4)
    S = _l2_rows(templates) @ C.T  # K×N
    n = len(C)
    other_scores = []
    for j in range(n):
        idx = [q for q in range(n) if q != j]
        Sj = S[:, idx]
        mu_j = Sj.mean(axis=1)
        sd_j = Sj.std(axis=1)
        sd_j = np.where(sd_j > 1e-6, sd_j, 1e-6)
        other_scores.append(float(np.max((S[:, j] - mu_j) / sd_j)))
    other_max = round(float(max(other_scores)), 4)
    thr, hi, cal, note = _thresholds_z(self_min, other_max)
    gap = round(self_min - other_max, 4)
    return {"threshold": float(thr), "gray_hi": float(hi), "calibrated": bool(cal),
            "self_min": self_min, "other_max": other_max, "gap": gap,
            "self_scores": [round(float(x), 4) for x in self_scores],
            "self_by_condition": {k: [round(float(x), 4) for x in v] for k, v in self_by.items()},
            "other_scores": [round(float(x), 4) for x in other_scores],
            "note": note, "score_mode": "asnorm", "as_mu": mu, "as_sd": sd,
            "templates": templates, "conditions": names, "n_cohort": int(n)}


def _score(sample_e, templates):
    return float(np.max(_l2_rows(templates) @ _l2(sample_e)))


def calibrate(embs_by_condition, other_embs=()):
    """阈值校准（纯函数）。返回 dict：
    threshold/gray_hi/calibrated/self_min/other_max/gap/self_scores/self_by_condition/
    other_scores/note。
    - CONDITIONS 三条件必须齐备且各 ≥2 句，否则 ValueError；
    - 主人 LOO 与运行期同口径：每折去掉该句后重建全部模板（条件 + global）再取 max 余弦；
    - 非主人：每段对完整模板集取 max 余弦；
    - 非主人 cohort ≥ AS_MIN_COHORT(10) 段时自动改走 AS-Norm z 域（见 _calibrate_asnorm，
      返回 score_mode='asnorm' + as_mu/as_sd，阈值也在 z 域）；
    - 阈值公式与边界见 _thresholds / _thresholds_z。"""
    groups = {}
    for c in CONDITIONS:
        vs = [_l2(e) for e in (embs_by_condition.get(c) or [])]
        if len(vs) < 2:
            raise ValueError(f"条件 {c} 样本不足 2 句（当前 {len(vs)} 句），请重录")
        groups[c] = vs
    others_raw = list(other_embs or ())
    if len(others_raw) >= AS_MIN_COHORT:
        return _calibrate_asnorm(groups, others_raw)
    templates, _ = build_templates(groups)
    self_scores, self_by = [], {}
    for c, vs in groups.items():
        for i in range(len(vs)):
            rest = {k: [v for j, v in enumerate(vs2) if not (k == c and j == i)]
                    for k, vs2 in groups.items()}
            t_loo, _ = build_templates(rest)
            s = _score(vs[i], t_loo)
            self_scores.append(s)
            self_by.setdefault(c, []).append(s)
    self_min = round(float(min(self_scores)), 4)
    others = [_l2(e) for e in others_raw]
    other_scores = [_score(e, templates) for e in others]
    other_max = round(float(max(other_scores)), 4) if other_scores else None
    thr, hi, cal, note = _thresholds(self_min, other_max)
    gap = None if other_max is None else round(self_min - other_max, 4)
    return {"threshold": float(thr), "gray_hi": float(hi), "calibrated": bool(cal),
            "self_min": self_min, "other_max": other_max, "gap": gap,
            "self_scores": [round(x, 4) for x in self_scores],
            "self_by_condition": {k: [round(x, 4) for x in v] for k, v in self_by.items()},
            "other_scores": [round(x, 4) for x in other_scores],
            "note": note}


# ---------------- 录音与多条件注册（需要真麦克风与人在场，交互式） ----------------

_COND_HINTS = {
    "soft": "轻声 / 贴近麦克风小声说",
    "normal": "平时距离与音量（正常说话）",
    "loud": "稍远（约 1 米）/ 抬高音量（模拟嘈杂环境 Lombard 效应）",
}


def _beep():
    """提示音：Windows 用 winsound 短促蜂鸣，其它/失败静默。"""
    try:
        import winsound
        winsound.Beep(880, 120)
    except Exception:
        pass


def _save_wav(path, audio):
    """float32 单声道 → 16k int16 wav（--save-wavs 复核用）。"""
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    pcm = np.clip(np.asarray(audio, dtype=np.float32).reshape(-1), -1.0, 1.0)
    pcm = (pcm * 32767.0).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def _record_sentence(sec_max=SPEAK_MAX_SEC, lead_sec=NOISE_SEC, tail_sec=TAIL_SEC):
    """录一句话（add-voiceprint-re-enroll 自适应底噪）：
    先 lead_sec(0.4s) 测底噪中位数 floor（底噪段不进音频）→
      speak_thr = max(0.003, floor*3 + 0.0008)；peak_thr = max(0.012, floor*4 + 0.002)；
    满足 rms >= speak_thr 或 rms > peak_thr 即起说；起说后连续静音 tail_sec(0.9s) 结束；
    语音累计上限 sec_max(8s)；始终未起说 → None。返回 float32 一维（16k mono）或 None。"""
    import sounddevice as sd
    frame = int(SR * 0.03)
    st = {"phase": "noise", "noise": [], "chunks": [], "spoke": False,
          "silent": 0, "speech": 0, "done": False,
          "speak_thr": 0.003, "peak_thr": PEAK_THR}

    def cb(indata, frames, t, status):
        x = indata.reshape(-1).copy()
        rms = float(np.sqrt((x ** 2).mean()))
        if st["phase"] == "noise":
            st["noise"].append(rms)
            if len(st["noise"]) * frames >= lead_sec * SR:
                floor = float(np.median(st["noise"])) if st["noise"] else 0.0
                st["speak_thr"] = max(0.003, floor * 3 + 0.0008)
                st["peak_thr"] = max(PEAK_THR, floor * 4 + 0.002)
                st["phase"] = "listen"
                st["chunks"] = []   # 丢掉底噪段
            return
        if st["done"]:
            return
        voiced = rms >= st["speak_thr"] or rms > st["peak_thr"]
        if voiced:
            st["spoke"] = True
            st["silent"] = 0
            st["chunks"].append(x)
            st["speech"] += frames
        elif st["spoke"]:
            st["silent"] += frames
            st["chunks"].append(x)
            if st["silent"] >= tail_sec * SR:
                st["done"] = True
        if st["spoke"] and st["speech"] >= sec_max * SR:
            st["done"] = True

    with sd.InputStream(samplerate=SR, channels=1, dtype="float32",
                        blocksize=frame, callback=cb):
        t0 = time.time()
        limit = lead_sec + sec_max + tail_sec + 4.0
        while not st["done"] and time.time() - t0 < limit:
            time.sleep(0.03)
    if not st["spoke"]:
        return None
    return np.concatenate(st["chunks"]).astype(np.float32).reshape(-1)


def cmd_enroll_multi(conditions=CONDITIONS, per_condition=PER_CONDITION, non_owner=0,
                     save_wavs=None, record_fn=None, input_fn=None, beep_fn=None,
                     embed_fn=None):
    """多条件重注册（add-voiceprint-re-enroll）。
    conditions 必须恰好是 soft/normal/loud 全集（顺序可换）；每条件录 per_condition 句（≥2）；
    可选录 non_owner 段旁人/电视/旁白样本 → 个体校准；覆盖前备份旧档；成功末行打印 ENROLL_OK。
    流程依赖可注入（单测不碰真麦/真模型）。返回结果 dict。"""
    conds = [str(c).strip() for c in (conditions or ()) if str(c).strip()]
    bad = [c for c in conds if c not in CONDITIONS]
    if bad:
        raise ValueError(f"未知条件 {bad}（可选: {', '.join(CONDITIONS)}）")
    if len(set(conds)) != len(conds):
        raise ValueError("--conditions 有重复")
    miss = [c for c in CONDITIONS if c not in conds]
    if miss:
        raise ValueError(f"缺少条件 {miss}：必须包含 {'/'.join(CONDITIONS)} 全部三个条件（多条件覆盖是本期核心）")
    per_condition = int(per_condition)
    if per_condition < 2:
        raise ValueError("--per-condition 至少 2 句（少于 2 句无法做留一校准）")
    non_owner = max(0, int(non_owner or 0))
    rec = record_fn or _record_sentence
    ask = input_fn or input
    beep = beep_fn or _beep
    embf = embed_fn or embed

    prof = load_profile()
    if prof is not None:
        ask(f"已有注册({prof.get('enrolled_at')})，重新注册将覆盖（旧档自动备份为 voiceprint.bak.npz），回车继续 / Ctrl+C 取消：")
    print(f"== 声纹多条件重注册：{len(conds)} 个条件 × {per_condition} 句 ==", flush=True)
    for c in conds:
        print(f"  [{c}] {_COND_HINTS.get(c, c)}", flush=True)
    embs_by = {c: [] for c in conds}
    n_total = len(conds) * per_condition
    k = 0
    for c in conds:
        for i in range(per_condition):
            k += 1
            while True:
                print(f"  ({k}/{n_total}) [{c}] 第 {i+1}/{per_condition} 句，请说话（1.5~4s，如「今天天气不错」）...", flush=True)
                beep()
                a = rec()
                if a is None or len(a) < int(MIN_SEC * SR):
                    print("  太短/没听到声音，重来", flush=True)
                    continue
                try:
                    e = _l2(embf(np.asarray(a, dtype=np.float32)))
                except Exception as ex:
                    print(f"  处理失败: {type(ex).__name__}: {ex}，重来", flush=True)
                    continue
                embs_by[c].append(e)
                if save_wavs:
                    try:
                        _save_wav(os.path.join(save_wavs, f"{c}-{i+1}.wav"), a)
                    except Exception as ex:
                        print(f"  [提示] wav 保存失败: {ex}", flush=True)
                print(f"  OK ({len(a)/SR:.1f}s)", flush=True)
                break
    other_embs = []
    if non_owner > 0:
        print(f"== 非主人样本：请让旁人/电视/其他声源说话，录 {non_owner} 段（用于校准阈值）==", flush=True)
        j = 0
        while j < non_owner:
            print(f"  [other] 第 {j+1}/{non_owner} 段，请说话...", flush=True)
            beep()
            a = rec()
            if a is None or len(a) < int(MIN_SEC * SR):
                print("  太短/没听到声音，重来", flush=True)
                continue
            try:
                e = _l2(embf(np.asarray(a, dtype=np.float32)))
            except Exception as ex:
                print(f"  处理失败: {type(ex).__name__}: {ex}，重来", flush=True)
                continue
            other_embs.append(e)
            j += 1
    cal = calibrate(embs_by, other_embs)
    zmode = cal.get("score_mode") == "asnorm"
    templates, names = build_templates(embs_by)
    emb = _l2(np.mean([_l2(e) for c in conds for e in embs_by[c]], axis=0))
    now = time.strftime("%Y-%m-%d %H:%M")
    meta = {"version": 3 if zmode else 2, "calibrated": cal["calibrated"], "self_min": cal["self_min"],
            "other_max": cal["other_max"], "gap": cal["gap"],
            "per_condition": {c: len(embs_by[c]) for c in conds},
            "conditions": names, "n_non_owner": len(other_embs), "enrolled_at": now}
    if zmode:
        meta["score_mode"] = "asnorm"
        meta["n_cohort"] = int(cal.get("n_cohort", len(other_embs)))
    backup = None
    if os.path.isfile(VP_FILE):
        try:
            shutil.copy2(VP_FILE, BACKUP_FILE)
            backup = BACKUP_FILE
        except Exception as ex:
            print(f"  [提示] 旧档备份失败({ex})，仍继续保存新档", flush=True)
    save_profile(emb, cal["threshold"], templates=templates, gray_hi=cal["gray_hi"],
                 conditions=names, meta=meta,
                 **({"as_mu": cal["as_mu"], "as_sd": cal["as_sd"]} if zmode else {}))
    print("-- 注册结果 --", flush=True)
    for c in conds:
        sc = cal["self_by_condition"].get(c, [])
        if sc:
            print(f"  {c}: {'LOO z 分数' if zmode else 'LOO 相似度'} {min(sc):.3f}~{max(sc):.3f}（{len(sc)} 句）", flush=True)
    tail = (f" | 非主人最高 other_max={cal['other_max']:.3f} gap={cal['gap']:.3f}"
            if cal["other_max"] is not None else " | 无非主人样本")
    print(f"  主人 LOO 最低 self_min={cal['self_min']:.3f}{tail}", flush=True)
    print(f"  阈值{'(z)' if zmode else ''}: {cal['threshold']:.3f}~{cal['gray_hi']:.3f} "
          f"（拦截<{cal['threshold']:.3f} | 灰区放行 {cal['threshold']:.3f}~{cal['gray_hi']:.3f} | "
          f"主人≥{cal['gray_hi']:.3f}；灰区 {cal['gray_hi'] - cal['threshold']:.3f}；"
          f"{len(names)} 模板/条件 {'/'.join(names[:-1])}）", flush=True)
    print(f"  校准: {'是 · ' if cal['calibrated'] else '否 · '}{cal['note']}", flush=True)
    print(f"✅ 已保存 {VP_FILE}" + (f"（旧档备份 {backup}）" if backup else ""), flush=True)
    if not cal["calibrated"]:
        print("  [提示] 未获个体校准：默认阈值来自单模板经验，多模板 max 会略抬分；"
              "建议加 --non-owner 3 录旁人/电视/旁白样本，或先保持声纹关闭调试。", flush=True)
    print("ENROLL_OK", flush=True)
    return {"templates": templates, "conditions": names, "threshold": cal["threshold"],
            "gray_hi": cal["gray_hi"], "calibrated": cal["calibrated"], "meta": meta,
            "calibration": cal, "backup": backup, "embs_by_condition": embs_by,
            "other_embs": other_embs}


# ---------------- AS-Norm 重校准：已存 wav + 多来源 TTS 旁白 cohort ----------------

TTS_COHORT_TEXTS = ("好的，已经帮你打开记事本了。", "主人，现在时间是晚上十二点二十分，需要我把音量调小一点吗？")
TTS_SAPI_EXTRA_TEXT = "OK, I've opened Notepad for you."
TTS_EDGE_VOICES = (
    "zh-CN-XiaoyiNeural", "zh-CN-YunjianNeural", "zh-CN-YunxiNeural", "zh-CN-YunxiaNeural",
    "zh-CN-YunyangNeural", "zh-CN-liaoning-XiaobeiNeural", "zh-CN-shaanxi-XiaoniNeural",
    "zh-HK-HiuGaaiNeural", "zh-HK-HiuMaanNeural", "zh-HK-WanLungNeural",
    "zh-TW-HsiaoChenNeural", "zh-TW-HsiaoYuNeural", "zh-TW-YunJheNeural",
)


def build_tts_cohort(embed_fn=None, log=None):
    """多来源 TTS 旁白 cohort → 嵌入列表（AS-Norm 的 impostor 侧统计来源）。
    edge 中文 13 声线 × 2 句 + SAPI 慧慧 × 3 句（约 29 段）；任一引擎/声线失败自动跳过。
    合并权重：语音声线越多样，z 的 mu/sd 越稳；少于 AS_MIN_COHORT 由调用方报错。"""
    import tts_providers as tp
    embf = embed_fn or embed

    def _emb(data, sr):
        try:
            import librosa
            a16 = np.asarray(data, dtype=np.float32)
            if sr != SR:
                a16 = librosa.resample(a16, orig_sr=sr, target_sr=SR)
        except Exception:
            a16 = np.asarray(data, dtype=np.float32)
        return _l2(embf(a16))

    out = []
    try:
        chain = tp.resolve("edge")
    except Exception:
        chain = []
    if chain:
        p = chain[0]
        for v in TTS_EDGE_VOICES:
            for t in TTS_COHORT_TEXTS:
                try:
                    data, sr = p.synthesize(t, voice=v)
                    out.append(_emb(data, sr))
                except Exception as ex:
                    if log:
                        log(f"  [cohort] edge {v} 跳过：{type(ex).__name__}")
    try:
        schain = tp.resolve("sapi")
    except Exception:
        schain = []
    if schain:
        sp = schain[0]
        for t in list(TTS_COHORT_TEXTS) + [TTS_SAPI_EXTRA_TEXT]:
            try:
                data, sr = sp.synthesize(t, voice="Huihui")
                out.append(_emb(data, sr))
            except Exception as ex:
                if log:
                    log(f"  [cohort] sapi 跳过：{type(ex).__name__}")
    return out


def recalibrate_from_wavs(wavs_dir, *, per_condition=PER_CONDITION, cohort_embs=None,
                          embed_fn=None, include_tts=True, backup=True, log=print):
    """用已落盘主人 wav（{cond}-{i}.wav，16k mono）+ 多来源旁白 cohort 重算 AS-Norm（v3 档）。
    保留原档案 enrolled_at；覆盖前备份为 voiceprint.bak.npz；判分/阈值全在 z 域（.threshold/.gray_hi）。
    返回 dict（与 cmd_enroll_multi 相近）。"""
    embf = embed_fn or embed
    embs_by = {}
    for c in CONDITIONS:
        lst = []
        for i in range(1, int(per_condition) + 1):
            p = os.path.join(wavs_dir, f"{c}-{i}.wav")
            if not os.path.isfile(p):
                raise ValueError(f"找不到 {p}（需要 {c}-1..{c}-{per_condition}.wav）")
            with wave.open(p, "rb") as w:
                if w.getframerate() != SR or w.getnchannels() != 1:
                    raise ValueError(f"{p} 需 16k 单声道 wav")
                a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32767.0
            if len(a) < int(MIN_SEC * SR):
                raise ValueError(f"{p} 太短（{len(a)/SR:.1f}s < {MIN_SEC}s），请重录该句")
            lst.append(_l2(embf(a)))
        embs_by[c] = lst
    if cohort_embs is not None:
        cohort = [_l2(e) for e in cohort_embs]
    elif include_tts:
        cohort = build_tts_cohort(embed_fn=embf, log=log)
    else:
        cohort = []
    if len(cohort) < AS_MIN_COHORT:
        raise ValueError(f"非主人 cohort 不足（{len(cohort)} 段，AS-Norm 至少 {AS_MIN_COHORT} 段）："
                         f"检查网络/edge-tts 或传入 cohort_embs")
    cal = calibrate(embs_by, cohort)
    if cal.get("score_mode") != "asnorm":
        raise ValueError("校准未进入 AS-Norm 模式：" + str(cal.get("note")))
    old = load_profile()
    enrolled_at = old.get("enrolled_at") if old else None
    backup_path = None
    if backup and os.path.isfile(VP_FILE):
        try:
            shutil.copy2(VP_FILE, BACKUP_FILE)
            backup_path = BACKUP_FILE
        except Exception as ex:
            print(f"  [提示] 旧档备份失败({ex})，仍继续保存新档", flush=True)
    templates = cal["templates"]
    names = cal["conditions"]
    emb = _l2(np.mean([e for c in CONDITIONS for e in embs_by[c]], axis=0))
    now = time.strftime("%Y-%m-%d %H:%M")
    meta = {"version": 3, "score_mode": "asnorm", "calibrated": cal["calibrated"],
            "self_min": cal["self_min"], "other_max": cal["other_max"], "gap": cal["gap"],
            "self_by_condition": cal["self_by_condition"],
            "per_condition": {c: len(embs_by[c]) for c in CONDITIONS},
            "conditions": names, "n_non_owner": len(cohort), "n_cohort": len(cohort),
            "enrolled_at": enrolled_at or now, "recalibrated_at": now}
    save_profile(emb, cal["threshold"], templates=templates, gray_hi=cal["gray_hi"],
                 conditions=names, meta=meta, as_mu=cal["as_mu"], as_sd=cal["as_sd"],
                 enrolled_at=enrolled_at)
    print("-- AS-Norm 重校准结果 --", flush=True)
    for c in CONDITIONS:
        sc = cal["self_by_condition"].get(c, [])
        if sc:
            print(f"  {c}: LOO z 分数 {min(sc):.3f}~{max(sc):.3f}（{len(sc)} 句）", flush=True)
    print(f"  主人 LOO z 最低 self_min={cal['self_min']:.3f} | 旁白 cohort z 最高 other_max={cal['other_max']:.3f} "
          f"gap={cal['gap']:.3f}（{len(cohort)} 段）", flush=True)
    print(f"  阈值(z): {cal['threshold']:.3f}~{cal['gray_hi']:.3f} "
          f"（拦截<{cal['threshold']:.3f} | 灰区放行 {cal['threshold']:.3f}~{cal['gray_hi']:.3f} | "
          f"主人≥{cal['gray_hi']:.3f}；灰区 {cal['gray_hi'] - cal['threshold']:.3f}；"
          f"{len(names)} 模板/条件 {'/'.join(names[:-1])}）", flush=True)
    print(f"  校准: {'是 · ' if cal['calibrated'] else '否 · '}{cal['note']}", flush=True)
    print(f"✅ 已保存 {VP_FILE}（v3 AS-Norm；旧档备份 {backup_path}）" if backup_path
          else f"✅ 已保存 {VP_FILE}（v3 AS-Norm）", flush=True)
    if old and enrolled_at:
        print(f"   保留原注册时间 {enrolled_at}（重校准于 {now}）", flush=True)
    print("RECALIBRATE_OK", flush=True)
    return {"templates": templates, "conditions": names, "threshold": cal["threshold"],
            "gray_hi": cal["gray_hi"], "calibrated": cal["calibrated"], "meta": meta,
            "calibration": cal, "backup": backup_path, "embs_by_condition": embs_by,
            "cohort_embs": cohort}


# ---------------- 旧版单模板注册（保留兼容） ----------------

def cmd_enroll(non_owner=0):
    prof = load_profile()
    if prof is not None:
        input(f"已有注册({prof.get('enrolled_at')})，重新注册将覆盖，回车继续 / Ctrl+C 取消：")
    print("== 主人注册：请用你平时对它说话的姿势/距离/音量 ==")
    print("   每句随意说（如今天天气不错/帮我打开计算器），说完停 1 秒自动进下一句")
    embs = []
    for i in range(5):
        while True:
            print(f"  第 {i+1}/5 句，请说话...", flush=True)
            a = _record_sentence()
            if a is None or len(a) < SR:
                print("  没听到声音，重来")
                continue
            try:
                embs.append(embed(a.reshape(-1)))
                print(f"  OK ({len(a)/SR:.1f}s)")
                break
            except Exception as ex:
                print(f"  处理失败: {ex}，重来")
    mean_emb = np.mean(embs, axis=0)
    mean_emb /= np.linalg.norm(mean_emb) + 1e-9
    # 主人内部离散度 → 阈值下界参考
    sims = [float(np.dot(e, mean_emb)) for e in embs]
    thr = DEFAULT_THR
    note = f"默认{DEFAULT_THR}"
    if non_owner > 0:
        print(f"== 非主人样本：请让旁人/电视/其他声源说话，录 {non_owner} 段 ==")
        no_sims = []
        for i in range(non_owner):
            print(f"  非主人段 {i+1}/{non_owner}，请说话...", flush=True)
            a = _record_sentence()
            if a is None or len(a) < SR:
                print("  没听到，跳过")
                continue
            e = embed(a.reshape(-1))
            no_sims.append(float(np.dot(e, mean_emb)))
            print(f"  相似度 {no_sims[-1]:.3f}")
        if no_sims:
            hi = max(no_sims)
            lo = min(sims)
            if hi >= lo:
                print("  ⚠ 非主人相似度过高，与主人不可分，保持默认阈值")
            else:
                thr = round((lo + hi) / 2, 3)
                note = f"校准: 主人min={lo:.3f} 非主人max={hi:.3f}"
    save_profile(mean_emb, thr)
    print(f"✅ 已保存 {VP_FILE}")
    print(f"   主人句相似度: {['%.3f' % s for s in sims]}")
    print(f"   阈值: {thr} ({note})")
    print("   想按轻声/正常/大声多条件重注册：python vp_gate.py enroll-multi")
    print('   关闭声纹：--no-vp 或 bridge.toml voiceprint = "off"；--vp 可显式开启')


def cmd_test(path):
    prof = load_profile()
    if prof is None:
        print("未注册。先跑: python vp_gate.py enroll-multi")
        return 1
    with wave.open(path, "rb") as w:
        assert w.getframerate() == SR and w.getnchannels() == 1, "需 16k 单声道 wav"
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32767
    ok, sim, why = check(a, profile=prof)
    thr = prof["threshold"]
    hi = prof.get("gray_hi", thr)
    print(f"{path}: sim={sim:.3f} thr={thr:.3f}~{hi:.3f} → {'放行' if ok else '拦截'} ({why})")
    return 0


def cmd_check():
    prof = load_profile()
    if prof is None:
        print(f"未注册（{VP_FILE} 不存在）。先跑: python vp_gate.py enroll-multi")
        return 1
    thr = prof["threshold"]
    hi = prof.get("gray_hi", thr)
    tpl = prof.get("templates")
    k = len(tpl) if tpl is not None else 1
    conds = "/".join(prof.get("conditions") or ["global"])
    print(f"已注册: {prof['enrolled_at']}  模板={k}（条件 {conds}）  维度={len(prof['emb'])}")
    is_z = prof.get("as_mu") is not None and prof.get("as_sd") is not None
    if hi > thr + 1e-9:
        print(f"阈值: 拦截<{thr:.3f} | 灰区放行 {thr:.3f}~{hi:.3f} | 主人≥{hi:.3f}  （灰区 {hi - thr:.3f}）"
              + ("  [z 归一化分数]" if is_z else ""))
    else:
        print(f"阈值: {thr:.3f}（无灰区{'；单模板/旧档' if k == 1 else ''}）"
              + ("  [z 归一化分数]" if is_z else ""))
    meta = prof.get("meta") or {}
    if is_z or meta.get("score_mode") == "asnorm":
        print(f"评分: AS-Norm 归一化 z=(cos-μ)/σ（旁白 cohort {meta.get('n_cohort', meta.get('n_non_owner', 0))} 段；"
              f"z 域：拦截<{thr:.2f} | 灰区放行 | 主人≥{hi:.2f}）")
    if meta:
        om = meta.get("other_max")
        gp = meta.get("gap")
        print(f"校准: {'是' if meta.get('calibrated') else '否'} | self_min={meta.get('self_min')} "
              f"other_max={om if om is not None else '—'} gap={gp if gp is not None else '—'} "
              f"| 非主人样本 {meta.get('n_non_owner', 0)} 段")
    return 0


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="本地声纹门（多条件注册/测试/状态）")
    ap.add_argument("cmd", choices=["enroll", "enroll-multi", "recalibrate", "test", "check"])
    ap.add_argument("wav", nargs="?", help="test 用：wav 路径(16k mono)")
    ap.add_argument("--wavs", default=os.path.join("voiceprint_enroll", "multi"),
                    help="recalibrate 用：主人 wav 目录（{cond}-{i}.wav，默认 voiceprint_enroll/multi）")
    ap.add_argument("--non-owner", type=int, default=0,
                    help="追加录 N 段非主人样本（他人/电视/旁白）用于校准阈值")
    ap.add_argument("--conditions", default="soft,normal,loud",
                    help="enroll-multi 条件（必须恰好是 soft,normal,loud 全集，顺序可换）")
    ap.add_argument("--per-condition", type=int, default=PER_CONDITION,
                    help=f"enroll-multi 每条件句数（默认 {PER_CONDITION}，至少 2）")
    ap.add_argument("--save-wavs", default=None, metavar="DIR",
                    help="enroll-multi 每句另存 wav 到 DIR（复核用，默认不落盘）")
    args = ap.parse_args()
    if args.cmd == "enroll":
        try:
            cmd_enroll(args.non_owner)
        except (KeyboardInterrupt, EOFError):
            print("\n已取消")
            sys.exit(130)
    elif args.cmd == "enroll-multi":
        conds = [c.strip() for c in str(args.conditions).split(",") if c.strip()]
        try:
            cmd_enroll_multi(conditions=conds, per_condition=args.per_condition,
                             non_owner=args.non_owner, save_wavs=args.save_wavs)
        except ValueError as ex:
            print(f"错误: {ex}")
            sys.exit(2)
        except (KeyboardInterrupt, EOFError):
            print("\n已取消（旧档未改动）")
            sys.exit(130)
    elif args.cmd == "recalibrate":
        try:
            recalibrate_from_wavs(args.wavs)
        except ValueError as ex:
            print(f"错误: {ex}")
            sys.exit(2)
    elif args.cmd == "test":
        if not args.wav:
            print("test 需要 wav 路径")
            sys.exit(1)
        sys.exit(cmd_test(args.wav))
    else:
        sys.exit(cmd_check())
