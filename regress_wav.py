"""回归：voice_sample.wav 全链路 + gate 用例。"""
import subprocess, sys, os, shutil, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
tmp_cabin = tempfile.mkdtemp(prefix="regress-cabin-")
env = dict(os.environ); env["PYTHONIOENCODING"] = "utf-8"
env["FREEFALL_CABIN_DATA"] = tmp_cabin  # 回归不碰真实座舱库（临时库隔离）
r = subprocess.run([sys.executable, "voice_bridge.py", "--wav", "voice_sample.wav",
                    "--wake", "", "--dry-run"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                   timeout=60, env=env)
out = r.stdout
print(f"exit={r.returncode}")
keys = ["[WAV]", "[原文]", "[听懂]", "[执行", "[继续听", "[退出]"]
for ln in out.splitlines():
    if any(k in ln for k in keys):
        print(ln)
if r.stderr.strip():
    print("STDERR:", r.stderr[:500])
assert r.returncode == 0, "回归退出码非 0"
assert "[原文]" in out and "[听懂]" in out, "转写/执行链路缺失"
shutil.rmtree(tmp_cabin, ignore_errors=True)
print("=== 回归 PASS ===")
