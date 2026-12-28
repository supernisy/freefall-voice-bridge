# -*- coding: utf-8 -*-
"""环境体检 doctor.py（S3 产品化第一件）——一条命令看清这套座舱是否就绪。

用法：
  python doctor.py                  # 全部检查：逐项 [OK]/[WARN]/[FAIL]/[SKIP] + 汇总
  python doctor.py --json           # 机器可读 JSON（只输出 JSON）
  python doctor.py --only env,deps  # 只看某几组（env/files/deps/config/keys/assets/tools/online）
  python doctor.py --list           # 列出检查组
  python doctor.py --online         # 额外试一次模型网关连通（要联网）

退出码：0 = 无 FAIL（可以带 WARN）；1 = 有 FAIL；2 = 参数错。
原则：doctor 自己永不抛异常；某项检查炸了记为 FAIL 详细写明原因，其余照跑。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))

REQUIRED_FILES = (
    "voice_bridge.py", "executors.py", "harness.py", "confirm_gate.py",
    "bench_engine.py", "shell.py", "cabin_memory.py", "roi_hook/sitecustomize.py",
)
CORE_DEPS = ("PIL", "numpy", "win32gui", "win32api", "psutil", "mss")
OPTIONAL_DEPS = (
    ("cv2", "眼睛/人脸检测（--eyes/--watch）"),
    ("onnxruntime", "人脸识别模型（--greet/--lock-on-away）"),
    ("pystray", "桌面壳托盘（--shell；缺了仍有热键+浮层）"),
    ("sherpa_onnx", "本地 KWS 唤醒词"),
    ("sounddevice", "麦克风采集"),
)
DEFAULT_KEY_ENV = "TOKEN_PLAN_API_KEY"
DEFAULT_BASE_URL = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"


def _res(cid, status, detail):
    return {"id": cid, "status": status, "detail": detail}


# ---------------------------------------------------------------------------
# 检查函数：fn(ctx) -> [(id, status, detail), ...]
# ---------------------------------------------------------------------------
def check_env(ctx):
    v = sys.version_info
    out = []
    out.append(("env.python", "ok" if v >= (3, 10) else "fail",
                f"Python {v.major}.{v.minor}.{v.micro}（要求 >= 3.10）"))
    in_venv = sys.prefix != sys.base_prefix
    out.append(("env.venv", "ok" if in_venv else "warn",
                f"虚拟环境：{sys.prefix}" if in_venv else "未在虚拟环境运行（建议用 src-freefall/.venv312）"))
    out.append(("env.platform", "ok", f"{sys.platform} / {os.name}"))
    return out


def check_files(ctx):
    root = ctx.get("root") or HERE
    out = []
    for rel in REQUIRED_FILES:
        p = os.path.join(root, rel.replace("/", os.sep))
        if not os.path.isfile(p):
            out.append((f"files.{rel}", "fail", f"缺少核心文件：{rel}"))
            continue
        try:
            with open(p, "rb") as f:
                compile(f.read(), p, "exec", dont_inherit=True)
            out.append((f"files.{rel}", "ok", f"{rel} 存在且语法可编译"))
        except SyntaxError as exc:
            out.append((f"files.{rel}", "fail", f"{rel} 语法错误：{exc}"))
        except Exception as exc:
            out.append((f"files.{rel}", "warn", f"{rel} 无法读取/编译检查：{type(exc).__name__}"))
    hook_dir = os.path.join(root, "roi_hook")
    for extra in ("privacy_guard.py", "privacy_patch.py", "wait_patch.py"):
        p = os.path.join(hook_dir, extra)
        out.append((f"files.{extra}", "ok" if os.path.isfile(p) else "warn",
                    f"roi_hook/{extra} " + ("存在" if os.path.isfile(p) else "缺失（对应补丁降级）")))
    return out


def _has_module(name):
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def check_deps(ctx):
    out = []
    for mod in CORE_DEPS:
        ok = _has_module(mod)
        out.append((f"deps.{mod}", "ok" if ok else "fail",
                    f"{mod} 可用" if ok else f"缺少核心依赖 {mod}（pip install 后重试）"))
    for mod, why in OPTIONAL_DEPS:
        ok = _has_module(mod)
        out.append((f"deps.{mod}", "ok" if ok else "warn",
                    f"{mod} 可用" if ok else f"未安装 {mod}（{why}）"))
    return out


def load_toml(path):
    try:
        import tomllib
    except Exception:
        return None, "缺少 tomllib（Python 需 3.11+）"
    try:
        with open(path, "rb") as f:
            return tomllib.load(f), None
    except FileNotFoundError:
        return None, "文件不存在"
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def _as_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def check_config(ctx):
    root = ctx.get("root") or HERE
    path = os.path.join(root, "bridge.toml")
    cfg, err = load_toml(path)
    if cfg is None:
        st = "warn" if err == "文件不存在" else "fail"
        return [("config.load", st, f"bridge.toml {err}（使用内置默认）" if st == "warn"
                 else f"bridge.toml 解析失败：{err}")]
    ctx["cfg"] = cfg
    out = [("config.load", "ok", f"bridge.toml 可解析（顶层 {len(cfg)} 个键）")]
    onoff = ("on", "off")
    for k in ("smart_wait", "privacy", "shell", "confirm", "roi"):
        if k in cfg:
            v = str(cfg.get(k)).strip().lower()
            out.append((f"config.{k}", "ok" if v in onoff else "warn",
                        f"{k}={cfg.get(k)!r}" + ("" if v in onoff else "（应为 on/off）")))
    if "max_edge" in cfg:
        me = _as_int(cfg.get("max_edge"))
        good = me is not None and 320 <= me <= 2560
        out.append(("config.max_edge", "ok" if good else "warn",
                    f"max_edge={cfg.get('max_edge')!r}" + ("" if good else "（应为 320~2560 整数）")))
    if "jpeg_quality" in cfg:
        jq = _as_int(cfg.get("jpeg_quality"))
        good = jq is not None and 30 <= jq <= 95
        out.append(("config.jpeg_quality", "ok" if good else "warn",
                    f"jpeg_quality={cfg.get('jpeg_quality')!r}" + ("" if good else "（应为 30~95 整数）")))
    eng = cfg.get("engine")
    if eng:
        reasons = []
        try:
            import executors as _ex
            if eng not in _ex.engine_names():
                reasons.append(f"未知档位 {eng!r}（--list-engines 可查）")
        except Exception:
            reasons.append("无法加载 executors 校验档位")
        out.append(("config.engine", "ok" if not reasons else "warn",
                    f"engine={eng!r}" + ("" if not reasons else "：" + "；".join(reasons))))
    return out


def _key_env_for(cfg):
    cfg = cfg or {}
    eng = cfg.get("engine")
    spec = {}
    engines = cfg.get("engines")
    if eng and isinstance(engines, dict):
        spec = engines.get(eng) or {}
    if not isinstance(spec, dict):
        spec = {}
    return str(spec.get("planner_key_env") or cfg.get("planner_key_env") or DEFAULT_KEY_ENV).strip()


def check_keys(ctx):
    key_env = _key_env_for(ctx.get("cfg"))
    v = os.environ.get(key_env, "")
    if v.strip():
        return [("keys.model", "ok", f"{key_env} 已设置（长度 {len(v)}，不打印值）")]
    return [("keys.model", "fail", f"未设置 {key_env}：模型调用会失败（在环境变量里配置后重开终端）")]


def check_assets(ctx):
    home = os.path.expanduser("~")
    out = []
    assets = [
        ("assets.voiceprint", os.path.join(home, ".freefall-bridge", "voiceprint.npz"),
         "声纹模板（--vp 开启才必需）"),
        ("assets.face_model", os.path.join(home, ".freefall-bridge", "face_model.npz"),
         "主人人脸模型（--greet/--lock-on-away 用）"),
        ("assets.kws_model", os.path.join(ctx.get("root") or HERE, "models",
         "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"), "本地 KWS 唤醒词模型目录"),
        ("assets.cabin_memory", os.path.join(home, ".letme-remember", "data-cabin"), "座舱记忆库目录"),
    ]
    for cid, path, why in assets:
        exists = os.path.exists(path)
        out.append((cid, "ok" if exists else "warn",
                    f"{why}：" + ("已就绪" if exists else f"未找到（{path}）")))
    logs = os.path.join(ctx.get("root") or HERE, "logs")
    if os.path.isdir(logs) and os.access(logs, os.W_OK):
        out.append(("assets.logs", "ok", "logs/ 存在且可写"))
    else:
        out.append(("assets.logs", "warn", "logs/ 不存在或不可写（首次运行会自动创建）"))
    return out


def check_tools(ctx):
    out = []
    for tool, why in (("git", "版本管理"), ("powershell", "截图/脚本调用")):
        p = shutil.which(tool)
        out.append((f"tools.{tool}", "ok" if p else "warn",
                    f"{tool} 可用" if p else f"{tool} 不在 PATH（{why}）"))
    edge = shutil.which("edge-tts")
    out.append(("tools.edge_tts", "ok" if edge else "warn",
                "edge-tts 可用" if edge else "未找到 edge-tts（TTS 可能回退 sapi/无声）"))
    root = ctx.get("root") or HERE
    ff_py = os.path.join(root, "src-freefall", ".venv312", "Scripts", "python.exe")
    out.append(("tools.freefall_python", "ok" if os.path.isfile(ff_py) else "fail",
                f"freefall 解释器：{ff_py}" if os.path.isfile(ff_py) else f"缺少 {ff_py}"))
    ff_src = os.path.join(root, "src-freefall", "src", "freefall")
    out.append(("tools.freefall_src", "ok" if os.path.isdir(ff_src) else "fail",
                "freefall 源码目录存在" if os.path.isdir(ff_src) else f"缺少 {ff_src}"))
    return out


def check_online(ctx):
    if not ctx.get("online"):
        return [("online.model", "skip", "未启用（加 --online 才试模型网关连通）")]
    cfg = ctx.get("cfg") or {}
    key_env = _key_env_for(cfg)
    key = os.environ.get(key_env, "").strip()
    if not key:
        return [("online.model", "skip", f"未设置 {key_env}，跳过连通测试")]
    base = str(cfg.get("planner_base_url") or "").strip().rstrip("/")
    if not base:
        try:
            import executors as _ex
            base = str(getattr(_ex, "DEFAULT_PLANNER_BASE_URL", DEFAULT_BASE_URL)).rstrip("/")
        except Exception:
            base = DEFAULT_BASE_URL
    url = base + "/models"
    try:
        import urllib.error
        import urllib.request
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"})
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=8) as resp:
            code = getattr(resp, "status", 200)
        ms = int((time.time() - t0) * 1000)
        if 200 <= code < 300:
            return [("online.model", "ok", f"模型网关可达（HTTP {code}，{ms}ms）")]
        return [("online.model", "fail", f"模型网关返回 HTTP {code}（{ms}ms）")]
    except Exception as exc:  # URLError / HTTPError / timeout
        return [("online.model", "fail", f"模型网关连不上：{type(exc).__name__}: {str(exc)[:120]}")]


CHECKS = (
    ("env", check_env),
    ("files", check_files),
    ("deps", check_deps),
    ("config", check_config),
    ("keys", check_keys),
    ("assets", check_assets),
    ("tools", check_tools),
    ("online", check_online),
)
GROUPS = tuple(g for g, _ in CHECKS)
VALID_STATUS = ("ok", "warn", "fail", "skip")


# ---------------------------------------------------------------------------
# 编排 / 输出
# ---------------------------------------------------------------------------
def run_checks(only=None, online=False, ctx=None, checks=None):
    """跑检查 → 结果列表（dict: id/group/status/detail）。永不抛异常。"""
    ctx = dict(ctx or {})
    ctx.setdefault("root", HERE)
    ctx["online"] = bool(online)
    if "cfg" not in ctx:
        try:
            cfg, _err = load_toml(os.path.join(ctx["root"], "bridge.toml"))
            ctx["cfg"] = cfg or {}
        except Exception:
            ctx["cfg"] = {}
    pool = list(checks if checks is not None else CHECKS)
    if only:
        want = {str(x).strip().lower() for x in only if str(x).strip()}
        pool = [(g, fn) for g, fn in pool if g in want]
    results = []
    for group, fn in pool:
        try:
            rows = fn(ctx) or []
        except Exception as exc:
            rows = [(f"{group}.error", "fail", f"检查自身异常：{type(exc).__name__}: {exc}")]
        for row in rows:
            try:
                cid, status, detail = row
            except Exception:
                cid, status, detail = f"{group}.row", "fail", f"检查返回格式错误：{row!r}"
            if status not in VALID_STATUS:
                status = "warn"
            results.append({"id": str(cid), "group": group,
                            "status": status, "detail": str(detail)})
    return results


def summarize(results):
    counts = {"ok": 0, "warn": 0, "fail": 0, "skip": 0}
    for r in results or ():
        st = r.get("status") if isinstance(r, dict) else None
        if st in counts:
            counts[st] += 1
    total = sum(counts.values())
    return {"ok": counts["ok"], "warn": counts["warn"], "fail": counts["fail"],
            "skip": counts["skip"], "total": total, "healthy": counts["fail"] == 0}


def format_text(results, elapsed=0.0):
    lines = []
    for r in results or ():
        tag = str(r.get("status", "?")).upper()
        lines.append(f"[{tag:4s}] {r.get('id', ''):24s} {r.get('detail', '')}".rstrip())
    s = summarize(results)
    lines.append("")
    lines.append(f"汇总：通过 {s['ok']} / 警告 {s['warn']} / 失败 {s['fail']} / 跳过 {s['skip']}"
                 f"（共 {s['total']} 项，{elapsed:.2f}s）"
                 + ("" if s["healthy"] else "  ← 有 FAIL，按上面提示处理"))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="freefall-voice-bridge 环境体检 doctor")
    ap.add_argument("--json", action="store_true", help="只输出 JSON（机器可读）")
    ap.add_argument("--only", default="", help="只查这些组（逗号分隔，如 env,deps）")
    ap.add_argument("--list", action="store_true", help="列出检查组")
    ap.add_argument("--online", action="store_true", help="额外试一次模型网关连通（联网）")
    args = ap.parse_args(argv)
    if args.list:
        print("检查组：" + "、".join(GROUPS))
        return 0
    only = [x for x in str(args.only or "").split(",") if x.strip()]
    if only:
        bad = [x for x in only if x.strip().lower() not in GROUPS]
        if bad:
            print(f"[doctor] 未知检查组：{','.join(bad)}（可用：{','.join(GROUPS)}）", file=sys.stderr)
            return 2
    t0 = time.time()
    results = run_checks(only=only or None, online=bool(args.online))
    s = summarize(results)
    elapsed = time.time() - t0
    if args.json:
        print(json.dumps({"tool": "doctor", "elapsed_sec": round(elapsed, 3),
                          "results": results, "summary": s}, ensure_ascii=False))
    else:
        print(f"[doctor] freefall-voice-bridge 环境体检（Python {sys.version.split()[0]} @ {sys.platform}）")
        print(format_text(results, elapsed))
    return 0 if s["healthy"] else 1


if __name__ == "__main__":
    sys.exit(main())
