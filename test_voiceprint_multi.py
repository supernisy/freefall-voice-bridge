"""add-voiceprint-re-enroll 回归：多条件模板 / 阈值校准 / 灰区放行 / 配置开关（离线，不碰真麦与真模型）。"""
import asyncio
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vp_gate
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


TMP = tempfile.mkdtemp(prefix="vp_multi_test_")
_ORIG = (vp_gate.VP_DIR, vp_gate.VP_FILE, vp_gate.BACKUP_FILE, vp_gate.embed)


def set_vp(tag):
    d = os.path.join(TMP, tag)
    os.makedirs(d, exist_ok=True)
    vp_gate.VP_DIR = d
    vp_gate.VP_FILE = os.path.join(d, "voiceprint.npz")
    vp_gate.BACKUP_FILE = os.path.join(d, "voiceprint.bak.npz")
    for p in (vp_gate.VP_FILE, vp_gate.BACKUP_FILE):
        if os.path.exists(p):
            os.remove(p)
    return d


D = 256


def basis(i):
    v = np.zeros(D, dtype=np.float32)
    v[i] = 1.0
    return v


def mix(parts):
    v = np.zeros(D, dtype=np.float32)
    for i, w in parts.items():
        v[i] = w
    return v / np.linalg.norm(v)


FAKE = {"vec": None}


def fake_embed(a, sr=16000):
    return FAKE["vec"].copy()


# ================= 1. build_templates / _l2 =================
e0, e1, e2, e3 = basis(0), basis(1), basis(2), basis(3)
tpl, names = vp_gate.build_templates({"soft": [e0, e0], "normal": [e1], "loud": [e2]})
chk(tpl.shape == (4, D) and names == ["soft", "normal", "loud", "global"], f"build_templates 形状/名字 → {tpl.shape} {names}")
chk(np.allclose(np.linalg.norm(tpl, axis=1), 1.0, atol=1e-5), "模板行均为单位向量")
chk(abs(float(np.dot(tpl[3], e0)) - 2 / np.sqrt(6)) < 1e-4, f"global 模板 = 全部样本均值方向(2句soft+1normal+1loud) → dot={float(np.dot(tpl[3], e0)):.4f}")
tpl2, _ = vp_gate.build_templates({"a": [e0, e1]})
chk(abs(float(np.dot(tpl2[0], e0)) - np.sqrt(0.5)) < 1e-4, "条件模板 = 条件内嵌入均值归一化")
for bad in ({}, {"a": [e0, np.zeros(10, dtype=np.float32)]}):
    try:
        vp_gate.build_templates(bad)
        chk(False, f"build_templates 坏输入应 ValueError: {list(bad)}")
    except ValueError:
        chk(True, f"build_templates 坏输入抛 ValueError: {list(bad)}")

# ================= 2. _thresholds 阈值策略 =================
thr, hi, cal, note = vp_gate._thresholds(0.90, None)
chk((thr, hi, cal) == (0.62, 0.68, False) and "默认" in note, f"默认阈值无灰区 → {thr}/{hi}/{cal}")
thr, hi, cal, note = vp_gate._thresholds(0.90, 0.53)
chk((thr, hi, cal) == (0.645, 0.781, True) and "校准" in note, f"可分校准公式 0.90/0.53 → {thr}/{hi}/{cal}")
thr, hi, cal, note = vp_gate._thresholds(0.70, 0.60)
chk(cal is True and hi > thr > 0.60, f"gap=0.10 边界视为可分 → {thr}/{hi}")
thr, hi, cal, note = vp_gate._thresholds(0.699, 0.60)
chk((thr, hi, cal) == (0.62, 0.68, False) and "不可分" in note, f"gap=0.099 不可分回退 → {thr}/{hi}")
thr, hi, cal, note = vp_gate._thresholds(0.63, 0.61)
chk((thr, hi, cal) == (0.62, 0.68, False) and "不可分" in note, "不可分回退不崩 0.63/0.61")
thr, hi, cal, note = vp_gate._thresholds(0.99, 0.20)
chk((thr, hi, cal) == (0.55, 0.724, True), f"下界夹紧 → {thr}/{hi}/{cal}")
thr, hi, cal, note = vp_gate._thresholds(1.0, 0.88)
chk((thr, hi, cal) == (0.92, 0.95, True) and hi - thr >= 0.02 - 1e-9, f"上界夹紧 → {thr}/{hi}/{cal}")
thr, hi, cal, note = vp_gate._thresholds(0.30, 0.20)
chk((thr, hi, cal) == (0.62, 0.68, False) and "越界" in note, f"阈值越过主人分数 → 回退默认: {note}")
thr, hi, cal, note = vp_gate._thresholds(0.31, 0.20)
chk((thr, hi, cal) == (0.62, 0.68, False) and "越界" in note, "阈值越过主人分数（gap 刚过门槛）→ 回退")

# ================= 3. calibrate 校准（LOO 同运行期口径） =================
by0 = {"soft": [e0, e0], "normal": [e1, e1], "loud": [e2, e2]}
c0 = vp_gate.calibrate(by0)
chk(c0["calibrated"] is False and c0["threshold"] == 0.62 and c0["gray_hi"] == 0.68, "calibrate 无可校准样本 → 默认 0.62/0.68")
chk(c0["self_min"] == 1.0 and c0["other_max"] is None and c0["gap"] is None and c0["other_scores"] == [], "calibrate 默认：self_min=1.0 / other_max=None")
chk(set(c0["self_by_condition"]) == {"soft", "normal", "loud"} and all(len(v) == 2 for v in c0["self_by_condition"].values()),
    "calibrate 返回各条件 LOO 分数")

u = mix({0: 0.5, 3: float(np.sqrt(0.75))})
tpl_full, _ = vp_gate.build_templates(by0)
u_sim = round(vp_gate._score(u, tpl_full), 4)
c1 = vp_gate.calibrate(by0, [u, u])
exp = vp_gate._thresholds(1.0, u_sim)
chk(c1["calibrated"] is True and c1["self_min"] == 1.0 and abs(c1["other_max"] - 0.5) < 1e-3,
    f"calibrate 非主人 0.5 → other_max={c1['other_max']}")
chk((c1["threshold"], c1["gray_hi"]) == (exp[0], exp[1]) and c1["gap"] == round(1.0 - u_sim, 4),
    f"calibrate 阈值与 _thresholds 一致 → {c1['threshold']}~{c1['gray_hi']} gap={c1['gap']}")
chk(c1["other_scores"] == [u_sim, u_sim] and "校准" in c1["note"], "calibrate other_scores / note")

# LOO 与运行期同口径：去掉该句后重建全部模板再取 max（能借到别的条件模板）
by2 = {"soft": [e0, e1], "normal": [e1, e1], "loud": [e2, e2]}
c2 = vp_gate.calibrate(by2)
chk(c2["self_by_condition"]["soft"][1] == 1.0,
    f"LOO 去掉 soft[1] 后借 normal 模板得 1.0（非只比同条件其余句）→ {c2['self_by_condition']['soft']}")
# 手工重算对照 soft[0]=e0：去掉 e0 后剩余 soft=[e1], normal=[e1,e1], loud=[e2,e2] → 全模板对 e0 最高 0
rest = {"soft": [e1], "normal": [e1, e1], "loud": [e2, e2]}
tl, _ = vp_gate.build_templates(rest)
chk(round(vp_gate._score(e0, tl), 4) == c2["self_by_condition"]["soft"][0] == 0.0,
    "LOO 手工对照 soft[0] → 0.0")

# 不可分回退（非主人贴近主人）
uclose = mix({0: 0.95, 3: float(np.sqrt(1 - 0.95 ** 2))})
c3 = vp_gate.calibrate(by0, [uclose])
chk(c3["calibrated"] is False and (c3["threshold"], c3["gray_hi"]) == (0.62, 0.68) and "不可分" in c3["note"],
    f"不可分 → 回退默认不抛错: {c3['note']}")

for bad_label, bad_by, key in (
        ("缺条件", {"soft": [e0, e0], "normal": [e1, e1]}, "loud"),
        ("样本不足", {"soft": [e0], "normal": [e1, e1], "loud": [e2, e2]}, "soft")):
    try:
        vp_gate.calibrate(bad_by)
        chk(False, f"calibrate {bad_label} 应 ValueError")
    except ValueError as ex:
        chk(key in str(ex) and "样本不足" in str(ex), f"calibrate {bad_label} 抛 ValueError: {ex}")

# ================= 4. 档案 v1 / v2 读写 =================
set_vp("profile")
vp_gate.save_profile(e0, 0.62)
with np.load(vp_gate.VP_FILE, allow_pickle=True) as d:
    chk(set(d.files) == {"emb", "threshold", "enrolled_at"}, f"旧两参 save_profile 仍写 v1 字段 → {sorted(d.files)}")
p1 = vp_gate.load_profile()
chk(p1["templates"].shape == (1, D) and p1["gray_hi"] == 0.62 and p1["conditions"] == ["global"] and p1["meta"] == {},
    "v1 旧档读出：单模板 / 无灰区 / conditions=[global]")
chk(not os.path.exists(vp_gate.VP_FILE + ".tmp.npz"), "原子写后不残留 tmp.npz")

tpl_raw = np.stack([e0, e1, e2, e0 + e1 + e2]).astype(np.float32) * 3.0  # 故意不归一化
vp_gate.save_profile(e0, 0.61, templates=tpl_raw, gray_hi=0.71,
                     conditions=["soft", "normal", "loud", "global"],
                     meta={"version": 2, "calibrated": True, "self_min": 0.9, "other_max": 0.5, "gap": 0.4,
                           "per_condition": {"soft": 3, "normal": 3, "loud": 3}, "conditions":
                           ["soft", "normal", "loud", "global"], "n_non_owner": 3, "enrolled_at": "x"})
p2 = vp_gate.load_profile()
chk(p2["templates"].shape == (4, D) and np.allclose(np.linalg.norm(p2["templates"], axis=1), 1.0, atol=1e-5),
    "v2 模板读入防御性归一化")
chk(p2["gray_hi"] == 0.71 and p2["threshold"] == 0.61 and p2["conditions"] == ["soft", "normal", "loud", "global"],
    "v2 gray_hi/threshold/conditions 往返")
chk(p2["meta"].get("calibrated") is True and p2["meta"].get("self_min") == 0.9 and p2["meta"].get("n_non_owner") == 3,
    "v2 meta JSON 往返")
chk(abs(float(np.dot(p2["templates"][3], e0)) - 1 / np.sqrt(3)) < 1e-4, "v2 global 模板方向保留")
chk(not os.path.exists(vp_gate.VP_FILE + ".tmp.npz"), "v2 原子写后不残留 tmp.npz")

with open(vp_gate.VP_FILE, "wb") as f:
    f.write(b"this is not npz")
chk(vp_gate.load_profile() is None, "坏档 → load_profile None")

np.savez(vp_gate.VP_FILE, emb=e0, threshold=0.62, gray_hi=0.68,
         templates=np.stack([e0, e1]), conditions=np.array(["a", "b"]), meta="{bad json")
pm = vp_gate.load_profile()
chk(pm is not None and pm["meta"] == {} and pm["templates"].shape == (2, D), "坏 meta JSON 容错为 {}，模板仍可读")

# ================= 5. check：多模板 / 三态 / 端点 / 裸 dict / 容错 =================
vp_gate.embed = fake_embed
prof4 = {"templates": np.stack([e0, e1, e2, e3]), "conditions": ["soft", "normal", "loud", "global"],
         "threshold": 0.61, "gray_hi": 0.71, "emb": e0, "enrolled_at": "t"}


def vec_dot0(s):
    return mix({0: s, 5: float(np.sqrt(max(0.0, 1 - s * s)))})


FAKE["vec"] = e1
ok, sim, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile=prof4)
chk(ok is True and abs(sim - 1.0) < 1e-5 and why == "主人", f"多模板取最大：对 e1 模板 1.0 → {why}")

FAKE["vec"] = vec_dot0(0.66)
ok, sim, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile=prof4)
chk(ok is True and abs(sim - 0.66) < 1e-3 and why == "灰区放行(0.61~0.71)", f"灰区放行并标注 → {sim:.3f} {why}")

FAKE["vec"] = vec_dot0(0.44)
ok, sim, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile=prof4)
chk(ok is False and abs(sim - 0.44) < 1e-3 and why == "低于阈值0.61", f"低于硬拦下界拦截 → {sim:.3f} {why}")

# 端点归属：用 _score 算出精确 sim 写进档案，保证边界值完全相等
v_edge = vec_dot0(0.5)
s_edge = vp_gate._score(v_edge, prof4["templates"])
FAKE["vec"] = v_edge
prof_edge_gray = dict(prof4, threshold=s_edge, gray_hi=s_edge + 0.05)
ok, sim, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile=prof_edge_gray)
chk(ok is True and why.startswith("灰区放行"), f"sim==threshold → 灰区放行（含端点）→ {why}")
prof_edge_owner = dict(prof4, threshold=s_edge - 0.05, gray_hi=s_edge)
ok, sim, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile=prof_edge_owner)
chk(ok is True and why == "主人", f"sim==gray_hi → 主人（含端点）→ {why}")

# 裸 dict（旧测试假档案，无 templates/gray_hi）
FAKE["vec"] = e0
ok, sim, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile={"emb": e0, "threshold": 0.62})
chk(ok is True and why == "主人", "裸 dict 档案：单模板判主人")
FAKE["vec"] = vec_dot0(0.61)
ok, sim, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile={"emb": e0, "threshold": 0.62})
chk(ok is False and why == "低于阈值0.62", "裸 dict 档案：无灰区低于阈值拦截")
# 裸 dict 档案缺 gray_hi 时不会产生灰区（sim==threshold 判主人，与旧一致）
s_bare = vp_gate._score(vec_dot0(0.7), e0)
FAKE["vec"] = vec_dot0(0.7)
ok, sim, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32),
                             profile={"emb": e0, "threshold": s_bare})
chk(ok is True and why == "主人", "裸 dict sim==threshold → 主人（无灰区，兼容旧行为）")

# v1 档文件 + check
set_vp("v1check")
vp_gate.save_profile(e0, 0.62)
pv1 = vp_gate.load_profile()
FAKE["vec"] = vec_dot0(0.60)
ok, sim, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile=pv1)
chk(ok is False and why == "低于阈值0.62", "v1 档 sim=0.60 → 拦截")
FAKE["vec"] = e0
ok, sim, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile=pv1)
chk(ok is True and why == "主人", "v1 档 sim=1.0 → 主人")

# 太短 / 未注册 / 嵌入异常 / 缺模板
FAKE["vec"] = e0
ok, sim, why = vp_gate.check(np.zeros(100, dtype=np.float32), profile=prof4)
chk(ok is True and sim == 0.0 and why.startswith("太短") and "不判" in why, f"太短不判放行 → {why}")
ok, sim, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile={})
if os.path.exists(vp_gate.VP_FILE):
    os.remove(vp_gate.VP_FILE)
ok, sim, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32))
chk(ok is True and sim == 0.0 and why == "未注册声纹", f"未注册放行 → {why}")


def boom(a, sr=16000):
    raise RuntimeError("x")


vp_gate.embed = boom
ok, sim, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile=prof4)
chk(ok is True and why == "嵌入失败放行: RuntimeError", f"嵌入异常放行 → {why}")
vp_gate.embed = fake_embed
ok, sim, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile={"threshold": 0.5})
chk(ok is True and why == "档案缺少模板", "缺模板/缺 emb 裸档案放行")
vp_gate.embed = _ORIG[3]

# ================= 6. describe_profile / cmd_check =================
d2 = vp_gate.describe_profile(prof4)
chk(d2 == "阈值=0.61~0.71（拦截<0.61 | 灰区放行 | 主人≥0.71；灰区 0.10；4 模板/soft/normal/loud）", f"describe v2 → {d2}")
d1 = vp_gate.describe_profile({"emb": e0, "threshold": 0.62, "gray_hi": 0.62, "templates": e0[None, :], "conditions": ["global"]})
chk(d1 == "阈值=0.62（1 模板/global）", f"describe v1 → {d1}")
dv = vp_gate.describe_profile(prof4, thr_override=0.7)
chk(dv == "阈值=0.70（4 模板/soft/normal/loud；--vp-thr 覆盖）", f"describe vp-thr 覆盖 → {dv}")
chk(vp_gate.describe_profile(None) == "未注册", "describe(None) → 未注册")

set_vp("check_cmd")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc0 = vp_gate.cmd_check()
chk(rc0 == 1 and "未注册" in buf.getvalue() and "enroll-multi" in buf.getvalue(), "cmd_check 未注册 → 退出码 1 + 提示 enroll-multi")

vp_gate.save_profile(e0, 0.645, templates=np.stack([e0, e1, e2, e0 + e1 + e2]), gray_hi=0.781,
                     conditions=["soft", "normal", "loud", "global"],
                     meta={"version": 2, "calibrated": True, "self_min": 0.9, "other_max": 0.53, "gap": 0.37,
                           "per_condition": {"soft": 3, "normal": 3, "loud": 3}, "n_non_owner": 3,
                           "enrolled_at": "2026-12-21 23:50"})
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc2 = vp_gate.cmd_check()
out2 = buf.getvalue()
chk(rc2 == 0 and "模板=4（条件 soft/normal/loud/global）" in out2 and "拦截<0.645 | 灰区放行 0.645~0.781 | 主人≥0.781" in out2,
    f"cmd_check v2 展示模板/三区间 → {out2.strip().splitlines()[-2:]}")
chk("校准: 是" in out2 and "self_min=0.9" in out2 and "other_max=0.53" in out2 and "非主人样本 3 段" in out2,
    "cmd_check v2 展示校准信息")

set_vp("check_cmd_v1")
vp_gate.save_profile(e0, 0.62)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc1 = vp_gate.cmd_check()
out1 = buf.getvalue()
chk(rc1 == 0 and "模板=1（条件 global）" in out1 and "阈值: 0.620（无灰区；单模板/旧档）" in out1,
    f"cmd_check v1 展示单模板无灰区 → {out1.strip().splitlines()[-1]}")

# CLI --help 与非法参数（不触碰真实 ~/.freefall-bridge）
r = subprocess.run([sys.executable, os.path.join(HERE, "vp_gate.py"), "--help"],
                   capture_output=True, text=True, timeout=60)
chk(r.returncode == 0 and all(k in r.stdout for k in ("enroll-multi", "--per-condition", "--conditions", "--save-wavs", "--non-owner")),
    "CLI --help 列出 enroll-multi 与参数")
for bad_args, expect in ((["enroll-multi", "--per-condition", "1"], "至少 2"),
                         (["enroll-multi", "--conditions", "soft,normal"], "缺少条件"),
                         (["enroll-multi", "--conditions", "soft,normal,loud,x"], "未知条件")):
    r = subprocess.run([sys.executable, os.path.join(HERE, "vp_gate.py")] + bad_args,
                       capture_output=True, text=True, timeout=60)
    chk(r.returncode == 2 and expect in (r.stdout + r.stderr), f"CLI 非法参数退出码 2：{bad_args} → {(r.stdout + r.stderr).strip()}")

# ================= 7. enroll-multi 注入流程 =================
def aud(marker, sec=1.0):
    a = np.full(int(vp_gate.SR * sec), 0.01, dtype=np.float32)
    a[0] = marker
    return a


EMB_BY_MARK = {1.0: e0, 2.0: e0, 3.0: e1, 4.0: e1, 5.0: e2, 6.0: e2, 7.0: u, 8.0: u}


def fake_embed_mark(a, sr=16000):
    m = round(float(a[0]), 3)
    if m == 99.0:
        raise ValueError("bad marker")
    return EMB_BY_MARK[m].copy()


set_vp("enroll_a")
vp_gate.save_profile(e3, 0.5)  # 旧档（v1）用于验证备份
wav_dir = os.path.join(TMP, "enroll_a", "wavs")
records = [aud(1), aud(2), aud(3), aud(4), aud(5), aud(6), aud(7), aud(8)]
asked = []
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    res = vp_gate.cmd_enroll_multi(conditions=vp_gate.CONDITIONS, per_condition=2, non_owner=2,
                                   save_wavs=wav_dir, record_fn=lambda: records.pop(0),
                                   input_fn=lambda p: (asked.append(p), "")[1],
                                   beep_fn=lambda: None, embed_fn=fake_embed_mark)
out = buf.getvalue()
exp_e = round(vp_gate._score(u, res["templates"]), 4)
exp_th = vp_gate._thresholds(1.0, exp_e)
chk(res["templates"].shape == (4, D) and res["conditions"] == ["soft", "normal", "loud", "global"],
    "enroll-multi 3 条件×2 句 → 4 模板")
chk(len(asked) == 1 and "已有注册" in asked[0] and "voiceprint.bak.npz" in asked[0], "已有档案 → 提示覆盖确认")
chk(vp_gate.os.path.isfile(vp_gate.BACKUP_FILE), "重录前生成 voiceprint.bak.npz")
with np.load(vp_gate.BACKUP_FILE, allow_pickle=True) as bd:
    chk(float(bd["threshold"]) == 0.5, "备份保留旧档内容（threshold=0.5）")
pl = vp_gate.load_profile()
chk(pl["templates"].shape == (4, D) and pl["threshold"] == res["threshold"] and pl["gray_hi"] == res["gray_hi"],
    "enroll-multi 保存 v2 档案并 load 一致")
chk(pl["threshold"] == exp_th[0] and pl["gray_hi"] == exp_th[1] and res["calibrated"] is True,
    f"enroll-multi 校准阈值 = _thresholds(1.0, {exp_e}) → {pl['threshold']}~{pl['gray_hi']}")
chk(pl["meta"].get("calibrated") is True and pl["meta"].get("n_non_owner") == 2
    and pl["meta"].get("per_condition") == {"soft": 2, "normal": 2, "loud": 2}
    and abs(pl["meta"].get("other_max") - exp_e) < 1e-9 and pl["meta"].get("self_min") == 1.0,
    f"meta 校准字段完整 → {pl['meta']}")
chk("ENROLL_OK" in out and out.rstrip().endswith("ENROLL_OK"), "末行 ENROLL_OK")
chk("校准: 是" in out and "拦截<" in out and "旧档备份" in out and "ENROLL_OK" in out, "输出含阈值三区间/校准状态/旧档备份")
chk("soft: LOO 相似度" in out and "self_min=1.000" in out, "输出含各条件 LOO 与 self_min")
wav_files = sorted(os.listdir(wav_dir)) if os.path.isdir(wav_dir) else []
chk(wav_files == ["loud-1.wav", "loud-2.wav", "normal-1.wav", "normal-2.wav", "soft-1.wav", "soft-2.wav"],
    f"--save-wavs 落 3 条件×2 句 wav → {wav_files}")
if len(wav_files) == 6:
    with wave.open(os.path.join(wav_dir, "soft-1.wav"), "rb") as w:
        chk(w.getframerate() == 16000 and w.getnchannels() == 1 and w.getnframes() == vp_gate.SR and w.getsampwidth() == 2,
            "wav 为 16k 单声道 int16 1.0s")
    y = np.abs(np.frombuffer(wave.open(os.path.join(wav_dir, "soft-1.wav"), "rb").readframes(vp_gate.SR), dtype=np.int16)).max()
    chk(y > 30000, "wav 内容非静音（marker≈1.0 → 近满幅）")

# 无校准样本（无非主人）→ 默认 + 未校准提示
set_vp("enroll_b")
records = [aud(1), aud(2), aud(3), aud(4), aud(5), aud(6)]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    res0 = vp_gate.cmd_enroll_multi(per_condition=2, record_fn=lambda: records.pop(0),
                                    input_fn=lambda p: "", beep_fn=lambda: None, embed_fn=fake_embed_mark)
out = buf.getvalue()
chk(res0["calibrated"] is False and (res0["threshold"], res0["gray_hi"]) == (0.62, 0.68), "无非主人样本 → 默认 0.62/0.68")
chk("未获个体校准" in out and res0["backup"] is None and "old" not in out, "未校准输出提示 + 无旧档时无备份")
p0 = vp_gate.load_profile()
chk(p0["meta"]["other_max"] is None and p0["meta"]["gap"] is None and p0["meta"]["n_non_owner"] == 0, "未校准 meta 字段")

# 重录容错：None / 太短 / 嵌入失败 → 提示重来
set_vp("enroll_c")
records = [None, aud(1, sec=0.2), aud(99), aud(1), aud(2), aud(3), aud(4), aud(5), aud(6)]
n_beep = []
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    resc = vp_gate.cmd_enroll_multi(per_condition=2, record_fn=lambda: records.pop(0),
                                    input_fn=lambda p: "", beep_fn=lambda: n_beep.append(1),
                                    embed_fn=fake_embed_mark)
out = buf.getvalue()
chk("太短/没听到声音" in out and "处理失败: ValueError: bad marker" in out and "重来" in out,
    "重录容错：无声音/太短/嵌入失败均提示重来")
chk(len(n_beep) == 9 and len(resc["embs_by_condition"]["soft"]) == 2
    and sum(len(v) for v in resc["embs_by_condition"].values()) == 6,
    f"重录后有效样本数正确、蜂鸣次数=9 → beep={len(n_beep)}")
chk(out.rstrip().endswith("ENROLL_OK"), "重录后仍成功保存")

# 非法参数前置校验（不改档）
set_vp("enroll_bad")
vp_gate.save_profile(e0, 0.62)
before = open(vp_gate.VP_FILE, "rb").read()
for kw, msg in (({"per_condition": 1}, "至少 2"),
                ({"conditions": ["soft", "normal"]}, "缺少条件"),
                ({"conditions": ["soft", "normal", "loud", "x"]}, "未知条件"),
                ({"conditions": ["soft", "soft", "normal", "loud"]}, "重复")):
    try:
        vp_gate.cmd_enroll_multi(record_fn=lambda: None, input_fn=lambda p: "", beep_fn=lambda: None, **kw)
        chk(False, f"非法参数应 ValueError: {kw}")
    except ValueError as ex:
        chk(msg in str(ex), f"非法参数 ValueError({msg}) → {ex}")
chk(open(vp_gate.VP_FILE, "rb").read() == before, "非法参数不改动旧档")

# ================= 8. 配置开关（apply_settings 优先级） =================
class A:
    def __init__(self, **kw):
        self.wake = kw.get("wake")
        self.followup_sec = kw.get("followup_sec")
        self.wake_join_sec = kw.get("wake_join_sec")
        self.stop_words = kw.get("stop_words")
        self.vad_thr = kw.get("vad_thr")
        if "vp" in kw:
            self.vp = kw["vp"]


a = A()
eff = vb.apply_settings(a, {})
chk(a.vp is True and eff["vp"] == "on", f"未指定且 cfg 无 voiceprint → 默认 on（a.vp={a.vp}）")
a = A(vp=None)
eff = vb.apply_settings(a, {"voiceprint": "off"})
chk(a.vp is False and eff["vp"] == "off", "cfg voiceprint=off → args.vp False / 摘要 off")
a = A(vp=True)
eff = vb.apply_settings(a, {"voiceprint": "off"})
chk(a.vp is True and eff["vp"] == "on", "CLI --vp（True）覆盖 cfg off")
a = A(vp=False)
eff = vb.apply_settings(a, {"voiceprint": "on"})
chk(a.vp is False and eff["vp"] == "off", "CLI --no-vp（False）覆盖 cfg on")
for val, want in (("OFF", False), ("false", False), ("0", False), ("no", False), ("关", False), (False, False),
                  ("on", True), ("true", True), ("开", True), (True, True), ("bogus", True)):
    a = A()
    vb.apply_settings(a, {"voiceprint": val})
    chk(a.vp is want, f"cfg voiceprint={val!r} → vp={want}")

cfg_repo, path_repo = vb.load_bridge_config()
chk(cfg_repo.get("voiceprint") == "off", f"仓库 bridge.toml 默认 voiceprint=off → {cfg_repo.get('voiceprint')}")
a = A()
eff = vb.apply_settings(a, cfg_repo)
chk(a.vp is False and eff["vp"] == "off", "用仓库 bridge.toml 默认 → 声纹关闭（调试期）")

# ================= 9. Bridge 灰区集成（假 vp_check，不碰真模型） =================
class FakeLoop:
    def call_soon_threadsafe(self, fn, *a):
        fn(*a)


class BArgs:
    wake = ["电脑"]
    followup_sec = 25
    wake_join_sec = 10
    stop_words = {"停止", "停"}
    no_vad = False
    vad_thr = 0.01
    vp = True
    vp_thr = None
    mem = "off"
    executor = "freefall"
    workmem = "off"
    workmem_turns = 5
    workmem_ttl = 300.0
    stop_instant = True
    stop_buffer = 0.4
    fake_busy = 0
    no_log = True
    log_dir = "logs"
    wav = None
    wav2 = None
    wav_mic = False
    dry_run = True
    kws = "off"
    kws_thr = 0.25
    kws_score = 1.0
    kws_model = None
    roi = "off"
    text = None
    asr = "local"
    harness = "on"
    announce = "console"
    trace_file = None


def mkbridge():
    b = vb.Bridge(BArgs())
    b.loop = FakeLoop()
    b.kws_active = False
    return b


# 9.1 _run_task 灰区：放行 + 打印 + trace note + 统计
b = mkbridge()
called = []
b.execute = lambda text: (called.append(text), 0)[1]
b.vp_prof = {"emb": np.zeros(256), "threshold": 0.62}
b.cur_utt = [np.full(vb.SR, 0.01, dtype=np.float32)]
b.cur_utt_ready = True
vb.vp_check = lambda audio, sr=16000, profile=None: (True, 0.66, "灰区放行(0.61~0.71)")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(b._run_task("打开记事本", "麦克风"))
out = buf.getvalue()
tr = b.harness.turns[-1]
sp = {x.name: x for x in tr.spans}
chk("[声纹] 灰区放行(sim=0.660, 灰区放行(0.61~0.71))" in out, "灰区：打印灰区放行(sim/why)")
chk("[声纹] 主人(" not in out, "灰区：不再误打「主人(...)」")
chk(sp.get("voiceprint") is not None and sp["voiceprint"].status == "ok"
    and "灰区放行 sim=0.66" in sp["voiceprint"].note, "灰区：trace 声纹段 note 灰区放行")
chk(called == ["打开记事本"] and tr.outcome == "任务成功" and "[听懂] 打开记事本" in out, "灰区：任务照常执行")
chk(b.vp_stat == {"checked": 1, "blocked": 0, "gray": 1}, f"灰区：vp_stat 计数 → {b.vp_stat}")

# 9.2 主人路径不被灰区分支影响
b = mkbridge()
b.execute = lambda text: 0
b.vp_prof = {"emb": np.zeros(256), "threshold": 0.62}
b.cur_utt = [np.full(vb.SR, 0.01, dtype=np.float32)]
b.cur_utt_ready = True
vb.vp_check = lambda audio, sr=16000, profile=None: (True, 0.88, "主人")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(b._run_task("打开记事本", "麦克风"))
out = buf.getvalue()
sp = {x.name: x for x in b.harness.turns[-1].spans}
chk("[声纹] 主人(sim=0.880, 主人)" in out and sp["voiceprint"].note == "主人 sim=0.88"
    and b.vp_stat == {"checked": 1, "blocked": 0, "gray": 0}, "主人路径输出/trace/统计不变")

# 9.3 拦截路径计数不变
b = mkbridge()
b.execute = lambda text: 0
b.vp_prof = {"emb": np.zeros(256), "threshold": 0.62}
b.cur_utt = [np.full(vb.SR, 0.01, dtype=np.float32)]
b.cur_utt_ready = True
vb.vp_check = lambda audio, sr=16000, profile=None: (False, 0.41, "低于阈值0.62")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(b._run_task("打开记事本", "麦克风"))
out = buf.getvalue()
chk("非主人声音(sim=0.410" in out and b.harness.turns[-1].outcome == "声纹拦截"
    and b.vp_stat == {"checked": 1, "blocked": 1, "gray": 0}, "拦截路径输出/trace/统计不变")

# 9.4 _mailbox_accept 灰区：计数 + 打印 + trace + 仍入队
async def _case_mailbox_gray():
    b = mkbridge()
    b.busy = True  # 防止 _kick_mailbox 立刻接力执行
    b.vp_prof = {"emb": np.zeros(256), "threshold": 0.62}
    b.cur_utt = [np.full(vb.SR, 0.01, dtype=np.float32)]
    b.cur_utt_ready = True
    vb.vp_check = lambda audio, sr=16000, profile=None: (True, 0.66, "灰区放行(0.61~0.71)")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        await b._mailbox_accept("打开记事本", "麦克风", 0, "打开记事本")
    return b, buf.getvalue()


b, out = asyncio.run(_case_mailbox_gray())
sp = {x.name: x for x in b.harness.turns[-1].spans}
chk("[声纹] 灰区放行(sim=0.660, 灰区放行(0.61~0.71))" in out, "邮箱灰区：打印灰区放行")
chk(b.vp_stat == {"checked": 1, "blocked": 0, "gray": 1}, f"邮箱灰区：vp_stat.gray 计数 → {b.vp_stat}")
chk(sp.get("voiceprint") is not None and sp["voiceprint"].note == "灰区放行 sim=0.66", "邮箱灰区：trace 声纹段 note")
chk(len(b.mailbox) == 1, "邮箱灰区：指令仍正常入队")

# 9.5 统计行
chk(vb._vp_stats_line({"checked": 3, "blocked": 1, "gray": 0}) == "[声纹统计] 判定 3 次 → 拦截 1 次",
    "统计行 gray=0 保持旧输出")
chk(vb._vp_stats_line({"checked": 3, "blocked": 1, "gray": 2}) == "[声纹统计] 判定 3 次 → 拦截 1 次 | 灰区放行 2 次",
    "统计行 gray>0 追加灰区放行次数")

# ================= 10. AS-Norm 归一化（add-voiceprint-asnorm, v0.24.0） =================
# 10.1 _thresholds_z
tz = vp_gate._thresholds_z(5.0, None)
chk(tz[:3] == (3.2, 3.6, False) and "默认" in tz[3], f"z 阈值：无非主人 → 默认 3.2/3.6 → {tz[:3]}")
tz = vp_gate._thresholds_z(3.6, 3.3)
chk(tz[:3] == (3.2, 3.6, False) and "不可分" in tz[3], f"z 阈值：gap=0.3<0.35 不可分回退默认 → {tz[3]}")
tz = vp_gate._thresholds_z(6.0, 2.0)
base_z, span_z = 2.0 + vp_gate.Z_IMPOSTOR_MARGIN, 6.0 - (2.0 + vp_gate.Z_IMPOSTOR_MARGIN)
chk(tz[2] is True and tz[0] == round(base_z + 0.25 * span_z, 3) and tz[1] >= tz[0] + vp_gate.Z_HI_MIN_BAND - 1e-9
    and "AS-Norm" in tz[3], f"z 阈值可分校准 → {tz[:3]} {tz[3]}")
tz = vp_gate._thresholds_z(4.0, 0.5)
chk(tz[2] is True and tz[0] == 2.0 and 2.7 <= tz[1] <= 2.9, f"z 阈值下界夹紧 thr=2.0 → {tz[:3]}")
tz = vp_gate._thresholds_z(8.5, 7.9)
chk(tz[2] is True and tz[0] == 8.0 and tz[1] > tz[0], f"z 阈值上界夹紧 thr=8.0 → {tz[:3]}")
tz = vp_gate._thresholds_z(9.0, 8.5)
chk(tz[2] is True and tz[0] == 8.0 and tz[1] > tz[0], f"z 阈值大 gap 上夹紧仍有效 → {tz[:3]}")

# 10.2 check z 档（裸 dict 注入 as_mu/as_sd；模板 e0..e3；sd=0.25 → z=4*cos）
vp_gate.embed = fake_embed
tpl_z = np.stack([e0, e1, e2, e3]).astype(np.float32)
prof_z = {"emb": e0, "templates": tpl_z, "conditions": ["soft", "normal", "loud", "global"],
          "threshold": 3.0, "gray_hi": 4.0,
          "as_mu": np.zeros(4, dtype=np.float32), "as_sd": np.array([0.25] * 4, dtype=np.float32), "meta": {}}
FAKE["vec"] = e0
ok, z1, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile=prof_z)
chk(ok is True and abs(z1 - 4.0) < 1e-5 and why == "主人", f"z 档 e0：z=4.0==gray_hi → 主人(含端点) → {z1:.2f} {why}")
FAKE["vec"] = mix({0: 0.9, 1: float(np.sqrt(1 - 0.81))})
ok, z2, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile=prof_z)
chk(ok is True and abs(z2 - 3.6) < 1e-3 and why == "灰区放行(3.00~4.00)", f"z 档 z=3.6 → 灰区放行 → {z2:.3f} {why}")
FAKE["vec"] = mix({0: 0.5, 1: 0.5})
ok, z3, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile=prof_z)
chk(ok is False and abs(z3 - 2.8284) < 1e-3 and why == "低于阈值3.00", f"z 档 z=2.83 → 拦截 → {z3:.3f} {why}")
# as_sd 含 0 → 防御性替换 1e-6（不产生 inf/nan 炸判定）
prof_zs = dict(prof_z, as_sd=np.array([0.0, 0.25, 0.25, 0.25], dtype=np.float32))
FAKE["vec"] = e1
ok, z4, why = vp_gate.check(np.zeros(vp_gate.SR, dtype=np.float32), profile=prof_zs)
chk(ok is True and why == "主人" and np.isfinite(z4), f"z 档 sd=0 防御 → {z4} {why}")

# 10.3 v3 档保存/读取/展示
set_vp("v3save")
vp_gate.save_profile(e0, 3.1, templates=tpl_z, gray_hi=3.5, conditions=["soft", "normal", "loud", "global"],
                     meta={"version": 3, "score_mode": "asnorm", "n_cohort": 29, "calibrated": True,
                           "self_min": 3.6, "other_max": 2.8, "gap": 0.8},
                     as_mu=np.zeros(4, dtype=np.float32), as_sd=np.array([0.25] * 4, dtype=np.float32))
with np.load(vp_gate.VP_FILE, allow_pickle=True) as d:
    chk("as_mu" in d.files and "as_sd" in d.files and d["as_mu"].shape == (4,), "v3 档落盘 as_mu/as_sd（4 模板）")
p3 = vp_gate.load_profile()
chk(p3["threshold"] == 3.1 and p3["gray_hi"] == 3.5 and p3["as_mu"].shape == (4,)
    and np.allclose(p3["as_sd"], 0.25), "v3 档读回：阈值(z)/as_mu/as_sd 完整")
chk("阈值(z)=3.10~3.50" in vp_gate.describe_profile(p3) and "AS-Norm" in vp_gate.describe_profile(p3),
    f"describe v3 → {vp_gate.describe_profile(p3)}")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rcz = vp_gate.cmd_check()
outz = buf.getvalue()
chk(rcz == 0 and "拦截<3.100 | 灰区放行 3.100~3.500 | 主人≥3.500" in outz and "[z 归一化分数]" in outz
    and "评分: AS-Norm 归一化" in outz and "旁白 cohort 29 段" in outz, f"cmd_check v3 展示 z 阈值/评分模式 → {outz.strip().splitlines()[1:4]}")
try:
    vp_gate.save_profile(e0, 3.1, templates=tpl_z, as_mu=np.zeros(3, dtype=np.float32), as_sd=np.ones(4, dtype=np.float32))
    chk(False, "as_mu 长度不符应 ValueError")
except ValueError as ex:
    chk("长度" in str(ex), f"as_mu 长度不符抛 ValueError: {ex}")
# 旧档（无 as_mu）不受影响：check 仍走余弦
chk(vp_gate.load_profile() is not None, "v3 保存后档案仍可读")

# 10.4 calibrate 自动切 AS-Norm（cohort≥10）与不可分回退
byz = {"soft": [e0, mix({0: 0.97, 10: 0.24})],
       "normal": [e1, mix({1: 0.97, 11: 0.24})],
       "loud": [e2, mix({2: 0.97, 12: 0.24})]}
cohort_z = [mix({20 + k: 1.0, 0: 0.3 + 0.01 * k}) for k in range(12)]
cal_z = vp_gate.calibrate(byz, cohort_z)
chk(cal_z.get("score_mode") == "asnorm" and cal_z["as_mu"].shape == (4,) and cal_z["as_sd"].shape == (4,)
    and cal_z.get("n_cohort") == 12, "calibrate cohort=12 → 自动 AS-Norm（as_mu/as_sd/n_cohort）")
exp_z = vp_gate._thresholds_z(cal_z["self_min"], cal_z["other_max"])
chk((cal_z["threshold"], cal_z["gray_hi"], cal_z["calibrated"]) == exp_z[:3] and cal_z["calibrated"] is True
    and cal_z["threshold"] > cal_z["other_max"] and "AS-Norm" in cal_z["note"],
    f"calibrate AS-Norm 阈值 = _thresholds_z → {cal_z['threshold']}~{cal_z['gray_hi']} self_min={cal_z['self_min']} other_max={cal_z['other_max']}")
chk(len(cal_z["other_scores"]) == 12 and len(cal_z["self_scores"]) == 6
    and set(cal_z["self_by_condition"]) == {"soft", "normal", "loud"}, "AS-Norm 返回全部 LOO/旁白分数")
chk(vp_gate.calibrate(byz, cohort_z[:3]).get("score_mode") is None, "cohort=3 < 10 → 仍走余弦旧路径")
hard = list(cohort_z[:-1]) + [e0]  # 一段与主人 soft 同向 → 不可分
c_hard = vp_gate.calibrate(byz, hard)
chk(c_hard.get("score_mode") == "asnorm" and c_hard["calibrated"] is False
    and (c_hard["threshold"], c_hard["gray_hi"]) == (3.2, 3.6) and "不可分" in c_hard["note"],
    f"AS-Norm 不可分 → 回退默认 z=3.2/3.6 不抛错: {c_hard['note']}")

# 10.5 build_tts_cohort 无 TTS 可用时优雅空列表
import tts_providers as _tpm
_orig_resolve = _tpm.resolve
_tpm.resolve = lambda name="auto": []
try:
    chk(vp_gate.build_tts_cohort(embed_fn=fake_embed) == [], "build_tts_cohort 无可用 TTS → 空列表不抛错")
finally:
    _tpm.resolve = _orig_resolve

# 10.6 recalibrate_from_wavs：读 wav + 注入 cohort → 存 v3（保留原注册时间/备份旧档）
set_vp("recal")
vp_gate.save_profile(e3, 0.5, enrolled_at="2026-12-01 10:00")
wdir = os.path.join(TMP, "recal", "wavs")
os.makedirs(wdir, exist_ok=True)


def wavmark(path, marker):
    a = np.full(vp_gate.SR, 0.02, dtype=np.float32)
    a[0] = marker
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(vp_gate.SR)
        w.writeframes((a * 32767).astype(np.int16).tobytes())


MARK_EMB = {0.1: e0, 0.2: mix({0: 0.97, 10: 0.24}), 0.3: e1, 0.4: mix({1: 0.97, 11: 0.24}),
            0.5: e2, 0.6: mix({2: 0.97, 12: 0.24})}
for c, b0 in (("soft", 0.1), ("normal", 0.3), ("loud", 0.5)):
    for i in (0, 1):
        wavmark(os.path.join(wdir, f"{c}-{i + 1}.wav"), round(b0 + 0.1 * i, 1))
FAKE["mark"] = MARK_EMB


def fake_embed_mark2(a, sr=16000):
    return FAKE["mark"][round(float(a[0]), 1)].copy()


buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    res_r = vp_gate.recalibrate_from_wavs(wdir, per_condition=2, cohort_embs=cohort_z, embed_fn=fake_embed_mark2)
outr = buf.getvalue()
pr = vp_gate.load_profile()
chk("AS-Norm 重校准结果" in outr and outr.rstrip().endswith("RECALIBRATE_OK"), "recalibrate 输出含结果段与末行 RECALIBRATE_OK")
chk(pr["as_mu"].shape == (4,) and pr["threshold"] == res_r["threshold"] and pr["gray_hi"] == res_r["gray_hi"],
    "recalibrate 保存 v3 档（阈值与返回一致）")
chk(pr["meta"].get("version") == 3 and pr["meta"].get("score_mode") == "asnorm"
    and pr["meta"].get("n_cohort") == 12 and pr["meta"].get("n_non_owner") == 12,
    f"recalibrate meta → {pr['meta'].get('version')} {pr['meta'].get('score_mode')} n_cohort={pr['meta'].get('n_cohort')}")
chk(pr["enrolled_at"] == "2026-12-01 10:00" and "保留原注册时间" in outr, f"recalibrate 保留原注册时间 → {pr['enrolled_at']}")
with np.load(vp_gate.BACKUP_FILE, allow_pickle=True) as bd:
    chk(float(bd["threshold"]) == 0.5, "recalibrate 前备份旧档（threshold=0.5）")
for argsbad, kw, msg in (
        ((wdir,), dict(per_condition=3, cohort_embs=cohort_z, embed_fn=fake_embed_mark2, backup=False), "找不到"),
        ((wdir,), dict(per_condition=2, cohort_embs=cohort_z[:5], embed_fn=fake_embed_mark2, backup=False), "cohort 不足"),
        ((wdir,), dict(per_condition=2, include_tts=False, embed_fn=fake_embed_mark2, backup=False), "cohort 不足")):
    try:
        vp_gate.recalibrate_from_wavs(*argsbad, **kw)
        chk(False, f"recalibrate 应 ValueError({msg})")
    except ValueError as ex:
        chk(msg in str(ex), f"recalibrate 坏输入 ValueError({msg}) → {str(ex)[:60]}")

# 10.7 Bridge z 标注：v3 档日志/trace 用 z= 而非 sim=
b = mkbridge()
b.execute = lambda text: 0
b.vp_prof = {"emb": np.zeros(256), "threshold": 3.177, "gray_hi": 3.406,
             "as_mu": np.zeros(4, dtype=np.float32), "as_sd": np.ones(4, dtype=np.float32)}
b.cur_utt = [np.full(vb.SR, 0.01, dtype=np.float32)]
b.cur_utt_ready = True
vb.vp_check = lambda audio, sr=16000, profile=None: (True, 3.90, "主人")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(b._run_task("打开记事本", "麦克风"))
outb = buf.getvalue()
spb = {x.name: x for x in b.harness.turns[-1].spans}
chk("[声纹] 主人(z=3.900, 主人)" in outb and spb["voiceprint"].note == "主人 z=3.90"
    and b.vp_stat == {"checked": 1, "blocked": 0, "gray": 0}, "Bridge z 档：日志与 trace 标 z=")

# 恢复全局（本进程退出即止，保持整洁）
vp_gate.VP_DIR, vp_gate.VP_FILE, vp_gate.BACKUP_FILE, vp_gate.embed = _ORIG

print(f"\n--- {passed} pass / {failed} fail")
sys.exit(0 if failed == 0 else 1)
